"""Simple indicator implementations for replay and planning."""

from __future__ import annotations

from collections.abc import Iterable

from codex_trader.domain.models import Candle


def ema(values: list[float], period: int) -> list[float]:
    """Return the exponential moving average series."""
    if period <= 0:
        raise ValueError("period must be positive")
    if not values:
        return []

    multiplier = 2 / (period + 1)
    series = [values[0]]
    for value in values[1:]:
        series.append((value - series[-1]) * multiplier + series[-1])
    return series


def vwap(candles: Iterable[Candle]) -> list[float]:
    """Return session VWAP values for a candle series."""
    cumulative_price_volume = 0.0
    cumulative_volume = 0.0
    series: list[float] = []
    for candle in candles:
        typical_price = (candle.high + candle.low + candle.close) / 3.0
        cumulative_price_volume += typical_price * candle.volume
        cumulative_volume += candle.volume
        if cumulative_volume == 0:
            series.append(candle.close)
        else:
            series.append(cumulative_price_volume / cumulative_volume)
    return series
