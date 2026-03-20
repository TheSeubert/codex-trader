from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from codex_trader.config.settings import RiskConfig, historical_level_detection_config
from codex_trader.domain.models import Bias, Candle, ReplayResult
from codex_trader.reporting.summary import render_portfolio_range_summary
from codex_trader.services.portfolio_backtest import (
    SETUPS,
    PortfolioCandidate,
    PortfolioRun,
    PortfolioSelectorConfig,
    StoredPortfolioBacktestService,
    _find_candidate,
    _qualifies_level_context,
    _score_candidate,
)
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import BreakHoldRetestMatch, DetectedLevel, LevelKind


@dataclass
class FakeRepository:
    saved_runs: list[tuple[str, ReplayResult]]

    def load_underlying_bars(self, symbol: str, session_date: date) -> list[Candle]:
        return [
            Candle(
                symbol=symbol,
                timestamp=datetime(2026, 3, 13, 14, 30, tzinfo=UTC),
                open=100.0,
                high=101.0,
                low=99.0,
                close=100.5,
                volume=1_000.0,
            )
        ]

    def load_underlying_bars_between(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        return []

    def save_replay_result(self, run_label: str, result: ReplayResult) -> None:
        self.saved_runs.append((run_label, result))


def test_score_candidate_keeps_current_baseline_ranking_bias() -> None:
    early_candidate = PortfolioCandidate(
        symbol="QQQ",
        setup=SETUPS[0],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="QQQ",
            timestamp=datetime(2026, 3, 13, 14, 19, tzinfo=UTC),
            open=600.0,
            high=600.2,
            low=599.8,
            close=599.98,
            volume=5_000.0,
        ),
        volume_ratio=1.58,
        score_feature=24.0,
        reason="qqq early",
        level_price=600.0,
        level_strength=4.0,
        level_score=0.0,
        has_qualifying_level_context=True,
    )
    confirmed_candidate = PortfolioCandidate(
        symbol="IWM",
        setup=SETUPS[1],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="IWM",
            timestamp=datetime(2026, 3, 13, 14, 43, tzinfo=UTC),
            open=247.9,
            high=248.0,
            low=247.5,
            close=247.67,
            volume=6_000.0,
        ),
        volume_ratio=2.08,
        score_feature=24.0,
        reason="iwm confirmed",
        level_price=247.8,
        level_strength=6.0,
        level_score=6.0,
        has_qualifying_level_context=True,
    )

    selector_config = PortfolioSelectorConfig()
    assert _score_candidate(
        early_candidate,
        option_entry_price=2.23,
        config=selector_config,
    ) > _score_candidate(
        confirmed_candidate,
        option_entry_price=0.94,
        config=selector_config,
    )


