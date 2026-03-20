"""Position management rules for single-leg options."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import Fill, ManagedPosition, OptionQuote, OrderAction, OrderIntent


@dataclass(frozen=True)
class PositionDecision:
    """A decision emitted when a position should be adjusted."""

    intents: tuple[OrderIntent, ...]
    position: ManagedPosition


class PositionManager:
    """Manage partial exits, break-even protection, and runner mode."""

    def __init__(self, config: RiskConfig) -> None:
        self._config = config

    def evaluate_quote(
        self,
        position: ManagedPosition,
        quote: OptionQuote,
    ) -> PositionDecision:
        """Evaluate a fresh quote and generate exit intents when needed."""

        if position.open_quantity <= 0:
            return PositionDecision(intents=(), position=position)

        intents: list[OrderIntent] = []
        profit_pct = (quote.mid_price - position.entry_price) / position.entry_price
        stop_grace_active = (
            position.stop_grace_until is not None and quote.timestamp < position.stop_grace_until
        )

        if (
            position.stop_at_break_even
            and quote.bid_price <= position.break_even_price
            and not stop_grace_active
        ):
            intents.append(
                self._close_intent(
                    position=position,
                    quantity=position.open_quantity,
                    price=quote.bid_price,
                    timestamp=quote.timestamp,
                    reason="break-even stop",
                )
            )
            return PositionDecision(intents=tuple(intents), position=position)

        if quote.bid_price <= position.stop_price and not stop_grace_active:
            intents.append(
                self._close_intent(
                    position=position,
                    quantity=position.open_quantity,
                    price=quote.bid_price,
                    timestamp=quote.timestamp,
                    reason="hard stop",
                )
            )
            return PositionDecision(intents=tuple(intents), position=position)

        if profit_pct >= self._config.partial_take_profits[0] and position.closed_quantity == 0:
            partial_quantity = max(1, position.quantity // 2)
            intents.append(
                self._close_intent(
                    position=position,
                    quantity=min(partial_quantity, position.open_quantity),
                    price=quote.bid_price,
                    timestamp=quote.timestamp,
                    reason="first partial",
                )
            )
            position.stop_at_break_even = True

        if profit_pct >= self._config.partial_take_profits[1] and position.open_quantity > 1:
            intents.append(
                self._close_intent(
                    position=position,
                    quantity=max(1, position.open_quantity // 2),
                    price=quote.bid_price,
                    timestamp=quote.timestamp,
                    reason="second partial",
                )
            )

        if profit_pct >= self._config.partial_take_profits[2]:
            position.runner_mode = True
            position.stop_at_break_even = True

        return PositionDecision(intents=tuple(intents), position=position)

    def apply_fill(
        self,
        position: ManagedPosition,
        fill: Fill,
    ) -> ManagedPosition:
        """Apply a fill to the managed position."""
        position.register_fill(fill)
        return position

    def _close_intent(
        self,
        position: ManagedPosition,
        quantity: int,
        price: float,
        timestamp: datetime,
        reason: str,
    ) -> OrderIntent:
        return OrderIntent(
            action=OrderAction.SELL_TO_CLOSE,
            symbol=position.contract.symbol,
            quantity=quantity,
            limit_price=round(price, 2),
            created_at=timestamp,
            reason=reason,
        )
