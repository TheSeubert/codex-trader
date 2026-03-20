# Application Functions

## Purpose

`codex-trader` is organized around one shared trading-analysis pipeline:

1. ingest market data
2. build stored historical levels
3. turn those levels into daily plans
4. replay or rank candidate trades from stored data
5. run the same selection logic in the live paper-trading engine
6. report outcomes from persisted database state

The main design rule is that technical-analysis inputs should stay aligned across commands. Historical levels now share one lookback and one detection contract across planning, replay, ranked portfolio selection, and live trading, and stored snapshots include provenance so stale rows can be rebuilt instead of silently reused.

## Command groups

### 1. Platform and configuration

Purpose:
- verify credentials and runtime defaults
- initialize local storage

Main commands:
- `codex-trader doctor`
- `codex-trader init-db`
- `codex-trader alpaca-check`

Key outputs:
- Alpaca paper/live mode
- database path
- shared `historical_level_lookback_days`

### 2. Historical ingestion

Purpose:
- populate SQLite with underlying bars, option chain snapshots, and option bars for replay and planning

Main commands:
- `codex-trader seed-underlying`
- `codex-trader seed-underlying-range`
- `codex-trader seed-session`
- `codex-trader seed-range`
- `codex-trader seed-multi-range`
- `codex-trader seed-option-chain`

Primary tables:
- `underlying_bars`
- `option_chain_snapshots`
- `option_bars`

### 3. Historical levels and planning

Purpose:
- convert stored underlying history into reusable higher-timeframe support and resistance levels
- generate daily trade plans from those persisted levels

Main commands:
- `codex-trader refresh-levels`
- `codex-trader historical-levels`
- `codex-trader plan-day`

Primary tables:
- `historical_levels`
- `trade_plans`

Notes:
- the app-level default historical lookback is `365` days
- `refresh-levels` and `plan-day` default to the current ET session date when `--session-date` is omitted
- `historical-levels` is the direct operator view into the stored level book
- `plan-day` narrows stored levels into session-specific in-play levels and scenario triggers

### 4. Replay and single-symbol backtesting

Purpose:
- replay one symbol through the shared strategy and position engine
- validate fills, stops, targets, and P&L against stored or live historical data

Main commands:
- `codex-trader backtest-session`
- `codex-trader backtest-stored-session`
- `codex-trader backtest-stored-day`
- `codex-trader backtest-range`

Primary services:
- `RealDataBacktestService`
- `StoredDataBacktestService`
- `ReplayService`

Shared analysis inputs:
- stored historical levels
- trend and momentum logic from EMA and VWAP
- replay-safe risk and position management

### 5. Ranked portfolio selection

Purpose:
- choose one daily trade across `SPY`, `QQQ`, and `IWM` without hindsight

Main commands:
- `codex-trader backtest-ranked-range`
- `codex-trader portfolio-report-day`
- `codex-trader portfolio-report-range`
- `codex-trader portfolio-export-range`

Primary service:
- `StoredPortfolioBacktestService`

Current selector behavior:
- evaluates `early`, `confirmed`, and `late` setups
- ranks one candidate per day across the three underlyings
- persists portfolio report rows for journaling and rollups

Primary table:
- `portfolio_reports`

### 6. Live paper trading

Purpose:
- run the ranked selector during market hours and reconcile actual Alpaca paper-order state

Main commands:
- `codex-trader stream-smoke`
- `codex-trader live-engine`
- `codex-trader live-report`
- `codex-trader live-validate-exit`
- `codex-trader live-audit`

Primary persisted state:
- `live_trade_sessions`
- `live_orders`
- `live_fills`
- `live_session_events`

Notes:
- `live-engine` defaults to preview mode unless `--submit-orders` is set
- `live-report` reconstructs trades from persisted fills, not just order rows
- `live-validate-exit` can run a one-shot paper session with `manage_position_seconds=0` and then validate shutdown-close ladder parity
- `live-audit` checks broker open quantity against persisted live orders, fills, and session events for one session
- the latest live report now prefers the latest session with fills so pre-open daemon rows do not hide the last traded session

## Shared technical-analysis contract

These pieces should stay aligned across the app:

- historical lookback window
- higher-timeframe level detection
- nearby-level filtering
- plan generation from stored levels
- ranked-selector use of level context
- live-entry selection use of the same stored level book

Current state:
- the shared historical lookback default is `365`
- changing the lookback now affects planning, real-data replay, stored replay, ranked selection, and live trading consistently
- stored historical-level snapshots now need matching lookback and detection provenance before engines will reuse them
- expanding the lookback changed some `plan-day` outputs, but did not yet change the ranked-selector result over the latest three-month comparison window

## Current open selector work

The next profitability-focused changes are constrained to the selector layer:

- turn on nonzero level weights in `PortfolioSelectorConfig`
- penalize trades with weak or missing downside/upside level context
- require more target room to the next historical level before selection

These changes should be measured against the current ranked-selector baseline before promotion.