def test_portfolio_service_selects_highest_ranked_candidate(monkeypatch) -> None:
    repository = FakeRepository(saved_runs=[])
    service = StoredPortfolioBacktestService(repository=repository, risk=RiskConfig())
    qqq_candidate = PortfolioCandidate(
        symbol="QQQ",
        setup=SETUPS[0],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="QQQ",
            timestamp=datetime(2026, 3, 13, 14, 19, tzinfo=UTC),
            open=600.0,
            high=600.2,
            low=599.8,
            close=599.98,
            volume=5_000.0,
        ),
        volume_ratio=1.58,
        score_feature=18.0,
        reason="qqq early",
        level_price=600.0,
        level_strength=4.0,
        level_score=0.0,
        has_qualifying_level_context=True,
    )
    iwm_candidate = PortfolioCandidate(
        symbol="IWM",
        setup=SETUPS[1],
        bias=Bias.BEARISH,
        candle=Candle(
            symbol="IWM",
            timestamp=datetime(2026, 3, 13, 14, 43, tzinfo=UTC),
            open=247.9,
            high=248.0,
            low=247.5,
            close=247.67,
            volume=6_000.0,
        ),
        volume_ratio=2.08,
        score_feature=24.0,
        reason="iwm confirmed",
        level_price=247.8,
        level_strength=6.0,
        level_score=6.0,
        has_qualifying_level_context=True,
    )

    def fake_find_candidate(  # noqa: ANN001
        symbol: str,
        candles: list[Candle],
        setup,
        historical_levels,
        config,
    ):
        if symbol == "QQQ" and setup.name == "early":
            return qqq_candidate
        if symbol == "IWM" and setup.name == "confirmed":
            return iwm_candidate
        return None

    def fake_select_option_contract(repository, candidate, session_date):  # noqa: ANN001
        price = 2.23 if candidate.symbol == "QQQ" else 0.94
        return (
            f"{candidate.symbol}260313P00000000",
            [
                Candle(
                    symbol=f"{candidate.symbol}260313P00000000",
                    timestamp=candidate.candle.timestamp,
                    open=price,
                    high=price + 0.1,
                    low=price - 0.1,
                    close=price,
                    volume=10.0,
                )
            ],
            price,
        )

    def fake_score_candidate(
        candidate: PortfolioCandidate,
        option_entry_price: float,
        config: PortfolioSelectorConfig,
    ) -> float:
        if candidate.symbol == "QQQ":
            return 10.0
        return 25.0

    def fake_replay(  # noqa: ANN001
        self,
        contract,
        entry_price,
        quantity,
        stop_price,
        quotes,
        stop_grace_minutes=0,
    ):
        return ReplayResult(
            symbol=contract.underlying,
            trades=1,
            wins=1,
            losses=0,
            realized_pnl=710.0,
            average_pnl=710.0,
            max_win=710.0,
            max_loss=710.0,
        )

    monkeypatch.setattr(
        "codex_trader.services.portfolio_backtest._find_candidate",
        fake_find_candidate,
    )
    monkeypatch.setattr(
        "codex_trader.services.portfolio_backtest._select_option_contract",
        fake_select_option_contract,
    )
    monkeypatch.setattr(
        "codex_trader.services.portfolio_backtest._score_candidate",
        fake_score_candidate,
    )
    monkeypatch.setattr(
        "codex_trader.services.replay.ReplayService.run_position_replay",
        fake_replay,
    )

    result = service.run_session(
        underlyings=("SPY", "QQQ", "IWM"),
        session_date=date(2026, 3, 13),
    )

    assert result.underlying == "IWM"
    assert result.setup_name == "confirmed"
    assert result.replay.realized_pnl == 710.0
    assert repository.saved_runs[0][0] == "2026-03-13:confirmed:IWM"


def test_portfolio_run_range_skips_weekends() -> None:
    class StubPortfolioService(StoredPortfolioBacktestService):
        def __init__(self) -> None:
            pass

        def run_session(self, underlyings: tuple[str, ...], session_date: date) -> PortfolioRun:
            return PortfolioRun(
                session_date=session_date,
                underlying="QQQ",
                setup_name="early",
                bias="bullish",
                contract_symbol="QQQ260313C00000000",
                replay=ReplayResult(
                    symbol="QQQ",
                    trades=1,
                    wins=1,
                    losses=0,
                    realized_pnl=100.0,
                    average_pnl=100.0,
                    max_win=100.0,
                    max_loss=100.0,
                ),
                entry_time_utc=datetime(2026, 3, 13, 14, 30, tzinfo=UTC),
                entry_price=1.5,
                quantity=2,
                stop_price=1.05,
                position_cost=300.0,
                reason="stub",
                selection_score=10.0,
            )

    results = StubPortfolioService().run_range(
        underlyings=("SPY", "QQQ", "IWM"),
        start_date=date(2026, 3, 13),
        end_date=date(2026, 3, 16),
    )

    assert [item.session_date for item in results] == [date(2026, 3, 13), date(2026, 3, 16)]
    assert render_portfolio_range_summary(results) == (
        "days=2, positive_days=2, negative_days=0, flat_days=0, realized_pnl=$200.00"
    )


