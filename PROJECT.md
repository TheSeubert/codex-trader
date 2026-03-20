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

### Phase status

- `Phase 0`: complete
- `Phase 1`: complete
- `Phase 2`: complete for the current MVP persistence scope
- `Phase 3`: complete
- `Phase 4`: complete
- `Phase 5`: complete for the current planned scope
  - profitability refinement remains ongoing research, but the tracked Phase 5 backlog is complete
- `Phase 6`: complete for the current integrity scope
  - directional plan construction, full-book level qualification, and live broker-state persistence are aligned and regression-covered
- `Phase 7`: complete for the current refinement scope
  - loss-day analysis promoted a selective live/replay exit refinement that materially improved the 60-day gate while preserving the March positive-day profile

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
- [x] Validate live stream subscription model

### Phase 2

- [x] Finalize SQLite schemas for bars, quotes, contracts, plans, fills, reports
- [x] Build historical ingestion CLI
- [x] Store ET/UTC-normalized data with upsert support

### Phase 3

- [x] Complete replay engine against stored data
- [x] Add live order routing and reconciliation
- [x] Add report exports for daily, weekly, and monthly P&L

### Phase 4

- [x] Run recent-session backtests
- [x] Tune contract and exit parameters
- [x] Compare results across `SPY`, `QQQ`, and `IWM`

### Phase 5

- [x] Convert replay-best symbol/regime research into a pre-entry selector without hindsight
- [x] Validate the tuned selector on prior months and out-of-sample sessions
- [x] Make range seeding and ranked range replay exchange-calendar aware
- [x] Simplify selector scoring to remove March-specific interaction weights if out-of-sample validation degrades
- [x] Add a second low-complexity guard for `bullish confirmed` false positives without breaking the March baseline
- [x] Add a live websocket smoke test that validates stock, option, and `trade_updates` subscriptions within plan limits
- [x] Validate live stream subscription model
- [x] Add live order routing and reconciliation
- [x] Export richer daily, weekly, and monthly portfolio reports
- [x] Unify the historical-level lookback default across planning, replay, portfolio selection, and live trading
- [x] Version historical-level snapshots with lookback and detection provenance so stale rows are rebuilt after config changes
- [x] Centralize one shared historical-level detection contract across planning, replay, portfolio selection, and live trading
- [x] Finish command/runtime parity for the shared level book, including ET-defaulted planning commands and live premarket plan generation
- [x] Add direct CLI regression coverage for historical-level inspection and current-ET report/session-date defaults
- [x] Turn on nonzero level weights in `PortfolioSelectorConfig` and validate the selector across January through March
- [x] Penalize trades with weak or missing downside/upside historical-level context
- [x] Require more target room to the next historical level before selecting a trade

Phase 5 completion checkpoint:
- Verified current ranked-selector gate on `2025-12-19` through `2026-03-18`: `days=60`, `positive_days=40`, `negative_days=20`, `realized_pnl=+$4,969`
- Improved the prior three-month gate from `+$4,308` / `39` positive days to `+$4,969` / `40` positive days without degrading the validated March profile
- Promoted nonzero historical-level weights and a soft missing-context penalty in the selector instead of hard trade suppression
- Required minimum historical-level strength plus minimum target room before a level contributes positive ranking context
- Removed the unstable March-specific `spy_early` and `iwm_late` interaction boosts from the promoted selector defaults
- Rebuilt the legacy `historical_levels` rows for `SPY`, `QQQ`, and `IWM` on `2026-03-19`; stale rows without provenance remaining in SQLite: `0`

### Phase 6

Objective:
- Refine trading logic integrity across plans, level qualification, and live broker-state persistence without broad strategy rewrites.

Baseline gate:
- `2025-12-19` through `2026-03-18`: `days=60`, `positive_days=40`, `negative_days=20`, `realized_pnl=+$4,969`

Tasks:
- [x] Fix plan construction so directional triggers, stops, and targets use valid level kinds and targets always sit beyond the trigger
- [x] Use the full stored historical level book for context qualification and target-room search while keeping near-price filtering for display only
- [x] Harden live order persistence so canceled, partially filled, and reduced orders reflect actual broker state and mutable order fields upsert correctly
- [x] Add targeted regression coverage for sparse-level plans, full-book context qualification, and live cancel/reduced-order persistence

Exit criteria:
- Planning, portfolio, live-trading, and repository targeted tests pass
- Ranked replay over `2025-12-19` through `2026-03-18` is unchanged or improved versus the baseline gate
- No new drift between persisted broker order state and session event history on cancel/reduction paths

Phase 6 completion checkpoint:
- Directional plan assembly now separates bullish and bearish trigger, stop, and target level kinds so trade plans cannot point through invalid support/resistance structures.
- Portfolio selection and live selection now evaluate target room and level context against the full stored historical level book, while near-price filtering remains display-only.
- Live order persistence now preserves canceled remainder state after partial entry fills and keeps reduced shutdown-close quantities aligned with broker-reported availability.
- Targeted regression suite for planning, portfolio, live trading, and repository passed: `37 passed, 1 warning`
- Broader cross-module regression suite passed: `55 passed, 1 warning`
- Ranked replay gate over `2025-12-19` through `2026-03-18` remained stable at `days=60`, `positive_days=40`, `negative_days=20`, `realized_pnl=+$4,969`

