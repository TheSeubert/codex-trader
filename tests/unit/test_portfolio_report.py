from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from codex_trader.domain.models import ReplayResult
from codex_trader.reporting.portfolio_report import (
    build_portfolio_day_reports,
    build_portfolio_period_reports,
    export_portfolio_day_reports_csv,
    export_portfolio_report_markdown,
    render_portfolio_day_report_table,
)
from codex_trader.services.portfolio_backtest import PortfolioRun


def test_build_portfolio_day_reports_computes_daily_return_pct() -> None:
    reports = build_portfolio_day_reports(
        [
            PortfolioRun(
                session_date=date(2026, 3, 18),
                underlying="QQQ",
                setup_name="early",
                bias="bearish",
                contract_symbol="QQQ260318P00601000",
                replay=ReplayResult(
                    symbol="QQQ",
                    trades=3,
                    wins=2,
                    losses=1,
                    realized_pnl=482.0,
                    average_pnl=160.67,
                    max_win=250.0,
                    max_loss=-40.0,
                ),
                entry_time_utc=datetime(2026, 3, 18, 14, 18, tzinfo=UTC),
                entry_price=2.24,
                quantity=4,
                stop_price=1.57,
                position_cost=896.0,
                reason="test",
                selection_score=8.74,
            )
        ]
    )

    assert reports[0].session_date == "2026-03-18"
    assert reports[0].underlying == "QQQ"
    assert reports[0].pnl_dollars == 482.0
    assert reports[0].pnl_pct == 53.79
    assert reports[0].selection == "QQQ early bearish"
    assert "QQQ 601P 18MAR26 x4 @ 2.24" in reports[0].detail


def test_render_portfolio_day_report_table_outputs_markdown_rows() -> None:
    table = render_portfolio_day_report_table(
        build_portfolio_day_reports(
            [
                PortfolioRun(
                    session_date=date(2026, 1, 2),
                    underlying="QQQ",
                    setup_name="early",
                    bias="bearish",
                    contract_symbol="QQQ260102P00607000",
                    replay=ReplayResult(
                        symbol="QQQ",
                        trades=2,
                        wins=1,
                        losses=1,
                        realized_pnl=729.0,
                        average_pnl=364.5,
                        max_win=800.0,
                        max_loss=-71.0,
                    ),
                    entry_time_utc=datetime(2026, 1, 2, 15, 18, tzinfo=UTC),
                    entry_price=2.11,
                    quantity=4,
                    stop_price=1.48,
                    position_cost=844.0,
                    reason="test",
                    selection_score=9.0,
                )
            ]
        )
    )

    assert "| Date | P&L $ | P&L % | Trades | Wins | Losses | Selection | Trade Detail |" in table
    assert "| 2026-01-02 | 729.00 | 86.37% | 2 | 1 | 1 | QQQ early bearish |" in table


def test_build_portfolio_period_reports_groups_by_month() -> None:
    reports = [
        *build_portfolio_day_reports(
            [
                PortfolioRun(
                    session_date=date(2026, 1, 2),
                    underlying="QQQ",
                    setup_name="early",
                    bias="bearish",
                    contract_symbol="QQQ260102P00607000",
                    replay=ReplayResult(
                        symbol="QQQ",
                        trades=2,
                        wins=1,
                        losses=1,
                        realized_pnl=729.0,
                        average_pnl=364.5,
                        max_win=800.0,
                        max_loss=-71.0,
                    ),
                    entry_time_utc=datetime(2026, 1, 2, 15, 18, tzinfo=UTC),
                    entry_price=2.11,
                    quantity=4,
                    stop_price=1.48,
                    position_cost=844.0,
                    reason="test",
                    selection_score=9.0,
                ),
                PortfolioRun(
                    session_date=date(2026, 1, 5),
                    underlying="IWM",
                    setup_name="confirmed",
                    bias="bullish",
                    contract_symbol="IWM260105C00252000",
                    replay=ReplayResult(
                        symbol="IWM",
                        trades=2,
                        wins=1,
                        losses=1,
                        realized_pnl=133.0,
                        average_pnl=66.5,
                        max_win=200.0,
                        max_loss=-67.0,
                    ),
                    entry_time_utc=datetime(2026, 1, 5, 15, 30, tzinfo=UTC),
                    entry_price=0.46,
                    quantity=38,
                    stop_price=0.34,
                    position_cost=1748.0,
                    reason="test",
                    selection_score=8.0,
                ),
            ]
        ),
    ]

    monthly = build_portfolio_period_reports(reports, period="month")

    assert len(monthly) == 1
    assert monthly[0].label == "2026-01"
    assert monthly[0].pnl_dollars == 862.0
    assert monthly[0].days == 2


def test_export_portfolio_report_artifacts(tmp_path: Path) -> None:
    reports = build_portfolio_day_reports(
        [
            PortfolioRun(
                session_date=date(2026, 3, 18),
                underlying="QQQ",
                setup_name="early",
                bias="bearish",
                contract_symbol="QQQ260318P00601000",
                replay=ReplayResult(
                    symbol="QQQ",
                    trades=3,
                    wins=2,
                    losses=1,
                    realized_pnl=482.0,
                    average_pnl=160.67,
                    max_win=250.0,
                    max_loss=-40.0,
                ),
                entry_time_utc=datetime(2026, 3, 18, 14, 18, tzinfo=UTC),
                entry_price=2.24,
                quantity=4,
                stop_price=1.57,
                position_cost=896.0,
                reason="test",
                selection_score=8.74,
            )
        ]
    )
    weekly = build_portfolio_period_reports(reports, period="week")
    monthly = build_portfolio_period_reports(reports, period="month")

    csv_path = export_portfolio_day_reports_csv(reports, tmp_path / "daily.csv")
    markdown_path = export_portfolio_report_markdown(
        reports,
        weekly=weekly,
        monthly=monthly,
        path=tmp_path / "report.md",
        title="Portfolio Report",
    )

    assert (
        csv_path.read_text(encoding="utf-8").splitlines()[0].startswith("session_date,underlying")
    )
    csv_lines = csv_path.read_text(encoding="utf-8").splitlines()
    assert "contract" in csv_lines[0]
    assert "QQQ 601P 18MAR26" in csv_lines[1]
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "# Portfolio Report" in markdown
    assert "## Weekly" in markdown
    assert "## Monthly" in markdown
