from datetime import UTC, datetime, timedelta

from codex_trader.domain.models import Bias, Candle
from codex_trader.strategies.levels import (
    DetectedLevel,
    LevelDetectionConfig,
    LevelKind,
    build_reference_levels,
    find_candidate_levels,
    levels_near_price,
    match_break_hold_retest,
)


def _build_candle(
    timestamp: datetime,
    high: float,
    low: float,
    *,
    symbol: str = "SPY",
) -> Candle:
    midpoint = round((high + low) / 2.0, 4)
    return Candle(
        symbol=symbol,
        timestamp=timestamp,
        open=midpoint,
        high=high,
        low=low,
        close=midpoint,
        volume=1_000.0,
    )


def test_find_candidate_levels_clusters_repeated_swing_highs_and_lows() -> None:
    start = datetime(2025, 9, 1, 14, 30, tzinfo=UTC)
    highs = [
        99.20,
        100.00,
        99.10,
        100.12,
        99.00,
        100.05,
        98.90,
        98.80,
        98.70,
        98.65,
        98.60,
        98.55,
        98.50,
    ]
    lows = [
        97.00,
        97.20,
        97.35,
        97.40,
        97.45,
        97.50,
        97.55,
        95.00,
        97.10,
        95.08,
        97.20,
        94.97,
        97.00,
    ]
    candles = [
        _build_candle(
            timestamp=start + timedelta(days=index * 10),
            high=high,
            low=low,
        )
        for index, (high, low) in enumerate(zip(highs, lows, strict=True))
    ]

    levels = find_candidate_levels(
        candles=candles,
        config=LevelDetectionConfig(
            swing_window=1,
            cluster_tolerance_pct=0.002,
            min_touches=2,
        ),
    )

    assert len(levels) == 2

    resistance_level = next(level for level in levels if level.kind == LevelKind.RESISTANCE)
    support_level = next(level for level in levels if level.kind == LevelKind.SUPPORT)

    assert resistance_level.touch_count == 3
    assert resistance_level.swing_high_touches == 3
    assert resistance_level.swing_low_touches == 0
    assert resistance_level.lower_bound == 100.0
    assert resistance_level.upper_bound == 100.12
    assert resistance_level.price == 100.0567

    assert support_level.touch_count == 3
    assert support_level.swing_high_touches == 0
    assert support_level.swing_low_touches == 3
    assert support_level.lower_bound == 94.97
    assert support_level.upper_bound == 95.08
    assert support_level.price == 95.0167


def test_find_candidate_levels_deduplicates_nearby_swing_highs() -> None:
    start = datetime(2025, 11, 3, 14, 30, tzinfo=UTC)
    highs = [99.10, 100.00, 99.20, 100.11, 99.30, 100.06, 99.10]
    lows = [98.60, 98.70, 98.75, 98.80, 98.82, 98.85, 98.90]
    candles = [
        _build_candle(
            timestamp=start + timedelta(days=index * 14),
            high=high,
            low=low,
        )
        for index, (high, low) in enumerate(zip(highs, lows, strict=True))
    ]

    levels = find_candidate_levels(
        candles=candles,
        config=LevelDetectionConfig(
            swing_window=1,
            cluster_tolerance_pct=0.0015,
            min_touches=2,
        ),
    )

    assert len(levels) == 1
    assert levels[0].kind == LevelKind.RESISTANCE
    assert levels[0].touch_count == 3
    assert levels[0].source_prices == (100.0, 100.06, 100.11)