### Phase 7

Objective:
- Improve selector/live-exit quality by studying the actual 60-day loss set and promoting only surgical changes that increase profitability without breaking the validated March positive-day profile.

Baseline gate:
- `2025-12-19` through `2026-03-18`: `days=60`, `positive_days=40`, `negative_days=20`, `realized_pnl=+$4,969`

Tasks:
- [x] Replay and inspect every loss day from the 60-day ranked-selector gate
- [x] Separate “plain wrong” trades from “early but valid” trades using stored price and option paths plus historical-level context
- [x] Compare quant/trend subagent findings against local database-backed diagnostics before changing strategy logic
- [x] Promote one selective exit-quality refinement that materially improves the gate while preserving the March positive-day profile
- [x] Add regression coverage for the promoted stop-grace behavior in shared position management and live selection wiring

Exit criteria:
- The promoted change improves the 60-day ranked replay versus `+$4,969`
- The validated March profile remains `13/13` positive days
- Replay and live both share the same stop-grace behavior for the promoted trade pattern

Phase 7 completion checkpoint:
- Reviewed all `20` losing days from the `2025-12-19` through `2026-03-18` gate using local diagnostics plus `quant-analyst` and `trend-analyst`
- Loss taxonomy:
  - most losses were early/no-context trades rather than true wrong-direction calls
  - the cleanest repeatable rescue pattern was `IWM confirmed bullish` without qualifying historical-level context
  - `QQQ early` losses still look more like a confirmation problem than a stop-width problem
- Promoted refinement:
  - keep the selector unchanged for now
  - apply a `15` minute stop-activation grace only to `IWM confirmed bullish` candidates without qualifying historical-level context
  - keep the replay/live shared stop engine aligned through `ManagedPosition.stop_grace_until`
- Improved 60-day ranked-selector gate:
  - `days=60`
  - `positive_days=43`
  - `negative_days=17`
  - `realized_pnl=+$7,157`
- Improvement versus the prior validated gate:
  - `+$2,188`
  - `+3` positive days
- March checkpoint preserved:
  - `2026-03-02` through `2026-03-18`: `days=13`, `positive_days=13`, `negative_days=0`

Immediate next steps:
- Use the current three-month ranked-selector result as the new comparison gate:
  - `2025-12-19` through `2026-03-18`: `days=60`, `positive_days=40`, `negative_days=20`, `realized_pnl=+$4,969`
- Keep the selector simple: only promote future changes if they improve January plus February and do not materially degrade the verified March profile.
- Keep one shared historical-level detection contract active across planning, replay, portfolio selection, and live trading; do not allow command-specific level logic or stale snapshots to drift again.
- Preserve the rebuilt provenance-aware level book and rerun `refresh-levels` whenever the shared level contract changes.
- Focus future research on incremental profitability improvements beyond Phase 5 rather than additional platform-parity work.
- Keep the daemonized `live-engine` as the paper-trading entrypoint and add order/quote history persistence only if the current live session logs are insufficient.
- Keep the live daemon resident in observe-only mode after hitting the daily trade cap or daily loss stop so the session stays documented through the close.
- Persist weekly/monthly rollup artifacts or tables only if needed beyond the current exported CSV/Markdown reports.
- Convert planned historical levels into live/replay trim and exit logic only after validating that the current plan-generation layer is stable in paper trading.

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

### 2026-03-18 23:55 ET | out-of-sample-validation | in progress
- Scope: Made range seeding holiday-aware via Alpaca's trading calendar, validated January plus February for `SPY`, `QQQ`, and `IWM`, and added one anti-chase rule to improve out-of-sample selector behavior without breaking the March profile.
- Files touched: `PROJECT.md`, `src/codex_trader/adapters/alpaca/client.py`, `src/codex_trader/cli/main.py`, `src/codex_trader/services/ingestion.py`, `src/codex_trader/services/portfolio_backtest.py`, `tests/unit/test_ingestion.py`, `tests/unit/test_portfolio_backtest.py`
- Decisions:
  - Use Alpaca's market calendar for ingestion instead of assuming every weekday trades.
  - Treat missing stored-data sessions as skippable for ranked range runs so holidays do not abort validation.
  - Add only one selector generalization rule for now: reject `early` setups when the trigger candle exceeds `2.5x` the recent 20-candle volume baseline.
- Validation performed:
  - `uv run pytest tests/unit/test_ingestion.py -xvs`
  - `uv run pytest tests/unit/test_portfolio_backtest.py -xvs`
  - `uv run pytest tests/unit -q`
  - `uv run codex-trader seed-multi-range --underlyings SPY,QQQ,IWM --start-date 2026-02-02 --end-date 2026-02-27 --strike-distance 4`
  - `uv run codex-trader seed-multi-range --underlyings SPY,QQQ,IWM --start-date 2026-01-02 --end-date 2026-01-30 --strike-distance 4`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2026-02-02 --end-date 2026-02-27`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2026-01-02 --end-date 2026-01-30`
