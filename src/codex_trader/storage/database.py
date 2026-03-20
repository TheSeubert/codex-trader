"""SQLite helpers for local market and trading state storage."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS underlying_bars (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    UNIQUE(symbol, timeframe, timestamp_utc)
);

CREATE TABLE IF NOT EXISTS option_chain_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    underlying TEXT NOT NULL,
    symbol TEXT NOT NULL,
    snapshot_time_utc TEXT NOT NULL,
    expiration_date TEXT NOT NULL,
    strike_price REAL NOT NULL,
    option_right TEXT NOT NULL,
    bid_price REAL,
    ask_price REAL,
    mid_price REAL,
    delta REAL,
    implied_volatility REAL,
    open_interest INTEGER,
    volume INTEGER,
    UNIQUE(symbol, snapshot_time_utc)
);

CREATE TABLE IF NOT EXISTS option_bars (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    underlying TEXT NOT NULL,
    symbol TEXT NOT NULL,
    expiration_date TEXT NOT NULL,
    strike_price REAL NOT NULL,
    option_right TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    UNIQUE(symbol, timeframe, timestamp_utc)
);

CREATE TABLE IF NOT EXISTS trade_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    market_date TEXT NOT NULL,
    estimated_open_price REAL NOT NULL DEFAULT 0,
    context_notes TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(symbol, market_date)
);

CREATE TABLE IF NOT EXISTS historical_levels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    lookback_days INTEGER,
    level_config_json TEXT,
    price REAL NOT NULL,
    lower_bound REAL NOT NULL,
    upper_bound REAL NOT NULL,
    touch_count INTEGER NOT NULL,
    swing_high_touches INTEGER NOT NULL,
    swing_low_touches INTEGER NOT NULL,
    first_seen_utc TEXT NOT NULL,
    last_seen_utc TEXT NOT NULL,
    kind TEXT NOT NULL,
    strength REAL NOT NULL,
    source_prices_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(symbol, as_of_date, price, kind)
);

CREATE TABLE IF NOT EXISTS replay_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    run_label TEXT NOT NULL,
    realized_pnl REAL NOT NULL,
    trades INTEGER NOT NULL,
    wins INTEGER NOT NULL,
    losses INTEGER NOT NULL,
    max_win REAL NOT NULL,
    max_loss REAL NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS portfolio_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date TEXT NOT NULL,
    underlying TEXT NOT NULL,
    setup_name TEXT NOT NULL,
    bias TEXT NOT NULL,
    contract_symbol TEXT NOT NULL,
    entry_time_utc TEXT NOT NULL,
    entry_price REAL NOT NULL,
    quantity INTEGER NOT NULL,
    position_cost REAL NOT NULL,
    realized_pnl REAL NOT NULL,
    pnl_pct REAL NOT NULL,
    trades INTEGER NOT NULL,
    wins INTEGER NOT NULL,
    losses INTEGER NOT NULL,
    selection TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(session_date, contract_symbol)
);

CREATE TABLE IF NOT EXISTS live_trade_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL UNIQUE,
    session_date TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT,
    mode TEXT NOT NULL,
    underlying TEXT,
    setup_name TEXT,
    bias TEXT,
    contract_symbol TEXT,
    selection_score REAL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS live_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    order_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    limit_price REAL,
    status TEXT NOT NULL,
    submitted_at_utc TEXT NOT NULL,
    filled_at_utc TEXT,
    filled_avg_price REAL,
    replaced_at_utc TEXT,
    replaced_by_order_id TEXT,
    replaces_order_id TEXT,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS live_fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price REAL NOT NULL,
    filled_at_utc TEXT NOT NULL,
    event_type TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS live_session_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    observed_at_utc TEXT NOT NULL,
    level TEXT NOT NULL,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def connect(database_path: Path) -> sqlite3.Connection:
    """Open the SQLite database, creating parent directories as needed."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database(database_path: Path) -> None:
    """Create the initial schema."""
    connection = connect(database_path)
    try:
        connection.executescript(SCHEMA)
        _ensure_column(
            connection,
            table="trade_plans",
            column="estimated_open_price",
            definition="REAL NOT NULL DEFAULT 0",
        )
        _ensure_column(
            connection,
            table="historical_levels",
            column="lookback_days",
            definition="INTEGER",
        )
        _ensure_column(
            connection,
            table="historical_levels",
            column="level_config_json",
            definition="TEXT",
        )
        _ensure_column(
            connection,
            table="live_orders",
            column="replaced_at_utc",
            definition="TEXT",
        )
        _ensure_column(
            connection,
            table="live_orders",
            column="replaced_by_order_id",
            definition="TEXT",
        )
        _ensure_column(
            connection,
            table="live_orders",
            column="replaces_order_id",
            definition="TEXT",
        )
        connection.commit()
    finally:
        connection.close()


def _ensure_column(
    connection: sqlite3.Connection,
    *,
    table: str,
    column: str,
    definition: str,
) -> None:
    existing_columns = {
        str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column in existing_columns:
        return
    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
