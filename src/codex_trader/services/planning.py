"""Trade-plan orchestration service."""

from __future__ import annotations

from codex_trader.domain.models import Candle, DailyTradePlan
from codex_trader.storage.repository import TradingRepository
from codex_trader.strategies.trend_pullback import TrendPullbackStrategy


class PlanningService:
    """Build and persist daily trade plans."""

    def __init__(self, repository: TradingRepository) -> None:
        self._repository = repository
        self._strategy = TrendPullbackStrategy()

    def build_and_store(self, symbol: str, candles: list[Candle]) -> DailyTradePlan:
        """Create and persist a plan for a symbol."""
        plan = self._strategy.build_plan(symbol=symbol, candles=candles)
        self._repository.save_trade_plan(plan)
        return plan