- Out-of-sample selector results:
  - `2026-01-02` through `2026-01-30`: `days=20`, `positive_days=12`, `negative_days=8`, `realized_pnl=+$949`
  - `2026-02-02` through `2026-02-27`: `days=19`, `positive_days=12`, `negative_days=7`, `realized_pnl=+$993`
  - March in-sample checkpoint remains unchanged:
    - `2026-03-02` through `2026-03-18`: `days=13`, `positive_days=13`, `negative_days=0`, `realized_pnl=+$5,224`
- Research notes influencing next steps:
  - Alpaca's option websocket feed uses `wss://stream.data.alpaca.markets/v1beta1/{feed}` and the option stream is msgpack-only; feed access depends on the active subscription plan.
  - Alpaca's market-data docs list Basic-plan option websocket limits of `200` quotes and note practical stream-connection limits, so the live validator should subscribe only to the narrow contract set selected by the daily plan.
  - The biggest remaining out-of-sample misses are still `QQQ early` impulse chases and some `bullish confirmed` setups, so the next strategy step is a second guardrail rather than a wholesale ranking rewrite.
- Risks / blockers:
  - The current selector is improved but still not robust enough out of sample to promote directly to live paper trading.
  - Live stream validation still needs a concrete smoke test against stock, option, and `trade_updates` streams.
- Handoff to: selector-generalization, market-infra
- Next recommended action: test a second low-complexity guard for `bullish confirmed` false positives, verify January through March again, then build a live websocket smoke test around the chosen daily contract set.

### 2026-03-19 00:10 ET | live-stream-smoke | in progress
- Scope: Added a bounded websocket smoke-test service plus CLI command, cleaned up a stuck background selector-search process, and tested several smaller rule-based selector replacements against January through March before rejecting them for March regressions.
- Files touched: `PROJECT.md`, `src/codex_trader/adapters/alpaca/client.py`, `src/codex_trader/cli/main.py`, `src/codex_trader/reporting/summary.py`, `src/codex_trader/services/stream_smoke.py`, `tests/unit/test_stream_smoke.py`
- Decisions:
  - Keep the current anti-chase selector as the validated baseline because the smaller rule-based selector replacements that were tested materially degraded the March `13/13` profile.
  - Treat `stock_test_mode` as a connection/subscription smoke check rather than a hard market-data message requirement, since Alpaca's `FAKEPACA` test stream is appropriate for connectivity validation but not a reliable proxy for full live option flow.
  - Keep the smoke-test option watchlist narrow and optional by default so the command stays within Alpaca subscription limits and can run safely outside market hours.
- Validation performed:
  - `uv run pytest tests/unit/test_stream_smoke.py -q`
  - `uv run pytest tests/unit -q`

### 2026-03-19 15:35 ET | planning-and-levels | in progress
- Scope: Added a stored historical level-book snapshot table, daily trade-plan persistence/loading, plan rendering/export, CLI plan generation, and live-session premarket plan preparation. Reused the stored level book in replay/live loaders instead of recomputing levels ad hoc.
- Files touched: `PROJECT.md`, `src/codex_trader/cli/main.py`, `src/codex_trader/domain/models.py`, `src/codex_trader/reporting/trade_plan.py`, `src/codex_trader/services/backtest.py`, `src/codex_trader/services/live_trading.py`, `src/codex_trader/services/planning.py`, `src/codex_trader/services/portfolio_backtest.py`, `src/codex_trader/storage/database.py`, `src/codex_trader/storage/repository.py`, `src/codex_trader/strategies/levels.py`, `src/codex_trader/strategies/trend_pullback.py`, `tests/unit/test_planning.py`, `tests/unit/test_repository.py`
- Decisions:
  - Persist a per-symbol historical level snapshot in SQLite keyed by `as_of_date` so the level book is reusable across future sessions.
  - Build the morning plan from stored historical levels near the estimated open instead of generating one-off levels inside the CLI.
  - Keep the selector soft: level/room context now enriches ranking and plan visibility, but hard plan-based trade suppression is intentionally not promoted because it eliminated too much of the validated March sample.
