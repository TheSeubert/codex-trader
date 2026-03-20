from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from codex_trader.config.settings import historical_level_detection_config
from codex_trader.domain.models import (
    Bias,
    Candle,
    DailyTradePlan,
    OptionContract,
    OptionRight,
    PlannedLevel,
    ScenarioPlan,
)
from codex_trader.reporting.portfolio_report import PortfolioDayReport
from codex_trader.storage.database import connect, initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import DetectedLevel, LevelKind


def test_repository_loads_one_session_of_underlying_and_option_bars(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)

    repository.save_underlying_bars(
        symbol="SPY",
        timeframe="1Min",
        bars=[
            {
                "timestamp_utc": datetime(2026, 3, 18, 13, 30, tzinfo=UTC).isoformat(),
                "open": 560.0,
                "high": 561.0,
                "low": 559.5,
                "close": 560.5,
                "volume": 1000.0,
            }
        ],
    )
    contract = OptionContract(
        symbol="SPY260318C00560000",
        underlying="SPY",
        expiration="2026-03-18",
        strike=560.0,
        right=OptionRight.CALL,
    )
    repository.save_option_bars(
        contract=contract,
        timeframe="1Min",
        bars=[
            Candle(
                symbol=contract.symbol,
                timestamp=datetime(2026, 3, 18, 14, 0, tzinfo=UTC),
                open=1.0,
                high=1.1,
                low=0.95,
                close=1.05,
                volume=25.0,
            )
        ],
    )

    stock_bars = repository.load_underlying_bars(symbol="SPY", session_date=date(2026, 3, 18))
    option_bars = repository.load_option_bars(
        symbol=contract.symbol,
        session_date=date(2026, 3, 18),
    )

    assert len(stock_bars) == 1
    assert stock_bars[0].close == 560.5
    assert len(option_bars) == 1
    assert option_bars[0].close == 1.05


def test_repository_saves_and_loads_portfolio_day_reports(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)

    repository.save_portfolio_day_reports(
        [
            PortfolioDayReport(
                session_date="2026-03-18",
                underlying="QQQ",
                setup_name="early",
                bias="bearish",
                contract_symbol="QQQ260318P00601000",
                entry_time_utc=datetime(2026, 3, 18, 14, 18, tzinfo=UTC).isoformat(),
                entry_price=2.24,
                quantity=4,
                position_cost=896.0,
                pnl_dollars=482.0,
                pnl_pct=53.79,
                trades=4,
                wins=3,
                losses=1,
                selection="QQQ early bearish",
                detail="QQQ260318P00601000 x4 @ 2.24 entry_et=10:18",
            )
        ]
    )

    reports = repository.load_portfolio_day_reports(
        date_from=date(2026, 3, 18),
        date_to=date(2026, 3, 18),
    )

    assert len(reports) == 1
    assert reports[0].underlying == "QQQ"
    assert reports[0].pnl_dollars == 482.0
    assert reports[0].selection == "QQQ early bearish"


def test_repository_loads_underlying_bars_across_utc_range(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)

    repository.save_underlying_bars(
        symbol="SPY",
        timeframe="1Min",
        bars=[
            {
                "timestamp_utc": datetime(2026, 3, 17, 13, 30, tzinfo=UTC).isoformat(),
                "open": 558.0,
                "high": 559.0,
                "low": 557.5,
                "close": 558.5,
                "volume": 900.0,
            },
            {
                "timestamp_utc": datetime(2026, 3, 18, 13, 30, tzinfo=UTC).isoformat(),
                "open": 560.0,
                "high": 561.0,
                "low": 559.5,
                "close": 560.5,
                "volume": 1000.0,
            },
        ],
    )

    bars = repository.load_underlying_bars_between(
        symbol="SPY",
        start=datetime(2026, 3, 17, 13, 0, tzinfo=UTC),
        end=datetime(2026, 3, 17, 20, 0, tzinfo=UTC),
    )

    assert len(bars) == 1
    assert bars[0].close == 558.5


