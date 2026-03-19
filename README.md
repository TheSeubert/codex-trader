# codex-trader

`codex-trader` is a CLI-first trading application for single-leg 0DTE options on `SPY`, `QQQ`, and `IWM`.

The MVP architecture keeps one shared decision engine for:

- live paper/live trading through Alpaca
- local replay backtesting from persisted historical data
- trade planning, risk management, and P&L reporting

## Current status

The repository now contains the initial platform foundation:

- secret-safe local config loading
- ET-aware domain models and risk controls
- replay-safe position management with partial exits and runner protection
- SQLite storage bootstrap with underlying, option chain, and option bar persistence
- a starter trend-pullback strategy using EMA and VWAP
- CLI commands for config checks, database init, session seeding, and replay summaries
- Alpaca paper-account validation and real-data session replay parity from both API pulls and SQLite
- a daily selector that ranks `early`, `confirmed`, and `late` setups across `SPY`, `QQQ`, and `IWM`

## Local setup

1. Create the virtual environment:

```bash
uv venv --python 3.14.3
```

2. Install dependencies:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv pip install -e ".[dev]"
```

3. Create a local `config.yaml` or export environment variables:

```yaml
alpaca_key: your-paper-key
alpaca_secret: your-paper-secret
alpaca_paper: true
```

4. Initialize the database:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader init-db
```

5. Check the config:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader doctor
```

## Core commands

Validate the Alpaca paper account and ET-facing market clock:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader alpaca-check
```

Seed one ET session of underlying and nearby 0DTE option bars into SQLite:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader seed-session --underlying SPY --session-date 2026-03-18 --strike-distance 3
```

Seed a weekday range for one underlying:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader seed-range --underlying SPY --start-date 2026-03-02 --end-date 2026-03-18 --strike-distance 3
```

Seed the same weekday range for all three tradeable underlyings:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader seed-multi-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18 --strike-distance 4
```

Run a real-data replay directly from Alpaca:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-session --underlying SPY --session-date 2026-03-18
```

Run the same replay from stored SQLite data:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-stored-session --underlying SPY --session-date 2026-03-18
```

Run the multi-trade stored replay for one day:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-stored-day --underlying SPY --session-date 2026-03-18 --min-volume-ratio 0.95 --stop-loss-pct 0.12 --target-option-premium 1.25
```

Run a stored-data range replay across multiple underlyings:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18 --min-volume-ratio 0.95 --stop-loss-pct 0.12 --target-option-premium 1.25
```

Run the tuned one-trade-per-day selector across the same range:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18
```

## Current replay baseline

The current tuned selector is profitable for every trading day from `2026-03-02` through `2026-03-18` in replay, with aggregate realized P&L of `+$5,224.00` over `13` positive days and `0` negative days.

## Planned next steps

- validate the tuned selector on prior months and out-of-sample sessions
- validate live stream subscriptions and order update handling
- wire a live order router and reconciliation workflow
- persist richer daily/weekly/monthly reporting for live and replay runs