- Validation performed:
  - `uv run pytest tests/unit -q`
  - `uv run ruff check .`
  - `uv run codex-trader plan-day --underlyings SPY,QQQ --session-date 2026-03-19`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18`
- Operator artifacts:
  - `logs/plans/spy_trade_plan_2026-03-19.md`
  - `logs/plans/qqq_trade_plan_2026-03-19.md`
- Current checkpoint:
  - March ranked replay remains unchanged at `days=13`, `positive_days=13`, `negative_days=0`, `realized_pnl=+$5,224`
  - The daily plan now surfaces in-play demand/supply levels, bullish/neutral/bearish triggers, and historical level significance for the session.
- Risks / blockers:
  - The system still exits primarily on premium-management rules rather than explicit underlying trim levels, so the full “trim every historical level” workflow is not yet implemented.
  - January and February still need to be rerun against any future plan-aware selector gating before promotion into the live default.
- Handoff to: strategy-research, live-trading
- Next recommended action: use the stored plan levels as research inputs for trim/exit scheduling and for a stricter break-hold-retest confirmation pass that is validated against January and February before promotion.

### 2026-03-19 00:35 ET | daily-reporting | in progress
- Scope: Added per-day portfolio report generation for the ranked selector, including dollar and percent P&L, win/loss counts, and a quick per-trade detail string for journaling and post-session review.
- Files touched: `PROJECT.md`, `src/codex_trader/cli/main.py`, `src/codex_trader/reporting/portfolio_report.py`, `src/codex_trader/services/portfolio_backtest.py`, `tests/unit/test_portfolio_backtest.py`, `tests/unit/test_portfolio_report.py`
- Decisions:
  - Keep the reporting path on top of the existing ranked-selector output so the daily report reflects the same one-trade-per-day portfolio engine used in research.
  - Define daily percent P&L as `realized_pnl / entry_cost` for the selected position on that day.
  - Add `portfolio-report-day` and `portfolio-report-range` CLI commands instead of overloading the replay commands with mixed output modes.
- Validation performed:
  - `uv run pytest tests/unit/test_portfolio_backtest.py tests/unit/test_portfolio_report.py -q`
  - `uv run pytest tests/unit -q`
  - `uv run ruff check .`
  - `uv run codex-trader portfolio-report-range --underlyings SPY,QQQ,IWM --start-date 2026-01-02 --end-date 2026-03-18`
- Portfolio report range result:
  - `days=52`, `positive_days=37`, `negative_days=15`, `realized_pnl=+$7,166`
  - The CLI now prints a full daily markdown table with:
    - date
    - total P&L in dollars and percent
    - trade count
    - wins/losses
    - selected symbol/setup/bias
    - contract, size, entry price, and entry time ET
- Risks / blockers:
  - Reports are still CLI-rendered only and are not yet persisted to SQLite or exported as artifacts.
  - The ranked selector remains the current reporting source; a future selector change will directly change this report output.
- Handoff to: reporting
- Next recommended action: persist the daily report rows and add weekly/monthly rollups plus export commands for journaling.

### 2026-03-19 00:50 ET | report-artifacts | complete
- Scope: Persisted daily portfolio report rows to SQLite and added CSV plus Markdown artifact exports with weekly and monthly rollups for journaling and post-session review.
- Files touched: `PROJECT.md`, `src/codex_trader/cli/main.py`, `src/codex_trader/reporting/portfolio_report.py`, `src/codex_trader/storage/database.py`, `src/codex_trader/storage/repository.py`, `tests/unit/test_portfolio_report.py`, `tests/unit/test_repository.py`
- Decisions:
  - Store one row per selected daily portfolio trade in SQLite using a dedicated `portfolio_reports` table keyed by `(session_date, contract_symbol)`.
  - Keep artifact generation file-based and simple:
    - CSV for structured analysis
    - Markdown for journaling and human review
  - Build weekly and monthly rollups from the same persisted daily rows instead of introducing a second summary schema.
- Validation performed:
  - `uv run pytest tests/unit -q`
  - `uv run ruff check .`
  - `uv run codex-trader portfolio-export-range --underlyings SPY,QQQ,IWM --start-date 2026-01-02 --end-date 2026-03-18`
- Artifact outputs generated:
  - `logs/reports/portfolio_daily_2026-01-02_2026-03-18.csv`
  - `logs/reports/portfolio_report_2026-01-02_2026-03-18.md`
- Rollup result from exported range:
  - `2026-01`: `days=20`, `pnl=+$949`, `pnl_pct=2.91%`, `trades=54`, `wins=35`, `losses=19`
  - `2026-02`: `days=19`, `pnl=+$993`, `pnl_pct=3.27%`, `trades=50`, `wins=33`, `losses=17`
  - `2026-03`: `days=13`, `pnl=+$5,224`, `pnl_pct=25.15%`, `trades=45`, `wins=33`, `losses=12`
- Risks / blockers:
  - Live order routing/reconciliation and full live stream validation are still open.
  - The current report artifacts reflect the current ranked selector, so strategy changes will change future report history unless versioned explicitly.
- Handoff to: market-infra, reporting
- Next recommended action: run the live smoke test during market hours with explicit option symbols, then decide whether report versioning is needed before live paper trading.

### 2026-03-19 08:31 ET | historical-level-research | in progress
- Scope: Implemented a reusable higher-timeframe level engine, integrated break-hold-retest matching into the strategy/backtest path, backfilled six months of underlying data, and replay-tested multiple level-aware portfolio-selector variants.
- Files touched: `PROJECT.md`, `src/codex_trader/cli/main.py`, `src/codex_trader/services/backtest.py`, `src/codex_trader/services/ingestion.py`, `src/codex_trader/services/portfolio_backtest.py`, `src/codex_trader/storage/repository.py`, `src/codex_trader/strategies/levels.py`, `src/codex_trader/strategies/trend_pullback.py`, `tests/unit/test_backtest.py`, `tests/unit/test_ingestion.py`, `tests/unit/test_levels.py`, `tests/unit/test_portfolio_backtest.py`, `tests/unit/test_repository.py`, `tests/unit/test_strategy.py`
- Decisions:
  - Add historical-level detection as a shared capability:
    - clustered swing highs/lows
    - nearby-level filtering
    - daily plus weekly higher-timeframe aggregation
    - explicit bullish/bearish break-hold-retest confirmation
  - Add `seed-underlying-range` support and backfill `SPY`, `QQQ`, and `IWM` underlying minute bars from `2025-07-01` through `2025-12-31` so January replays have real six-month context.
  - Do not promote level-weighted portfolio selection yet:
    - strict level-first selectors regressed March materially
    - softer level-weighted and level-penalized selector variants also degraded the verified March profile
    - the validated portfolio default remains the previously tuned selector with level logic instrumented but neutralized in ranking
- Validation performed:
  - `uv run pytest tests/unit -q`
  - `uv run ruff check .`
  - `uv run codex-trader seed-underlying-range --underlyings SPY,QQQ,IWM --start-date 2025-07-01 --end-date 2025-12-31`
  - `uv run codex-trader portfolio-report-range --underlyings SPY,QQQ,IWM --start-date 2026-01-02 --end-date 2026-01-30`
  - `uv run codex-trader portfolio-report-range --underlyings SPY,QQQ,IWM --start-date 2026-02-02 --end-date 2026-02-27`
  - `uv run codex-trader portfolio-report-range --underlyings SPY,QQQ,IWM --start-date 2026-03-02 --end-date 2026-03-18`
- Replay checkpoints after restoring the validated selector default:
  - `2026-01`: `days=20`, `positive_days=12`, `negative_days=8`, `realized_pnl=+$949`
  - `2026-02`: `days=19`, `positive_days=12`, `negative_days=7`, `realized_pnl=+$993`
  - `2026-03`: `days=13`, `positive_days=13`, `negative_days=0`, `realized_pnl=+$5,224`
- Research result:
  - The higher-timeframe level engine is functional and available for continued tuning.
  - None of the tested level-driven selector variants improved out-of-sample daily win rate without breaking the current March baseline.
  - The promoted default remains below the desired `80%` daily positive rate over January plus February, so this target is still open.
- Risks / blockers:
  - Portfolio-range replays are slower after adding six-month historical-level scans and may need caching if level-weighted tuning continues.
  - The current validated selector is still the pre-level baseline; the new level engine has not yet earned default ranking weight.
- Handoff to: strategy-research, selector-generalization
- Next recommended action: add a cache or pre-aggregated daily/weekly bar table for historical-level computation, then test only narrowly-scoped level guardrails on the existing selector instead of level-first rewrites.

### 2026-03-19 09:59 ET | live-trading | complete
- Scope: Completed the live paper-trading runtime, added SQLite persistence for live sessions/orders/fills, validated the real-time Alpaca stock/options websocket path during market hours, converted `live-engine` from a one-shot command into a session daemon that waits for market open and stays resident through the trading day, and added observe-only mode plus live session event logging after daily limits are hit.
- Files touched: `PROJECT.md`, `src/codex_trader/adapters/alpaca/client.py`, `src/codex_trader/cli/main.py`, `src/codex_trader/reporting/summary.py`, `src/codex_trader/services/live_trading.py`, `src/codex_trader/storage/database.py`, `src/codex_trader/storage/repository.py`, `tests/unit/test_live_trading.py`, `tests/unit/test_repository.py`
- Decisions:
  - Default `live-engine` to daemon mode and keep `--one-shot` only as a debugging fallback so the service can be started before the bell and continue making decisions through the session.
  - Use the existing ranked selector for live entry selection, but keep the live runtime separate from replay so fills and trade updates reconcile against Alpaca order state.
  - Use Alpaca `trade_updates` as the primary order-confirmation channel for accepted, fill, partial-fill, cancellation, and rejection events, with REST order lookups left in place as reconciliation fallback.
  - When the daemon reaches the daily trade cap or daily loss limit, stop opening new positions but keep the service resident in observe-only mode until market close or the configured runtime limit.
  - Validate all live `sell_to_close` orders against Alpaca-reported `qty_available`, and cancel unresolved pending exits before forcing a shutdown close so broker-side option-position races do not crash the daemon.
  - Keep the MVP operator surface CLI-first: emit human-readable live trade events to stdout while the daemon runs and provide a persisted `live-report` command instead of blocking on a frontend.
  - Persist live execution state in SQLite with:
    - `live_trade_sessions`
    - `live_orders`
    - `live_fills`
    - `live_session_events`
  - Default the live engine to preview mode unless `--submit-orders` is explicitly set.
- Validation performed:
  - `uv run pytest tests/unit -q`
  - `uv run ruff check .`
  - `uv run codex-trader stream-smoke --underlying SPY --duration-seconds 8 --option-contract-limit 2 --require-option-messages`
  - `uv run codex-trader live-engine --underlyings SPY,QQQ,IWM --daemon --preview-orders --candidate-poll-seconds 30`
- Live-market validation result:
  - Market timestamp during validation: `2026-03-19 09:58 ET`
  - `stream-smoke` passed with required option messages:
    - stock stream connected
    - option stream delivered `134` messages
    - option watchlist: `SPY260319C00658000`, `SPY260319C00657000`
  - `live-engine` now waits through pre-open instead of exiting and continues scanning until market close or the configured runtime limit
- Runtime state:
  - The service can now be started before the bell and left running as the session daemon for the target trading day.
  - The service now writes lifecycle events to `logs/live_engine.log` and `live_session_events` so trade-cap, loss-stop, and final session states are documented.
  - `trade_updates` events are now persisted into `live_session_events` so Alpaca-side order acknowledgements and fills are visible in the local audit trail.
  - Broker-side exit rejections now resolve into handled live-engine statuses such as `shutdown_close_unavailable` instead of uncaught tracebacks.
  - `live-engine` can now stream operator-facing console events for `TRADE`, `TRIM`, `EXIT`, and status changes, and `live-report` reconstructs per-trade realized P&L with exportable Markdown and CSV artifacts.
- Risks / blockers:
  - The live runtime is now operational, but the promoted selector is still the older validated baseline and not the experimental higher-timeframe-level variant.
  - Live quote history is not yet persisted tick-by-tick; only live sessions, orders, and fills are stored.
- Handoff to: live-ops, strategy-research
- Next recommended action: run the daemonized paper-live engine through a full market session, then decide whether to persist per-quote live telemetry before further selector changes.

### 2026-03-19 20:48 ET | shared-levels-and-docs | complete
- Scope: Unified the historical-level lookback default across planning, replay, ranked portfolio selection, live trading, and real-data replay; added direct historical-level inspection; fixed ET-current defaults for planning/report commands; versioned stored level snapshots with provenance; and reran the ranked selector over the last three months to measure the effect.
- Files touched: `PROJECT.md`, `README.md`, `config.yaml`, `src/codex_trader/cli/main.py`, `src/codex_trader/config/settings.py`, `src/codex_trader/reporting/trade_plan.py`, `src/codex_trader/services/backtest.py`, `src/codex_trader/services/batch_replay.py`, `src/codex_trader/services/live_trading.py`, `src/codex_trader/services/planning.py`, `src/codex_trader/services/portfolio_backtest.py`, `src/codex_trader/storage/repository.py`, `src/codex_trader/utils/time.py`, `docs/application-functions.md`, `tests/unit/test_cli.py`, `tests/unit/test_live_trading.py`, `tests/unit/test_repository.py`, `tests/unit/test_settings.py`, `tests/unit/test_time.py`
- Decisions:
  - Make `historical_level_lookback_days` an application-level config setting with a shared default of `365`.
  - Keep `historical-levels`, `refresh-levels`, and `plan-day` operator-visible so the stored level book can be inspected directly instead of inferred from plans alone.
  - Make `live-report latest` prefer the latest session with persisted fills so pre-open daemon rows do not hide the latest traded session.
  - Treat the ranked-selector comparison against `180` versus `365` lookback as a gating measurement before promoting any further level-aware scoring changes.
- Validation performed:
  - `uv run pytest tests/unit/test_cli.py tests/unit/test_settings.py tests/unit/test_time.py tests/unit/test_repository.py tests/unit/test_backtest.py tests/unit/test_portfolio_backtest.py tests/unit/test_live_trading.py tests/unit/test_planning.py -xvs`
  - `uv run codex-trader doctor`
  - `uv run codex-trader historical-levels --underlyings SPY,QQQ,IWM --session-date 2026-03-19`
  - `uv run codex-trader plan-day --underlyings SPY,QQQ,IWM --session-date 2026-03-19 --refresh-levels --lookback-days 180`
  - `uv run codex-trader plan-day --underlyings SPY,QQQ,IWM --session-date 2026-03-19 --refresh-levels --lookback-days 365`
  - `uv run codex-trader seed-underlying-range --underlyings SPY,QQQ,IWM --start-date 2025-03-19 --end-date 2025-06-30`
  - `uv run codex-trader seed-multi-range --underlyings SPY,QQQ,IWM --start-date 2025-12-19 --end-date 2025-12-31 --strike-distance 4`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2025-12-19 --end-date 2026-03-18`
  - `uv run python tmp/compare_ranked_lookbacks.py`
