"""Replay simulation service."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean

from codex_trader.config.settings import RiskConfig
from codex_trader.domain.models import (
    Fill,
    ManagedPosition,
    OptionContract,
    OptionQuote,
    OrderAction,
    ReplayResult,
)
from codex_trader.domain.positions import PositionManager


@dataclass(frozen=True)
class ReplayExecution:
    """Detailed replay output for backtest orchestration."""

    result: ReplayResult
    opened_at: datetime
    closed_at: datetime
    closing_reason: str


class ReplayService:
    """Replay a premium path through the shared position manager."""

    def __init__(self, risk: RiskConfig) -> None:
        self._positions = PositionManager(config=risk)

    def run_position_replay(
        self,
        contract: OptionContract,
        entry_price: float,
        quantity: int,
        stop_price: float,
        quotes: Iterable[OptionQuote],
        stop_grace_minutes: int = 0,
    ) -> ReplayResult:
        """Replay a single position against a quote series."""
        return self.run_position_replay_detailed(
            contract=contract,
            entry_price=entry_price,
            quantity=quantity,
            stop_price=stop_price,
            quotes=quotes,
            stop_grace_minutes=stop_grace_minutes,
        ).result

    def run_position_replay_detailed(
        self,
        contract: OptionContract,
        entry_price: float,
        quantity: int,
        stop_price: float,
        quotes: Iterable[OptionQuote],
        stop_grace_minutes: int = 0,
    ) -> ReplayExecution:
        """Replay a single position and return timing details."""
        quote_list = list(quotes)
        if not quote_list:
            raise ValueError("Quote series is required for replay.")

        position = ManagedPosition(
            contract=contract,
            opened_at=quote_list[0].timestamp,
            quantity=quantity,
            entry_price=entry_price,
            stop_price=stop_price,
            take_profit_levels=(0.20, 0.40, 0.50),
            stop_grace_until=(
                quote_list[0].timestamp + timedelta(minutes=stop_grace_minutes)
                if stop_grace_minutes > 0
                else None
            ),
        )
        trade_pnls: list[float] = []
        closed_at = quote_list[-1].timestamp
        closing_reason = "end of replay"

        for quote in quote_list:
            decision = self._positions.evaluate_quote(position=position, quote=quote)
            for intent in decision.intents:
                fill = Fill(
                    symbol=intent.symbol,
                    quantity=intent.quantity,
                    price=intent.limit_price,
                    timestamp=intent.created_at,
                    action=OrderAction.SELL_TO_CLOSE,
                    reason=intent.reason,
                )
                before = position.realized_pnl
                position = self._positions.apply_fill(position=position, fill=fill)
                trade_pnls.append(position.realized_pnl - before)
                closed_at = fill.timestamp
                closing_reason = fill.reason
            if position.open_quantity <= 0:
                break

        if position.open_quantity > 0:
            final_quote = quote_list[-1]
            fill = Fill(
                symbol=contract.symbol,
                quantity=position.open_quantity,
                price=final_quote.bid_price,
                timestamp=final_quote.timestamp,
                action=OrderAction.SELL_TO_CLOSE,
                reason="end of replay",
            )
            before = position.realized_pnl
            position = self._positions.apply_fill(position=position, fill=fill)
            trade_pnls.append(position.realized_pnl - before)
            closed_at = fill.timestamp
            closing_reason = fill.reason

        wins = sum(1 for pnl in trade_pnls if pnl > 0)
        losses = sum(1 for pnl in trade_pnls if pnl <= 0)
        return ReplayExecution(
            result=ReplayResult(
                symbol=contract.underlying,
                trades=len(trade_pnls),
                wins=wins,
                losses=losses,
                realized_pnl=round(sum(trade_pnls), 2),
                average_pnl=round(mean(trade_pnls), 2),
                max_win=round(max(trade_pnls), 2),
                max_loss=round(min(trade_pnls), 2),
            ),
            opened_at=quote_list[0].timestamp,
            closed_at=closed_at,
            closing_reason=closing_reason,
        )