def test_portfolio_run_range_skips_missing_holiday_sessions() -> None:
    class StubPortfolioService(StoredPortfolioBacktestService):
        def __init__(self) -> None:
            pass

        def run_session(self, underlyings: tuple[str, ...], session_date: date) -> PortfolioRun:
            if session_date == date(2026, 1, 19):
                raise ValueError("No underlying bars returned for SPY on 2026-01-19.")
            return PortfolioRun(
                session_date=session_date,
                underlying="IWM",
                setup_name="confirmed",
                bias="bearish",
                contract_symbol="IWM260120P00000000",
                replay=ReplayResult(
                    symbol="IWM",
                    trades=1,
                    wins=1,
                    losses=0,
                    realized_pnl=75.0,
                    average_pnl=75.0,
                    max_win=75.0,
                    max_loss=75.0,
                ),
                entry_time_utc=datetime(2026, 1, 20, 15, 30, tzinfo=UTC),
                entry_price=0.95,
                quantity=4,
                stop_price=0.71,
                position_cost=380.0,
                reason="stub",
                selection_score=8.0,
            )

    results = StubPortfolioService().run_range(
        underlyings=("SPY", "QQQ", "IWM"),
        start_date=date(2026, 1, 16),
        end_date=date(2026, 1, 20),
    )

    assert [item.session_date for item in results] == [date(2026, 1, 16), date(2026, 1, 20)]


def test_find_candidate_returns_none_without_setup_conditions() -> None:
    candles = [
        Candle(
            symbol="SPY",
            timestamp=datetime(2026, 3, 18, 14, 31, tzinfo=UTC),
            open=560.0,
            high=560.1,
            low=559.9,
            close=560.0,
            volume=100.0,
        )
        for _ in range(60)
    ]

    candidate = _find_candidate(
        symbol="SPY",
        candles=candles,
        setup=SETUPS[1],
        historical_levels=[],
        config=PortfolioSelectorConfig(),
    )

    assert candidate is None


def test_find_candidate_marks_missing_level_context_for_bullish_confirmed_setup() -> None:
    candles = [
        Candle(
            symbol="IWM",
            timestamp=datetime(2026, 3, 18, 14, 31, tzinfo=UTC) + timedelta(minutes=index),
            open=260.0 + (index * 0.01),
            high=260.2 + (index * 0.01),
            low=259.9 + (index * 0.01),
            close=260.15 + (index * 0.01),
            volume=100.0 if index < 48 else 180.0,
        )
        for index in range(60)
    ]

    candidate = _find_candidate(
        symbol="IWM",
        candles=candles,
        setup=SETUPS[1],
        historical_levels=[],
        config=PortfolioSelectorConfig(),
    )

    assert candidate is not None
    assert candidate.has_qualifying_level_context is False


def test_score_candidate_penalizes_breakout_without_level_context() -> None:
    candidate = PortfolioCandidate(
        symbol="QQQ",
        setup=SETUPS[2],
        bias=Bias.BULLISH,
        candle=Candle(
            symbol="QQQ",
            timestamp=datetime(2026, 3, 13, 16, 0, tzinfo=UTC),
            open=610.0,
            high=610.5,
            low=609.9,
            close=610.45,
            volume=5_000.0,
        ),
        volume_ratio=1.8,
        score_feature=12.0,
        reason="late bullish",
        level_price=None,
        level_strength=0.0,
        level_score=0.0,
        has_qualifying_level_context=False,
    )

    penalized = _score_candidate(
        candidate=candidate,
        option_entry_price=1.0,
        config=PortfolioSelectorConfig(),
    )
    unpenalized = _score_candidate(
        replace(
            candidate,
            level_price=610.2,
            level_strength=4.0,
            level_score=5.0,
            has_qualifying_level_context=True,
        ),
        option_entry_price=1.0,
        config=PortfolioSelectorConfig(),
    )

    assert penalized < unpenalized