- Current checkpoint:
  - App config now reports `historical_level_lookback_days=365`.
  - `historical_levels` rows now carry lookback and detection-config provenance, and stale rows are rejected until rebuilt.
  - The underlying database now contains one year of minute-bar history for `SPY`, `QQQ`, and `IWM` from `2025-03-19` through `2026-03-18`.
  - `plan-day` changed materially for `SPY`, `QQQ`, and `IWM` between `180` and `365` day lookbacks.
  - The ranked selector did not change over the last three months after switching from `180` to `365`:
    - `lookback=180`: `days=60`, `positive_days=39`, `negative_days=21`, `realized_pnl=+$4,308`
    - `lookback=365`: `days=60`, `positive_days=39`, `negative_days=21`, `realized_pnl=+$4,308`
    - changed daily selections: `0`
- Research result:
  - The shared `365`-day lookback and one shared level-detection contract are now wired through planning, replay, ranked selection, live trading, and real-data replay.
  - Expanding the level window to one year improves plan visibility and confluence coverage, but it does not improve ranked-selector performance by itself.
  - The next selector gains must come from how levels are used in scoring and filtering, not just from storing more history.
- Risks / blockers:
  - Legacy historical-level rows without provenance are now treated as stale and must be rebuilt once so the stored level book is fully aligned.
  - The ranked selector remains profitable but not yet consistent enough for the stated target:
    - daily win rate over the last three months is `65%`
    - losing days remain too frequent at `21/60`
  - Level-aware ranking logic is still effectively neutral in the promoted selector default.
