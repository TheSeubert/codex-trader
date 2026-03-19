"""Initial 0DTE trend-pullback strategy logic."""

from __future__ import annotations

from dataclasses import dataclass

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


class TrendPullbackStrategy:
    """Create trade plans from simple EMA, VWAP, and level context."""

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

    def find_entry(self, symbol: str, candles: list[Candle]) -> tuple[Bias, Candle, str] | None:
        """Return the first qualifying intraday trend entry."""
        if len(candles) < 60:
            return None

        closes = [candle.close for candle in candles]
        ema_8 = ema(closes, 8)
        ema_13 = ema(closes, 13)
        ema_48 = ema(closes, 48)
        vwap_series = vwap(candles)

        for index in range(48, len(candles)):
            candle = candles[index]
            market_time = candle.timestamp.astimezone(EASTERN_TZ)
            if market_time.hour < 10 or market_time.hour >= 14:
                continue

            average_volume = sum(item.volume for item in candles[index - 20 : index]) / 20
            volume_ratio = candle.volume / average_volume if average_volume else 0.0
            if volume_ratio < 1.05:
                continue

            if candle.close > vwap_series[index] and ema_8[index] > ema_13[index] > ema_48[index]:
                reason = (
                    f"{symbol} trend continuation above VWAP with EMA alignment and "
                    f"volume_ratio={volume_ratio:.2f}"
                )
                return Bias.BULLISH, candle, reason

            if candle.close < vwap_series[index] and ema_8[index] < ema_13[index] < ema_48[index]:
                reason = (
                    f"{symbol} bearish continuation below VWAP with EMA alignment and "
                    f"volume_ratio={volume_ratio:.2f}"
                )
                return Bias.BEARISH, candle, reason

        return None
