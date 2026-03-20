"""Session reporting for live-trading runs."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from codex_trader.storage.repository import (
    LiveFillRow,
    LiveOrderRow,
    LiveSessionEventRow,
    LiveTradeSessionRow,
)
from codex_trader.utils.options import format_option_symbol, format_option_text
from codex_trader.utils.time import to_market_time

FINAL_ORDER_STATUSES = {"filled", "canceled", "expired", "rejected"}


@dataclass(frozen=True)
class LiveTradeStepReport:
    """One realized trade event inside a live session."""

    trade_number: int
    event_label: str
    filled_at_utc: str
    symbol: str
    quantity: int
    price: float
    realized_delta: float
    realized_total: float
    remaining_quantity: int
    reason: str


@dataclass(frozen=True)
class LiveTradeReport:
    """One opened live trade reconstructed from fills."""

    trade_number: int
    symbol: str
    entry_time_utc: str
    entry_price: float
    entry_quantity: int
    reason: str
    status: str
    realized_pnl: float
    steps: tuple[LiveTradeStepReport, ...]


@dataclass(frozen=True)
class LiveSessionReport:
    """Operator-facing summary of a live daemon session."""

    session: LiveTradeSessionRow
    trades: tuple[LiveTradeReport, ...]
    events: tuple[LiveSessionEventRow, ...]
    realized_pnl: float
    wins: int
    losses: int


@dataclass(frozen=True)
class LiveSessionAuditCheck:
    """One parity check for a persisted live session against broker state."""

    name: str
    status: str
    detail: str


@dataclass(frozen=True)
class LiveSessionAudit:
    """Operator-facing audit of broker, order, fill, and event parity."""

    session: LiveTradeSessionRow
    report: LiveSessionReport
    broker_open_quantity: int
    broker_avg_entry_price: float | None
    db_open_quantity: int
    working_orders: tuple[LiveOrderRow, ...]
    checks: tuple[LiveSessionAuditCheck, ...]

    @property
    def passed(self) -> bool:
        return all(check.status == "PASS" for check in self.checks)


@dataclass
class _TradeAccumulator:
    trade_number: int
    symbol: str
    entry_time_utc: str
    entry_price: float
    entry_quantity: int
    reason: str
    remaining_quantity: int
    realized_pnl: float = 0.0
    status: str = "open"
    steps: list[LiveTradeStepReport] = field(default_factory=list)


def build_live_session_audit(
    *,
    session: LiveTradeSessionRow,
    report: LiveSessionReport,
    orders: list[LiveOrderRow],
    broker_open_quantity: int,
    broker_avg_entry_price: float | None,
) -> LiveSessionAudit:
    """Compare broker open quantity with persisted live session state."""
    db_open_quantity = _db_open_quantity(report)
    working_orders = tuple(order for order in orders if order.status not in FINAL_ORDER_STATUSES)
    checks = (
        _quantity_parity_check(
            broker_open_quantity=broker_open_quantity,
            db_open_quantity=db_open_quantity,
        ),
        _session_status_parity_check(
            status=session.status,
            broker_open_quantity=broker_open_quantity,
        ),
        _working_order_parity_check(
            working_orders=working_orders,
            broker_open_quantity=broker_open_quantity,
        ),
        _exit_confirmation_check(
            orders=orders,
            events=report.events,
        ),
    )
    return LiveSessionAudit(
        session=session,
        report=report,
        broker_open_quantity=broker_open_quantity,
        broker_avg_entry_price=broker_avg_entry_price,
        db_open_quantity=db_open_quantity,
        working_orders=working_orders,
        checks=checks,
    )


def build_live_session_report(
    *,
    session: LiveTradeSessionRow,
    fills: list[LiveFillRow],
    events: list[LiveSessionEventRow],
) -> LiveSessionReport:
    """Reconstruct live trades and realized P&L from persisted fills."""
    trades: list[LiveTradeReport] = []
    current_trade: _TradeAccumulator | None = None
    trade_number = 0

    for fill in fills:
        if fill.action == "buy_to_open":
            if current_trade is not None:
                trades.append(_finalize_trade(current_trade))
            trade_number += 1
            current_trade = _TradeAccumulator(
                trade_number=trade_number,
                symbol=fill.symbol,
                entry_time_utc=fill.filled_at_utc,
                entry_price=fill.price,
                entry_quantity=fill.quantity,
                reason=fill.reason,
                remaining_quantity=fill.quantity,
            )
            continue

        if current_trade is None:
            continue

        realized_delta = round((fill.price - current_trade.entry_price) * 100 * fill.quantity, 2)
        current_trade.realized_pnl = round(current_trade.realized_pnl + realized_delta, 2)
        current_trade.remaining_quantity = max(current_trade.remaining_quantity - fill.quantity, 0)
        event_label = "EXIT" if current_trade.remaining_quantity == 0 else "TRIM"
        current_trade.steps.append(
            LiveTradeStepReport(
                trade_number=current_trade.trade_number,
                event_label=event_label,
                filled_at_utc=fill.filled_at_utc,
                symbol=fill.symbol,
                quantity=fill.quantity,
                price=fill.price,
                realized_delta=realized_delta,
                realized_total=current_trade.realized_pnl,
                remaining_quantity=current_trade.remaining_quantity,
                reason=fill.reason,
            )
        )
        if current_trade.remaining_quantity == 0:
            current_trade.status = "closed"
            trades.append(_finalize_trade(current_trade))
            current_trade = None

    if current_trade is not None:
        trades.append(_finalize_trade(current_trade))

    realized_pnl = round(sum(item.realized_pnl for item in trades), 2)
    return LiveSessionReport(
        session=session,
        trades=tuple(trades),
        events=tuple(events),
        realized_pnl=realized_pnl,
        wins=sum(1 for item in trades if item.realized_pnl > 0),
        losses=sum(1 for item in trades if item.realized_pnl < 0),
    )


def render_live_session_summary(report: LiveSessionReport) -> str:
    """Render a short summary line for one live session."""
    contract = "-"
    if report.session.contract_symbol:
        contract = format_option_symbol(report.session.contract_symbol)
    return (
        f"session_id={report.session.session_id} date={report.session.session_date} "
        f"status={report.session.status} trades={len(report.trades)} "
        f"wins={report.wins} losses={report.losses} realized_pnl=${report.realized_pnl:.2f} "
        f"contract={contract}"
    )


def render_live_session_audit_summary(audit: LiveSessionAudit) -> str:
    """Render a short parity summary line for one live session."""
    contract = "-"
    if audit.session.contract_symbol:
        contract = format_option_symbol(audit.session.contract_symbol)
    avg_entry = (
        "-" if audit.broker_avg_entry_price is None else f"{audit.broker_avg_entry_price:.2f}"
    )
    status = "PASS" if audit.passed else "FAIL"
    return (
        f"session_id={audit.session.session_id} audit={status} "
        f"session_status={audit.session.status} contract={contract} "
        f"broker_open_qty={audit.broker_open_quantity} db_open_qty={audit.db_open_quantity} "
        f"working_orders={len(audit.working_orders)} broker_avg_entry={avg_entry}"
    )


def render_live_session_audit_checks(audit: LiveSessionAudit) -> str:
    """Render parity checks for one live session."""
    headers = ("Check", "Status", "Detail")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| --- | --- | --- |",
    ]
    for check in audit.checks:
        lines.append(
            "| " + " | ".join((check.name, check.status, format_option_text(check.detail))) + " |"
        )
    return "\n".join(lines)


def render_live_order_table(orders: list[LiveOrderRow]) -> str:
    """Render persisted live order snapshots for one session."""
    headers = ("Order ID", "Action", "Qty", "Limit", "Status", "Reason")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| --- | --- | ---: | ---: | --- | --- |",
    ]
    for order in orders:
        limit_price = "-" if order.limit_price is None else f"{order.limit_price:.2f}"
        lines.append(
            "| "
            + " | ".join(
                (
                    order.order_id,
                    order.action,
                    str(order.quantity),
                    limit_price,
                    order.status,
                    format_option_text(order.reason),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def render_live_trade_report_table(report: LiveSessionReport) -> str:
    """Render a markdown table summarizing reconstructed live trades."""
    headers = ("Trade", "Symbol", "Entry ET", "Qty", "Entry", "Status", "P&L $", "Reason")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| ---: | --- | --- | ---: | ---: | --- | ---: | --- |",
    ]
    for trade in report.trades:
        lines.append(
            "| "
            + " | ".join(
                (
                    str(trade.trade_number),
                    format_option_symbol(trade.symbol),
                    _market_timestamp(trade.entry_time_utc),
                    str(trade.entry_quantity),
                    f"{trade.entry_price:.2f}",
                    trade.status,
                    f"{trade.realized_pnl:.2f}",
                    format_option_text(trade.reason),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def render_live_trade_step_table(report: LiveSessionReport) -> str:
    """Render TRADE/TRIM/EXIT steps with realized P&L progression."""
    headers = (
        "Trade",
        "Event",
        "Time ET",
        "Qty",
        "Price",
        "P&L Delta $",
        "P&L Total $",
        "Remaining",
        "Reason",
    )
    lines = [
        "| " + " | ".join(headers) + " |",
        "| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for trade in report.trades:
        lines.append(
            "| "
            + " | ".join(
                (
                    str(trade.trade_number),
                    "TRADE",
                    _market_timestamp(trade.entry_time_utc),
                    str(trade.entry_quantity),
                    f"{trade.entry_price:.2f}",
                    "-",
                    "0.00",
                    str(trade.entry_quantity),
                    trade.reason,
                )
            )
            + " |"
        )
        for step in trade.steps:
            lines.append(
                "| "
                + " | ".join(
                    (
                        str(step.trade_number),
                        step.event_label,
                        _market_timestamp(step.filled_at_utc),
                        str(step.quantity),
                        f"{step.price:.2f}",
                        f"{step.realized_delta:.2f}",
                        f"{step.realized_total:.2f}",
                        str(step.remaining_quantity),
                        format_option_text(step.reason),
                    )
                )
                + " |"
            )
    return "\n".join(lines)


def render_live_session_event_table(report: LiveSessionReport) -> str:
    """Render persisted live session events."""
    headers = ("Time ET", "Level", "Event", "Message")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| --- | --- | --- | --- |",
    ]
    for event in report.events:
        lines.append(
            "| "
            + " | ".join(
                (
                    _market_timestamp(event.observed_at_utc),
                    event.level,
                    event.event_type,
                    format_option_text(event.message.replace("\n", " ")),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def export_live_trade_steps_csv(report: LiveSessionReport, path: Path) -> Path:
    """Export live TRADE/TRIM/EXIT rows as CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "trade_number",
                "event_label",
                "time_et",
                "symbol",
                "quantity",
                "price",
                "realized_delta",
                "realized_total",
                "remaining_quantity",
                "reason",
            ]
        )
        for trade in report.trades:
            writer.writerow(
                [
                    trade.trade_number,
                    "TRADE",
                    _market_timestamp(trade.entry_time_utc),
                    format_option_symbol(trade.symbol),
                    trade.entry_quantity,
                    trade.entry_price,
                    "",
                    0.0,
                    trade.entry_quantity,
                    format_option_text(trade.reason),
                ]
            )
            for step in trade.steps:
                writer.writerow(
                    [
                        step.trade_number,
                        step.event_label,
                        _market_timestamp(step.filled_at_utc),
                        format_option_symbol(step.symbol),
                        step.quantity,
                        step.price,
                        step.realized_delta,
                        step.realized_total,
                        step.remaining_quantity,
                        format_option_text(step.reason),
                    ]
                )
    return path