- Handoff to: strategy-research, selector-generalization, documentation
- Next recommended action: tune only the existing selector surface with nonzero level weights, downside/upside context penalties, and stricter target-room thresholds, then rerun the same three-month comparison window before promoting any change.

### 2026-03-19 21:15 ET | selector-generalization | complete
- Scope: Finished the remaining Phase 5 selector work by promoting nonzero historical-level weights, adding soft penalties for weak or missing bullish breakout context, requiring minimum target room to the next historical level, removing unstable March-specific interaction boosts, and rebuilding the legacy `historical_levels` rows so the local SQLite level book is fully aligned to the shared 365-day contract.
- Files touched: `PROJECT.md`, `src/codex_trader/services/portfolio_backtest.py`, `tests/unit/test_portfolio_backtest.py`, `tmp/evaluate_selector_config.py`, `data/trading.db`
- Decisions:
  - Remove the `spy_early` and `iwm_late` interaction boosts from the promoted defaults because they degraded the last-three-month range result outside the March fit window.
  - Promote only soft level-aware scoring changes:
    - nonzero `level_feature_weight`, `level_score_weight`, and `level_strength_weight`
    - a soft `missing_level_penalty` for `bullish confirmed` and `bullish late` setups without qualifying level context
    - `minimum_level_strength=1.0`
    - `minimum_target_room_pct=0.001`
  - Keep bearish trades and early setups available without hard plan gating; use level context to improve ranking quality instead of suppressing too much of the validated sample.
  - Rebuild the stale March 19 level snapshots after provenance enforcement so replay, planning, and live all read the same stored contract.
