"""Validation helpers for live-engine broker/DB parity checks."""

from __future__ import annotations

from dataclasses import dataclass

from codex_trader.storage.repository import (
    LiveFillRow,
    LiveOrderRow,
    LiveSessionEventRow,
    LiveTradeSessionRow,
)
from codex_trader.utils.options import format_option_symbol

FINAL_ORDER_STATUSES = {"filled", "canceled", "expired", "rejected"}
RESIDUAL_EVENT_TYPES = {"residual_position_open", "shutdown_close_residual_open"}


@dataclass(frozen=True)
class LiveExecutionValidationReport:
    """One broker/DB/event parity verdict for a live session."""

    session_id: str
    session_status: str
    contract_symbol: str | None
    broker_open_quantity: int
    db_open_quantity: int
    buy_fill_quantity: int
    sell_fill_quantity: int
    exit_confirmed: bool
    residual_event_present: bool
    shutdown_close_submitted: bool
    exit_repriced: bool
    ladder_exercised: bool
    latest_exit_order_id: str | None
    latest_exit_order_status: str | None
    broker_exit_order_status: str | None
    passed: bool
    failures: tuple[str, ...]


def build_live_execution_validation_report(
    *,
    session: LiveTradeSessionRow,
    orders: list[LiveOrderRow],
    fills: list[LiveFillRow],
    events: list[LiveSessionEventRow],
    broker_open_quantity: int,
    broker_exit_order_status: str | None = None,
    require_shutdown_ladder: bool = True,
) -> LiveExecutionValidationReport:
    """Compare broker position state with persisted fills, orders, and events."""
    buy_fill_quantity = sum(fill.quantity for fill in fills if fill.action == "buy_to_open")
    sell_fill_quantity = sum(fill.quantity for fill in fills if fill.action == "sell_to_close")
    db_open_quantity = max(buy_fill_quantity - sell_fill_quantity, 0)
    exit_confirmed = any(event.event_type == "exit_order_confirmed" for event in events)
    residual_event_present = any(event.event_type in RESIDUAL_EVENT_TYPES for event in events)
    shutdown_close_submitted = any(
        event.event_type == "shutdown_close_submitted" for event in events
    )
    exit_repriced = any(event.event_type == "exit_order_repriced" for event in events)
    shutdown_close_fill = any(fill.reason == "shutdown close" for fill in fills)
    ladder_exercised = shutdown_close_submitted and (
        exit_repriced
        or shutdown_close_fill
        or residual_event_present
        or session.status in {"position_still_open", "shutdown_close_unavailable"}
    )
    exit_orders = [order for order in orders if order.action == "sell_to_close"]
    latest_exit_order = exit_orders[-1] if exit_orders else None

    failures: list[str] = []
    if require_shutdown_ladder and not ladder_exercised:
        failures.append("shutdown-close ladder was not exercised in this session")
    if broker_open_quantity != db_open_quantity:
        failures.append(
            f"broker_open_qty={broker_open_quantity} does not match db_open_qty={db_open_quantity}"
        )
    if session.status == "completed" and broker_open_quantity > 0:
        failures.append("session marked completed while broker still reports an open position")
    if (
        session.status != "completed"
        and broker_open_quantity == 0
        and db_open_quantity == 0
        and buy_fill_quantity > 0
    ):
        failures.append("session is non-success even though broker and DB both show flat")
    if exit_orders and not exit_confirmed:
        failures.append("missing exit_order_confirmed event for at least one exit order")
    if (
        latest_exit_order is not None
        and broker_open_quantity == 0
        and latest_exit_order.status not in FINAL_ORDER_STATUSES
    ):
        failures.append(
            "latest persisted exit order is still non-final even though broker reports flat"
        )
    if broker_open_quantity > 0 and not residual_event_present:
        failures.append("broker still reports open quantity but no residual-open event was logged")
    if (
        latest_exit_order is not None
        and broker_exit_order_status is not None
        and latest_exit_order.status != broker_exit_order_status
    ):
        failures.append(
            "latest persisted exit order status does not match broker order status "
            f"({latest_exit_order.status} vs {broker_exit_order_status})"
        )

    return LiveExecutionValidationReport(
        session_id=session.session_id,
        session_status=session.status,
        contract_symbol=session.contract_symbol,
        broker_open_quantity=broker_open_quantity,
        db_open_quantity=db_open_quantity,
        buy_fill_quantity=buy_fill_quantity,
        sell_fill_quantity=sell_fill_quantity,
        exit_confirmed=exit_confirmed,
        residual_event_present=residual_event_present,
        shutdown_close_submitted=shutdown_close_submitted,
        exit_repriced=exit_repriced,
        ladder_exercised=ladder_exercised,
        latest_exit_order_id=(
            latest_exit_order.order_id if latest_exit_order is not None else None
        ),
        latest_exit_order_status=(
            latest_exit_order.status if latest_exit_order is not None else None
        ),
        broker_exit_order_status=broker_exit_order_status,
        passed=not failures,
        failures=tuple(failures),
    )


def render_live_execution_validation_summary(report: LiveExecutionValidationReport) -> str:
    """Render a one-line validation verdict."""
    contract = "-"
    if report.contract_symbol:
        contract = format_option_symbol(report.contract_symbol)
    outcome = "pass" if report.passed else "fail"
    latest_exit_status = report.latest_exit_order_status or "-"
    broker_exit_status = report.broker_exit_order_status or "-"
    return (
        f"live_validation outcome={outcome} session_id={report.session_id} "
        f"status={report.session_status} contract={contract} "
        f"broker_open_qty={report.broker_open_quantity} db_open_qty={report.db_open_quantity} "
        f"exit_confirmed={report.exit_confirmed} ladder_exercised={report.ladder_exercised} "
        f"latest_exit_status={latest_exit_status} broker_exit_status={broker_exit_status}"
    )


def render_live_execution_validation_details(report: LiveExecutionValidationReport) -> str:
    """Render failure reasons or a short success note."""
    if report.passed:
        return (
            "validation checks passed: broker quantity, persisted fills, order state, "
            "and session events are aligned"
        )
    return "\n".join(f"- {failure}" for failure in report.failures)
