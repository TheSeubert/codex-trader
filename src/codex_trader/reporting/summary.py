"""Reporting helpers for replay runs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from codex_trader.domain.models import ReplayResult
from codex_trader.services.backtest import DailyBacktestResult
from codex_trader.utils.options import format_option_symbol, format_option_text

if TYPE_CHECKING:
    from codex_trader.services.live_trading import LiveTradingResult
    from codex_trader.services.portfolio_backtest import PortfolioRun
    from codex_trader.services.stream_smoke import StreamChannelStatus, StreamSmokeResult


def render_replay_summary(result: ReplayResult) -> str:
    """Render a short replay summary for CLI output."""
    win_rate = 0.0
    if result.trades:
        win_rate = (result.wins / result.trades) * 100
    return (
        f"{result.symbol} replay: trades={result.trades}, wins={result.wins}, "
        f"losses={result.losses}, win_rate={win_rate:.1f}%, "
        f"realized_pnl=${result.realized_pnl:.2f}, avg_pnl=${result.average_pnl:.2f}, "
        f"max_win=${result.max_win:.2f}, max_loss=${result.max_loss:.2f}"
    )


def render_daily_backtest_summary(result: DailyBacktestResult) -> str:
    """Render a concise multi-trade daily summary."""
    return (
        f"{result.session_date} {result.symbol}: trades={len(result.trades)}, "
        f"wins={result.wins}, losses={result.losses}, realized_pnl=${result.realized_pnl:.2f}"
    )


def render_range_backtest_summary(results: list[DailyBacktestResult]) -> str:
    """Render an aggregate summary for a date-range replay batch."""
    realized_pnl = round(sum(item.realized_pnl for item in results), 2)
    positive_days = sum(1 for item in results if item.realized_pnl > 0)
    negative_days = sum(1 for item in results if item.realized_pnl < 0)
    flat_days = sum(1 for item in results if item.realized_pnl == 0)
    unique_days = len({item.session_date for item in results})
    return (
        f"rows={len(results)}, unique_days={unique_days}, positive_rows={positive_days}, "
        f"negative_rows={negative_days}, flat_rows={flat_days}, "
        f"realized_pnl=${realized_pnl:.2f}"
    )


def render_portfolio_run_summary(result: PortfolioRun) -> str:
    """Render one selected multi-symbol day."""
    return (
        f"{result.session_date} {result.underlying} {result.setup_name}: "
        f"bias={result.bias}, contract={format_option_symbol(result.contract_symbol)}, "
        f"score={result.selection_score:.2f}, "
        f"realized_pnl=${result.replay.realized_pnl:.2f}"
    )


def render_portfolio_range_summary(results: list[PortfolioRun]) -> str:
    """Render an aggregate summary for selected daily portfolio trades."""
    realized_pnl = round(sum(item.replay.realized_pnl for item in results), 2)
    positive_days = sum(1 for item in results if item.replay.realized_pnl > 0)
    negative_days = sum(1 for item in results if item.replay.realized_pnl < 0)
    flat_days = sum(1 for item in results if item.replay.realized_pnl == 0)
    return (
        f"days={len(results)}, positive_days={positive_days}, negative_days={negative_days}, "
        f"flat_days={flat_days}, realized_pnl=${realized_pnl:.2f}"
    )


def render_stream_channel_status(result: StreamChannelStatus) -> str:
    """Render one websocket channel smoke-test status."""
    first_message = result.first_message_et or "none"
    subscribed = ",".join(result.subscribed_symbols) if result.subscribed_symbols else "-"
    outcome = "pass" if result.passed else "fail"
    detail = result.error or result.skipped_reason or "-"
    return (
        f"{result.name}: outcome={outcome}, required={result.required_message}, "
        f"started={result.started}, stopped_cleanly={result.stopped_cleanly}, "
        f"messages={result.messages_received}, first_message_et={first_message}, "
        f"subscribed={subscribed}, detail={detail}"
    )


def render_stream_smoke_summary(result: StreamSmokeResult) -> str:
    """Render a one-line smoke-test summary."""
    outcome = "pass" if result.passed else "fail"
    return (
        f"stream_smoke outcome={outcome}, duration_seconds="
        f"{round((result.finished_at - result.started_at).total_seconds(), 2):.2f}, "
        f"option_watchlist={','.join(result.option_watchlist) or '-'}"
    )


def render_live_trading_summary(result: LiveTradingResult) -> str:
    """Render a concise summary for one live trading run."""
    selection = "-"
    if result.selection is not None:
        selection = (
            f"{result.selection.candidate.symbol} {result.selection.candidate.setup.name} "
            f"{result.selection.candidate.bias.value} "
            f"{format_option_symbol(result.selection.contract.symbol)} "
            f"x{result.selection.quantity} "
            f"entry_limit={result.selection.entry_limit_price:.2f}"
        )
    return (
        f"live_run status={result.status}, realized_pnl=${result.realized_pnl:.2f}, "
        f"trades_completed={result.trades_completed}, previews_seen={result.previews_seen}, "
        f"entry_order_id={result.entry_order_id or '-'}, exit_orders={len(result.exit_order_ids)}, "
        f"selection={selection}, detail={format_option_text(result.detail)}"
    )