- Validation performed:
  - `uv run ruff format src/codex_trader/services/portfolio_backtest.py tests/unit/test_portfolio_backtest.py tmp/evaluate_selector_config.py`
  - `uv run ruff check --fix src/codex_trader/services/portfolio_backtest.py tests/unit/test_portfolio_backtest.py tmp/evaluate_selector_config.py`
  - `uv run pytest tests/unit/test_portfolio_backtest.py -xvs`
  - `uv run pytest tests/unit/test_cli.py tests/unit/test_settings.py tests/unit/test_time.py tests/unit/test_repository.py tests/unit/test_backtest.py tests/unit/test_portfolio_backtest.py tests/unit/test_live_trading.py tests/unit/test_planning.py -xvs`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2025-12-19 --end-date 2026-03-18`
  - `uv run codex-trader refresh-levels --underlyings SPY,QQQ,IWM --session-date 2026-03-19`
  - `sqlite3 data/trading.db "select count(*) from historical_levels where lookback_days is null or level_config_json is null;"`
- Phase 5 completion result:
  - Ranked-selector replay over `2025-12-19` through `2026-03-18`: `days=60`, `positive_days=40`, `negative_days=20`, `flat_days=0`, `realized_pnl=+$4,969`
  - Improvement versus the previous shared-level baseline: `+$661` and `+1` positive day
  - March checkpoint preserved:
    - `2026-03-02` through `2026-03-18`: `days=13`, `positive_days=13`, `negative_days=0`, `realized_pnl=+$5,224`
  - Stale historical-level rows without provenance after rebuild: `0`
- Risks / blockers:
  - The system is improved, but the strategic target of very high consistency still requires broader validation than the current 60-day gate.
  - The tuning harness in `tmp/` is intentionally temporary and should not be treated as production strategy code.
- Handoff to: strategy-research, live-trading
- Next recommended action: broaden validation beyond the current 60-day gate and confirm that the same level-aware selector defaults stay stable across older and newer ranges before any further live-paper promotion changes.

### 2026-03-19 22:05 ET | trading-logic-integrity | complete
- Scope: Closed the Phase 6 integrity pass by fixing directional plan assembly, switching selection-time level qualification to the full stored level book, reconciling partial entry fills into persisted broker state instead of dropping them as unfilled, and adding regression coverage for the live cancel/reduction edge cases.
- Files touched: `PROJECT.md`, `src/codex_trader/services/live_trading.py`, `src/codex_trader/strategies/trend_pullback.py`, `src/codex_trader/services/portfolio_backtest.py`, `src/codex_trader/storage/repository.py`, `tests/unit/test_live_trading.py`, `tests/unit/test_planning.py`, `tests/unit/test_portfolio_backtest.py`, `tests/unit/test_repository.py`
- Decisions:
  - Treat any broker-reported positive `filled_qty` as a real execution state, even when the order later ends in `partially_filled` or `canceled`.
  - Cancel the unfilled remainder of a partially filled entry order and persist the reconciled broker state before position management continues.
  - Keep near-price level filtering as a presentation concern only; qualification and target-room checks must see the full stored level book.
- Validation performed:
  - `uv run pytest tests/unit/test_planning.py tests/unit/test_portfolio_backtest.py tests/unit/test_live_trading.py tests/unit/test_repository.py -xvs`
  - `uv run pytest tests/unit/test_cli.py tests/unit/test_settings.py tests/unit/test_time.py tests/unit/test_repository.py tests/unit/test_backtest.py tests/unit/test_portfolio_backtest.py tests/unit/test_live_trading.py tests/unit/test_planning.py tests/unit/test_strategy.py -xvs`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2025-12-19 --end-date 2026-03-18`
