from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from codex_trader.domain.models import ReplayResult
from codex_trader.reporting.replay_integration import (
    CandidateDiagnostics,
    DailyReplayInspection,
    LossReplayInspection,
    build_range_replay_inspection,
    default_output_dir,
    write_daily_replay_inspection,
    write_loss_replay_inspection,
    write_range_replay_inspection,
)
from codex_trader.services.portfolio_backtest import PortfolioRun


def test_build_range_replay_inspection_summarizes_runs_and_loss_dates() -> None:
    class FakeService:
        def run_range(self, underlyings, start_date, end_date):  # noqa: ANN001
            assert underlyings == ("SPY", "QQQ", "IWM")
            assert start_date == date(2026, 1, 2)
            assert end_date == date(2026, 2, 3)
            return [
                _portfolio_run(
                    session_date=date(2026, 1, 2),
                    underlying="SPY",
                    setup_name="early",
                    pnl=120.0,
                ),
                _portfolio_run(
                    session_date=date(2026, 1, 5),
                    underlying="QQQ",
                    setup_name="confirmed",
                    pnl=-50.0,
                ),
                _portfolio_run(
                    session_date=date(2026, 2, 3),
                    underlying="IWM",
                    setup_name="late",
                    pnl=70.0,
                ),
            ]

    inspection = build_range_replay_inspection(
        service=FakeService(),
        start_date=date(2026, 1, 2),
        end_date=date(2026, 2, 3),
        underlyings=("SPY", "QQQ", "IWM"),
    )

    assert inspection.summary == (
        "days=3, positive_days=2, negative_days=1, flat_days=0, realized_pnl=$140.00"
    )
    assert inspection.loss_dates == ("2026-01-05",)
    assert [report.label for report in inspection.monthly_reports] == ["2026-01", "2026-02"]
    assert inspection.monthly_reports[0].negative_days == 1


def test_replay_integration_writers_create_standard_artifacts(tmp_path: Path) -> None:
    selected_run = _portfolio_run(
        session_date=date(2026, 3, 19),
        underlying="QQQ",
        setup_name="early",
        pnl=-40.0,
    )
    selected_diagnostics = CandidateDiagnostics(
        symbol="QQQ",
        setup="early",
        bias="bearish",
        selected=True,
        selection_score=8.1,
        entry_time_et="2026-03-19T10:18:00-04:00",
        contract_symbol="QQQ260319P00586000",
        entry_price=1.29,
        quantity=12,
        stop_price=0.9,
        realized_pnl=-40.0,
        closing_reason="stop loss",
        closing_time_et="2026-03-19T10:22:00-04:00",
        level_price=586.0,
        level_strength=1.4,
        level_score=1.2,
        has_qualifying_level_context=False,
        mfe_pct=3.2,
        mae_pct=-18.1,
        hold_to_close_pnl=55.0,
        close_vs_entry_pct=3.6,
        reason="QQQ early bearish trend with volume_ratio=1.06",
    )
    profitable_alternative = CandidateDiagnostics(
        symbol="SPY",
        setup="confirmed",
        bias="bearish",
        selected=False,
        selection_score=7.9,
        entry_time_et="2026-03-19T10:30:00-04:00",
        contract_symbol="SPY260319P00650000",
        entry_price=1.11,
        quantity=10,
        stop_price=0.84,
        realized_pnl=80.0,
        closing_reason="target",
        closing_time_et="2026-03-19T10:55:00-04:00",
        level_price=650.0,
        level_strength=1.8,
        level_score=1.5,
        has_qualifying_level_context=True,
        mfe_pct=12.0,
        mae_pct=-4.0,
        hold_to_close_pnl=62.0,
        close_vs_entry_pct=5.2,
        reason="SPY confirmed bearish trend with volume_ratio=1.61",
    )
    daily = DailyReplayInspection(
        session_date="2026-03-19",
        selected_run_summary=(
            "2026-03-19 QQQ early: bias=bearish, contract=QQQ 586P 19MAR26, "
            "score=8.10, realized_pnl=$-40.00"
        ),
        selected_run=selected_run,
        selected_diagnostics=selected_diagnostics,
        best_same_day_candidate=selected_diagnostics,
        best_profitable_alternative=profitable_alternative,
        all_candidates=(selected_diagnostics, profitable_alternative),
    )
    losses = LossReplayInspection(
        start_date="2026-03-01",
        end_date="2026-03-31",
        loss_dates=("2026-03-19",),
        days=(daily,),
    )

    range_inspection = build_range_replay_inspection(
        service=type(
            "FakeService",
            (),
            {
                "run_range": lambda self, underlyings, start_date, end_date: [selected_run],
            },
        )(),
        start_date=date(2026, 3, 1),
        end_date=date(2026, 3, 31),
        underlyings=("SPY", "QQQ", "IWM"),
    )

    daily_paths = write_daily_replay_inspection(daily, output_dir=tmp_path / "daily")
    range_paths = write_range_replay_inspection(range_inspection, output_dir=tmp_path / "monthly")
    loss_paths = write_loss_replay_inspection(losses, output_dir=tmp_path / "losses")

    assert all(path.exists() for path in (*daily_paths, *range_paths, *loss_paths))
    assert "best_profitable_alternative=SPY confirmed pnl=$80.00" in (
        daily_paths[0].read_text(encoding="utf-8")
    )
    assert "2026-03-19" in range_paths[3].read_text(encoding="utf-8")
    assert "QQQ" in loss_paths[2].read_text(encoding="utf-8")
    assert default_output_dir(workflow="losses", label="2026-03") == Path(
        "tmp/replay_integration/losses/2026-03"
    )


def _portfolio_run(
    *,
    session_date: date,
    underlying: str,
    setup_name: str,
    pnl: float,
) -> PortfolioRun:
    return PortfolioRun(
        session_date=session_date,
        underlying=underlying,
        setup_name=setup_name,
        bias="bearish",
        contract_symbol=f"{underlying}260319P00586000",
        replay=ReplayResult(
            symbol=f"{underlying}260319P00586000",
            trades=1,
            wins=1 if pnl > 0 else 0,
            losses=1 if pnl <= 0 else 0,
            realized_pnl=pnl,
            average_pnl=pnl,
            max_win=max(pnl, 0.0),
            max_loss=min(pnl, 0.0),
        ),
        entry_time_utc=datetime(2026, 3, 19, 14, 18, tzinfo=UTC),
        entry_price=1.29,
        quantity=12,
        stop_price=0.9,
        position_cost=1548.0,
        reason=f"{underlying} {setup_name} bearish",
        selection_score=8.1,
    )
