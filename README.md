# codex-trader

`codex-trader` is a CLI-first Python trading system for single-leg `0DTE` options on `SPY`, `QQQ`, and `IWM`.

It keeps one shared technical-analysis foundation across:

- historical level generation
- daily trade planning
- stored-data replay backtesting
- ranked one-trade-per-day portfolio selection
- live paper trading and reporting

## Current status

- Platform, ingestion, replay, reporting, and live paper-trading infrastructure are in place.
- Historical levels now use a shared `365`-day lookback across planning, replay, ranked selection, and live trading, with snapshot provenance used to rebuild stale rows after contract changes.
- Planning and day-report commands now default to the current ET session date, and `live-report latest` resolves to the latest session with persisted fills.
- The ranked selector remains profitable over the latest verified three-month window, but consistency is still below the desired target:
  - `2025-12-19` through `2026-03-18`
  - `days=60`
  - `positive_days=39`
  - `negative_days=21`
  - `realized_pnl=+$4,308.00`

## Local setup

1. Create the virtual environment:

```bash
uv venv --python 3.14.3
```

2. Install dependencies:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv pip install -e ".[dev]"
```

3. Create `config.yaml`:

```yaml
alpaca_key: your-paper-key
alpaca_secret: your-paper-secret
alpaca_paper: true
historical_level_lookback_days: 365
```

4. Initialize the database:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader init-db
```

5. Verify the active configuration:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader doctor
```

## Usage

### Platform and config

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader doctor
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader init-db
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader alpaca-check
```

### Historical data ingestion

Seed one underlying session:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader seed-session \
  --underlying SPY \
  --session-date 2026-03-18 \
  --strike-distance 3
```

Seed underlying history only:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader seed-underlying-range \
  --underlyings SPY,QQQ,IWM \
  --start-date 2025-03-19 \
  --end-date 2026-03-18
```

Seed replay-ready option sessions:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader seed-multi-range \
  --underlyings SPY,QQQ,IWM \
  --start-date 2026-01-02 \
  --end-date 2026-03-18 \
  --strike-distance 4
```

### Levels and planning

Refresh stored higher-timeframe levels:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader refresh-levels \
  --underlyings SPY,QQQ,IWM \
  --session-date 2026-03-19
```

Inspect stored levels directly:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader historical-levels \
  --underlyings SPY,QQQ,IWM \
  --session-date 2026-03-19
```

Build daily plans:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader plan-day \
  --underlyings SPY,QQQ,IWM \
  --session-date 2026-03-19 \
  --refresh-levels
```

### Replay and ranked research

Run a direct Alpaca-backed replay:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-session \
  --underlying SPY \
  --session-date 2026-03-18
```

Run a stored replay:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-stored-session \
  --underlying SPY \
  --session-date 2026-03-18
```

Run the ranked portfolio selector over a range:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader backtest-ranked-range \
  --underlyings SPY,QQQ,IWM \
  --start-date 2025-12-19 \
  --end-date 2026-03-18
```

Standardized replay integration testing for daily inspection, monthly gates, and loss-day review is documented in [docs/replay-integration-testing.md](/Users/justin/Projects/codex-trader/docs/replay-integration-testing.md) and implemented in `scripts/replay_integration.py`.

### Reporting

Render one day of ranked-selector portfolio output:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader portfolio-report-day \
  --underlyings SPY,QQQ,IWM
```

`portfolio-report-day` defaults to the current ET date when `--session-date` is omitted.

Export daily plus weekly/monthly report artifacts:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader portfolio-export-range \
  --underlyings SPY,QQQ,IWM \
  --start-date 2026-01-02 \
  --end-date 2026-03-18
```

### Live paper trading

Smoke-test the live streams:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader stream-smoke \
  --underlying SPY \
  --duration-seconds 8 \
  --option-contract-limit 2 \
  --require-option-messages
```

Run the live engine in preview mode:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader live-engine \
  --underlyings SPY,QQQ,IWM \
  --daemon \
  --preview-orders
```

Render the latest persisted live-trading report:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader live-report --session-id latest --no-export
```

Force the shutdown-close ladder path in paper mode, then validate broker/DB parity:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader live-validate-exit \
  --run-engine \
  --underlyings SPY \
  --wait-for-candidate-seconds 300 \
  --manage-position-seconds 0

UV_CACHE_DIR=/tmp/uv-cache uv run codex-trader live-audit --session-id latest
```

`live-report --session-id latest` prefers the latest traded session with fills so pre-open daemon rows do not mask the last completed session.
`live-validate-exit` is the purpose-built paper validation run for the shutdown-close ladder. `live-audit` is the inspect-only parity check against the latest or specified session.

## Documentation

- Function breakdown: [docs/application-functions.md](docs/application-functions.md)
- Project status and work log: [PROJECT.md](PROJECT.md)

## Current refinement focus

The next selector-improvement pass is intentionally narrow:

- turn on nonzero level weights in `PortfolioSelectorConfig`
- penalize trades with weak or missing downside/upside level context
- require more target room to the next historical level before selection

Any change must beat the current baseline without breaking the validated March profile.