def test_repository_loads_latest_historical_level_snapshots(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    levels = [
        DetectedLevel(
            price=600.0,
            lower_bound=599.5,
            upper_bound=600.5,
            touch_count=3,
            swing_high_touches=2,
            swing_low_touches=1,
            first_seen=datetime(2026, 3, 10, 15, 0, tzinfo=UTC),
            last_seen=datetime(2026, 3, 18, 15, 0, tzinfo=UTC),
            kind=LevelKind.RESISTANCE,
            strength=3.2,
            source_prices=(599.5, 600.0, 600.5),
        )
    ]
    repository.save_historical_levels(symbol="QQQ", as_of_date=date(2026, 3, 18), levels=levels)
    repository.save_historical_levels(symbol="QQQ", as_of_date=date(2026, 3, 19), levels=levels)
    repository.save_historical_levels(symbol="SPY", as_of_date=date(2026, 3, 18), levels=levels)

    snapshots = repository.load_historical_level_snapshots(as_of_date=date(2026, 3, 19))
    qqq_snapshot = repository.load_historical_level_snapshot(
        symbol="QQQ",
        as_of_date=date(2026, 3, 19),
    )

    assert [snapshot.symbol for snapshot in snapshots] == ["QQQ", "SPY"]
    assert snapshots[0].as_of_date == "2026-03-19"
    assert len(snapshots[0].levels) == 1
    assert qqq_snapshot is not None
    assert qqq_snapshot.as_of_date == "2026-03-19"
    assert qqq_snapshot.levels[0].kind is LevelKind.RESISTANCE


def test_repository_saves_live_trade_session_order_and_fill(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    started_at = datetime(2026, 3, 19, 14, 20, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id="session-1",
        session_date=date(2026, 3, 19),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="QQQ",
        setup_name="early",
        bias="bearish",
        contract_symbol="QQQ260319P00601000",
        selection_score=10.5,
        status="completed",
        detail="session complete",
    )
    repository.save_live_order(
        session_id="session-1",
        order_id="order-1",
        symbol="QQQ260319P00601000",
        action="buy_to_open",
        quantity=4,
        limit_price=2.12,
        status="filled",
        submitted_at=started_at,
        filled_at=started_at,
        filled_avg_price=2.1,
        reason="entry",
    )
    repository.save_live_fill(
        session_id="session-1",
        order_id="order-1",
        symbol="QQQ260319P00601000",
        action="buy_to_open",
        quantity=4,
        price=2.1,
        filled_at=started_at,
        event_type="fill",
        reason="entry fill",
    )
    repository.save_live_session_event(
        session_id="session-1",
        observed_at=started_at,
        level="INFO",
        event_type="market_closed_observe_only",
        message=(
            "Observe-only mode stayed active through market close after daily trade cap reached."
        ),
    )

    connection = connect(database_path)
    try:
        session_row = connection.execute(
            "SELECT status, contract_symbol FROM live_trade_sessions WHERE session_id = ?",
            ("session-1",),
        ).fetchone()
        order_row = connection.execute(
            "SELECT status, filled_avg_price FROM live_orders WHERE order_id = ?",
            ("order-1",),
        ).fetchone()
        fill_row = connection.execute(
            "SELECT price, event_type FROM live_fills WHERE order_id = ?",
            ("order-1",),
        ).fetchone()
        event_row = connection.execute(
            "SELECT event_type, level FROM live_session_events WHERE session_id = ?",
            ("session-1",),
        ).fetchone()
    finally:
        connection.close()

    assert session_row is not None
    assert session_row["status"] == "completed"
    assert session_row["contract_symbol"] == "QQQ260319P00601000"
    assert order_row is not None
    assert order_row["status"] == "filled"
    assert float(order_row["filled_avg_price"]) == 2.1
    assert fill_row is not None
    assert float(fill_row["price"]) == 2.1
    assert fill_row["event_type"] == "fill"
    assert event_row is not None
    assert event_row["event_type"] == "market_closed_observe_only"
    assert event_row["level"] == "INFO"


def test_repository_load_latest_live_trade_session_can_require_fills(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    older_started_at = datetime(2026, 3, 19, 18, 0, tzinfo=UTC)
    newer_started_at = datetime(2026, 3, 19, 20, 30, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id="session-with-fills",
        session_date=date(2026, 3, 19),
        started_at=older_started_at,
        finished_at=older_started_at,
        mode="paper-live",
        underlying="QQQ",
        setup_name="early",
        bias="bearish",
        contract_symbol="QQQ260319P00601000",
        selection_score=10.5,
        status="completed",
        detail="completed",
    )
    repository.save_live_fill(
        session_id="session-with-fills",
        order_id="order-1",
        symbol="QQQ260319P00601000",
        action="buy_to_open",
        quantity=4,
        price=2.1,
        filled_at=older_started_at,
        event_type="fill",
        reason="entry fill",
    )
    repository.save_live_trade_session(
        session_id="session-without-fills",
        session_date=date(2026, 3, 20),
        started_at=newer_started_at,
        finished_at=None,
        mode="paper-live",
        underlying=None,
        setup_name=None,
        bias=None,
        contract_symbol=None,
        selection_score=None,
        status="waiting_market_open",
        detail="waiting",
    )

    latest_any = repository.load_latest_live_trade_session()
    latest_with_fills = repository.load_latest_live_trade_session(require_fills=True)

    assert latest_any is not None
    assert latest_any.session_id == "session-without-fills"
    assert latest_with_fills is not None
    assert latest_with_fills.session_id == "session-with-fills"


def test_repository_saves_and_loads_trade_plan_and_historical_levels(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_date = date(2026, 3, 19)
    first_seen = datetime(2025, 12, 1, 20, 0, tzinfo=UTC)
    last_seen = datetime(2026, 3, 18, 20, 0, tzinfo=UTC)

    repository.save_historical_levels(
        symbol="SPY",
        as_of_date=session_date,
        levels=[
            DetectedLevel(
                price=587.0,
                lower_bound=586.4,
                upper_bound=587.3,
                touch_count=4,
                swing_high_touches=3,
                swing_low_touches=1,
                first_seen=first_seen,
                last_seen=last_seen,
                kind=LevelKind.RESISTANCE,
                strength=7.2,
                source_prices=(586.4, 586.9, 587.1, 587.3),
            )
        ],
    )
    repository.save_trade_plan(
        DailyTradePlan(
            symbol="SPY",
            market_date=session_date.isoformat(),
            estimated_open_price=584.5,
            scenarios={
                Bias.BULLISH: ScenarioPlan(
                    bias=Bias.BULLISH,
                    entry_level=587.0,
                    stop_level=582.0,
                    exit_levels=(590.0, 594.0),
                    notes="bullish",
                ),
                Bias.NEUTRAL: ScenarioPlan(
                    bias=Bias.NEUTRAL,
                    entry_level=584.5,
                    stop_level=582.0,
                    exit_levels=(587.0,),
                    notes="neutral",
                ),
                Bias.BEARISH: ScenarioPlan(
                    bias=Bias.BEARISH,
                    entry_level=582.0,
                    stop_level=587.0,
                    exit_levels=(579.0, 576.0),
                    notes="bearish",
                ),
            },
            levels_in_play=(
                PlannedLevel(
                    price=587.0,
                    lower_bound=586.4,
                    upper_bound=587.3,
                    touch_count=4,
                    kind="resistance",
                    strength=7.2,
                    first_seen_utc=first_seen.isoformat(),
                    last_seen_utc=last_seen.isoformat(),
                    significance="high",
                ),
            ),
            context_notes="stored plan",
        )
    )

    levels = repository.load_historical_levels(symbol="SPY", as_of_date=session_date)
    plan = repository.load_trade_plan(symbol="SPY", market_date=session_date)

    assert len(levels) == 1
    assert levels[0].price == 587.0
    assert plan is not None
    assert plan.market_date == "2026-03-19"
    assert plan.estimated_open_price == 584.5
    assert plan.levels_in_play[0].price == 587.0


def test_repository_rejects_stale_historical_level_snapshot_provenance(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    level_config = historical_level_detection_config()
    levels = [
        DetectedLevel(
            price=587.0,
            lower_bound=586.4,
            upper_bound=587.3,
            touch_count=4,
            swing_high_touches=3,
            swing_low_touches=1,
            first_seen=datetime(2025, 12, 1, 20, 0, tzinfo=UTC),
            last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
            kind=LevelKind.RESISTANCE,
            strength=7.2,
            source_prices=(586.4, 586.9, 587.1, 587.3),
        )
    ]
    repository.save_historical_levels(
        symbol="SPY",
        as_of_date=date(2026, 3, 19),
        levels=levels,
        lookback_days=180,
        level_config=level_config,
    )

    assert (
        repository.load_historical_levels(
            symbol="SPY",
            as_of_date=date(2026, 3, 19),
            lookback_days=365,
            level_config=level_config,
        )
        == []
    )


def test_repository_loads_historical_level_snapshot_provenance(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    level_config = historical_level_detection_config()
    repository.save_historical_levels(
        symbol="QQQ",
        as_of_date=date(2026, 3, 19),
        levels=[
            DetectedLevel(
                price=600.0,
                lower_bound=599.5,
                upper_bound=600.5,
                touch_count=3,
                swing_high_touches=2,
                swing_low_touches=1,
                first_seen=datetime(2026, 3, 10, 15, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 15, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=3.2,
                source_prices=(599.5, 600.0, 600.5),
            )
        ],
        lookback_days=365,
        level_config=level_config,
    )

    snapshot = repository.load_historical_level_snapshot(
        symbol="QQQ",
        as_of_date=date(2026, 3, 19),
    )

    assert snapshot is not None
    assert snapshot.lookback_days == 365
    assert snapshot.level_config == level_config


def test_repository_preserves_zero_selection_score(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    started_at = datetime(2026, 3, 19, 14, 20, tzinfo=UTC)
    repository.save_live_trade_session(
        session_id="session-zero-score",
        session_date=date(2026, 3, 19),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="SPY",
        setup_name="early",
        bias="bullish",
        contract_symbol="SPY260319C00587000",
        selection_score=0.0,
        status="preview",
        detail="zero score preview",
    )

    session = repository.load_live_trade_session("session-zero-score")

    assert session is not None
    assert session.selection_score == 0.0


def test_repository_save_live_order_upsert_updates_mutable_fields(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    submitted_at = datetime(2026, 3, 19, 14, 20, tzinfo=UTC)

    repository.save_live_order(
        session_id="session-1",
        order_id="order-1",
        symbol="QQQ260319P00601000",
        action="sell_to_close",
        quantity=2,
        limit_price=1.25,
        status="accepted",
        submitted_at=submitted_at,
        reason="initial",
    )
    repository.save_live_order(
        session_id="session-1",
        order_id="order-1",
        symbol="QQQ260319P00601000",
        action="sell_to_close",
        quantity=1,
        limit_price=1.18,
        status="replaced",
        submitted_at=submitted_at + timedelta(seconds=15),
        reason="entry timeout cancel",
        replaced_at=submitted_at + timedelta(seconds=20),
        replaced_by_order_id="order-2",
        replaces_order_id="order-0",
    )

    connection = connect(database_path)
    try:
        order_row = connection.execute(
            """
            SELECT
                quantity,
                limit_price,
                status,
                submitted_at_utc,
                replaced_at_utc,
                replaced_by_order_id,
                replaces_order_id,
                reason
            FROM live_orders
            WHERE order_id = ?
            """,
            ("order-1",),
        ).fetchone()
    finally:
        connection.close()

    assert order_row is not None
    assert int(order_row["quantity"]) == 1
    assert float(order_row["limit_price"]) == 1.18
    assert order_row["status"] == "replaced"
    assert order_row["submitted_at_utc"] == (submitted_at + timedelta(seconds=15)).isoformat()
    assert order_row["replaced_at_utc"] == (submitted_at + timedelta(seconds=20)).isoformat()
    assert order_row["replaced_by_order_id"] == "order-2"
    assert order_row["replaces_order_id"] == "order-0"
    assert order_row["reason"] == "entry timeout cancel"
