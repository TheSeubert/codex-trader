from __future__ import annotations

from codex_trader.reporting.live_validation import build_live_execution_validation_report
from codex_trader.storage.repository import (
    LiveFillRow,
    LiveOrderRow,
    LiveSessionEventRow,
    LiveTradeSessionRow,
)


def test_build_live_execution_validation_report_passes_when_broker_and_db_align() -> None:
    session = LiveTradeSessionRow(
        session_id="session-1",
        session_date="2026-03-20",
        started_at_utc="2026-03-20T14:30:00+00:00",
        finished_at_utc="2026-03-20T14:35:00+00:00",
        mode="paper-live",
        underlying="SPY",
        setup_name="confirmed",
        bias="bearish",
        contract_symbol="SPY260320P00650000",
        selection_score=8.0,
        status="completed",
        detail="shutdown close",
    )
    orders = [
        LiveOrderRow(
            session_id="session-1",
            order_id="entry-1",
            symbol="SPY260320P00650000",
            action="buy_to_open",
            quantity=2,
            limit_price=1.03,
            status="filled",
            submitted_at_utc="2026-03-20T14:30:00+00:00",
            filled_at_utc="2026-03-20T14:30:05+00:00",
            filled_avg_price=1.03,
            reason="entry fill",
        ),
        LiveOrderRow(
            session_id="session-1",
            order_id="exit-2",
            symbol="SPY260320P00650000",
            action="sell_to_close",
            quantity=2,
            limit_price=1.20,
            status="filled",
            submitted_at_utc="2026-03-20T14:34:00+00:00",
            filled_at_utc="2026-03-20T14:34:02+00:00",
            filled_avg_price=1.19,
            reason="shutdown close",
        ),
    ]
    fills = [
        LiveFillRow(
            session_id="session-1",
            order_id="entry-1",
            symbol="SPY260320P00650000",
            action="buy_to_open",
            quantity=2,
            price=1.03,
            filled_at_utc="2026-03-20T14:30:05+00:00",
            event_type="fill",
            reason="entry fill",
        ),
        LiveFillRow(
            session_id="session-1",
            order_id="exit-2",
            symbol="SPY260320P00650000",
            action="sell_to_close",
            quantity=2,
            price=1.19,
            filled_at_utc="2026-03-20T14:34:02+00:00",
            event_type="fill",
            reason="shutdown close",
        ),
    ]
    events = [
        LiveSessionEventRow(
            session_id="session-1",
            observed_at_utc="2026-03-20T14:34:00+00:00",
            level="INFO",
            event_type="shutdown_close_submitted",
            message="EXIT submitted SPY 650P 20MAR26 qty=2 limit=1.20 reason=shutdown close",
        ),
        LiveSessionEventRow(
            session_id="session-1",
            observed_at_utc="2026-03-20T14:34:00+00:00",
            level="INFO",
            event_type="exit_order_confirmed",
            message="EXIT confirmed order_id=exit-2 status=new reason=shutdown close",
        ),
    ]

    report = build_live_execution_validation_report(
        session=session,
        orders=orders,
        fills=fills,
        events=events,
        broker_open_quantity=0,
        broker_exit_order_status="filled",
    )

    assert report.passed is True
    assert report.ladder_exercised is True
    assert report.latest_exit_order_status == "filled"
    assert report.failures == ()


def test_build_live_execution_validation_report_fails_when_broker_db_and_events_disagree() -> None:
    session = LiveTradeSessionRow(
        session_id="session-2",
        session_date="2026-03-20",
        started_at_utc="2026-03-20T14:30:00+00:00",
        finished_at_utc="2026-03-20T14:35:00+00:00",
        mode="paper-live",
        underlying="SPY",
        setup_name="confirmed",
        bias="bearish",
        contract_symbol="SPY260320P00650000",
        selection_score=8.0,
        status="completed",
        detail="manage timeout",
    )
    orders = [
        LiveOrderRow(
            session_id="session-2",
            order_id="exit-2",
            symbol="SPY260320P00650000",
            action="sell_to_close",
            quantity=2,
            limit_price=1.20,
            status="new",
            submitted_at_utc="2026-03-20T14:34:00+00:00",
            filled_at_utc=None,
            filled_avg_price=None,
            reason="shutdown close",
        ),
    ]
    fills = [
        LiveFillRow(
            session_id="session-2",
            order_id="entry-1",
            symbol="SPY260320P00650000",
            action="buy_to_open",
            quantity=2,
            price=1.03,
            filled_at_utc="2026-03-20T14:30:05+00:00",
            event_type="fill",
            reason="entry fill",
        ),
    ]
    events = [
        LiveSessionEventRow(
            session_id="session-2",
            observed_at_utc="2026-03-20T14:34:00+00:00",
            level="INFO",
            event_type="shutdown_close_submitted",
            message="EXIT submitted SPY 650P 20MAR26 qty=2 limit=1.20 reason=shutdown close",
        ),
    ]

    report = build_live_execution_validation_report(
        session=session,
        orders=orders,
        fills=fills,
        events=events,
        broker_open_quantity=1,
        broker_exit_order_status="new",
    )

    assert report.passed is False
    assert "broker_open_qty=1 does not match db_open_qty=2" in report.failures
    assert "session marked completed while broker still reports an open position" in report.failures
    assert "missing exit_order_confirmed event for at least one exit order" in report.failures
    assert (
        "broker still reports open quantity but no residual-open event was logged"
        in report.failures
    )


def test_build_live_execution_validation_report_only_flags_not_exercised_for_unfilled_entry() -> (
    None
):
    session = LiveTradeSessionRow(
        session_id="session-3",
        session_date="2026-03-20",
        started_at_utc="2026-03-20T14:30:00+00:00",
        finished_at_utc="2026-03-20T14:31:00+00:00",
        mode="paper-live",
        underlying="SPY",
        setup_name="early",
        bias="bearish",
        contract_symbol="SPY260320P00652000",
        selection_score=7.5,
        status="entry_unfilled",
        detail="Entry order timed out.",
    )

    report = build_live_execution_validation_report(
        session=session,
        orders=[],
        fills=[],
        events=[],
        broker_open_quantity=0,
        broker_exit_order_status=None,
    )

    assert report.passed is False
    assert report.failures == ("shutdown-close ladder was not exercised in this session",)
