"""Initial 0DTE trend-pullback strategy logic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from codex_trader.domain.models import Bias, Candle, DailyTradePlan, PlannedLevel, ScenarioPlan
from codex_trader.strategies.indicators import ema, vwap
from codex_trader.strategies.levels import (
    BreakHoldRetestMatch,
    DetectedLevel,
    LevelKind,
    match_break_hold_retest,
)
from codex_trader.utils.time import EASTERN_TZ, market_date_key


@dataclass(frozen=True)
class StrategySnapshot:
    """A single strategy evaluation snapshot."""

    symbol: str
    bias: Bias
    price: float
    ema_8: float
    ema_13: float
    ema_48: float
    ema_200: float
    vwap: float
    volume_ratio: float


@dataclass(frozen=True)
class StrategyConfig:
    """Tunables for the intraday trend-pullback strategy."""

    name: str = "default"
    min_volume_ratio: float = 1.2
    opening_range_minutes: int = 30
    entry_start_minutes: int = 10 * 60
    entry_end_minutes: int = 13 * 60
    max_vwap_distance_pct: float = 0.0035
    require_ema_200_alignment: bool = True
    pullback_lookback: int = 5
    breakout_buffer_pct: float = 0.0005
    strike_offset: int = 0
    stop_factor: float = 0.70
    premium_min: float = 0.0
    premium_max: float = 99.0
    enable_reversal_entries: bool = False
    enable_continuation_fallback: bool = False
    require_historical_level_retest: bool = True
    historical_level_retest_tolerance_pct: float = 0.0010
    historical_level_retest_window: int = 4
    historical_level_score_weight: float = 0.35


@dataclass(frozen=True)
class StrategyEntry:
    """A qualified intraday setup with a simple ranking score."""

    setup_name: str
    bias: Bias
    candle: Candle
    reason: str
    score: float
    volume_ratio: float
    level_price: float | None = None
    level_strength: float = 0.0


class TrendPullbackStrategy:
    """Create trade plans from simple EMA, VWAP, and level context."""

    def __init__(self, config: StrategyConfig | None = None) -> None:
        self._config = config or StrategyConfig()

    def build_plan(
        self,
        symbol: str,
        candles: list[Candle],
        historical_levels: list[DetectedLevel] | None = None,
        estimated_open_price: float | None = None,
        plan_date: date | None = None,
    ) -> DailyTradePlan:
        """Create a three-scenario trade plan for the latest session."""
        if len(candles) < 200:
            raise ValueError("At least 200 candles are required to build a plan.")

        closes = [candle.close for candle in candles]
        ema_8 = ema(closes, 8)[-1]
        ema_13 = ema(closes, 13)[-1]
        ema_48 = ema(closes, 48)[-1]
        ema_200 = ema(closes, 200)[-1]
        latest_vwap = vwap(candles)[-1]

        current_price = estimated_open_price if estimated_open_price is not None else closes[-1]
        previous_day_high = max(candle.high for candle in candles[-78:])
        previous_day_low = min(candle.low for candle in candles[-78:])
        available_levels = sorted(historical_levels or [], key=lambda level: level.price)
        bullish_breakout_levels = _levels_for_direction(
            levels=available_levels,
            current_price=current_price,
            bias=Bias.BULLISH,
            role="trigger",
        )
        bearish_breakdown_levels = _levels_for_direction(
            levels=available_levels,
            current_price=current_price,
            bias=Bias.BEARISH,
            role="trigger",
        )
        bullish_stop_levels = _levels_for_direction(
            levels=available_levels,
            current_price=current_price,
            bias=Bias.BULLISH,
            role="stop",
        )
        bearish_stop_levels = _levels_for_direction(
            levels=available_levels,
            current_price=current_price,
            bias=Bias.BEARISH,
            role="stop",
        )

        bullish_entry = (
            bullish_breakout_levels[0].price
            if bullish_breakout_levels
            else max(current_price, ema_8, latest_vwap)
        )
        bearish_entry = (
            bearish_breakdown_levels[-1].price
            if bearish_breakdown_levels
            else min(current_price, ema_8, latest_vwap)
        )
        bullish_stop = (
            bullish_stop_levels[-1].price if bullish_stop_levels else min(ema_48, latest_vwap)
        )
        bearish_stop = (
            bearish_stop_levels[0].price if bearish_stop_levels else max(ema_48, latest_vwap)
        )
        bullish_targets = _scenario_targets(
            candidate_levels=[level.price for level in bullish_breakout_levels],
            entry_level=bullish_entry,
            fallback_levels=(
                max(previous_day_high, bullish_entry * 1.002),
                max(current_price * 1.004, bullish_entry * 1.004),
                max(current_price * 1.008, bullish_entry * 1.008),
            ),
            direction="above",
        )
        bearish_targets = _scenario_targets(
            candidate_levels=[level.price for level in bearish_breakdown_levels],
            entry_level=bearish_entry,
            fallback_levels=(
                min(previous_day_low, bearish_entry * 0.998),
                min(current_price * 0.996, bearish_entry * 0.996),
                min(current_price * 0.992, bearish_entry * 0.992),
            ),
            direction="below",
        )
        range_floor = bullish_stop_levels[-1].price if bullish_stop_levels else previous_day_low
        range_ceiling = bearish_stop_levels[0].price if bearish_stop_levels else previous_day_high

        bullish = ScenarioPlan(
            bias=Bias.BULLISH,
            entry_level=round(bullish_entry, 2),
            stop_level=round(bullish_stop, 2),
            exit_levels=tuple(round(level, 2) for level in bullish_targets),
            notes=(
                "Break and hold above the trigger, then wait for the retest to hold before "
                "entering. Trim into the next major historical levels only."
            ),
        )
        neutral = ScenarioPlan(
            bias=Bias.NEUTRAL,
            entry_level=round(current_price, 2),
            stop_level=round(range_floor, 2),
            exit_levels=(round(range_ceiling, 2),),
            notes=(
                "Stand aside inside the opening range unless price clearly accepts above or "
                "below a major level with follow-through."
            ),
        )
        bearish = ScenarioPlan(
            bias=Bias.BEARISH,
            entry_level=round(bearish_entry, 2),
            stop_level=round(bearish_stop, 2),
            exit_levels=tuple(round(level, 2) for level in bearish_targets),
            notes=(
                "Break and hold below the trigger, then wait for the retest to fail before "
                "entering. Use prior demand-to-supply flips as trim and exit levels."
            ),
        )

        notes = (
            f"Estimated open={current_price:.2f}; EMA stack: 8={ema_8:.2f}, 13={ema_13:.2f}, "
            f"48={ema_48:.2f}, 200={ema_200:.2f}; VWAP={latest_vwap:.2f}; "
            f"stored_levels={len(available_levels)}"
        )
        return DailyTradePlan(
            symbol=symbol,
            market_date=(
                plan_date.isoformat()
                if plan_date is not None
                else market_date_key(candles[-1].timestamp)
            ),
            estimated_open_price=round(current_price, 2),
            scenarios={
                Bias.BULLISH: bullish,
                Bias.NEUTRAL: neutral,
                Bias.BEARISH: bearish,
            },
            levels_in_play=tuple(_to_planned_level(level) for level in available_levels),
            context_notes=notes,
        )

    def find_entries(
        self,
        symbol: str,
        candles: list[Candle],
        historical_levels: list[DetectedLevel] | None = None,
    ) -> list[StrategyEntry]:
        """Return all qualifying intraday entries for one session."""
        if len(candles) < 60:
            return []

        available_levels = historical_levels or []
        closes = [candle.close for candle in candles]
        ema_8 = ema(closes, 8)
        ema_13 = ema(closes, 13)
        ema_48 = ema(closes, 48)
        ema_200 = ema(closes, 200)
        vwap_series = vwap(candles)
        opening_range_size = min(self._config.opening_range_minutes, len(candles))
        opening_range_high = max(candle.high for candle in candles[:opening_range_size])
        opening_range_low = min(candle.low for candle in candles[:opening_range_size])
        entries: list[StrategyEntry] = []

        start_index = max(48, opening_range_size, self._config.pullback_lookback)
        for index in range(start_index, len(candles)):
            candle = candles[index]
            previous_candle = candles[index - 1]
            market_time = candle.timestamp.astimezone(EASTERN_TZ)
            if not self._is_entry_window(market_time):
                continue

            average_volume = sum(item.volume for item in candles[index - 20 : index]) / 20
            volume_ratio = candle.volume / average_volume if average_volume else 0.0
            if volume_ratio < self._config.min_volume_ratio:
                continue

            vwap_distance_pct = abs(candle.close - vwap_series[index]) / candle.close

            recent_window = candles[index - self._config.pullback_lookback : index]
            bullish_ema_aligned = ema_8[index] > ema_13[index] > ema_48[index]
            bearish_ema_aligned = ema_8[index] < ema_13[index] < ema_48[index]

            if candle.close > vwap_series[index] and bullish_ema_aligned:
                if vwap_distance_pct > self._config.max_vwap_distance_pct:
                    continue
                if self._config.require_ema_200_alignment and candle.close <= ema_200[index]:
                    continue
                if candle.close <= opening_range_high * (1 + self._config.breakout_buffer_pct):
                    continue
                if min(item.low for item in recent_window) > max(vwap_series[index], ema_13[index]):
                    continue
                level_match = self._match_historical_level(
                    candles=candles,
                    index=index,
                    bias=Bias.BULLISH,
                    historical_levels=available_levels,
                )
                if self._config.require_historical_level_retest and level_match is None:
                    continue
                score = self._score_entry(
                    candle=candle,
                    volume_ratio=volume_ratio,
                    vwap_value=vwap_series[index],
                    fast_ema=ema_8[index],
                    slow_ema=ema_48[index],
                    level_match=level_match,
                )
                entries.append(
                    StrategyEntry(
                        setup_name=self._config.name,
                        bias=Bias.BULLISH,
                        candle=candle,
                        reason=(
                            f"{symbol} bullish opening-range break with pullback support, "
                            f"volume_ratio={volume_ratio:.2f}{self._format_level_reason(level_match)}"
                        ),
                        score=score,
                        volume_ratio=volume_ratio,
                        level_price=level_match.level.price if level_match is not None else None,
                        level_strength=level_match.level.strength
                        if level_match is not None
                        else 0.0,
                    )
                )
                continue

            if candle.close < vwap_series[index] and bearish_ema_aligned:
                if vwap_distance_pct > self._config.max_vwap_distance_pct:
                    continue
                if self._config.require_ema_200_alignment and candle.close >= ema_200[index]:
                    continue
                if candle.close >= opening_range_low * (1 - self._config.breakout_buffer_pct):
                    continue
                if max(item.high for item in recent_window) < min(
                    vwap_series[index], ema_13[index]
                ):
                    continue
                level_match = self._match_historical_level(
                    candles=candles,
                    index=index,
                    bias=Bias.BEARISH,
                    historical_levels=available_levels,
                )
                if self._config.require_historical_level_retest and level_match is None:
                    continue
                score = self._score_entry(
                    candle=candle,
                    volume_ratio=volume_ratio,
                    vwap_value=vwap_series[index],
                    fast_ema=ema_8[index],
                    slow_ema=ema_48[index],
                    level_match=level_match,
                )
                entries.append(
                    StrategyEntry(
                        setup_name=self._config.name,
                        bias=Bias.BEARISH,
                        candle=candle,
                        reason=(
                            f"{symbol} bearish opening-range breakdown with pullback resistance, "
                            f"volume_ratio={volume_ratio:.2f}{self._format_level_reason(level_match)}"
                        ),
                        score=score,
                        volume_ratio=volume_ratio,
                        level_price=level_match.level.price if level_match is not None else None,
                        level_strength=level_match.level.strength
                        if level_match is not None
                        else 0.0,
                    )
                )
                continue

            if self._config.enable_reversal_entries:
                bullish_reversal = self._build_bullish_reversal_entry(
                    symbol=symbol,
                    candle=candle,
                    previous_candle=previous_candle,
                    recent_window=recent_window,
                    volume_ratio=volume_ratio,
                    opening_range_low=opening_range_low,
                    fast_ema=ema_8[index],
                    vwap_value=vwap_series[index],
                )
                if bullish_reversal is not None:
                    entries.append(bullish_reversal)
                    continue

                bearish_reversal = self._build_bearish_reversal_entry(
                    symbol=symbol,
                    candle=candle,
                    previous_candle=previous_candle,
                    recent_window=recent_window,
                    volume_ratio=volume_ratio,
                    opening_range_high=opening_range_high,
                    fast_ema=ema_8[index],
                    vwap_value=vwap_series[index],
                )
                if bearish_reversal is not None:
                    entries.append(bearish_reversal)
                    continue

            if self._config.enable_continuation_fallback:
                fallback_entry = self._build_continuation_fallback_entry(
                    symbol=symbol,
                    candle=candle,
                    volume_ratio=volume_ratio,
                    bias=Bias.BULLISH,
                    ema_200_value=ema_200[index],
                    fast_ema=ema_8[index],
                    mid_ema=ema_13[index],
                    slow_ema=ema_48[index],
                    vwap_value=vwap_series[index],
                )
                if fallback_entry is not None:
                    entries.append(fallback_entry)
                    continue

                fallback_entry = self._build_continuation_fallback_entry(
                    symbol=symbol,
                    candle=candle,
                    volume_ratio=volume_ratio,
                    bias=Bias.BEARISH,
                    ema_200_value=ema_200[index],
                    fast_ema=ema_8[index],
                    mid_ema=ema_13[index],
                    slow_ema=ema_48[index],
                    vwap_value=vwap_series[index],
                )
                if fallback_entry is not None:
                    entries.append(fallback_entry)

        return entries

    def find_entry(self, symbol: str, candles: list[Candle]) -> tuple[Bias, Candle, str] | None:
        """Return the first qualifying intraday trend entry."""
        entries = self.find_entries(symbol=symbol, candles=candles)
        if not entries:
            return None
        first_entry = entries[0]
        return first_entry.bias, first_entry.candle, first_entry.reason

    def _is_entry_window(self, value: datetime) -> bool:
        total_minutes = (value.hour * 60) + value.minute
        return self._config.entry_start_minutes <= total_minutes <= self._config.entry_end_minutes

    def _score_entry(
        self,
        candle: Candle,
        volume_ratio: float,
        vwap_value: float,
        fast_ema: float,
        slow_ema: float,
        level_match: BreakHoldRetestMatch | None = None,
    ) -> float:
        trend_strength = abs(fast_ema - slow_ema) / candle.close
        vwap_edge = abs(candle.close - vwap_value) / candle.close
        level_edge = 0.0
        if level_match is not None:
            level_edge = max(
                0.0,
                level_match.score * self._config.historical_level_score_weight,
            )
        return round(
            (volume_ratio * 10) + (trend_strength * 1000) + (vwap_edge * 1000) + level_edge,
            4,
        )

    def _build_bullish_reversal_entry(
        self,
        symbol: str,
        candle: Candle,
        previous_candle: Candle,
        recent_window: list[Candle],
        volume_ratio: float,
        opening_range_low: float,
        fast_ema: float,
        vwap_value: float,
    ) -> StrategyEntry | None:
        reclaim_level = opening_range_low * (1 + self._config.breakout_buffer_pct)
        had_failed_breakdown = min(item.low for item in recent_window) < opening_range_low
        reclaimed_range = (
            previous_candle.close <= opening_range_low and candle.close > reclaim_level
        )
        if not had_failed_breakdown or not reclaimed_range:
            return None
        if candle.close <= candle.open or candle.close <= fast_ema:
            return None

        score = self._score_reversal(
            candle=candle,
            volume_ratio=volume_ratio,
            opening_range_level=opening_range_low,
            excursion_price=min(item.low for item in recent_window),
            vwap_value=vwap_value,
        )
        return StrategyEntry(
            setup_name=f"{self._config.name}:bullish_reversal",
            bias=Bias.BULLISH,
            candle=candle,
            reason=(
                f"{symbol} bullish failed breakdown reclaim of opening range low, "
                f"volume_ratio={volume_ratio:.2f}"
            ),
            score=score,
            volume_ratio=volume_ratio,
        )

    def _build_bearish_reversal_entry(
        self,
        symbol: str,
        candle: Candle,
        previous_candle: Candle,
        recent_window: list[Candle],
        volume_ratio: float,
        opening_range_high: float,
        fast_ema: float,
        vwap_value: float,
    ) -> StrategyEntry | None:
        reclaim_level = opening_range_high * (1 - self._config.breakout_buffer_pct)
        had_failed_breakout = max(item.high for item in recent_window) > opening_range_high
        rejected_range = (
            previous_candle.close >= opening_range_high and candle.close < reclaim_level
        )
        if not had_failed_breakout or not rejected_range:
            return None
        if candle.close >= candle.open or candle.close >= fast_ema:
            return None

        score = self._score_reversal(
            candle=candle,
            volume_ratio=volume_ratio,
            opening_range_level=opening_range_high,
            excursion_price=max(item.high for item in recent_window),
            vwap_value=vwap_value,
        )
        return StrategyEntry(
            setup_name=f"{self._config.name}:bearish_reversal",
            bias=Bias.BEARISH,
            candle=candle,
            reason=(
                f"{symbol} bearish failed breakout rejection of opening range high, "
                f"volume_ratio={volume_ratio:.2f}"
            ),
            score=score,
            volume_ratio=volume_ratio,
        )

    def _score_reversal(
        self,
        candle: Candle,
        volume_ratio: float,
        opening_range_level: float,
        excursion_price: float,
        vwap_value: float,
    ) -> float:
        excursion_pct = abs(excursion_price - opening_range_level) / candle.close
        vwap_edge = abs(candle.close - vwap_value) / candle.close
        return round((volume_ratio * 10) + (excursion_pct * 1000) + (vwap_edge * 1000), 4)

    def _build_continuation_fallback_entry(
        self,
        symbol: str,
        candle: Candle,
        volume_ratio: float,
        bias: Bias,
        ema_200_value: float,
        fast_ema: float,
        mid_ema: float,
        slow_ema: float,
        vwap_value: float,
    ) -> StrategyEntry | None:
        bullish = bias is Bias.BULLISH
        ema_aligned = fast_ema > mid_ema > slow_ema if bullish else fast_ema < mid_ema < slow_ema
        price_vs_vwap = candle.close > vwap_value if bullish else candle.close < vwap_value
        if not ema_aligned or not price_vs_vwap:
            return None
        if self._config.require_ema_200_alignment:
            above_ema_200 = candle.close > ema_200_value
            if bullish and not above_ema_200:
                return None
            if not bullish and above_ema_200:
                return None

        score = self._score_entry(
            candle=candle,
            volume_ratio=volume_ratio,
            vwap_value=vwap_value,
            fast_ema=fast_ema,
            slow_ema=slow_ema,
        )
        direction = "bullish" if bullish else "bearish"
        return StrategyEntry(
            setup_name=f"{self._config.name}-fallback",
            bias=bias,
            candle=candle,
            reason=(
                f"{symbol} {direction} EMA/VWAP continuation fallback, "
                f"volume_ratio={volume_ratio:.2f}"
            ),
            score=score,
            volume_ratio=volume_ratio,
        )

    def _match_historical_level(
        self,
        *,
        candles: list[Candle],
        index: int,
        bias: Bias,
        historical_levels: list[DetectedLevel],
    ) -> BreakHoldRetestMatch | None:
        return match_break_hold_retest(
            candles=candles,
            index=index,
            bias=bias,
            levels=historical_levels,
            break_buffer_pct=self._config.breakout_buffer_pct,
            retest_tolerance_pct=self._config.historical_level_retest_tolerance_pct,
            max_breakout_bars=self._config.historical_level_retest_window,
        )

    def _format_level_reason(self, level_match: BreakHoldRetestMatch | None) -> str:
        if level_match is None:
            return ""
        return (
            f", level={level_match.level.price:.2f}"
            f", touches={level_match.level.touch_count}"
            f", break_bars={level_match.bars_since_break}"
        )


def _to_planned_level(level: DetectedLevel) -> PlannedLevel:
    return PlannedLevel(
        price=round(level.price, 2),
        lower_bound=round(level.lower_bound, 2),
        upper_bound=round(level.upper_bound, 2),
        touch_count=level.touch_count,
        kind=level.kind.value,
        strength=round(level.strength, 2),
        first_seen_utc=level.first_seen.isoformat(),
        last_seen_utc=level.last_seen.isoformat(),
        significance=_level_significance(level),
    )


def _levels_for_direction(
    *,
    levels: list[DetectedLevel],
    current_price: float,
    bias: Bias,
    role: str,
) -> list[DetectedLevel]:
    if bias is Bias.BULLISH:
        if role == "trigger":
            return [
                level
                for level in levels
                if level.price > current_price
                and level.kind in {LevelKind.RESISTANCE, LevelKind.MIXED}
            ]
        if role == "stop":
            return [
                level
                for level in levels
                if level.price < current_price
                and level.kind in {LevelKind.SUPPORT, LevelKind.MIXED}
            ]
    if bias is Bias.BEARISH:
        if role == "trigger":
            return [
                level
                for level in levels
                if level.price < current_price
                and level.kind in {LevelKind.SUPPORT, LevelKind.MIXED}
            ]
        if role == "stop":
            return [
                level
                for level in levels
                if level.price > current_price
                and level.kind in {LevelKind.RESISTANCE, LevelKind.MIXED}
            ]
    return []


def _scenario_targets(
    *,
    candidate_levels: list[float],
    entry_level: float,
    fallback_levels: tuple[float, ...],
    direction: str,
) -> tuple[float, ...]:
    if direction == "above":
        filtered = [level for level in candidate_levels if level > entry_level]
        fallback_filtered = [level for level in fallback_levels if level > entry_level]
    else:
        filtered = [level for level in reversed(candidate_levels) if level < entry_level]
        fallback_filtered = [level for level in fallback_levels if level < entry_level]

    ordered_targets: list[float] = []
    for level in [*filtered, *fallback_filtered]:
        rounded_level = round(level, 2)
        if rounded_level == round(entry_level, 2):
            continue
        if rounded_level in ordered_targets:
            continue
        ordered_targets.append(rounded_level)
        if len(ordered_targets) == 3:
            break

    if ordered_targets:
        return tuple(ordered_targets)

    if direction == "above":
        return (
            round(entry_level * 1.002, 2),
            round(entry_level * 1.004, 2),
            round(entry_level * 1.008, 2),
        )
    return (
        round(entry_level * 0.998, 2),
        round(entry_level * 0.996, 2),
        round(entry_level * 0.992, 2),
    )


def _level_significance(level: DetectedLevel) -> str:
    if level.strength >= 8 or level.touch_count >= 5:
        return "major"
    if level.strength >= 5 or level.touch_count >= 3:
        return "high"
    return "moderate"
