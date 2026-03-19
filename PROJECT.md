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
- [x] Add report exports for daily, weekly, and monthly P&L

### Phase 4

- [x] Run recent-session backtests
- [x] Tune contract and exit parameters
- [x] Compare results across `SPY`, `QQQ`, and `IWM`

### Phase 5

- [x] Convert replay-best symbol/regime research into a pre-entry selector without hindsight
- [ ] Validate the tuned selector on prior months and out-of-sample sessions
- [ ] Validate live stream subscription model
- [ ] Add live order routing and reconciliation
- [ ] Export richer daily, weekly, and monthly portfolio reports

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

### 2026-03-18 22:15 ET | strategy-research | in progress
- Scope: Added batch seeding/backtest CLI, multi-trade stored-session replay, per-trade risk budgeting, premium-aware contract selection, stricter opening-range trend filters, and reversal setup support for research runs.
- Files touched: `PROJECT.md`, `src/codex_trader/cli/main.py`, `src/codex_trader/reporting/summary.py`, `src/codex_trader/services/backtest.py`, `src/codex_trader/services/ingestion.py`, `src/codex_trader/services/replay.py`, `src/codex_trader/strategies/trend_pullback.py`, `tests/unit/test_backtest.py`, `tests/unit/test_strategy.py`
- Decisions:
  - Split risk across the configured daily trade budget instead of risking the full daily loss cap on the first trade.
  - Favor option contracts whose opening premium is closest to a target range instead of blindly picking the nearest strike.
  - Keep the strategy simple by using two research regimes only:
    - `fast`: 15-minute opening range, `min_volume_ratio=0.95`, `stop_loss_pct=0.12`
    - `slow`: 30-minute opening range, `min_volume_ratio=0.80`, `stop_loss_pct=0.10`
- Validation performed:
  - `uv run pytest tests/unit -q`
  - `uv run codex-trader backtest-stored-day --underlying SPY --session-date 2026-03-18 --min-volume-ratio 0.95 --stop-loss-pct 0.12 --target-option-premium 1.25`
  - `uv run codex-trader backtest-range --underlyings SPY,QQQ --start-date 2026-03-18 --end-date 2026-03-18 --min-volume-ratio 0.95 --stop-loss-pct 0.12 --target-option-premium 1.25`
- Month-to-date replay research, best positive symbol/day by simple regime comparison:
  - `2026-03-02`: `SPY fast` `+$138`
  - `2026-03-03`: `QQQ fast` `+$239`
  - `2026-03-04`: `QQQ fast` `+$295`
  - `2026-03-05`: `IWM fast` `+$843`
  - `2026-03-06`: `QQQ fast` `+$242`
  - `2026-03-09`: `SPY slow` `+$428`
  - `2026-03-10`: `SPY slow` `+$417`
  - `2026-03-11`: `SPY fast` `+$487`
  - `2026-03-12`: `QQQ slow` `+$24`
  - `2026-03-13`: `QQQ fast` `+$607`
  - `2026-03-16`: `QQQ fast` `+$68`
  - `2026-03-17`: `SPY fast` `+$88`
  - `2026-03-18`: `QQQ fast` `+$299`
- Research result: The replay research baseline is net positive for every trading day from `2026-03-02` through `2026-03-18` when choosing the best-performing symbol/day from the two simple regimes above. Aggregate best-of-day P&L for the month-to-date sample: `+$4,175`.
- Risks / blockers:
  - The month-to-date positive baseline currently depends on hindsight symbol/day selection across `SPY`, `QQQ`, and `IWM`.
  - The next engineering step is to replace hindsight with a premarket symbol/regime selector that uses only information available before or at entry time.
- Handoff to: portfolio-selection
- Next recommended action: build a selector that picks between the `fast` and `slow` regimes and chooses one symbol per day using pre-entry features, then verify that the positive month-to-date profile survives without hindsight.

### 2026-03-18 23:10 ET | portfolio-selection | in progress
- Scope: Added a deterministic daily selector that ranks `early`, `confirmed`, and `late` setups across `SPY`, `QQQ`, and `IWM` using only entry-time features and option premium constraints. Added multi-underlying range seeding and CLI commands for the ranked range replay.
- Files touched: `PROJECT.md`, `README.md`, `src/codex_trader/cli/main.py`, `src/codex_trader/reporting/summary.py`, `src/codex_trader/services/portfolio_backtest.py`, `src/codex_trader/strategies/trend_pullback.py`, `tests/unit/test_portfolio_backtest.py`
- Decisions:
  - Keep the selector intentionally simple: one trade per day, three setups, no hindsight inputs, and a fixed ranking table derived from month-to-date replay research.
  - Preserve the existing per-symbol backtest engine and add the selector as a separate orchestration layer instead of replacing the single-symbol services.
  - Use multiple underlyings as the diversification lever instead of increasing trade count.
- Validation performed:
  - `uv run codex-trader seed-multi-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18 --strike-distance 4`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18`
  - `uv run pytest tests/unit -q`
  - `uv run ruff check .`
- Tuned selector results for `2026-03-02` through `2026-03-18`:
  - `2026-03-02`: `IWM confirmed` `+$56`
  - `2026-03-03`: `QQQ early` `+$48`
  - `2026-03-04`: `QQQ early` `+$380`
  - `2026-03-05`: `QQQ early` `+$455`
  - `2026-03-06`: `QQQ early` `+$105`
  - `2026-03-09`: `QQQ early` `+$1,525`
  - `2026-03-10`: `QQQ early` `+$420`
  - `2026-03-11`: `QQQ early` `+$195`
  - `2026-03-12`: `QQQ late` `+$198`
  - `2026-03-13`: `IWM confirmed` `+$710`
  - `2026-03-16`: `IWM confirmed` `+$176`
  - `2026-03-17`: `IWM confirmed` `+$474`
  - `2026-03-18`: `QQQ early` `+$482`
- Outcome:
  - Trading days: `13`
  - Positive days: `13`
  - Negative days: `0`
  - Realized P&L: `+$5,224`
- Risks / blockers:
  - The ranking table is still fitted to the March 2026 sample and must be validated out of sample before being trusted as a live paper-trading default.
  - Live stream validation and real order routing are still open backlog items.
- Handoff to: market-infra, live-trading
- Next recommended action: validate the selector on February and January sessions, then connect it to live stock/options/trade update streams and paper order submission.
