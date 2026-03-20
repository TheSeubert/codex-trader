"""Persistence helpers for plans and replay summaries."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from codex_trader.domain.models import (
    Bias,
    Candle,
    DailyTradePlan,
    OptionContract,
    OptionQuote,
    PlannedLevel,
    ReplayResult,
    ScenarioPlan,
)
from codex_trader.reporting.portfolio_report import PortfolioDayReport
from codex_trader.storage.database import connect
from codex_trader.strategies.levels import DetectedLevel, LevelDetectionConfig, LevelKind
from codex_trader.utils.time import session_bounds_utc


@dataclass(frozen=True)
class LiveTradeSessionRow:
    session_id: str
    session_date: str
    started_at_utc: str
    finished_at_utc: str | None
    mode: str
    underlying: str | None
    setup_name: str | None
    bias: str | None
    contract_symbol: str | None
    selection_score: float | None
    status: str
    detail: str


@dataclass(frozen=True)
class LiveOrderRow:
    session_id: str
    order_id: str
    symbol: str
    action: str
    quantity: int
    limit_price: float | None
    status: str
    submitted_at_utc: str
    filled_at_utc: str | None
    filled_avg_price: float | None
    reason: str
    replaced_at_utc: str | None = None
    replaced_by_order_id: str | None = None
    replaces_order_id: str | None = None


@dataclass(frozen=True)
class LiveFillRow:
    session_id: str
    order_id: str
    symbol: str
    action: str
    quantity: int
    price: float
    filled_at_utc: str
    event_type: str
    reason: str


@dataclass(frozen=True)
class LiveSessionEventRow:
    session_id: str
    observed_at_utc: str
    level: str
    event_type: str
    message: str


@dataclass(frozen=True)
class HistoricalLevelSnapshot:
    symbol: str
    as_of_date: str
    lookback_days: int | None
    level_config: LevelDetectionConfig | None
    levels: tuple[DetectedLevel, ...]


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
                INSERT INTO trade_plans (
                    symbol, market_date, estimated_open_price, context_notes, plan_json
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(symbol, market_date)
                DO UPDATE SET
                    estimated_open_price = excluded.estimated_open_price,
                    context_notes = excluded.context_notes,
                    plan_json = excluded.plan_json
                """,
                (
                    plan.symbol,
                    plan.market_date,
                    plan.estimated_open_price,
                    plan.context_notes,
                    json.dumps(asdict(plan), default=str),
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def load_trade_plan(self, *, symbol: str, market_date: date) -> DailyTradePlan | None:
        """Load one persisted daily trade plan."""
        connection = connect(self._database_path)
        try:
            row = connection.execute(
                """
                SELECT plan_json
                FROM trade_plans
                WHERE symbol = ? AND market_date = ?
                """,
                (symbol, market_date.isoformat()),
            ).fetchone()
        finally:
            connection.close()

        if row is None:
            return None

        payload = json.loads(str(row["plan_json"]))
        return DailyTradePlan(
            symbol=str(payload["symbol"]),
            market_date=str(payload["market_date"]),
            estimated_open_price=float(payload["estimated_open_price"]),
            scenarios={
                Bias(key): _to_scenario_plan(value)
                for key, value in dict(payload["scenarios"]).items()
            },
            levels_in_play=tuple(
                PlannedLevel(
                    price=float(level["price"]),
                    lower_bound=float(level["lower_bound"]),
                    upper_bound=float(level["upper_bound"]),
                    touch_count=int(level["touch_count"]),
                    kind=str(level["kind"]),
                    strength=float(level["strength"]),
                    first_seen_utc=str(level["first_seen_utc"]),
                    last_seen_utc=str(level["last_seen_utc"]),
                    significance=str(level["significance"]),
                )
                for level in payload.get("levels_in_play", [])
            ),
            context_notes=str(payload["context_notes"]),
        )

    def save_historical_levels(
        self,
        *,
        symbol: str,
        as_of_date: date,
        levels: list[DetectedLevel],
        lookback_days: int | None = None,
        level_config: LevelDetectionConfig | None = None,
    ) -> None:
        """Replace one symbol's historical level snapshot for a given date."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                "DELETE FROM historical_levels WHERE symbol = ? AND as_of_date = ?",
                (symbol, as_of_date.isoformat()),
            )
            connection.executemany(
                """
                INSERT INTO historical_levels (
                    symbol,
                    as_of_date,
                    lookback_days,
                    level_config_json,
                    price,
                    lower_bound,
                    upper_bound,
                    touch_count,
                    swing_high_touches,
                    swing_low_touches,
                    first_seen_utc,
                    last_seen_utc,
                    kind,
                    strength,
                    source_prices_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        symbol,
                        as_of_date.isoformat(),
                        lookback_days,
                        _serialize_level_config(level_config),
                        level.price,
                        level.lower_bound,
                        level.upper_bound,
                        level.touch_count,
                        level.swing_high_touches,
                        level.swing_low_touches,
                        level.first_seen.isoformat(),
                        level.last_seen.isoformat(),
                        level.kind.value,
                        level.strength,
                        json.dumps(level.source_prices),
                    )
                    for level in levels
                ],
            )
            connection.commit()
        finally:
            connection.close()

    def load_historical_levels(
        self,
        *,
        symbol: str,
        as_of_date: date,
        lookback_days: int | None = None,
        level_config: LevelDetectionConfig | None = None,
    ) -> list[DetectedLevel]:
        """Load the latest stored historical level snapshot at or before a date."""
        snapshot = self.load_historical_level_snapshot(
            symbol=symbol,
            as_of_date=as_of_date,
            lookback_days=lookback_days,
            level_config=level_config,
        )
        if snapshot is None:
            return []
        return list(snapshot.levels)

    def list_historical_level_symbols(self) -> tuple[str, ...]:
        """Return symbols that have at least one stored historical-level snapshot."""
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT DISTINCT symbol
                FROM historical_levels
                ORDER BY symbol
                """,
            ).fetchall()
        finally:
            connection.close()
        return tuple(str(row["symbol"]) for row in rows)

    def load_historical_level_snapshot(
        self,
        *,
        symbol: str,
        as_of_date: date | None = None,
        lookback_days: int | None = None,
        level_config: LevelDetectionConfig | None = None,
    ) -> HistoricalLevelSnapshot | None:
        """Load one symbol's latest stored historical-level snapshot."""
        connection = connect(self._database_path)
        try:
            snapshot_row = _load_historical_level_snapshot_row(
                connection=connection,
                symbol=symbol,
                as_of_date=as_of_date,
            )
            if snapshot_row is None:
                return None
            snapshot_lookback_days = (
                int(snapshot_row["lookback_days"])
                if snapshot_row["lookback_days"] is not None
                else None
            )
            snapshot_level_config = _deserialize_level_config(snapshot_row["level_config_json"])
            if lookback_days is not None and snapshot_lookback_days != lookback_days:
                return None
            if level_config is not None and snapshot_level_config != level_config:
                return None
            snapshot_date = str(snapshot_row["as_of_date"])
            rows = connection.execute(
                """
                SELECT
                    price,
                    lower_bound,
                    upper_bound,
                    touch_count,
                    swing_high_touches,
                    swing_low_touches,
                    first_seen_utc,
                    last_seen_utc,
                    kind,
                    strength,
                    source_prices_json
                FROM historical_levels
                WHERE symbol = ? AND as_of_date = ?
                ORDER BY price
                """,
                (symbol, snapshot_date),
            ).fetchall()
        finally:
            connection.close()

        return HistoricalLevelSnapshot(
            symbol=symbol,
            as_of_date=snapshot_date,
            lookback_days=snapshot_lookback_days,
            level_config=snapshot_level_config,
            levels=tuple(_to_detected_level(row) for row in rows),
        )

    def load_historical_level_snapshots(
        self,
        *,
        symbols: tuple[str, ...] | None = None,
        as_of_date: date | None = None,
    ) -> list[HistoricalLevelSnapshot]:
        """Load latest stored historical-level snapshots for multiple symbols."""
        target_symbols = symbols or self.list_historical_level_symbols()
        snapshots: list[HistoricalLevelSnapshot] = []
        for symbol in target_symbols:
            snapshot = self.load_historical_level_snapshot(symbol=symbol, as_of_date=as_of_date)
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots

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

    def save_live_trade_session(
        self,
        *,
        session_id: str,
        session_date: date,
        started_at: datetime,
        finished_at: datetime | None,
        mode: str,
        underlying: str | None,
        setup_name: str | None,
        bias: str | None,
        contract_symbol: str | None,
        selection_score: float | None,
        status: str,
        detail: str,
    ) -> None:
        """Upsert one live trading session status row."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                """
                INSERT INTO live_trade_sessions (
                    session_id,
                    session_date,
                    started_at_utc,
                    finished_at_utc,
                    mode,
                    underlying,
                    setup_name,
                    bias,
                    contract_symbol,
                    selection_score,
                    status,
                    detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id)
                DO UPDATE SET
                    finished_at_utc = excluded.finished_at_utc,
                    underlying = excluded.underlying,
                    setup_name = excluded.setup_name,
                    bias = excluded.bias,
                    contract_symbol = excluded.contract_symbol,
                    selection_score = excluded.selection_score,
                    status = excluded.status,
                    detail = excluded.detail
                """,
                (
                    session_id,
                    session_date.isoformat(),
                    started_at.isoformat(),
                    finished_at.isoformat() if finished_at is not None else None,
                    mode,
                    underlying,
                    setup_name,
                    bias,
                    contract_symbol,
                    selection_score,
                    status,
                    detail,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def save_live_order(
        self,
        *,
        session_id: str,
        order_id: str,
        symbol: str,
        action: str,
        quantity: int,
        limit_price: float | None,
        status: str,
        submitted_at: datetime,
        reason: str,
        filled_at: datetime | None = None,
        filled_avg_price: float | None = None,
        replaced_at: datetime | None = None,
        replaced_by_order_id: str | None = None,
        replaces_order_id: str | None = None,
    ) -> None:
        """Upsert a live order row."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                """
                INSERT INTO live_orders (
                    session_id,
                    order_id,
                    symbol,
                    action,
                    quantity,
                    limit_price,
                    status,
                    submitted_at_utc,
                    filled_at_utc,
                    filled_avg_price,
                    replaced_at_utc,
                    replaced_by_order_id,
                    replaces_order_id,
                    reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id)
                DO UPDATE SET
                    symbol = excluded.symbol,
                    action = excluded.action,
                    quantity = excluded.quantity,
                    limit_price = excluded.limit_price,
                    status = excluded.status,
                    submitted_at_utc = excluded.submitted_at_utc,
                    filled_at_utc = excluded.filled_at_utc,
                    filled_avg_price = excluded.filled_avg_price,
                    replaced_at_utc = excluded.replaced_at_utc,
                    replaced_by_order_id = excluded.replaced_by_order_id,
                    replaces_order_id = excluded.replaces_order_id,
                    reason = excluded.reason
                """,
                (
                    session_id,
                    order_id,
                    symbol,
                    action,
                    quantity,
                    limit_price,
                    status,
                    submitted_at.isoformat(),
                    filled_at.isoformat() if filled_at is not None else None,
                    filled_avg_price,
                    replaced_at.isoformat() if replaced_at is not None else None,
                    replaced_by_order_id,
                    replaces_order_id,
                    reason,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def save_live_fill(
        self,
        *,
        session_id: str,
        order_id: str,
        symbol: str,
        action: str,
        quantity: int,
        price: float,
        filled_at: datetime,
        event_type: str,
        reason: str,
    ) -> None:
        """Persist one live fill event row."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                """
                INSERT INTO live_fills (
                    session_id,
                    order_id,
                    symbol,
                    action,
                    quantity,
                    price,
                    filled_at_utc,
                    event_type,
                    reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    order_id,
                    symbol,
                    action,
                    quantity,
                    price,
                    filled_at.isoformat(),
                    event_type,
                    reason,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def save_live_session_event(
        self,
        *,
        session_id: str,
        observed_at: datetime,
        level: str,
        event_type: str,
        message: str,
    ) -> None:
        """Persist one live-session event row."""
        connection = connect(self._database_path)
        try:
            connection.execute(
                """
                INSERT INTO live_session_events (
                    session_id,
                    observed_at_utc,
                    level,
                    event_type,
                    message
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    observed_at.isoformat(),
                    level,
                    event_type,
                    message,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def load_latest_live_trade_session(
        self,
        *,
        require_fills: bool = False,
    ) -> LiveTradeSessionRow | None:
        """Load the most recent live-trading session row."""
        connection = connect(self._database_path)
        try:
            row = _load_latest_live_trade_session_row(
                connection=connection,
                require_fills=require_fills,
            )
        finally:
            connection.close()
        if row is None:
            return None
        return _to_live_trade_session_row(row)

    def load_live_trade_session(self, session_id: str) -> LiveTradeSessionRow | None:
        """Load one live-trading session by id."""
        connection = connect(self._database_path)
        try:
            row = connection.execute(
                """
                SELECT
                    session_id,
                    session_date,
                    started_at_utc,
                    finished_at_utc,
                    mode,
                    underlying,
                    setup_name,
                    bias,
                    contract_symbol,
                    selection_score,
                    status,
                    detail
                FROM live_trade_sessions
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return None
        return _to_live_trade_session_row(row)

    def load_live_orders(self, session_id: str) -> list[LiveOrderRow]:
        """Load live orders for one session."""
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT
                    session_id,
                    order_id,
                    symbol,
                    action,
                    quantity,
                    limit_price,
                    status,
                    submitted_at_utc,
                    filled_at_utc,
                    filled_avg_price,
                    replaced_at_utc,
                    replaced_by_order_id,
                    replaces_order_id,
                    reason
                FROM live_orders
                WHERE session_id = ?
                ORDER BY submitted_at_utc, order_id
                """,
                (session_id,),
            ).fetchall()
        finally:
            connection.close()
        return [_to_live_order_row(row) for row in rows]

    def load_live_fills(self, session_id: str) -> list[LiveFillRow]:
        """Load live fills for one session."""
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT
                    session_id,
                    order_id,
                    symbol,
                    action,
                    quantity,
                    price,
                    filled_at_utc,
                    event_type,
                    reason
                FROM live_fills
                WHERE session_id = ?
                ORDER BY filled_at_utc, order_id
                """,
                (session_id,),
            ).fetchall()
        finally:
            connection.close()
        return [_to_live_fill_row(row) for row in rows]

    def load_live_session_events(self, session_id: str) -> list[LiveSessionEventRow]:
        """Load persisted live session events for one session."""
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT
                    session_id,
                    observed_at_utc,
                    level,
                    event_type,
                    message
                FROM live_session_events
                WHERE session_id = ?
                ORDER BY observed_at_utc, id
                """,
                (session_id,),
            ).fetchall()
        finally:
            connection.close()
        return [_to_live_session_event_row(row) for row in rows]

    def save_portfolio_day_reports(self, reports: list[PortfolioDayReport]) -> None:
        """Upsert generated daily portfolio report rows."""
        if not reports:
            return

        connection = connect(self._database_path)
        try:
            connection.executemany(
                """
                INSERT INTO portfolio_reports (
                    session_date,
                    underlying,
                    setup_name,
                    bias,
                    contract_symbol,
                    entry_time_utc,
                    entry_price,
                    quantity,
                    position_cost,
                    realized_pnl,
                    pnl_pct,
                    trades,
                    wins,
                    losses,
                    selection,
                    detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_date, contract_symbol)
                DO UPDATE SET
                    underlying = excluded.underlying,
                    setup_name = excluded.setup_name,
                    bias = excluded.bias,
                    entry_time_utc = excluded.entry_time_utc,
                    entry_price = excluded.entry_price,
                    quantity = excluded.quantity,
                    position_cost = excluded.position_cost,
                    realized_pnl = excluded.realized_pnl,
                    pnl_pct = excluded.pnl_pct,
                    trades = excluded.trades,
                    wins = excluded.wins,
                    losses = excluded.losses,
                    selection = excluded.selection,
                    detail = excluded.detail
                """,
                [
                    (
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
                    )
                    for report in reports
                ],
            )
            connection.commit()
        finally:
            connection.close()

    def load_portfolio_day_reports(
        self,
        date_from: date,
        date_to: date,
    ) -> list[PortfolioDayReport]:
        """Load saved portfolio day reports across an inclusive date range."""
        connection = connect(self._database_path)
        try:
            rows = connection.execute(
                """
                SELECT
                    session_date,
                    underlying,
                    setup_name,
                    bias,
                    contract_symbol,
                    entry_time_utc,
                    entry_price,
                    quantity,
                    position_cost,
                    realized_pnl,
                    pnl_pct,
                    trades,
                    wins,
                    losses,
                    selection,
                    detail
                FROM portfolio_reports
                WHERE session_date >= ?
                  AND session_date <= ?
                ORDER BY session_date
                """,
                (date_from.isoformat(), date_to.isoformat()),
            ).fetchall()
        finally:
            connection.close()

        return [
            PortfolioDayReport(
                session_date=str(row["session_date"]),
                underlying=str(row["underlying"]),
                setup_name=str(row["setup_name"]),
                bias=str(row["bias"]),
                contract_symbol=str(row["contract_symbol"]),
                entry_time_utc=str(row["entry_time_utc"]),
                entry_price=float(row["entry_price"]),
                quantity=int(row["quantity"]),
                position_cost=float(row["position_cost"]),
                pnl_dollars=float(row["realized_pnl"]),
                pnl_pct=float(row["pnl_pct"]),
                trades=int(row["trades"]),
                wins=int(row["wins"]),
                losses=int(row["losses"]),
                selection=str(row["selection"]),
                detail=str(row["detail"]),
            )
            for row in rows
        ]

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

    def load_underlying_bars_between(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        timeframe: str = "1Min",
    ) -> list[Candle]:
        """Load stored underlying bars across an arbitrary UTC range."""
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
                    start.isoformat(),
                    end.isoformat(),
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


def _to_live_trade_session_row(row: object) -> LiveTradeSessionRow:
    return LiveTradeSessionRow(
        session_id=str(row["session_id"]),
        session_date=str(row["session_date"]),
        started_at_utc=str(row["started_at_utc"]),
        finished_at_utc=str(row["finished_at_utc"]) if row["finished_at_utc"] else None,
        mode=str(row["mode"]),
        underlying=str(row["underlying"]) if row["underlying"] else None,
        setup_name=str(row["setup_name"]) if row["setup_name"] else None,
        bias=str(row["bias"]) if row["bias"] else None,
        contract_symbol=str(row["contract_symbol"]) if row["contract_symbol"] else None,
        selection_score=(
            float(row["selection_score"]) if row["selection_score"] is not None else None
        ),
        status=str(row["status"]),
        detail=str(row["detail"]),
    )


def _to_detected_level(row: object) -> DetectedLevel:
    return DetectedLevel(
        price=float(row["price"]),
        lower_bound=float(row["lower_bound"]),
        upper_bound=float(row["upper_bound"]),
        touch_count=int(row["touch_count"]),
        swing_high_touches=int(row["swing_high_touches"]),
        swing_low_touches=int(row["swing_low_touches"]),
        first_seen=datetime.fromisoformat(str(row["first_seen_utc"])),
        last_seen=datetime.fromisoformat(str(row["last_seen_utc"])),
        kind=LevelKind(str(row["kind"])),
        strength=float(row["strength"]),
        source_prices=tuple(float(price) for price in json.loads(str(row["source_prices_json"]))),
    )


def _to_live_order_row(row: object) -> LiveOrderRow:
    return LiveOrderRow(
        session_id=str(row["session_id"]),
        order_id=str(row["order_id"]),
        symbol=str(row["symbol"]),
        action=str(row["action"]),
        quantity=int(row["quantity"]),
        limit_price=float(row["limit_price"]) if row["limit_price"] is not None else None,
        status=str(row["status"]),
        submitted_at_utc=str(row["submitted_at_utc"]),
        filled_at_utc=str(row["filled_at_utc"]) if row["filled_at_utc"] else None,
        filled_avg_price=(
            float(row["filled_avg_price"]) if row["filled_avg_price"] is not None else None
        ),
        reason=str(row["reason"]),
        replaced_at_utc=str(row["replaced_at_utc"]) if row["replaced_at_utc"] else None,
        replaced_by_order_id=(
            str(row["replaced_by_order_id"]) if row["replaced_by_order_id"] else None
        ),
        replaces_order_id=str(row["replaces_order_id"]) if row["replaces_order_id"] else None,
    )


def _to_live_fill_row(row: object) -> LiveFillRow:
    return LiveFillRow(
        session_id=str(row["session_id"]),
        order_id=str(row["order_id"]),
        symbol=str(row["symbol"]),
        action=str(row["action"]),
        quantity=int(row["quantity"]),
        price=float(row["price"]),
        filled_at_utc=str(row["filled_at_utc"]),
        event_type=str(row["event_type"]),
        reason=str(row["reason"]),
    )


def _to_live_session_event_row(row: object) -> LiveSessionEventRow:
    return LiveSessionEventRow(
        session_id=str(row["session_id"]),
        observed_at_utc=str(row["observed_at_utc"]),
        level=str(row["level"]),
        event_type=str(row["event_type"]),
        message=str(row["message"]),
    )


def _to_scenario_plan(payload: dict[str, object]) -> ScenarioPlan:
    return ScenarioPlan(
        bias=Bias(str(payload["bias"])),
        entry_level=float(payload["entry_level"]),
        stop_level=float(payload["stop_level"]),
        exit_levels=tuple(float(value) for value in payload["exit_levels"]),
        notes=str(payload["notes"]),
    )


def _load_historical_level_snapshot_row(
    *,
    connection,
    symbol: str,
    as_of_date: date | None,
):  # noqa: ANN202
    if as_of_date is None:
        return connection.execute(
            """
            SELECT as_of_date, lookback_days, level_config_json
            FROM historical_levels
            WHERE symbol = ?
            ORDER BY as_of_date DESC
            LIMIT 1
            """,
            (symbol,),
        ).fetchone()
    return connection.execute(
        """
        SELECT as_of_date, lookback_days, level_config_json
        FROM historical_levels
        WHERE symbol = ? AND as_of_date <= ?
        ORDER BY as_of_date DESC
        LIMIT 1
        """,
        (symbol, as_of_date.isoformat()),
    ).fetchone()


def _serialize_level_config(level_config: LevelDetectionConfig | None) -> str | None:
    if level_config is None:
        return None
    return json.dumps(asdict(level_config), sort_keys=True)


def _deserialize_level_config(payload: object) -> LevelDetectionConfig | None:
    if payload is None:
        return None
    parsed = json.loads(str(payload))
    return LevelDetectionConfig(**parsed)


def _load_latest_live_trade_session_row(
    *,
    connection,
    require_fills: bool,
):  # noqa: ANN202
    base_query = """
        SELECT
            session_id,
            session_date,
            started_at_utc,
            finished_at_utc,
            mode,
            underlying,
            setup_name,
            bias,
            contract_symbol,
            selection_score,
            status,
            detail
        FROM live_trade_sessions
    """
    if require_fills:
        row = connection.execute(
            base_query
            + """
            WHERE EXISTS (
                SELECT 1
                FROM live_fills
                WHERE live_fills.session_id = live_trade_sessions.session_id
            )
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        if row is not None:
            return row
    return connection.execute(
        base_query
        + """
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