def test_levels_near_price_filters_and_sorts_by_distance() -> None:
    timestamp = datetime(2026, 3, 18, 15, 0, tzinfo=UTC)
    levels = [
        DetectedLevel(
            price=99.80,
            lower_bound=99.78,
            upper_bound=99.82,
            touch_count=2,
            swing_high_touches=2,
            swing_low_touches=0,
            first_seen=timestamp,
            last_seen=timestamp,
            kind=LevelKind.RESISTANCE,
            strength=4.0,
            source_prices=(99.78, 99.82),
        ),
        DetectedLevel(
            price=100.10,
            lower_bound=100.05,
            upper_bound=100.12,
            touch_count=3,
            swing_high_touches=2,
            swing_low_touches=1,
            first_seen=timestamp,
            last_seen=timestamp,
            kind=LevelKind.MIXED,
            strength=3.0,
            source_prices=(100.05, 100.12, 100.13),
        ),
        DetectedLevel(
            price=101.40,
            lower_bound=101.35,
            upper_bound=101.45,
            touch_count=4,
            swing_high_touches=4,
            swing_low_touches=0,
            first_seen=timestamp,
            last_seen=timestamp,
            kind=LevelKind.RESISTANCE,
            strength=6.0,
            source_prices=(101.35, 101.40, 101.44, 101.45),
        ),
    ]

    nearby_levels = levels_near_price(
        levels=levels,
        reference_price=100.0,
        percent_band=0.003,
    )

    assert [level.price for level in nearby_levels] == [100.10, 99.80]


def test_build_reference_levels_uses_prior_sessions_only() -> None:
    historical_start = datetime(2025, 10, 1, 19, 55, tzinfo=UTC)
    historical_candles = [
        _build_candle(
            timestamp=historical_start + timedelta(days=index * 14),
            high=101.20 if index % 2 else 100.90,
            low=98.80 if index % 2 else 99.10,
        )
        for index in range(8)
    ]
    session_candle = _build_candle(
        timestamp=datetime(2026, 3, 18, 14, 35, tzinfo=UTC),
        high=101.55,
        low=100.10,
    )

    levels = build_reference_levels(
        historical_candles + [session_candle],
        session_date=datetime(2026, 3, 18, 14, 35, tzinfo=UTC).date(),
        reference_price=100.95,
        lookback_days=180,
        config=LevelDetectionConfig(
            swing_window=1,
            cluster_tolerance_pct=0.004,
            near_price_band_pct=0.03,
            min_touches=2,
            max_levels=6,
        ),
    )

    assert levels
    assert all(level.last_seen < session_candle.timestamp for level in levels)


def test_match_break_hold_retest_confirms_bullish_retest_at_level() -> None:
    timestamp = datetime(2026, 3, 18, 14, 25, tzinfo=UTC)
    level = DetectedLevel(
        price=100.0,
        lower_bound=99.95,
        upper_bound=100.05,
        touch_count=4,
        swing_high_touches=3,
        swing_low_touches=1,
        first_seen=timestamp - timedelta(days=90),
        last_seen=timestamp - timedelta(days=7),
        kind=LevelKind.RESISTANCE,
        strength=5.5,
        source_prices=(99.98, 100.0, 100.02, 100.05),
    )
    candles = [
        Candle(
            symbol="SPY",
            timestamp=timestamp,
            open=99.82,
            high=100.04,
            low=99.78,
            close=99.96,
            volume=1_100.0,
        ),
        Candle(
            symbol="SPY",
            timestamp=timestamp + timedelta(minutes=1),
            open=99.97,
            high=100.28,
            low=99.94,
            close=100.18,
            volume=1_500.0,
        ),
        Candle(
            symbol="SPY",
            timestamp=timestamp + timedelta(minutes=2),
            open=100.08,
            high=100.22,
            low=99.99,
            close=100.16,
            volume=1_400.0,
        ),
    ]

    match = match_break_hold_retest(
        candles=candles,
        index=2,
        bias=Bias.BULLISH,
        levels=[level],
        break_buffer_pct=0.0005,
        retest_tolerance_pct=0.001,
        max_breakout_bars=3,
    )

    assert match is not None
    assert match.level.price == 100.0
    assert match.bias == Bias.BULLISH
    assert match.bars_since_break == 1