def test_portfolio_service_loads_full_historical_level_book_for_context_checks(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_date = date(2026, 3, 19)
    repository.save_historical_levels(
        symbol="QQQ",
        as_of_date=session_date,
        lookback_days=365,
        level_config=historical_level_detection_config(),
        levels=[
            DetectedLevel(
                price=600.0,
                lower_bound=599.8,
                upper_bound=600.2,
                touch_count=4,
                swing_high_touches=4,
                swing_low_touches=0,
                first_seen=datetime(2025, 12, 20, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=6.0,
                source_prices=(599.8, 600.0, 600.1, 600.2),
            ),
            DetectedLevel(
                price=612.0,
                lower_bound=611.7,
                upper_bound=612.3,
                touch_count=3,
                swing_high_touches=3,
                swing_low_touches=0,
                first_seen=datetime(2025, 10, 15, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 2, 27, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=5.0,
                source_prices=(611.7, 612.0, 612.3),
            ),
        ],
    )

    service = StoredPortfolioBacktestService(repository=repository, risk=RiskConfig())

    loaded_levels = service._load_historical_levels(
        symbol="QQQ",
        session_date=session_date,
    )

    assert [level.price for level in loaded_levels] == [600.0, 612.0]


def test_qualifies_level_context_uses_full_book_for_next_target_room() -> None:
    levels = [
        DetectedLevel(
            price=600.0,
            lower_bound=599.8,
            upper_bound=600.2,
            touch_count=4,
            swing_high_touches=4,
            swing_low_touches=0,
            first_seen=datetime(2025, 12, 20, 20, 0, tzinfo=UTC),
            last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
            kind=LevelKind.RESISTANCE,
            strength=6.0,
            source_prices=(599.8, 600.0, 600.1, 600.2),
        ),
        DetectedLevel(
            price=612.0,
            lower_bound=611.7,
            upper_bound=612.3,
            touch_count=3,
            swing_high_touches=3,
            swing_low_touches=0,
            first_seen=datetime(2025, 10, 15, 20, 0, tzinfo=UTC),
            last_seen=datetime(2026, 2, 27, 20, 0, tzinfo=UTC),
            kind=LevelKind.RESISTANCE,
            strength=5.0,
            source_prices=(611.7, 612.0, 612.3),
        ),
    ]
    candle = Candle(
        symbol="QQQ",
        timestamp=datetime(2026, 3, 19, 15, 0, tzinfo=UTC),
        open=600.35,
        high=600.7,
        low=599.95,
        close=600.45,
        volume=5_000.0,
    )
    level_match = BreakHoldRetestMatch(
        level=levels[0],
        bias=Bias.BULLISH,
        break_candle=Candle(
            symbol="QQQ",
            timestamp=datetime(2026, 3, 19, 14, 58, tzinfo=UTC),
            open=599.9,
            high=600.7,
            low=599.8,
            close=600.6,
            volume=4_000.0,
        ),
        retest_candle=candle,
        bars_since_break=1,
        retest_distance_pct=0.0001,
        score=10.0,
    )
    config = PortfolioSelectorConfig(minimum_target_room_pct=0.005)

    assert _qualifies_level_context(
        level_match=level_match,
        historical_levels=levels,
        candle=candle,
        bias=Bias.BULLISH,
        config=config,
    )
    assert not _qualifies_level_context(
        level_match=level_match,
        historical_levels=[levels[0]],
        candle=candle,
        bias=Bias.BULLISH,
        config=config,
    )


def test_portfolio_service_keeps_full_level_book_for_context_qualification() -> None:
    session_date = date(2026, 3, 19)
    stored_levels = [
        DetectedLevel(
            price=100.4,
            lower_bound=100.35,
            upper_bound=100.45,
            touch_count=3,
            swing_high_touches=3,
            swing_low_touches=0,
            first_seen=datetime(2025, 12, 1, 15, 0, tzinfo=UTC),
            last_seen=datetime(2026, 3, 18, 15, 0, tzinfo=UTC),
            kind=LevelKind.RESISTANCE,
            strength=4.0,
            source_prices=(100.35, 100.4, 100.45),
        ),
        DetectedLevel(
            price=103.0,
            lower_bound=102.95,
            upper_bound=103.05,
            touch_count=2,
            swing_high_touches=2,
            swing_low_touches=0,
            first_seen=datetime(2025, 10, 1, 15, 0, tzinfo=UTC),
            last_seen=datetime(2026, 3, 10, 15, 0, tzinfo=UTC),
            kind=LevelKind.RESISTANCE,
            strength=3.0,
            source_prices=(102.95, 103.05),
        ),
    ]

    @dataclass
    class LevelRepository:
        levels: list[DetectedLevel]

        def load_historical_levels(self, **kwargs) -> list[DetectedLevel]:  # noqa: ANN003
            return self.levels

    service = StoredPortfolioBacktestService(
        repository=LevelRepository(stored_levels),
        risk=RiskConfig(),
    )

    loaded_levels = service._load_historical_levels(  # noqa: SLF001
        symbol="SPY",
        session_date=session_date,
    )

    assert [level.price for level in loaded_levels] == [100.4, 103.0]