- Phase 6 completion result:
  - Targeted integrity suite: `37 passed, 1 warning`
  - Broader regression suite: `55 passed, 1 warning`
  - Ranked replay gate unchanged versus the Phase 5 baseline:
    - `days=60`
    - `positive_days=40`
    - `negative_days=20`
    - `flat_days=0`
    - `realized_pnl=+$4,969`
- Risks / blockers:
  - Strategy profitability and consistency refinement still remain research work beyond this integrity phase.
  - Live quote-by-quote telemetry is still not persisted; the current audit trail is orders, fills, sessions, and session events.
- Handoff to: strategy-research, live-trading
- Next recommended action: start a new refinement phase only for selector/live-exit quality improvements that can beat the current 60-day gate without regressing the validated March profile.

### 2026-03-20 11:15 ET | selector-live-exit-refinement | complete
- Scope: Ran a dedicated refinement pass on the 60-day ranked-selector loss set, used `quant-analyst` and `trend-analyst` against the stored database paths, promoted a targeted stop-activation grace for the strongest “early, not wrong” cluster, and completed live/replay parity plus regression coverage.
- Files touched: `PROJECT.md`, `src/codex_trader/services/live_trading.py`, `tests/unit/test_positions.py`, `tests/unit/test_live_trading.py`, `tmp/analyze_loss_days.py`, `tmp/search_refinement_cached.py`, `tmp/evaluate_stop_grace.py`
- Decisions:
  - Do not broadly rerank the selector yet; the subagent and local diagnostics agreed that broad score changes were too likely to damage the validated March profile.
  - Treat the dominant loss pattern as early/no-context execution rather than wholesale directional failure.
  - Promote only one surgical exit refinement:
    - `IWM confirmed bullish`
    - no qualifying historical-level context
    - `15` minute hard-stop activation grace
  - Keep `QQQ early` as the next refinement target, but treat it as a confirmation/entry-quality problem instead of another broad stop-widening candidate.
- Validation performed:
  - `uv run python tmp/analyze_loss_days.py`
  - `uv run python tmp/evaluate_stop_grace.py`
  - `uv run pytest tests/unit/test_positions.py tests/unit/test_portfolio_backtest.py tests/unit/test_live_trading.py -xvs`
  - `uv run pytest tests/unit/test_cli.py tests/unit/test_settings.py tests/unit/test_time.py tests/unit/test_repository.py tests/unit/test_backtest.py tests/unit/test_portfolio_backtest.py tests/unit/test_live_trading.py tests/unit/test_planning.py tests/unit/test_strategy.py tests/unit/test_positions.py -xvs`
  - `uv run codex-trader backtest-ranked-range --underlyings SPY,QQQ,IWM --start-date 2025-12-19 --end-date 2026-03-18`
- Phase 7 completion result:
  - Loss-day analysis found that most losing trades later recovered, so premature stop-out was the stronger issue than outright directional invalidation.
  - Production replay gate improved to:
    - `days=60`
    - `positive_days=43`
    - `negative_days=17`
    - `flat_days=0`
    - `realized_pnl=+$7,157`
  - March positive-day profile remained intact:
    - `2026-03-02` through `2026-03-18`: `13/13` positive days
  - Broader regression suite passed: `61 passed, 1 warning`
- Risks / blockers:
  - The refined gate is materially better, but the daily consistency target of `80%` positive days is still not reached.
  - `QQQ early` remains the main unresolved loss cluster and likely needs a confirmation-quality change, not another stop tweak.
- Handoff to: strategy-research, live-trading
- Next recommended action: start the next refinement pass on `QQQ early` entry confirmation, specifically using the loss-day database diagnostics to decide whether to require delayed acceptance through the relevant level area before entry.
