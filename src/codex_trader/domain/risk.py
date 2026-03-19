"""Risk controls shared by live and replay modes."""

from __future__ import annotations

from dataclasses import dataclass

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import EntrySignal


@dataclass
class DailyRiskState:
    """Runtime state for daily trading controls."""

    trades_taken: int = 0
    realized_pnl: float = 0.0

    @property
    def remaining_loss_budget(self) -> float:
        """Return the remaining loss budget before the daily stop is hit."""
        if self.realized_pnl >= 0:
            return 0.0
        return abs(self.realized_pnl)


class DailyRiskManager:
    """Decide whether a new position can be opened."""

    def __init__(self, config: RiskConfig) -> None:
        self._config = config
        self._state = DailyRiskState()

    @property
    def state(self) -> DailyRiskState:
        """Expose the current daily state."""
        return self._state

    def register_trade_close(self, pnl: float) -> None:
        """Record the result of a completed trade."""
        self._state.trades_taken += 1
        self._state.realized_pnl += pnl

    def can_open_position(self, signal: EntrySignal, quantity: int) -> tuple[bool, str]:
        """Validate a potential new trade against daily risk guardrails."""

        position_cost = signal.premium_target * 100 * quantity
        if quantity <= 0:
            return False, "Quantity must be positive."
        if self._state.trades_taken >= self._config.max_trades_per_day:
            return False, "Daily trade limit reached."
        if abs(min(self._state.realized_pnl, 0.0)) >= self._config.max_daily_loss:
            return False, "Daily loss limit reached."
        if position_cost > self._config.max_position_capital:
            return False, "Position cost exceeds capital cap."
        return True, "approved"
