"""Daily report builders and renderers for portfolio selector runs."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from codex_trader.utils.options import format_option_symbol
from codex_trader.utils.time import to_market_time

if TYPE_CHECKING:
    from codex_trader.services.portfolio_backtest import PortfolioRun


@dataclass(frozen=True)
class PortfolioDayReport:
    """One daily report row for the selected portfolio trade."""

    session_date: str
    underlying: str
    setup_name: str
    bias: str
    contract_symbol: str
    entry_time_utc: str
    entry_price: float
    quantity: int
    position_cost: float
    pnl_dollars: float
    pnl_pct: float
    trades: int
    wins: int
    losses: int
    selection: str
    detail: str


def build_portfolio_day_reports(results: list[PortfolioRun]) -> list[PortfolioDayReport]:
    """Build sorted daily report rows from portfolio replay runs."""
    reports: list[PortfolioDayReport] = []
    for result in sorted(results, key=lambda item: item.session_date):
        pnl_pct = 0.0
        if result.position_cost > 0:
            pnl_pct = round((result.replay.realized_pnl / result.position_cost) * 100, 2)
        reports.append(
            PortfolioDayReport(
                session_date=result.session_date.isoformat(),
                underlying=result.underlying,
                setup_name=result.setup_name,
                bias=result.bias,
                contract_symbol=result.contract_symbol,
                entry_time_utc=result.entry_time_utc.isoformat(),
                entry_price=result.entry_price,
                quantity=result.quantity,
                position_cost=result.position_cost,
                pnl_dollars=round(result.replay.realized_pnl, 2),
                pnl_pct=pnl_pct,
                trades=result.replay.trades,
                wins=result.replay.wins,
                losses=result.replay.losses,
                selection=f"{result.underlying} {result.setup_name} {result.bias}",
                detail=(
                    f"{format_option_symbol(result.contract_symbol)} x{result.quantity} @ "
                    f"{result.entry_price:.2f} "
                    f"entry_et={to_market_time(result.entry_time_utc).strftime('%H:%M')}"
                ),
            )
        )
    return reports


@dataclass(frozen=True)
class PortfolioPeriodReport:
    """Aggregate report row for a week or month."""

    label: str
    days: int
    positive_days: int
    negative_days: int
    flat_days: int
    pnl_dollars: float
    pnl_pct: float
    trades: int
    wins: int
    losses: int


def build_portfolio_period_reports(
    reports: list[PortfolioDayReport],
    *,
    period: str,
) -> list[PortfolioPeriodReport]:
    """Aggregate daily report rows into weekly or monthly rollups."""
    grouped: dict[str, list[PortfolioDayReport]] = {}
    for report in reports:
        session_day = date.fromisoformat(report.session_date)
        if period == "week":
            iso_year, iso_week, _ = session_day.isocalendar()
            label = f"{iso_year}-W{iso_week:02d}"
        elif period == "month":
            label = session_day.strftime("%Y-%m")
        else:
            raise ValueError("period must be 'week' or 'month'")
        grouped.setdefault(label, []).append(report)

    results: list[PortfolioPeriodReport] = []
    for label in sorted(grouped):
        rows = grouped[label]
        position_cost = round(sum(item.position_cost for item in rows), 2)
        pnl_dollars = round(sum(item.pnl_dollars for item in rows), 2)
        pnl_pct = 0.0
        if position_cost > 0:
            pnl_pct = round((pnl_dollars / position_cost) * 100, 2)
        results.append(
            PortfolioPeriodReport(
                label=label,
                days=len(rows),
                positive_days=sum(1 for item in rows if item.pnl_dollars > 0),
                negative_days=sum(1 for item in rows if item.pnl_dollars < 0),
                flat_days=sum(1 for item in rows if item.pnl_dollars == 0),
                pnl_dollars=pnl_dollars,
                pnl_pct=pnl_pct,
                trades=sum(item.trades for item in rows),
                wins=sum(item.wins for item in rows),
                losses=sum(item.losses for item in rows),
            )
        )
    return results


def render_portfolio_day_report_table(reports: list[PortfolioDayReport]) -> str:
    """Render a markdown table for daily portfolio reports."""
    headers = (
        "Date",
        "P&L $",
        "P&L %",
        "Trades",
        "Wins",
        "Losses",
        "Selection",
        "Trade Detail",
    )
    lines = [
        "| " + " | ".join(headers) + " |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for report in reports:
        lines.append(
            "| "
            + " | ".join(
                (
                    report.session_date,
                    f"{report.pnl_dollars:.2f}",
                    f"{report.pnl_pct:.2f}%",
                    str(report.trades),
                    str(report.wins),
                    str(report.losses),
                    report.selection,
                    report.detail,
                )
            )
            + " |"
        )
    return "\n".join(lines)


def render_portfolio_period_report_table(reports: list[PortfolioPeriodReport]) -> str:
    """Render a markdown table for weekly or monthly rollups."""
    headers = (
        "Period",
        "Days",
        "Pos",
        "Neg",
        "Flat",
        "P&L $",
        "P&L %",
        "Trades",
        "Wins",
        "Losses",
    )
    lines = [
        "| " + " | ".join(headers) + " |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for report in reports:
        lines.append(
            "| "
            + " | ".join(
                (
                    report.label,
                    str(report.days),
                    str(report.positive_days),
                    str(report.negative_days),
                    str(report.flat_days),
                    f"{report.pnl_dollars:.2f}",
                    f"{report.pnl_pct:.2f}%",
                    str(report.trades),
                    str(report.wins),
                    str(report.losses),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def export_portfolio_day_reports_csv(reports: list[PortfolioDayReport], path: Path) -> Path:
    """Write daily report rows to CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "session_date",
                "underlying",
                "setup_name",
                "bias",
                "contract",
                "entry_time_utc",
                "entry_price",
                "quantity",
                "position_cost",
                "pnl_dollars",
                "pnl_pct",
                "trades",
                "wins",
                "losses",
                "selection",
                "detail",
            ]
        )
        for report in reports:
            writer.writerow(
                [
                    report.session_date,
                    report.underlying,
                    report.setup_name,
                    report.bias,
                    format_option_symbol(report.contract_symbol),
                    report.entry_time_utc,
                    report.entry_price,
                    report.quantity,
                    report.position_cost,
                    report.pnl_dollars,
                    report.pnl_pct,
                    report.trades,
                    report.wins,
                    report.losses,
                    report.selection,
                    report.detail,
                ]
            )
    return path


def export_portfolio_report_markdown(
    reports: list[PortfolioDayReport],
    *,
    weekly: list[PortfolioPeriodReport],
    monthly: list[PortfolioPeriodReport],
    path: Path,
    title: str,
) -> Path:
    """Write markdown artifact with daily rows and weekly/monthly rollups."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sections = [
        f"# {title}",
        "",
        "## Daily",
        render_portfolio_day_report_table(reports),
        "",
        "## Weekly",
        render_portfolio_period_report_table(weekly),
        "",
        "## Monthly",
        render_portfolio_period_report_table(monthly),
        "",
    ]
    path.write_text("\n".join(sections), encoding="utf-8")
    return path
