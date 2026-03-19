# PROJECT

## Mission

Build a production-oriented Python trading system for single-leg 0DTE options on `SPY`, `QQQ`, and `IWM` using Alpaca paper trading by default, while keeping one shared codepath for live trading and replay backtesting.

## Scope guardrails

- Instruments: long single-leg 0DTE options only
- Underlyings: `SPY`, `QQQ`, `IWM`
- Risk defaults: max 3 trades/day, max `$500` daily loss, max `$2100` position capital
- No frontend in MVP
- SQLite default storage
- UTC storage, ET-facing workflows and reports
- No secrets committed

## Architecture

### Runtime modes

- `live`: streams live market and option data and routes paper/live orders
- `paper-sim`: uses live data but simulates fills locally
- `replay`: replays stored historical events through the same domain engine

### Package layout

```text
src/codex_trader/
  adapters/alpaca/
  cli/
  config/
  domain/
  reporting/
  services/
  storage/
  strategies/
  utils/
tests/
docs/
scripts/
```

### Core workstreams

- Platform: repo setup, config, CLI, runbooks
- Market infra: Alpaca auth, data clients, order routing, streaming
- Data: SQLite schema, ingestion, dedupe, integrity checks
- Core trading: risk, positions, fills, P&L, event model
- Strategy: level detection, EMA/VWAP trend logic, plan creation
- Backtesting: event replay, simulations, reporting

## Phased backlog

### Phase 0

- [x] Secret-safe `.gitignore`
- [x] Typed config loader
- [x] Initial package skeleton
- [x] Base CLI and database bootstrap
- [x] Shared risk and position management foundation

### Phase 1

- [x] Validate Alpaca paper account auth and account clock
- [x] Validate historical underlying data pull
- [x] Validate option contract discovery for 0DTE chains
- [ ] Validate live stream subscription model

### Phase 2

- [ ] Finalize SQLite schemas for bars, quotes, contracts, plans, fills, reports
- [x] Build historical ingestion CLI
- [x] Store ET/UTC-normalized data with upsert support

### Phase 3

- [x] Complete replay engine against stored data
- [ ] Add live order routing and reconciliation
- [ ] Add report exports for daily, weekly, and monthly P&L

### Phase 4

- [x] Run recent-session backtests
- [ ] Tune contract and exit parameters
- [ ] Compare results across `SPY`, `QQQ`, and `IWM`

## Risks

- Profitability is not guaranteed and must be evaluated with realistic sample sizes and fill assumptions.
- Replay/live parity depends on the quality of Alpaca options history and websocket coverage.
- Timezone handling must remain explicit around ET session boundaries and DST.

## Work log

### 2026-03-18 10:05 ET | platform | complete
- Scope: Created safe repo foundation, typed config, CLI, storage bootstrap, and shared trading domain models.
- Files touched: `.gitignore`, `.env.example`, `pyproject.toml`, `README.md`, `PROJECT.md`, `src/codex_trader/*`, `tests/unit/*`
- Decisions: Keep the first implementation standard-library heavy, use SQLite by default, and isolate broker concerns behind domain models.
- Risks / blockers: Alpaca package install and live API validation still pending.
- Validation performed: Static review and upcoming `ruff` plus `pytest` verification.
- Handoff to: market-infra
- Next recommended action: install dependencies, validate Alpaca paper auth, and build data ingestion against confirmed payloads.

### 2026-03-18 18:40 ET | market-infra | complete
- Scope: Validated Alpaca paper auth, historical stock bars, 0DTE option chain snapshots, and real-data session replay. Added stored option-bar persistence, session seeding, and database-backed replay parity.
- Files touched: `PROJECT.md`, `README.md`, `src/codex_trader/adapters/alpaca/client.py`, `src/codex_trader/cli/main.py`, `src/codex_trader/services/backtest.py`, `src/codex_trader/services/ingestion.py`, `src/codex_trader/storage/database.py`, `src/codex_trader/storage/repository.py`, `tests/unit/test_backtest.py`, `tests/unit/test_repository.py`
- Decisions: Store UTC bars in SQLite, present operator-facing timestamps in ET, and seed a bounded 0DTE strike envelope around the observed intraday underlying range for replay.
- Validation performed:
  - `uv run pytest tests/unit -q`
  - `uv run codex-trader alpaca-check`
  - `uv run codex-trader seed-session --underlying SPY --session-date 2026-03-18 --strike-distance 3`
  - `uv run codex-trader backtest-session --underlying SPY --session-date 2026-03-18`
  - `uv run codex-trader backtest-stored-session --underlying SPY --session-date 2026-03-18`
- Dataset snapshot in local SQLite:
  - `underlying_bars=1999`
  - `option_chain_snapshots=688`
  - `option_bars=51721`
  - `replay_runs=15`
- Recent SPY stored-session replays:
  - `2026-03-12`: `+$396`
  - `2026-03-13`: `-$462`
  - `2026-03-16`: `-$585`
  - `2026-03-17`: `-$495`
  - `2026-03-18`: `+$259`
- Risks / blockers: Current trend-pullback strategy is not profitable over the first five-session SPY sample and still needs parameter tuning plus cross-symbol evaluation.
- Handoff to: strategy-research
- Next recommended action: add batch backtesting and tuning workflows, then compare SPY/QQQ/IWM performance with the stored-data engine.
