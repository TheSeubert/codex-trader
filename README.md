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

Run a real-data replay directly from Alpaca:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-session --underlying SPY --session-date 2026-03-18
```

Run the same replay from stored SQLite data:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-stored-session --underlying SPY --session-date 2026-03-18
```

## Planned next steps

- validate live stream subscriptions and order update handling
- expand replay reporting and batch backtest tooling
- wire a live order router and reconciliation workflow
- tune strategy parameters with evidence across `SPY`, `QQQ`, and `IWM`
