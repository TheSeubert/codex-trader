"""Reporting helpers for replay runs."""

from __future__ import annotations

from codex_trader.domain.models import ReplayResult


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