def export_live_session_report_markdown(report: LiveSessionReport, path: Path) -> Path:
    """Export one markdown artifact for a live session."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sections = [
        f"# Live Session Report {report.session.session_id}",
        "",
        render_live_session_summary(report),
        "",
        "## Trades",
        render_live_trade_report_table(report),
        "",
        "## Trade Events",
        render_live_trade_step_table(report),
        "",
        "## Session Events",
        render_live_session_event_table(report),
        "",
    ]
    path.write_text("\n".join(sections), encoding="utf-8")
    return path


def _finalize_trade(trade: _TradeAccumulator) -> LiveTradeReport:
    return LiveTradeReport(
        trade_number=trade.trade_number,
        symbol=trade.symbol,
        entry_time_utc=trade.entry_time_utc,
        entry_price=trade.entry_price,
        entry_quantity=trade.entry_quantity,
        reason=trade.reason,
        status=trade.status if trade.remaining_quantity == 0 else "open",
        realized_pnl=trade.realized_pnl,
        steps=tuple(trade.steps),
    )


def _db_open_quantity(report: LiveSessionReport) -> int:
    entry_quantity = sum(trade.entry_quantity for trade in report.trades)
    exit_quantity = sum(
        step.quantity
        for trade in report.trades
        for step in trade.steps
        if step.event_label in {"TRIM", "EXIT"}
    )
    return max(entry_quantity - exit_quantity, 0)


def _quantity_parity_check(
    *,
    broker_open_quantity: int,
    db_open_quantity: int,
) -> LiveSessionAuditCheck:
    if broker_open_quantity == db_open_quantity:
        return LiveSessionAuditCheck(
            name="quantity_parity",
            status="PASS",
            detail=f"Broker and DB both show {broker_open_quantity} open contracts.",
        )
    return LiveSessionAuditCheck(
        name="quantity_parity",
        status="FAIL",
        detail=(
            f"Broker reports {broker_open_quantity} open contracts but DB reconstructs "
            f"{db_open_quantity}."
        ),
    )


def _session_status_parity_check(
    *,
    status: str,
    broker_open_quantity: int,
) -> LiveSessionAuditCheck:
    if broker_open_quantity > 0 and status == "completed":
        return LiveSessionAuditCheck(
            name="session_status",
            status="FAIL",
            detail="Session is marked completed while the broker still reports open quantity.",
        )
    return LiveSessionAuditCheck(
        name="session_status",
        status="PASS",
        detail=(
            f"Session status={status} is consistent with broker_open_qty={broker_open_quantity}."
        ),
    )


def _working_order_parity_check(
    *,
    working_orders: tuple[LiveOrderRow, ...],
    broker_open_quantity: int,
) -> LiveSessionAuditCheck:
    if working_orders and broker_open_quantity <= 0:
        return LiveSessionAuditCheck(
            name="working_orders",
            status="FAIL",
            detail="Persisted working orders remain even though the broker is flat.",
        )
    return LiveSessionAuditCheck(
        name="working_orders",
        status="PASS",
        detail=f"Found {len(working_orders)} non-final persisted order snapshots.",
    )


def _exit_confirmation_check(
    *,
    orders: list[LiveOrderRow],
    events: tuple[LiveSessionEventRow, ...],
) -> LiveSessionAuditCheck:
    has_exit_orders = any(order.action == "sell_to_close" for order in orders)
    confirmed_exit = any(event.event_type == "exit_order_confirmed" for event in events)
    if has_exit_orders and not confirmed_exit:
        return LiveSessionAuditCheck(
            name="exit_confirmation",
            status="FAIL",
            detail="Persisted exit orders exist but no EXIT confirmed session event was recorded.",
        )
    return LiveSessionAuditCheck(
        name="exit_confirmation",
        status="PASS",
        detail="Exit confirmation events are present when exit orders were submitted.",
    )


def _market_timestamp(value: str) -> str:
    return to_market_time(datetime.fromisoformat(value)).strftime("%Y-%m-%d %H:%M:%S")
