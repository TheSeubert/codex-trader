"""Trade-plan orchestration service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from codex_trader.config.settings import (
    DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
    historical_level_detection_config,
)
from codex_trader.domain.models import Candle, DailyTradePlan
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.levels import (
    DetectedLevel,
    LevelDetectionConfig,
    build_level_book,
    levels_near_price,
)
from codex_trader.strategies.trend_pullback import TrendPullbackStrategy
from codex_trader.utils.time import session_bounds_utc


@dataclass(frozen=True)
class PlanPreparationResult:
    """One symbol's refreshed level book and stored daily trade plan."""

    symbol: str
    plan: DailyTradePlan
    stored_level_count: int
    in_play_level_count: int


class PlanningService:
    """Build and persist daily trade plans from stored market data."""

    def __init__(
        self,
        repository: TradingRepository,
        *,
        level_config: LevelDetectionConfig | None = None,
    ) -> None:
        self._repository = repository
        self._strategy = TrendPullbackStrategy()
        self._level_config = level_config or historical_level_detection_config()

    def refresh_historical_levels(
        self,
        *,
        symbol: str,
        session_date: date,
        lookback_days: int = DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
    ) -> list[DetectedLevel]:
        """Rebuild and store one symbol's higher-timeframe level snapshot."""
        session_start, _ = session_bounds_utc(session_date)
        candles = self._repository.load_underlying_bars_between(
            symbol=symbol,
            start=session_start - timedelta(days=lookback_days),
            end=session_start - timedelta(minutes=1),
        )
        levels = build_level_book(
            candles,
            session_date=session_date,
            lookback_days=lookback_days,
            config=self._level_config,
        )
        self._repository.save_historical_levels(
            symbol=symbol,
            as_of_date=session_date,
            levels=levels,
            lookback_days=lookback_days,
            level_config=self._level_config,
        )
        return levels

    def build_and_store(
        self,
        *,
        symbol: str,
        session_date: date,
        estimated_open_price: float | None = None,
        refresh_levels: bool = False,
        lookback_days: int = DEFAULT_HISTORICAL_LEVEL_LOOKBACK_DAYS,
    ) -> PlanPreparationResult:
        """Create and persist a plan for one symbol and session date."""
        stored_levels = self._repository.load_historical_levels(
            symbol=symbol,
            as_of_date=session_date,
            lookback_days=lookback_days,
            level_config=self._level_config,
        )
        if refresh_levels or not stored_levels:
            stored_levels = self.refresh_historical_levels(
                symbol=symbol,
                session_date=session_date,
                lookback_days=lookback_days,
            )

        plan_candles = self._load_plan_context_bars(
            symbol=symbol,
            session_date=session_date,
            lookback_days=5,
        )
        if len(plan_candles) < 200:
            raise ValueError(
                f"Not enough stored bars to build a plan for {symbol} on {session_date}."
            )

        reference_price = (
            estimated_open_price if estimated_open_price is not None else plan_candles[-1].close
        )
        in_play_levels = levels_near_price(
            levels=stored_levels,
            reference_price=reference_price,
            percent_band=self._level_config.near_price_band_pct,
        )
        if not in_play_levels:
            in_play_levels = _nearest_levels(stored_levels, reference_price=reference_price)

        plan = self._strategy.build_plan(
            symbol=symbol,
            candles=plan_candles,
            historical_levels=in_play_levels,
            estimated_open_price=reference_price,
            plan_date=session_date,
        )
        self._repository.save_trade_plan(plan)
        return PlanPreparationResult(
            symbol=symbol,
            plan=plan,
            stored_level_count=len(stored_levels),
            in_play_level_count=len(plan.levels_in_play),
        )

    def load_plan(self, *, symbol: str, session_date: date) -> DailyTradePlan | None:
        """Load a persisted daily plan."""
        return self._repository.load_trade_plan(symbol=symbol, market_date=session_date)

    def _load_plan_context_bars(
        self,
        *,
        symbol: str,
        session_date: date,
        lookback_days: int,
    ) -> list[Candle]:
        session_start, _ = session_bounds_utc(session_date)
        return self._repository.load_underlying_bars_between(
            symbol=symbol,
            start=session_start - timedelta(days=lookback_days),
            end=session_start - timedelta(minutes=1),
        )


def _nearest_levels(levels: list[DetectedLevel], *, reference_price: float) -> list[DetectedLevel]:
    ranked = sorted(
        levels,
        key=lambda level: (
            abs(level.price - reference_price) / reference_price,
            -level.strength,
            level.price,
        ),
    )
    return ranked[:6]
