from datetime import UTC, datetime, timedelta

from codex_trader.domain.models import Bias, Candle
from codex_trader.strategies.levels import DetectedLevel, LevelKind
from codex_trader.strategies.trend_pullback import StrategyConfig, TrendPullbackStrategy


def test_trend_pullback_strategy_finds_bullish_breakout_entry() -> None:
    start = datetime(2026, 3, 18, 13, 30, tzinfo=UTC)
    candles: list[Candle] = []
    close = 100.0
    for index in range(80):
        timestamp = start + timedelta(minutes=index)
        if index < 48:
            close = 100.0 + (index * 0.001)
            volume = 100.0
        elif index < 54:
            close += 0.025
            volume = 120.0
        elif index < 58:
            close -= 0.02
            volume = 90.0
        else:
            close += 0.03
            volume = 165.0 if index == 58 else 135.0

        candles.append(
            Candle(
                symbol="SPY",
                timestamp=timestamp,
                open=close - 0.015,
                high=close + 0.03,
                low=close - 0.03,
                close=close,
                volume=volume,
            )
        )

    historical_levels = [
        DetectedLevel(
            price=100.12,
            lower_bound=100.05,
            upper_bound=100.18,
            touch_count=3,
            swing_high_touches=3,
            swing_low_touches=0,
            first_seen=start - timedelta(days=45),
            last_seen=start - timedelta(days=3),
            kind=LevelKind.RESISTANCE,
            strength=4.8,
            source_prices=(100.05, 100.11, 100.18),
        )
    ]

    entries = TrendPullbackStrategy(
        StrategyConfig(
            min_volume_ratio=1.1,
            max_vwap_distance_pct=0.01,
            require_ema_200_alignment=False,
        )
    ).find_entries(
        symbol="SPY",
        candles=candles,
        historical_levels=historical_levels,
    )

    assert entries
    assert entries[0].bias == Bias.BULLISH
    assert "opening-range break" in entries[0].reason
    assert "level=" in entries[0].reason
    assert entries[0].level_price == 100.12


def test_trend_pullback_strategy_finds_bullish_failed_breakdown_reversal() -> None:
    start = datetime(2026, 3, 18, 13, 30, tzinfo=UTC)
    candles: list[Candle] = []
    close = 100.0
    for index in range(80):
        timestamp = start + timedelta(minutes=index)
        if index < 48:
            close = 100.0 + (index * 0.001)
            volume = 100.0
        elif index < 53:
            close -= 0.03
            volume = 115.0
        elif index == 53:
            close = 99.94
            volume = 110.0
        elif index == 54:
            close = 100.16
            volume = 160.0
        else:
            close += 0.01
            volume = 120.0

        candles.append(
            Candle(
                symbol="SPY",
                timestamp=timestamp,
                open=close - 0.01 if index != 54 else close - 0.08,
                high=close + 0.025,
                low=close - 0.035,
                close=close,
                volume=volume,
            )
        )

    entries = TrendPullbackStrategy(
        StrategyConfig(
            min_volume_ratio=1.1,
            max_vwap_distance_pct=0.01,
            require_ema_200_alignment=False,
            require_historical_level_retest=False,
            enable_reversal_entries=True,
        )
    ).find_entries(symbol="SPY", candles=candles)

    assert entries
    assert any(entry.bias == Bias.BULLISH for entry in entries)
    assert any("failed breakdown reclaim" in entry.reason for entry in entries)
