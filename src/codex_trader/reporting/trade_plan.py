"""Rendering helpers for persisted daily trade plans."""

from __future__ import annotations

from pathlib import Path

from codex_trader.domain.models import Bias, DailyTradePlan
from codex_trader.storage.repository import HistoricalLevelSnapshot
from codex_trader.utils.time import to_market_time


def render_trade_plan_summary(plan: DailyTradePlan) -> str:
    """Render a short one-line summary."""
    return (
        f"{plan.symbol} plan date={plan.market_date} "
        f"estimated_open={plan.estimated_open_price:.2f} "
        f"in_play_levels={len(plan.levels_in_play)}"
    )


def render_trade_plan_scenarios(plan: DailyTradePlan) -> str:
    """Render the bullish, neutral, and bearish scenarios."""
    headers = ("Bias", "Entry", "Stop", "Targets", "Notes")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| --- | ---: | ---: | --- | --- |",
    ]
    for bias in (Bias.BULLISH, Bias.NEUTRAL, Bias.BEARISH):
        scenario = plan.scenarios[bias]
        lines.append(
            "| "
            + " | ".join(
                (
                    bias.value,
                    f"{scenario.entry_level:.2f}",
                    f"{scenario.stop_level:.2f}",
                    ", ".join(f"{value:.2f}" for value in scenario.exit_levels),
                    scenario.notes,
                )
            )
            + " |"
        )
    return "\n".join(lines)


def render_trade_plan_levels(plan: DailyTradePlan) -> str:
    """Render the in-play historical levels for the session."""
    headers = ("Level", "Zone", "Kind", "Touches", "Strength", "Significance", "Seen")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| ---: | --- | --- | ---: | ---: | --- | --- |",
    ]
    for level in plan.levels_in_play:
        seen = (
            f"{to_market_time(_parse(level.first_seen_utc)).strftime('%d%b%y').upper()} -> "
            f"{to_market_time(_parse(level.last_seen_utc)).strftime('%d%b%y').upper()}"
        )
        lines.append(
            "| "
            + " | ".join(
                (
                    f"{level.price:.2f}",
                    f"{level.lower_bound:.2f}-{level.upper_bound:.2f}",
                    level.kind,
                    str(level.touch_count),
                    f"{level.strength:.2f}",
                    level.significance,
                    seen,
                )
            )
            + " |"
        )
    return "\n".join(lines)


def render_historical_level_snapshot_summary(snapshot: HistoricalLevelSnapshot) -> str:
    """Render a short summary for one stored historical-level snapshot."""
    parts = [
        f"{snapshot.symbol} historical_levels as_of_date={snapshot.as_of_date}",
        f"count={len(snapshot.levels)}",
    ]
    if snapshot.lookback_days is not None:
        parts.append(f"lookback_days={snapshot.lookback_days}")
    if snapshot.level_config is not None:
        parts.append(f"near_price_band_pct={snapshot.level_config.near_price_band_pct:.3f}")
        parts.append(f"max_levels={snapshot.level_config.max_levels}")
    return " ".join(parts)


def render_historical_level_snapshot_table(snapshot: HistoricalLevelSnapshot) -> str:
    """Render one stored historical-level snapshot as a markdown table."""
    headers = (
        "Level",
        "Zone",
        "Kind",
        "Touches",
        "Highs",
        "Lows",
        "Strength",
        "Seen",
    )
    lines = [
        "| " + " | ".join(headers) + " |",
        "| ---: | --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for level in snapshot.levels:
        seen = (
            f"{to_market_time(level.first_seen).strftime('%d%b%y').upper()} -> "
            f"{to_market_time(level.last_seen).strftime('%d%b%y').upper()}"
        )
        lines.append(
            "| "
            + " | ".join(
                (
                    f"{level.price:.2f}",
                    f"{level.lower_bound:.2f}-{level.upper_bound:.2f}",
                    level.kind.value,
                    str(level.touch_count),
                    str(level.swing_high_touches),
                    str(level.swing_low_touches),
                    f"{level.strength:.2f}",
                    seen,
                )
            )
            + " |"
        )
    return "\n".join(lines)


def export_trade_plan_markdown(plan: DailyTradePlan, path: Path) -> Path:
    """Write a markdown artifact for a persisted daily plan."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                f"# {plan.symbol} Trade Plan {plan.market_date}",
                "",
                render_trade_plan_summary(plan),
                "",
                plan.context_notes,
                "",
                "## Scenarios",
                render_trade_plan_scenarios(plan),
                "",
                "## In-Play Levels",
                render_trade_plan_levels(plan),
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _parse(value: str):  # noqa: ANN202
    from datetime import datetime

    return datetime.fromisoformat(value)
