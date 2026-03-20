from __future__ import annotations

import argparse
from datetime import date

from codex_trader.cli.main import _selector_config
from codex_trader.config.settings import load_config
from codex_trader.reporting.replay_integration import (
    build_daily_replay_inspection,
    build_loss_replay_inspection,
    build_range_replay_inspection,
    default_output_dir,
    write_daily_replay_inspection,
    write_loss_replay_inspection,
    write_range_replay_inspection,
)
from codex_trader.services.portfolio_backtest import (
    StoredPortfolioBacktestService,
    _is_missing_session_error,
)
from codex_trader.services.replay import ReplayService
from codex_trader.storage.database import initialize_database
from codex_trader.storage.repository import TradingRepository


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Standardized integration replay workflows for daily, monthly, and loss-day testing."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    daily = subparsers.add_parser(
        "daily",
        help="Inspect one replay day with full candidate diagnostics.",
    )
    daily.add_argument("--session-date", required=True)
    daily.add_argument("--underlyings", default="SPY,QQQ,IWM")
    daily.add_argument("--output-dir")

    monthly = subparsers.add_parser(
        "monthly",
        help=(
            "Run the standardized replay gate over a date window and emit daily/monthly artifacts."
        ),
    )
    monthly.add_argument("--start-date", required=True)
    monthly.add_argument("--end-date", required=True)
    monthly.add_argument("--underlyings", default="SPY,QQQ,IWM")
    monthly.add_argument("--output-dir")

    losses = subparsers.add_parser(
        "losses",
        help="Inspect every negative replay day in a date window.",
    )
    losses.add_argument("--start-date", required=True)
    losses.add_argument("--end-date", required=True)
    losses.add_argument("--underlyings", default="SPY,QQQ,IWM")
    losses.add_argument("--output-dir")

    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config()
    initialize_database(config.storage.database_path)
    repository = TradingRepository(config.storage.database_path)
    portfolio_service = StoredPortfolioBacktestService(
        repository=repository,
        risk=config.risk,
        selector_config=_selector_config(config),
    )
    replay_service = ReplayService(config.risk)
    underlyings = tuple(
        item.strip().upper() for item in args.underlyings.split(",") if item.strip()
    )

    if args.command == "daily":
        session_date = date.fromisoformat(args.session_date)
        output_dir = (
            default_output_dir(workflow="daily", label=session_date.isoformat())
            if args.output_dir is None
            else _path_from_arg(args.output_dir)
        )
        try:
            inspection = build_daily_replay_inspection(
                repository=repository,
                service=portfolio_service,
                replay_service=replay_service,
                session_date=session_date,
                underlyings=underlyings,
            )
        except ValueError as exc:
            if _is_missing_session_error(exc):
                print(f"no_stored_replay_candidates session_date={session_date}")
                return
            raise
        paths = write_daily_replay_inspection(inspection, output_dir=output_dir)
        print(inspection.selected_run_summary)
        for path in paths:
            print(path)
        return

    if args.command == "monthly":
        start_date = date.fromisoformat(args.start_date)
        end_date = date.fromisoformat(args.end_date)
        output_dir = (
            default_output_dir(workflow="monthly", label=f"{start_date}_{end_date}")
            if args.output_dir is None
            else _path_from_arg(args.output_dir)
        )
        inspection = build_range_replay_inspection(
            service=portfolio_service,
            start_date=start_date,
            end_date=end_date,
            underlyings=underlyings,
        )
        paths = write_range_replay_inspection(inspection, output_dir=output_dir)
        print(inspection.summary)
        print(f"loss_days={len(inspection.loss_dates)}")
        for path in paths:
            print(path)
        return

    start_date = date.fromisoformat(args.start_date)
    end_date = date.fromisoformat(args.end_date)
    output_dir = (
        default_output_dir(workflow="losses", label=f"{start_date}_{end_date}")
        if args.output_dir is None
        else _path_from_arg(args.output_dir)
    )
    inspection = build_loss_replay_inspection(
        repository=repository,
        service=portfolio_service,
        replay_service=replay_service,
        start_date=start_date,
        end_date=end_date,
        underlyings=underlyings,
    )
    paths = write_loss_replay_inspection(inspection, output_dir=output_dir)
    print(f"loss_days={len(inspection.loss_dates)}")
    print(",".join(inspection.loss_dates) if inspection.loss_dates else "none")
    for path in paths:
        print(path)


def _path_from_arg(raw_path: str):
    from pathlib import Path

    return Path(raw_path)


if __name__ == "__main__":
    main()
