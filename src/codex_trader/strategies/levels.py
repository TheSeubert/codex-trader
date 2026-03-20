"""Helpers for deriving higher-timeframe levels of interest."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Literal

from codex_trader.domain.models import Bias, Candle
from codex_trader.utils.time import to_market_time


class LevelKind(StrEnum):
    """Classification for a detected price level."""

    SUPPORT = "support"
    RESISTANCE = "resistance"
    MIXED = "mixed"


@dataclass(frozen=True)
class LevelDetectionConfig:
    """Configuration for higher-timeframe level detection."""

    swing_window: int = 2
    cluster_tolerance_pct: float = 0.0025
    near_price_band_pct: float = 0.01
    min_touches: int = 2
    max_levels: int = 12


@dataclass(frozen=True)
class DetectedLevel:
    """A clustered support or resistance level."""

    price: float
    lower_bound: float
    upper_bound: float
    touch_count: int
    swing_high_touches: int
    swing_low_touches: int
    first_seen: datetime
    last_seen: datetime
    kind: LevelKind
    strength: float
    source_prices: tuple[float, ...]


@dataclass(frozen=True)
class BreakHoldRetestMatch:
    """A validated break-hold-retest interaction with a historical level."""

    level: DetectedLevel
    bias: Bias
    break_candle: Candle
    retest_candle: Candle
    bars_since_break: int
    retest_distance_pct: float
    score: float


@dataclass(frozen=True)
class _LevelTouch:
    price: float
    timestamp: datetime
    source: Literal["high", "low"]


@dataclass
class _LevelCluster:
    touches: list[_LevelTouch]

    def add_touch(self, touch: _LevelTouch) -> None:
        self.touches.append(touch)

    @property
    def price(self) -> float:
        return sum(touch.price for touch in self.touches) / len(self.touches)

    @property
    def lower_bound(self) -> float:
        return min(touch.price for touch in self.touches)

    @property
    def upper_bound(self) -> float:
        return max(touch.price for touch in self.touches)

    @property
    def first_seen(self) -> datetime:
        return min(touch.timestamp for touch in self.touches)

    @property
    def last_seen(self) -> datetime:
        return max(touch.timestamp for touch in self.touches)

    @property
    def swing_high_touches(self) -> int:
        return sum(1 for touch in self.touches if touch.source == "high")

    @property
    def swing_low_touches(self) -> int:
        return sum(1 for touch in self.touches if touch.source == "low")

    @property
    def kind(self) -> LevelKind:
        if self.swing_high_touches > self.swing_low_touches:
            return LevelKind.RESISTANCE
        if self.swing_low_touches > self.swing_high_touches:
            return LevelKind.SUPPORT
        return LevelKind.MIXED

    @property
    def strength(self) -> float:
        span_days = max((self.last_seen - self.first_seen).days, 0)
        kind_bonus = 0.5 if self.kind is LevelKind.MIXED else 0.0
        time_span_bonus = min(span_days / 30.0, 6.0) * 0.1
        return round(len(self.touches) + kind_bonus + time_span_bonus, 3)

    def to_detected_level(self) -> DetectedLevel:
        return DetectedLevel(
            price=round(self.price, 4),
            lower_bound=round(self.lower_bound, 4),
            upper_bound=round(self.upper_bound, 4),
            touch_count=len(self.touches),
            swing_high_touches=self.swing_high_touches,
            swing_low_touches=self.swing_low_touches,
            first_seen=self.first_seen,
            last_seen=self.last_seen,
            kind=self.kind,
            strength=self.strength,
            source_prices=tuple(round(touch.price, 4) for touch in self.touches),
        )


def find_candidate_levels(
    candles: list[Candle],
    config: LevelDetectionConfig | None = None,
) -> list[DetectedLevel]:
    """Detect clustered higher-timeframe support and resistance levels."""
    active_config = config or LevelDetectionConfig()
    if not candles or active_config.max_levels < 1:
        return []

    ordered_candles = sorted(candles, key=lambda candle: candle.timestamp)
    touches = _extract_swing_touches(ordered_candles, active_config.swing_window)
    if not touches:
        return []

    clusters = _cluster_touches(touches, active_config.cluster_tolerance_pct)
    candidate_levels = [
        cluster.to_detected_level()
        for cluster in clusters
        if len(cluster.touches) >= active_config.min_touches
    ]
    candidate_levels.sort(key=lambda level: (-level.strength, -level.touch_count, level.price))
    return candidate_levels[: active_config.max_levels]


def levels_near_price(
    levels: list[DetectedLevel],
    reference_price: float,
    percent_band: float,
) -> list[DetectedLevel]:
    """Return detected levels close to the supplied reference price."""
    if reference_price <= 0:
        raise ValueError("reference_price must be positive")
    if percent_band < 0:
        raise ValueError("percent_band must be non-negative")

    matched_levels = [
        level
        for level in levels
        if abs(level.price - reference_price) / reference_price <= percent_band
    ]
    matched_levels.sort(
        key=lambda level: (
            abs(level.price - reference_price) / reference_price,
            -level.strength,
            level.price,
        )
    )
    return matched_levels


def find_nearby_candidate_levels(
    candles: list[Candle],
    reference_price: float,
    config: LevelDetectionConfig | None = None,
) -> list[DetectedLevel]:
    """Convenience helper to detect and filter levels near a price."""
    active_config = config or LevelDetectionConfig()
    levels = find_candidate_levels(candles=candles, config=active_config)
    return levels_near_price(
        levels=levels,
        reference_price=reference_price,
        percent_band=active_config.near_price_band_pct,
    )


def build_reference_levels(
    candles: list[Candle],
    *,
    session_date: date,
    reference_price: float,
    lookback_days: int = 180,
    config: LevelDetectionConfig | None = None,
) -> list[DetectedLevel]:
    """Build nearby daily and weekly levels from prior sessions only."""
    active_config = config or LevelDetectionConfig()
    if reference_price <= 0:
        raise ValueError("reference_price must be positive")

    earliest_day = session_date - timedelta(days=lookback_days)
    historical_candles = [
        candle
        for candle in candles
        if earliest_day <= to_market_time(candle.timestamp).date() < session_date
    ]
    if not historical_candles:
        return []

    daily_levels = find_nearby_candidate_levels(
        candles=_aggregate_candles(historical_candles, timeframe="day"),
        reference_price=reference_price,
        config=active_config,
    )
    weekly_levels = find_nearby_candidate_levels(
        candles=_aggregate_candles(historical_candles, timeframe="week"),
        reference_price=reference_price,
        config=active_config,
    )
    return _merge_detected_levels(
        [*daily_levels, *weekly_levels],
        reference_price=reference_price,
        tolerance_pct=active_config.cluster_tolerance_pct,
        max_levels=active_config.max_levels,
    )


def build_level_book(
    candles: list[Candle],
    *,
    session_date: date,
    lookback_days: int = 180,
    config: LevelDetectionConfig | None = None,
) -> list[DetectedLevel]:
    """Build the stored higher-timeframe level book from prior sessions only."""
    active_config = config or LevelDetectionConfig()
    earliest_day = session_date - timedelta(days=lookback_days)
    historical_candles = [
        candle
        for candle in candles
        if earliest_day <= to_market_time(candle.timestamp).date() < session_date
    ]
    if not historical_candles:
        return []

    book_levels = _merge_detected_levels(
        [
            *find_candidate_levels(
                candles=_aggregate_candles(historical_candles, timeframe="day"),
                config=active_config,
            ),
            *find_candidate_levels(
                candles=_aggregate_candles(historical_candles, timeframe="week"),
                config=active_config,
            ),
        ],
        reference_price=historical_candles[-1].close,
        tolerance_pct=active_config.cluster_tolerance_pct,
        max_levels=max(active_config.max_levels * 3, active_config.max_levels),
    )
    return sorted(book_levels, key=lambda level: level.price)


def match_break_hold_retest(
    *,
    candles: list[Candle],
    index: int,
    bias: Bias,
    levels: list[DetectedLevel],
    break_buffer_pct: float,
    retest_tolerance_pct: float,
    max_breakout_bars: int = 4,
) -> BreakHoldRetestMatch | None:
    """Confirm that price broke a historical level, held it, and retested it."""
    if index <= 0 or not levels:
        return None

    retest_candle = candles[index]
    matches: list[BreakHoldRetestMatch] = []
    for level in levels:
        match = _match_level(
            candles=candles,
            index=index,
            bias=bias,
            level=level,
            retest_candle=retest_candle,
            break_buffer_pct=break_buffer_pct,
            retest_tolerance_pct=retest_tolerance_pct,
            max_breakout_bars=max_breakout_bars,
        )
        if match is not None:
            matches.append(match)

    if not matches:
        return None
    return max(matches, key=lambda item: item.score)


def _extract_swing_touches(candles: list[Candle], swing_window: int) -> list[_LevelTouch]:
    if swing_window < 1 or len(candles) < (swing_window * 2) + 1:
        return []

    touches: list[_LevelTouch] = []
    for index in range(swing_window, len(candles) - swing_window):
        center = candles[index]
        left_window = candles[index - swing_window : index]
        right_window = candles[index + 1 : index + swing_window + 1]
        if _is_swing_high(center, left_window, right_window):
            touches.append(
                _LevelTouch(
                    price=center.high,
                    timestamp=center.timestamp,
                    source="high",
                )
            )
        if _is_swing_low(center, left_window, right_window):
            touches.append(
                _LevelTouch(
                    price=center.low,
                    timestamp=center.timestamp,
                    source="low",
                )
            )
    return touches


def _is_swing_high(center: Candle, left_window: list[Candle], right_window: list[Candle]) -> bool:
    left_high = max(candle.high for candle in left_window)
    right_high = max(candle.high for candle in right_window)
    return (
        center.high >= left_high
        and center.high >= right_high
        and center.high > min(left_high, right_high)
    )


def _is_swing_low(center: Candle, left_window: list[Candle], right_window: list[Candle]) -> bool:
    left_low = min(candle.low for candle in left_window)
    right_low = min(candle.low for candle in right_window)
    return (
        center.low <= left_low and center.low <= right_low and center.low < max(left_low, right_low)
    )


def _cluster_touches(
    touches: list[_LevelTouch],
    tolerance_pct: float,
) -> list[_LevelCluster]:
    if tolerance_pct < 0:
        raise ValueError("tolerance_pct must be non-negative")

    clusters: list[_LevelCluster] = []
    for touch in sorted(touches, key=lambda item: item.price):
        matched_cluster = next(
            (
                cluster
                for cluster in clusters
                if abs(cluster.price - touch.price) / cluster.price <= tolerance_pct
            ),
            None,
        )
        if matched_cluster is None:
            clusters.append(_LevelCluster(touches=[touch]))
            continue
        matched_cluster.add_touch(touch)

    return clusters


def _aggregate_candles(candles: list[Candle], *, timeframe: Literal["day", "week"]) -> list[Candle]:
    grouped: dict[str, list[Candle]] = {}
    for candle in candles:
        market_time = to_market_time(candle.timestamp)
        if timeframe == "day":
            key = market_time.strftime("%Y-%m-%d")
        else:
            iso_year, iso_week, _ = market_time.isocalendar()
            key = f"{iso_year}-W{iso_week:02d}"
        grouped.setdefault(key, []).append(candle)

    aggregated: list[Candle] = []
    for group in grouped.values():
        ordered = sorted(group, key=lambda item: item.timestamp)
        aggregated.append(
            Candle(
                symbol=ordered[0].symbol,
                timestamp=ordered[-1].timestamp,
                open=ordered[0].open,
                high=max(item.high for item in ordered),
                low=min(item.low for item in ordered),
                close=ordered[-1].close,
                volume=sum(item.volume for item in ordered),
            )
        )
    aggregated.sort(key=lambda candle: candle.timestamp)
    return aggregated


def _merge_detected_levels(
    levels: list[DetectedLevel],
    *,
    reference_price: float,
    tolerance_pct: float,
    max_levels: int,
) -> list[DetectedLevel]:
    if not levels:
        return []

    clusters: list[list[DetectedLevel]] = []
    for level in sorted(levels, key=lambda item: item.price):
        matched_cluster = next(
            (
                cluster
                for cluster in clusters
                if abs(_cluster_price(cluster) - level.price) / _cluster_price(cluster)
                <= tolerance_pct
            ),
            None,
        )
        if matched_cluster is None:
            clusters.append([level])
            continue
        matched_cluster.append(level)

    merged_levels = [_collapse_detected_cluster(cluster) for cluster in clusters]
    merged_levels.sort(
        key=lambda level: (
            abs(level.price - reference_price) / reference_price,
            -level.strength,
            -level.touch_count,
        )
    )
    return merged_levels[:max_levels]


def _cluster_price(cluster: list[DetectedLevel]) -> float:
    return sum(level.price for level in cluster) / len(cluster)


def _collapse_detected_cluster(cluster: list[DetectedLevel]) -> DetectedLevel:
    total_touches = sum(level.touch_count for level in cluster)
    weighted_price = sum(level.price * level.touch_count for level in cluster) / total_touches
    swing_high_touches = sum(level.swing_high_touches for level in cluster)
    swing_low_touches = sum(level.swing_low_touches for level in cluster)
    if swing_high_touches > swing_low_touches:
        kind = LevelKind.RESISTANCE
    elif swing_low_touches > swing_high_touches:
        kind = LevelKind.SUPPORT
    else:
        kind = LevelKind.MIXED

    return DetectedLevel(
        price=round(weighted_price, 4),
        lower_bound=round(min(level.lower_bound for level in cluster), 4),
        upper_bound=round(max(level.upper_bound for level in cluster), 4),
        touch_count=total_touches,
        swing_high_touches=swing_high_touches,
        swing_low_touches=swing_low_touches,
        first_seen=min(level.first_seen for level in cluster),
        last_seen=max(level.last_seen for level in cluster),
        kind=kind,
        strength=round(sum(level.strength for level in cluster) + max(len(cluster) - 1, 0), 3),
        source_prices=tuple(sorted(price for level in cluster for price in level.source_prices)),
    )


def _match_level(
    *,
    candles: list[Candle],
    index: int,
    bias: Bias,
    level: DetectedLevel,
    retest_candle: Candle,
    break_buffer_pct: float,
    retest_tolerance_pct: float,
    max_breakout_bars: int,
) -> BreakHoldRetestMatch | None:
    if bias is Bias.BULLISH:
        return _match_bullish_level(
            candles=candles,
            index=index,
            level=level,
            retest_candle=retest_candle,
            break_buffer_pct=break_buffer_pct,
            retest_tolerance_pct=retest_tolerance_pct,
            max_breakout_bars=max_breakout_bars,
        )
    if bias is Bias.BEARISH:
        return _match_bearish_level(
            candles=candles,
            index=index,
            level=level,
            retest_candle=retest_candle,
            break_buffer_pct=break_buffer_pct,
            retest_tolerance_pct=retest_tolerance_pct,
            max_breakout_bars=max_breakout_bars,
        )
    return None


def _match_bullish_level(
    *,
    candles: list[Candle],
    index: int,
    level: DetectedLevel,
    retest_candle: Candle,
    break_buffer_pct: float,
    retest_tolerance_pct: float,
    max_breakout_bars: int,
) -> BreakHoldRetestMatch | None:
    break_price = level.price * (1 + break_buffer_pct)
    hold_floor = level.price * (1 - retest_tolerance_pct)
    retest_ceiling = level.price * (1 + retest_tolerance_pct)
    if retest_candle.low > retest_ceiling:
        return None
    if retest_candle.close <= break_price or retest_candle.close <= retest_candle.open:
        return None

    for bars_since_break in range(1, max_breakout_bars + 1):
        break_index = index - bars_since_break
        if break_index < 0:
            break
        break_candle = candles[break_index]
        if break_candle.close <= break_price or break_candle.close <= break_candle.open:
            continue
        between = candles[break_index + 1 : index]
        if any(item.close < hold_floor for item in between):
            continue
        distance_pct = abs(retest_candle.low - level.price) / level.price
        return BreakHoldRetestMatch(
            level=level,
            bias=Bias.BULLISH,
            break_candle=break_candle,
            retest_candle=retest_candle,
            bars_since_break=bars_since_break,
            retest_distance_pct=round(distance_pct, 6),
            score=_match_score(
                level=level,
                distance_pct=distance_pct,
                bars_since_break=bars_since_break,
                bias=Bias.BULLISH,
            ),
        )
    return None


def _match_bearish_level(
    *,
    candles: list[Candle],
    index: int,
    level: DetectedLevel,
    retest_candle: Candle,
    break_buffer_pct: float,
    retest_tolerance_pct: float,
    max_breakout_bars: int,
) -> BreakHoldRetestMatch | None:
    break_price = level.price * (1 - break_buffer_pct)
    hold_ceiling = level.price * (1 + retest_tolerance_pct)
    retest_floor = level.price * (1 - retest_tolerance_pct)
    if retest_candle.high < retest_floor:
        return None
    if retest_candle.close >= break_price or retest_candle.close >= retest_candle.open:
        return None

    for bars_since_break in range(1, max_breakout_bars + 1):
        break_index = index - bars_since_break
        if break_index < 0:
            break
        break_candle = candles[break_index]
        if break_candle.close >= break_price or break_candle.close >= break_candle.open:
            continue
        between = candles[break_index + 1 : index]
        if any(item.close > hold_ceiling for item in between):
            continue
        distance_pct = abs(retest_candle.high - level.price) / level.price
        return BreakHoldRetestMatch(
            level=level,
            bias=Bias.BEARISH,
            break_candle=break_candle,
            retest_candle=retest_candle,
            bars_since_break=bars_since_break,
            retest_distance_pct=round(distance_pct, 6),
            score=_match_score(
                level=level,
                distance_pct=distance_pct,
                bars_since_break=bars_since_break,
                bias=Bias.BEARISH,
            ),
        )
    return None


def _match_score(
    *,
    level: DetectedLevel,
    distance_pct: float,
    bars_since_break: int,
    bias: Bias,
) -> float:
    kind_bonus = 0.0
    if bias is Bias.BULLISH and level.kind in {LevelKind.RESISTANCE, LevelKind.MIXED}:
        kind_bonus = 1.0
    if bias is Bias.BEARISH and level.kind in {LevelKind.SUPPORT, LevelKind.MIXED}:
        kind_bonus = 1.0
    return round(
        (level.strength * 5) + kind_bonus - (distance_pct * 1000) - (bars_since_break * 0.5),
        4,
    )
