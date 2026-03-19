"""Initial 0DTE trend-pullback strategy logic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from codex_trader.domain.models import Bias, Candle, DailyTradePlan, ScenarioPlan
from codex_trader.strategies.indicators import ema, vwap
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
    enable_reversal_entries: bool = True
    enable_continuation_fallback: bool = True


@dataclass(frozen=True)
class StrategyEntry:
    """A qualified intraday setup with a simple ranking score."""

    setup_name: str
    bias: Bias
    candle: Candle
    reason: str
    score: float
    volume_ratio: float


class TrendPullbackStrategy:
    """Create trade plans from simple EMA, VWAP, and level context."""

    def __init__(self, config: StrategyConfig | None = None) -> None:
        self._config = config or StrategyConfig()

    def build_plan(self, symbol: str, candles: list[Candle]) -> DailyTradePlan:
        """Create a three-scenario trade plan for the latest session."""
        if len(candles) < 200:
            raise ValueError("At least 200 candles are required to build a plan.")

        closes = [candle.close for candle in candles]
        ema_8 = ema(closes, 8)[-1]
        ema_13 = ema(closes, 13)[-1]
        ema_48 = ema(closes, 48)[-1]
        ema_200 = ema(closes, 200)[-1]
        latest_vwap = vwap(candles)[-1]

        current_price = closes[-1]
        previous_day_high = max(candle.high for candle in candles[-78:])
        previous_day_low = min(candle.low for candle in candles[-78:])

        bullish = ScenarioPlan(
            bias=Bias.BULLISH,
            entry_level=max(current_price, ema_8, latest_vwap),
            stop_level=min(ema_48, latest_vwap),
            exit_levels=(previous_day_high, current_price * 1.003, current_price * 1.006),
            notes="Trade call premium only if price reclaims trend support with volume.",
        )
        neutral = ScenarioPlan(
            bias=Bias.NEUTRAL,
            entry_level=current_price,
            stop_level=min(previous_day_low, ema_48),
            exit_levels=(current_price * 1.002, current_price * 1.004),
            notes="Stand aside unless price accepts above VWAP and breaks opening balance.",
        )
        bearish = ScenarioPlan(
            bias=Bias.BEARISH,
            entry_level=min(current_price, ema_8, latest_vwap),
            stop_level=max(ema_48, latest_vwap),
            exit_levels=(previous_day_low, current_price * 0.997, current_price * 0.994),
            notes="Trade put premium only if price rejects resistance and loses VWAP.",
        )

        notes = (
            f"EMA stack: 8={ema_8:.2f}, 13={ema_13:.2f}, 48={ema_48:.2f}, 200={ema_200:.2f}; "
            f"VWAP={latest_vwap:.2f}"
        )
        return DailyTradePlan(
            symbol=symbol,
            market_date=market_date_key(candles[-1].timestamp),
            scenarios={
                Bias.BULLISH: bullish,
                Bias.NEUTRAL: neutral,
                Bias.BEARISH: bearish,
            },
            context_notes=notes,
        )

    def find_entries(self, symbol: str, candles: list[Candle]) -> list[StrategyEntry]:
        """Return all qualifying intraday entries for one session."""
        if len(candles) < 60:
            return []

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
                score = self._score_entry(
                    candle=candle,
                    volume_ratio=volume_ratio,
                    vwap_value=vwap_series[index],
                    fast_ema=ema_8[index],
                    slow_ema=ema_48[index],
                )
                entries.append(
                    StrategyEntry(
                        setup_name=self._config.name,
                        bias=Bias.BULLISH,
                        candle=candle,
                        reason=(
                            f"{symbol} bullish opening-range break with pullback support, "
                            f"volume_ratio={volume_ratio:.2f}"
                        ),
                        score=score,
                        volume_ratio=volume_ratio,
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
                score = self._score_entry(
                    candle=candle,
                    volume_ratio=volume_ratio,
                    vwap_value=vwap_series[index],
                    fast_ema=ema_8[index],
                    slow_ema=ema_48[index],
                )
                entries.append(
                    StrategyEntry(
                        setup_name=self._config.name,
                        bias=Bias.BEARISH,
                        candle=candle,
                        reason=(
                            f"{symbol} bearish opening-range breakdown with pullback resistance, "
                            f"volume_ratio={volume_ratio:.2f}"
                        ),
                        score=score,
                        volume_ratio=volume_ratio,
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
    ) -> float:
        trend_strength = abs(fast_ema - slow_ema) / candle.close
        vwap_edge = abs(candle.close - vwap_value) / candle.close
        return round((volume_ratio * 10) + (trend_strength * 1000) + (vwap_edge * 1000), 4)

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
