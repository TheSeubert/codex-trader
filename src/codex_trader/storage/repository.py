"""Persistence helpers for plans and replay summaries."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from codex_trader.domain.models import (
    Candle,
    DailyTradePlan,
    OptionContract,
    OptionQuote,
    ReplayResult,
)
from codex_trader.storage.database import connect
from codex_trader.utils.time import session_bounds_utc


class TradingRepository:
    """Store and retrieve trading plans and replay summaries."""

    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def save_trade_plan(self, plan: DailyTradePlan) -> None:
        """Upsert a daily trade plan."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                """
                INSERT INTO trade_plans (symbol, market_date, context_notes, plan_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(symbol, market_date)
                DO UPDATE SET context_notes = excluded.context_notes, plan_json = excluded.plan_json
                """,
                (
                    plan.symbol,
                    plan.market_date,
                    plan.context_notes,
                    json.dumps(asdict(plan), default=str),
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def save_replay_result(self, run_label: str, result: ReplayResult) -> None:
        """Persist a replay summary row."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                """
                INSERT INTO replay_runs (
                    symbol, run_label, realized_pnl, trades, wins, losses, max_win, max_loss
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result.symbol,
                    run_label,
                    result.realized_pnl,
                    result.trades,
                    result.wins,
                    result.losses,
                    result.max_win,
                    result.max_loss,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def save_underlying_bars(
        self,
        symbol: str,
        timeframe: str,
        bars: list[dict[str, float | str]],
    ) -> None:
        """Upsert underlying bars fetched from Alpaca."""
        connection = connect(self._database_path)
        try:
            connection.executemany(
                """
                INSERT INTO underlying_bars (
                    symbol, timeframe, timestamp_utc, open, high, low, close, volume
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, timeframe, timestamp_utc)
                DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume
                """,
                [
                    (
                        symbol,
                        timeframe,
                        str(bar["timestamp_utc"]),
                        bar["open"],
                        bar["high"],
                        bar["low"],
                        bar["close"],
                        bar["volume"],
                    )
                    for bar in bars
                ],
            )
            connection.commit()
        finally:
            connection.close()

    def save_option_chain_snapshot(
        self,
        snapshot_time: datetime,
        contract: OptionContract,
        quote: OptionQuote | None,
        implied_volatility: float | None = None,
    ) -> None:
        """Upsert a single option chain snapshot row."""
        connection = connect(self._database_path)
        try:
            bid_price = quote.bid_price if quote else None
            ask_price = quote.ask_price if quote else None
            mid_price = quote.mid_price if quote else None
            connection.execute(
                """
                INSERT INTO option_chain_snapshots (
                    underlying,
                    symbol,
                    snapshot_time_utc,
                    expiration_date,
                    strike_price,
                    option_right,
                    bid_price,
                    ask_price,
                    mid_price,
                    delta,
                    implied_volatility,
                    open_interest,
                    volume
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, snapshot_time_utc)
                DO UPDATE SET
                    bid_price = excluded.bid_price,
                    ask_price = excluded.ask_price,
                    mid_price = excluded.mid_price,
                    delta = excluded.delta,
                    implied_volatility = excluded.implied_volatility,
                    open_interest = excluded.open_interest,
                    volume = excluded.volume
                """,
                (
                    contract.underlying,
                    contract.symbol,
                    snapshot_time.isoformat(),
                    contract.expiration,
                    contract.strike,
                    contract.right.value,
                    bid_price,
                    ask_price,
                    mid_price,
                    contract.delta,
                    implied_volatility,
                    contract.open_interest,
                    contract.volume,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def save_option_bars(
        self,
        contract: OptionContract,
        timeframe: str,
        bars: list[Candle],
    ) -> None:
        """Upsert historical option bars for one contract."""
        if not bars:
            return

        connection = connect(self._database_path)
        try:
            connection.executemany(
                """
                INSERT INTO option_bars (
                    underlying,
                    symbol,
                    expiration_date,
                    strike_price,
                    option_right,
                    timeframe,
                    timestamp_utc,
                    open,
                    high,
                    low,
                    close,
                    volume
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, timeframe, timestamp_utc)
                DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume
                """,
                [
                    (
                        contract.underlying,
                        contract.symbol,
                        contract.expiration,
                        contract.strike,
                        contract.right.value,
                        timeframe,
                        bar.timestamp.isoformat(),
                        bar.open,
                        bar.high,
                        bar.low,
                        bar.close,
                        bar.volume,
                    )
                    for bar in bars
                ],
            )
            connection.commit()
        finally:
            connection.close()

    def load_underlying_bars(
        self,
        symbol: str,
        session_date: date,
        timeframe: str = "1Min",
    ) -> list[Candle]:
        """Load one ET session of stored underlying bars."""
        session_start, session_end = session_bounds_utc(session_date)
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT symbol, timestamp_utc, open, high, low, close, volume
                FROM underlying_bars
                WHERE symbol = ?
                  AND timeframe = ?
                  AND timestamp_utc >= ?
                  AND timestamp_utc <= ?
                ORDER BY timestamp_utc
                """,
                (
                    symbol,
                    timeframe,
                    session_start.isoformat(),
                    session_end.isoformat(),
                ),
            ).fetchall()
        finally:
            connection.close()

        return [
            Candle(
                symbol=str(row["symbol"]),
                timestamp=datetime.fromisoformat(str(row["timestamp_utc"])),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"]),
            )
            for row in rows
        ]

    def load_option_bars(
        self,
        symbol: str,
        session_date: date,
        timeframe: str = "1Min",
    ) -> list[Candle]:
        """Load one ET session of stored option bars for one contract."""
        session_start, session_end = session_bounds_utc(session_date)
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT symbol, timestamp_utc, open, high, low, close, volume
                FROM option_bars
                WHERE symbol = ?
                  AND timeframe = ?
                  AND timestamp_utc >= ?
                  AND timestamp_utc <= ?
                ORDER BY timestamp_utc
                """,
                (
                    symbol,
                    timeframe,
                    session_start.isoformat(),
                    session_end.isoformat(),
                ),
            ).fetchall()
        finally:
            connection.close()

        return [
            Candle(
                symbol=str(row["symbol"]),
                timestamp=datetime.fromisoformat(str(row["timestamp_utc"])),
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"]),
            )
            for row in rows
        ]
