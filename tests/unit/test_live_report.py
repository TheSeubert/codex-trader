from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from codex_trader.reporting.live_report import (
    build_live_session_audit,
    build_live_session_report,
    export_live_session_report_markdown,
    export_live_trade_steps_csv,
    render_live_order_table,
    render_live_session_audit_checks,
    render_live_session_audit_summary,
    render_live_session_event_table,
    render_live_session_summary,
    render_live_trade_report_table,
    render_live_trade_step_table,
)
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository


def test_build_live_session_report_reconstructs_trade_steps(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_id = "session-1"
    started_at = datetime(2026, 3, 19, 14, 20, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id=session_id,
        session_date=date(2026, 3, 19),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="QQQ",
        setup_name="early",
        bias="bearish",
        contract_symbol="QQQ260319P00589000",
        selection_score=7.75,
        status="completed",
        detail="session complete",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="entry-1",
        symbol="QQQ260319P00589000",
        action="buy_to_open",
        quantity=10,
        price=1.46,
        filled_at=started_at,
        event_type="fill",
        reason="QQQ early bearish trend with volume_ratio=1.22",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="exit-1",
        symbol="QQQ260319P00589000",
        action="sell_to_close",
        quantity=5,
        price=1.80,
        filled_at=started_at.replace(minute=25),
        event_type="fill",
        reason="first partial",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="exit-2",
        symbol="QQQ260319P00589000",
        action="sell_to_close",
        quantity=5,
        price=2.00,
        filled_at=started_at.replace(minute=28),
        event_type="fill",
        reason="runner exit",
    )
    repository.save_live_session_event(
        session_id=session_id,
        observed_at=started_at,
        level="INFO",
        event_type="trade_selected",
        message="Selected QQQ260319P00589000 x10 entry_limit=1.46 reason=test",
    )

    session = repository.load_live_trade_session(session_id)
    assert session is not None
    report = build_live_session_report(
        session=session,
        fills=repository.load_live_fills(session_id),
        events=repository.load_live_session_events(session_id),
    )

    assert report.realized_pnl == 440.0
    assert report.wins == 1
    assert len(report.trades) == 1
    assert report.trades[0].steps[0].event_label == "TRIM"
    assert report.trades[0].steps[0].realized_delta == 170.0
    assert report.trades[0].steps[1].event_label == "EXIT"
    assert report.trades[0].steps[1].realized_total == 440.0


def test_live_session_report_render_and_export(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_id = "session-2"
    started_at = datetime(2026, 3, 19, 14, 20, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id=session_id,
        session_date=date(2026, 3, 19),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="IWM",
        setup_name="confirmed",
        bias="bullish",
        contract_symbol="IWM260319C00245000",
        selection_score=8.01,
        status="completed",
        detail="session complete",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="entry-1",
        symbol="IWM260319C00245000",
        action="buy_to_open",
        quantity=20,
        price=0.40,
        filled_at=started_at,
        event_type="fill",
        reason="entry fill",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="exit-1",
        symbol="IWM260319C00245000",
        action="sell_to_close",
        quantity=20,
        price=0.55,
        filled_at=started_at.replace(minute=24),
        event_type="fill",
        reason="shutdown close",
    )

    session = repository.load_live_trade_session(session_id)
    assert session is not None
    report = build_live_session_report(
        session=session,
        fills=repository.load_live_fills(session_id),
        events=repository.load_live_session_events(session_id),
    )

    summary = render_live_session_summary(report)
    trades = render_live_trade_report_table(report)
    steps = render_live_trade_step_table(report)
    events = render_live_session_event_table(report)
    markdown_path = export_live_session_report_markdown(report, tmp_path / "live.md")
    csv_path = export_live_trade_steps_csv(report, tmp_path / "live.csv")

    assert "session_id=session-2" in summary
    assert "IWM 245C 19MAR26" in summary
    assert "| Trade | Symbol | Entry ET | Qty | Entry | Status | P&L $ | Reason |" in trades
    assert "IWM 245C 19MAR26" in trades
    assert "| 1 | EXIT |" in steps
    assert "| Time ET | Level | Event | Message |" in events
    assert "# Live Session Report session-2" in markdown_path.read_text(encoding="utf-8")
    assert (
        csv_path.read_text(encoding="utf-8")
        .splitlines()[0]
        .startswith("trade_number,event_label,time_et")
    )


def test_render_live_session_event_table_formats_occ_symbols_in_messages(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_id = "session-3"
    started_at = datetime(2026, 3, 19, 14, 20, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id=session_id,
        session_date=date(2026, 3, 19),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="QQQ",
        setup_name="early",
        bias="bearish",
        contract_symbol="QQQ260319P00589000",
        selection_score=7.75,
        status="completed",
        detail="session complete",
    )
    repository.save_live_session_event(
        session_id=session_id,
        observed_at=started_at,
        level="INFO",
        event_type="trade_selected",
        message="Selected QQQ260319P00589000 x10 entry_limit=1.46 reason=test",
    )

    session = repository.load_live_trade_session(session_id)
    assert session is not None
    report = build_live_session_report(
        session=session,
        fills=repository.load_live_fills(session_id),
        events=repository.load_live_session_events(session_id),
    )

    events = render_live_session_event_table(report)

    assert "QQQ 589P 19MAR26" in events


def test_build_live_session_audit_passes_when_broker_and_db_match(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_id = "session-audit-pass"
    started_at = datetime(2026, 3, 20, 14, 30, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id=session_id,
        session_date=date(2026, 3, 20),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="SPY",
        setup_name="confirmed",
        bias="bearish",
        contract_symbol="SPY260320P00650000",
        selection_score=8.5,
        status="completed",
        detail="shutdown close",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="entry-1",
        symbol="SPY260320P00650000",
        action="buy_to_open",
        quantity=5,
        price=1.03,
        filled_at=started_at,
        event_type="fill",
        reason="entry fill",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="exit-1",
        symbol="SPY260320P00650000",
        action="sell_to_close",
        quantity=5,
        price=1.20,
        filled_at=started_at.replace(minute=35),
        event_type="fill",
        reason="shutdown close",
    )
    repository.save_live_order(
        session_id=session_id,
        order_id="exit-1",
        symbol="SPY260320P00650000",
        action="sell_to_close",
        quantity=5,
        limit_price=1.20,
        status="filled",
        submitted_at=started_at.replace(minute=34),
        filled_at=started_at.replace(minute=35),
        filled_avg_price=1.20,
        reason="shutdown close",
    )
    repository.save_live_session_event(
        session_id=session_id,
        observed_at=started_at.replace(minute=34),
        level="INFO",
        event_type="exit_order_confirmed",
        message="EXIT confirmed order_id=exit-1 status=new reason=shutdown close",
    )

    session = repository.load_live_trade_session(session_id)
    assert session is not None
    report = build_live_session_report(
        session=session,
        fills=repository.load_live_fills(session_id),
        events=repository.load_live_session_events(session_id),
    )
    audit = build_live_session_audit(
        session=session,
        report=report,
        orders=repository.load_live_orders(session_id),
        broker_open_quantity=0,
        broker_avg_entry_price=None,
    )

    assert audit.passed is True
    assert "audit=PASS" in render_live_session_audit_summary(audit)
    assert "quantity_parity" in render_live_session_audit_checks(audit)
    order_table = render_live_order_table(
        list(audit.working_orders) or repository.load_live_orders(session_id)
    )
    assert "| exit-1 | sell_to_close | 5 | 1.20 | filled | shutdown close |" in order_table


def test_build_live_session_audit_fails_when_broker_still_open(tmp_path: Path) -> None:
    database_path = tmp_path / "trading.db"
    initialize_database(database_path)
    repository = TradingRepository(database_path)
    session_id = "session-audit-fail"
    started_at = datetime(2026, 3, 20, 14, 30, tzinfo=UTC)

    repository.save_live_trade_session(
        session_id=session_id,
        session_date=date(2026, 3, 20),
        started_at=started_at,
        finished_at=started_at,
        mode="paper-live",
        underlying="SPY",
        setup_name="confirmed",
        bias="bearish",
        contract_symbol="SPY260320P00650000",
        selection_score=8.5,
        status="completed",
        detail="manage timeout",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="entry-1",
        symbol="SPY260320P00650000",
        action="buy_to_open",
        quantity=9,
        price=1.03,
        filled_at=started_at,
        event_type="fill",
        reason="entry fill",
    )
    repository.save_live_fill(
        session_id=session_id,
        order_id="exit-1",
        symbol="SPY260320P00650000",
        action="sell_to_close",
        quantity=8,
        price=1.27,
        filled_at=started_at.replace(minute=32),
        event_type="fill",
        reason="first partial",
    )
    repository.save_live_order(
        session_id=session_id,
        order_id="exit-2",
        symbol="SPY260320P00650000",
        action="sell_to_close",
        quantity=9,
        limit_price=1.20,
        status="new",
        submitted_at=started_at.replace(minute=33),
        reason="shutdown close",
    )

    session = repository.load_live_trade_session(session_id)
    assert session is not None
    report = build_live_session_report(
        session=session,
        fills=repository.load_live_fills(session_id),
        events=repository.load_live_session_events(session_id),
    )
    audit = build_live_session_audit(
        session=session,
        report=report,
        orders=repository.load_live_orders(session_id),
        broker_open_quantity=1,
        broker_avg_entry_price=1.03,
    )

    assert audit.passed is False
    checks = render_live_session_audit_checks(audit)
    assert "Session is marked completed while the broker still reports open quantity." in checks
    assert "Persisted exit orders exist but no EXIT confirmed session event was recorded." in checks
