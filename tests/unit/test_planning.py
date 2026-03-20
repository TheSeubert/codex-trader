from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from codex_trader.config.settings import historical_level_detection_config
from codex_trader.domain.models import Bias
from codex_trader.reporting.trade_plan import (
    export_trade_plan_markdown,
    render_trade_plan_levels,
    render_trade_plan_scenarios,
    render_trade_plan_summary,
)
from codex_trader.services.planning import PlanningService
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import DetectedLevel, LevelKind


def test_planning_service_builds_and_stores_daily_plan(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = PlanningService(repository)
    session_date = date(2026, 3, 19)
    session_start = datetime(2026, 3, 18, 13, 30, tzinfo=UTC)

    repository.save_underlying_bars(
        symbol="SPY",
        timeframe="1Min",
        bars=[
            {
                "timestamp_utc": (session_start + timedelta(minutes=index)).isoformat(),
                "open": 583.0 + (index * 0.01),
                "high": 583.2 + (index * 0.01),
                "low": 582.8 + (index * 0.01),
                "close": 583.0 + (index * 0.01),
                "volume": 1000.0 + index,
            }
            for index in range(240)
        ],
    )
    repository.save_historical_levels(
        symbol="SPY",
        as_of_date=session_date,
        lookback_days=365,
        level_config=historical_level_detection_config(),
        levels=[
            DetectedLevel(
                price=584.0,
                lower_bound=583.8,
                upper_bound=584.1,
                touch_count=3,
                swing_high_touches=0,
                swing_low_touches=3,
                first_seen=datetime(2025, 12, 20, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.SUPPORT,
                strength=6.5,
                source_prices=(583.8, 584.0, 584.1),
            ),
            DetectedLevel(
                price=587.0,
                lower_bound=586.8,
                upper_bound=587.2,
                touch_count=4,
                swing_high_touches=4,
                swing_low_touches=0,
                first_seen=datetime(2025, 11, 20, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=7.5,
                source_prices=(586.8, 586.9, 587.0, 587.2),
            ),
        ],
    )

    result = service.build_and_store(symbol="SPY", session_date=session_date, refresh_levels=False)
    loaded = service.load_plan(symbol="SPY", session_date=session_date)

    assert result.plan.market_date == "2026-03-19"
    assert result.plan.levels_in_play
    assert loaded is not None
    assert Bias.BULLISH in loaded.scenarios
    assert loaded.scenarios[Bias.BULLISH].entry_level == 587.0
    assert loaded.scenarios[Bias.BULLISH].stop_level == 584.0
    assert (
        loaded.scenarios[Bias.BULLISH].exit_levels[0] > loaded.scenarios[Bias.BULLISH].entry_level
    )
    assert loaded.scenarios[Bias.BEARISH].entry_level == 584.0
    assert loaded.scenarios[Bias.BEARISH].stop_level == 587.0
    assert (
        loaded.scenarios[Bias.BEARISH].exit_levels[0] < loaded.scenarios[Bias.BEARISH].entry_level
    )
    assert loaded.levels_in_play[0].significance in {"high", "major", "moderate"}


def test_trade_plan_report_renders_and_exports_markdown(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = PlanningService(repository)
    session_date = date(2026, 3, 19)
    session_start = datetime(2026, 3, 18, 13, 30, tzinfo=UTC)

    repository.save_underlying_bars(
        symbol="QQQ",
        timeframe="1Min",
        bars=[
            {
                "timestamp_utc": (session_start + timedelta(minutes=index)).isoformat(),
                "open": 591.0 + (index * 0.005),
                "high": 591.2 + (index * 0.005),
                "low": 590.8 + (index * 0.005),
                "close": 591.0 + (index * 0.005),
                "volume": 900.0 + index,
            }
            for index in range(240)
        ],
    )
    repository.save_historical_levels(
        symbol="QQQ",
        as_of_date=session_date,
        lookback_days=365,
        level_config=historical_level_detection_config(),
        levels=[
            DetectedLevel(
                price=592.0,
                lower_bound=591.9,
                upper_bound=592.1,
                touch_count=4,
                swing_high_touches=4,
                swing_low_touches=0,
                first_seen=datetime(2025, 12, 20, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=7.5,
                source_prices=(591.9, 592.0, 592.05, 592.1),
            )
        ],
    )

    plan = service.build_and_store(
        symbol="QQQ", session_date=session_date, refresh_levels=False
    ).plan
    summary = render_trade_plan_summary(plan)
    scenarios = render_trade_plan_scenarios(plan)
    levels = render_trade_plan_levels(plan)
    markdown = export_trade_plan_markdown(plan, tmp_path / "qqq_plan.md").read_text(
        encoding="utf-8"
    )

    assert "QQQ plan date=2026-03-19" in summary
    assert "| Bias | Entry | Stop | Targets | Notes |" in scenarios
    assert "| Level | Zone | Kind | Touches | Strength | Significance | Seen |" in levels
    assert "# QQQ Trade Plan 2026-03-19" in markdown


def test_planning_service_uses_directional_levels_without_duplicate_targets(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    service = PlanningService(repository)
    session_date = date(2026, 3, 19)
    session_start = datetime(2026, 3, 18, 13, 30, tzinfo=UTC)

    repository.save_underlying_bars(
        symbol="IWM",
        timeframe="1Min",
        bars=[
            {
                "timestamp_utc": (session_start + timedelta(minutes=index)).isoformat(),
                "open": 210.0 + (index * 0.01),
                "high": 210.2 + (index * 0.01),
                "low": 209.8 + (index * 0.01),
                "close": 210.0 + (index * 0.01),
                "volume": 800.0 + index,
            }
            for index in range(240)
        ],
    )
    repository.save_historical_levels(
        symbol="IWM",
        as_of_date=session_date,
        lookback_days=365,
        level_config=historical_level_detection_config(),
        levels=[
            DetectedLevel(
                price=211.5,
                lower_bound=211.4,
                upper_bound=211.6,
                touch_count=3,
                swing_high_touches=0,
                swing_low_touches=3,
                first_seen=datetime(2025, 11, 20, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.SUPPORT,
                strength=5.5,
                source_prices=(211.4, 211.5, 211.6),
            ),
            DetectedLevel(
                price=212.7,
                lower_bound=212.6,
                upper_bound=212.8,
                touch_count=4,
                swing_high_touches=4,
                swing_low_touches=0,
                first_seen=datetime(2025, 11, 10, 20, 0, tzinfo=UTC),
                last_seen=datetime(2026, 3, 18, 20, 0, tzinfo=UTC),
                kind=LevelKind.RESISTANCE,
                strength=6.5,
                source_prices=(212.6, 212.7, 212.8),
            ),
        ],
    )

    plan = service.build_and_store(
        symbol="IWM",
        session_date=session_date,
        refresh_levels=False,
    ).plan

    bullish = plan.scenarios[Bias.BULLISH]
    bearish = plan.scenarios[Bias.BEARISH]

    assert bullish.entry_level == 212.7
    assert bullish.stop_level == 211.5
    assert bullish.exit_levels[0] > bullish.entry_level
    assert bullish.exit_levels[0] != bullish.entry_level
    assert bearish.entry_level == 211.5
    assert bearish.stop_level == 212.7
    assert bearish.exit_levels[0] < bearish.entry_level
    assert bearish.exit_levels[0] != bearish.entry_level
