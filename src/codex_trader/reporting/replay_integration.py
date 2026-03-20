"""Integration helpers for daily, monthly, and loss-focused replay testing."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from codex_trader.domain.models import Bias, OptionContract, OptionRight
from codex_trader.reporting.portfolio_report import (
    PortfolioDayReport,
    PortfolioPeriodReport,
    build_portfolio_day_reports,
    build_portfolio_period_reports,
    render_portfolio_day_report_table,
    render_portfolio_period_report_table,
)
from codex_trader.reporting.summary import (
    render_portfolio_range_summary,
    render_portfolio_run_summary,
)
from codex_trader.services.backtest import _bars_to_quotes, _determine_quantity
from codex_trader.services.portfolio_backtest import (
    SETUPS,
    PortfolioCandidate,
    PortfolioRun,
    StoredPortfolioBacktestService,
    _find_candidate,
    _score_candidate,
    _select_option_contract,
)
from codex_trader.services.replay import ReplayService
from codex_trader.storage.repository import TradingRepository
from codex_trader.utils.time import to_market_time


@dataclass(frozen=True)
class CandidateDiagnostics:
    """Per-candidate replay diagnostics for one session."""

    symbol: str
    setup: str
    bias: str
    selected: bool
    selection_score: float
    entry_time_et: str
    contract_symbol: str
    entry_price: float
    quantity: int
    stop_price: float
    realized_pnl: float
    closing_reason: str
    closing_time_et: str
    level_price: float | None
    level_strength: float
    level_score: float
    has_qualifying_level_context: bool
    mfe_pct: float
    mae_pct: float
    hold_to_close_pnl: float
    close_vs_entry_pct: float
    reason: str


@dataclass(frozen=True)
class DailyReplayInspection:
    """One standardized daily replay inspection result."""

    session_date: str
    selected_run_summary: str
    selected_run: PortfolioRun
    selected_diagnostics: CandidateDiagnostics
    best_same_day_candidate: CandidateDiagnostics
    best_profitable_alternative: CandidateDiagnostics | None
    all_candidates: tuple[CandidateDiagnostics, ...]


@dataclass(frozen=True)
class RangeReplayInspection:
    """One standardized replay range or monthly gate result."""

    start_date: str
    end_date: str
    summary: str
    daily_reports: tuple[PortfolioDayReport, ...]
    monthly_reports: tuple[PortfolioPeriodReport, ...]
    loss_dates: tuple[str, ...]
    runs: tuple[PortfolioRun, ...]


@dataclass(frozen=True)
class LossReplayInspection:
    """Loss-day diagnostics for one replay refinement pass."""

    start_date: str
    end_date: str
    loss_dates: tuple[str, ...]
    days: tuple[DailyReplayInspection, ...]


def build_daily_replay_inspection(
    *,
    repository: TradingRepository,
    service: StoredPortfolioBacktestService,
    replay_service: ReplayService,
    session_date: date,
    underlyings: tuple[str, ...],
) -> DailyReplayInspection:
    """Inspect one session with selected-run and candidate diagnostics."""
    selected_run = service.run_session(underlyings=underlyings, session_date=session_date)
    diagnostics = tuple(
        _build_candidate_diagnostics_for_day(
            repository=repository,
            service=service,
            replay_service=replay_service,
            session_date=session_date,
            underlyings=underlyings,
            selected_run=selected_run,
        )
    )
    selected = next(item for item in diagnostics if item.selected)
    best_profitable_alternative = next(
        (item for item in diagnostics if item.realized_pnl > 0 and not item.selected),
        None,
    )
    return DailyReplayInspection(
        session_date=session_date.isoformat(),
        selected_run_summary=render_portfolio_run_summary(selected_run),
        selected_run=selected_run,
        selected_diagnostics=selected,
        best_same_day_candidate=diagnostics[0],
        best_profitable_alternative=best_profitable_alternative,
        all_candidates=diagnostics,
    )


def build_range_replay_inspection(
    *,
    service: StoredPortfolioBacktestService,
    start_date: date,
    end_date: date,
    underlyings: tuple[str, ...],
) -> RangeReplayInspection:
    """Build a standardized replay gate over a date range."""
    runs = tuple(
        service.run_range(
            underlyings=underlyings,
            start_date=start_date,
            end_date=end_date,
        )
    )
    daily_reports = tuple(build_portfolio_day_reports(list(runs)))
    monthly_reports = tuple(build_portfolio_period_reports(list(daily_reports), period="month"))
    loss_dates = tuple(report.session_date for report in daily_reports if report.pnl_dollars < 0)
    return RangeReplayInspection(
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        summary=render_portfolio_range_summary(list(runs)),
        daily_reports=daily_reports,
        monthly_reports=monthly_reports,
        loss_dates=loss_dates,
        runs=runs,
    )


def build_loss_replay_inspection(
    *,
    repository: TradingRepository,
    service: StoredPortfolioBacktestService,
    replay_service: ReplayService,
    start_date: date,
    end_date: date,
    underlyings: tuple[str, ...],
) -> LossReplayInspection:
    """Build diagnostics for every negative replay day in a range."""
    range_inspection = build_range_replay_inspection(
        service=service,
        start_date=start_date,
        end_date=end_date,
        underlyings=underlyings,
    )
    days = tuple(
        build_daily_replay_inspection(
            repository=repository,
            service=service,
            replay_service=replay_service,
            session_date=date.fromisoformat(loss_date),
            underlyings=underlyings,
        )
        for loss_date in range_inspection.loss_dates
    )
    return LossReplayInspection(
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        loss_dates=range_inspection.loss_dates,
        days=days,
    )


def write_daily_replay_inspection(
    inspection: DailyReplayInspection,
    *,
    output_dir: Path,
) -> tuple[Path, ...]:
    """Write daily inspection artifacts to disk."""
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "summary.txt"
    selected_path = output_dir / "selected_run.json"
    candidates_json_path = output_dir / "candidates.json"
    candidates_tsv_path = output_dir / "candidates.tsv"

    summary_path.write_text(
        "\n".join(
            [
                inspection.selected_run_summary,
                f"best_same_day_candidate={inspection.best_same_day_candidate.symbol} "
                f"{inspection.best_same_day_candidate.setup} "
                f"pnl=${inspection.best_same_day_candidate.realized_pnl:.2f}",
                (
                    "best_profitable_alternative="
                    f"{inspection.best_profitable_alternative.symbol} "
                    f"{inspection.best_profitable_alternative.setup} "
                    f"pnl=${inspection.best_profitable_alternative.realized_pnl:.2f}"
                    if inspection.best_profitable_alternative is not None
                    else "best_profitable_alternative=none"
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    selected_path.write_text(
        json.dumps(_daily_inspection_payload(inspection), indent=2),
        encoding="utf-8",
    )
    candidates_json_path.write_text(
        json.dumps([asdict(item) for item in inspection.all_candidates], indent=2),
        encoding="utf-8",
    )
    _write_candidate_diagnostics_tsv(inspection.all_candidates, candidates_tsv_path)
    return (summary_path, selected_path, candidates_json_path, candidates_tsv_path)


def write_range_replay_inspection(
    inspection: RangeReplayInspection,
    *,
    output_dir: Path,
) -> tuple[Path, ...]:
    """Write replay range artifacts to disk."""
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "summary.txt"
    daily_md_path = output_dir / "daily_report.md"
    monthly_md_path = output_dir / "monthly_report.md"
    daily_csv_path = output_dir / "daily_report.csv"
    monthly_csv_path = output_dir / "monthly_report.csv"
    runs_json_path = output_dir / "runs.json"

    summary_path.write_text(
        "\n".join(
            [
                inspection.summary,
                f"loss_days={len(inspection.loss_dates)}",
                ",".join(inspection.loss_dates) if inspection.loss_dates else "none",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    daily_md_path.write_text(
        render_portfolio_day_report_table(list(inspection.daily_reports)) + "\n",
        encoding="utf-8",
    )
    monthly_md_path.write_text(
        render_portfolio_period_report_table(list(inspection.monthly_reports)) + "\n",
        encoding="utf-8",
    )
    _write_daily_reports_csv(inspection.daily_reports, daily_csv_path)
    _write_monthly_reports_csv(inspection.monthly_reports, monthly_csv_path)
    runs_json_path.write_text(
        json.dumps([_portfolio_run_payload(run) for run in inspection.runs], indent=2),
        encoding="utf-8",
    )
    return (
        summary_path,
        daily_md_path,
        monthly_md_path,
        daily_csv_path,
        monthly_csv_path,
        runs_json_path,
    )


def write_loss_replay_inspection(
    inspection: LossReplayInspection,
    *,
    output_dir: Path,
) -> tuple[Path, ...]:
    """Write loss-day artifacts to disk."""
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "summary.txt"
    json_path = output_dir / "loss_day_analysis.json"
    tsv_path = output_dir / "loss_day_details.tsv"

    summary_path.write_text(
        "\n".join(
            [
                f"loss_days={len(inspection.loss_dates)}",
                ",".join(inspection.loss_dates) if inspection.loss_dates else "none",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    json_path.write_text(
        json.dumps([_daily_inspection_payload(day) for day in inspection.days], indent=2),
        encoding="utf-8",
    )
    _write_loss_review_tsv(inspection.days, tsv_path)
    return (summary_path, json_path, tsv_path)


def default_output_dir(*, workflow: str, label: str) -> Path:
    """Return a consistent tmp artifact location."""
    return Path("tmp") / "replay_integration" / workflow / label


def _build_candidate_diagnostics_for_day(
    *,
    repository: TradingRepository,
    service: StoredPortfolioBacktestService,
    replay_service: ReplayService,
    session_date: date,
    underlyings: tuple[str, ...],
    selected_run: PortfolioRun,
) -> list[CandidateDiagnostics]:
    diagnostics: list[CandidateDiagnostics] = []
    for symbol in underlyings:
        stock_bars = repository.load_underlying_bars(symbol=symbol, session_date=session_date)
        if not stock_bars:
            continue
        historical_levels = service._load_historical_levels(  # noqa: SLF001
            symbol=symbol,
            session_date=session_date,
        )
        for setup in SETUPS:
            candidate = _find_candidate(
                symbol=symbol,
                candles=stock_bars,
                setup=setup,
                historical_levels=historical_levels,
                config=service._selector_config,  # noqa: SLF001
            )
            if candidate is None:
                continue
            contract_data = _select_option_contract(
                repository=repository,
                candidate=candidate,
                session_date=session_date,
            )
            if contract_data is None:
                continue
            contract_symbol, option_bars, entry_price = contract_data
            diagnostics.append(
                _candidate_diagnostics(
                    replay_service=replay_service,
                    candidate=candidate,
                    session_date=session_date,
                    contract_symbol=contract_symbol,
                    option_bars=option_bars,
                    entry_price=entry_price,
                    risk=service._risk,  # noqa: SLF001
                    selection_config=service._selector_config,  # noqa: SLF001
                    selected=_is_selected_run(
                        selected_run=selected_run,
                        candidate=candidate,
                        contract_symbol=contract_symbol,
                    ),
                )
            )
    return sorted(diagnostics, key=lambda item: item.selection_score, reverse=True)


def _candidate_diagnostics(
    *,
    replay_service: ReplayService,
    candidate: PortfolioCandidate,
    session_date: date,
    contract_symbol: str,
    option_bars: list,
    entry_price: float,
    risk,
    selection_config,
    selected: bool,
) -> CandidateDiagnostics:
    stop_price = round(entry_price * candidate.setup.stop_factor, 2)
    quantity = _determine_quantity(entry_price=entry_price, stop_price=stop_price, risk=risk)
    replay_execution = replay_service.run_position_replay_detailed(
        contract=_build_contract(candidate, contract_symbol, session_date),
        entry_price=entry_price,
        quantity=quantity,
        stop_price=stop_price,
        quotes=_bars_to_quotes(option_bars),
    )
    quotes = _bars_to_quotes(option_bars)
    bid_prices = [quote.bid_price for quote in quotes]
    hold_to_close_pnl = round((bid_prices[-1] - entry_price) * quantity * 100, 2)
    mfe_pct = round(((max(bid_prices) - entry_price) / entry_price) * 100, 2)
    mae_pct = round(((min(bid_prices) - entry_price) / entry_price) * 100, 2)
    close_vs_entry_pct = round(((bid_prices[-1] - entry_price) / entry_price) * 100, 2)
    return CandidateDiagnostics(
        symbol=candidate.symbol,
        setup=candidate.setup.name,
        bias=candidate.bias.value,
        selected=selected,
        selection_score=_score_candidate(
            candidate=candidate,
            option_entry_price=entry_price,
            config=selection_config,
        ),
        entry_time_et=_market_timestamp(candidate.candle.timestamp),
        contract_symbol=contract_symbol,
        entry_price=round(entry_price, 2),
        quantity=quantity,
        stop_price=stop_price,
        realized_pnl=replay_execution.result.realized_pnl,
        closing_reason=replay_execution.closing_reason,
        closing_time_et=_market_timestamp(replay_execution.closed_at),
        level_price=round(candidate.level_price, 2) if candidate.level_price is not None else None,
        level_strength=round(candidate.level_strength, 2),
        level_score=round(candidate.level_score, 2),
        has_qualifying_level_context=candidate.has_qualifying_level_context,
        mfe_pct=mfe_pct,
        mae_pct=mae_pct,
        hold_to_close_pnl=hold_to_close_pnl,
        close_vs_entry_pct=close_vs_entry_pct,
        reason=candidate.reason,
    )


def _build_contract(
    candidate: PortfolioCandidate,
    contract_symbol: str,
    session_date: date,
) -> OptionContract:
    return OptionContract(
        symbol=contract_symbol,
        underlying=candidate.symbol,
        expiration=session_date.isoformat(),
        strike=int(contract_symbol[-8:]) / 1000.0,
        right=OptionRight.CALL if candidate.bias is Bias.BULLISH else OptionRight.PUT,
    )


def _is_selected_run(
    *,
    selected_run: PortfolioRun,
    candidate: PortfolioCandidate,
    contract_symbol: str,
) -> bool:
    return (
        selected_run.underlying == candidate.symbol
        and selected_run.setup_name == candidate.setup.name
        and selected_run.bias == candidate.bias.value
        and selected_run.contract_symbol == contract_symbol
    )


def _market_timestamp(timestamp) -> str:  # noqa: ANN001
    return to_market_time(timestamp).isoformat()


def _portfolio_run_payload(run: PortfolioRun) -> dict[str, object]:
    return {
        "session_date": run.session_date.isoformat(),
        "underlying": run.underlying,
        "setup_name": run.setup_name,
        "bias": run.bias,
        "contract_symbol": run.contract_symbol,
        "entry_time_utc": run.entry_time_utc.isoformat(),
        "entry_price": run.entry_price,
        "quantity": run.quantity,
        "stop_price": run.stop_price,
        "position_cost": run.position_cost,
        "reason": run.reason,
        "selection_score": run.selection_score,
        "replay": asdict(run.replay),
    }


def _daily_inspection_payload(inspection: DailyReplayInspection) -> dict[str, object]:
    return {
        "session_date": inspection.session_date,
        "selected_run_summary": inspection.selected_run_summary,
        "selected_run": _portfolio_run_payload(inspection.selected_run),
        "selected_diagnostics": asdict(inspection.selected_diagnostics),
        "best_same_day_candidate": asdict(inspection.best_same_day_candidate),
        "best_profitable_alternative": (
            asdict(inspection.best_profitable_alternative)
            if inspection.best_profitable_alternative is not None
            else None
        ),
        "all_candidates": [asdict(item) for item in inspection.all_candidates],
    }


def _write_daily_reports_csv(reports: tuple[PortfolioDayReport, ...], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "session_date",
                "underlying",
                "setup_name",
                "bias",
                "contract_symbol",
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
                    report.contract_symbol,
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


def _write_monthly_reports_csv(reports: tuple[PortfolioPeriodReport, ...], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "label",
                "days",
                "positive_days",
                "negative_days",
                "flat_days",
                "pnl_dollars",
                "pnl_pct",
                "trades",
                "wins",
                "losses",
            ]
        )
        for report in reports:
            writer.writerow(
                [
                    report.label,
                    report.days,
                    report.positive_days,
                    report.negative_days,
                    report.flat_days,
                    report.pnl_dollars,
                    report.pnl_pct,
                    report.trades,
                    report.wins,
                    report.losses,
                ]
            )


def _write_candidate_diagnostics_tsv(
    diagnostics: tuple[CandidateDiagnostics, ...],
    path: Path,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(
            [
                "symbol",
                "setup",
                "bias",
                "selected",
                "selection_score",
                "entry_time_et",
                "contract_symbol",
                "entry_price",
                "quantity",
                "stop_price",
                "realized_pnl",
                "closing_reason",
                "closing_time_et",
                "level_price",
                "level_strength",
                "level_score",
                "has_qualifying_level_context",
                "mfe_pct",
                "mae_pct",
                "hold_to_close_pnl",
                "close_vs_entry_pct",
                "reason",
            ]
        )
        for item in diagnostics:
            writer.writerow(
                [
                    item.symbol,
                    item.setup,
                    item.bias,
                    item.selected,
                    item.selection_score,
                    item.entry_time_et,
                    item.contract_symbol,
                    item.entry_price,
                    item.quantity,
                    item.stop_price,
                    item.realized_pnl,
                    item.closing_reason,
                    item.closing_time_et,
                    item.level_price,
                    item.level_strength,
                    item.level_score,
                    item.has_qualifying_level_context,
                    item.mfe_pct,
                    item.mae_pct,
                    item.hold_to_close_pnl,
                    item.close_vs_entry_pct,
                    item.reason,
                ]
            )


def _write_loss_review_tsv(days: tuple[DailyReplayInspection, ...], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(
            [
                "session_date",
                "symbol",
                "setup",
                "bias",
                "selected",
                "selection_score",
                "realized_pnl",
                "mfe_pct",
                "mae_pct",
                "hold_to_close_pnl",
                "close_vs_entry_pct",
                "has_qualifying_level_context",
                "reason",
            ]
        )
        for day in days:
            for item in day.all_candidates:
                writer.writerow(
                    [
                        day.session_date,
                        item.symbol,
                        item.setup,
                        item.bias,
                        item.selected,
                        item.selection_score,
                        item.realized_pnl,
                        item.mfe_pct,
                        item.mae_pct,
                        item.hold_to_close_pnl,
                        item.close_vs_entry_pct,
                        item.has_qualifying_level_context,
                        item.reason,
                    ]
                )


__all__ = [
    "CandidateDiagnostics",
    "DailyReplayInspection",
    "LossReplayInspection",
    "RangeReplayInspection",
    "build_daily_replay_inspection",
    "build_loss_replay_inspection",
    "build_range_replay_inspection",
    "default_output_dir",
    "write_daily_replay_inspection",
    "write_loss_replay_inspection",
    "write_range_replay_inspection",
]
