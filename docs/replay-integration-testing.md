# Replay Integration Testing

This document standardizes how replay logic is validated in this repository.

The goal is to replace ad hoc `tmp/` experimentation with one repeatable workflow for:

- single-day replay inspection
- monthly and multi-month replay gates
- loss-day diagnostics for strategy refinement

The supported entrypoint is:

```bash
uv run python scripts/replay_integration.py <workflow> ...
```

Artifacts are written under `tmp/replay_integration/` by default so every run leaves a reproducible trail.

## Why This Exists

The project has been using a mix of temporary scripts in `tmp/`:

- `tmp/analyze_loss_days.py`
- `tmp/evaluate_stop_grace.py`
- `tmp/evaluate_selector_config.py`
- `tmp/compare_ranked_lookbacks.py`

Those scripts were useful for one-off research, but they were not a stable testing process. The standardized integration workflow moves the recurring parts into `scripts/` and documents how they should be used during daily validation and trading-logic refinement.

## Standard Workflows

### 1. Daily replay inspection

Use this when validating one specific session, especially after:

- strategy changes
- level-book changes
- selector scoring changes
- stop/exit-management changes

Command:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py daily \
  --session-date 2026-03-19 \
  --underlyings SPY,QQQ,IWM
```

Default artifact location:

```text
tmp/replay_integration/daily/2026-03-19/
```

Artifacts:

- `summary.txt`
  - selected trade summary
  - best same-day candidate
  - best profitable alternative, if any
- `selected_run.json`
  - selected run plus chosen-candidate diagnostics
- `candidates.json`
  - all replayable candidates for the day, ranked by selector score
- `candidates.tsv`
  - quick spreadsheet-friendly candidate table

Use this workflow to answer:

- Did the selector choose the intended trade?
- Was the day’s losing trade actually wrong, or just early?
- Was there a clearly better profitable candidate on the same day?
- Did level context improve or degrade the selected trade?

### 2. Monthly or range replay gate

Use this as the standard integration gate after any non-trivial change.

Command:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py monthly \
  --start-date 2025-12-19 \
  --end-date 2026-03-18 \
  --underlyings SPY,QQQ,IWM
```

For one-month windows:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py monthly \
  --start-date 2026-03-02 \
  --end-date 2026-03-31 \
  --underlyings SPY,QQQ,IWM
```

Default artifact location:

```text
tmp/replay_integration/monthly/<start>_<end>/
```

Artifacts:

- `summary.txt`
  - range summary
  - number of loss days
  - explicit loss-date list
- `daily_report.md`
  - markdown table for day-by-day review
- `monthly_report.md`
  - markdown table for month rollups
- `daily_report.csv`
  - spreadsheet export of day-level runs
- `monthly_report.csv`
  - spreadsheet export of monthly aggregates
- `runs.json`
  - structured run output for comparisons and journaling

This is the main integration gate for strategy changes. Use the same date window each time when comparing variants.

Recommended windows:

- current-session validation: one day
- current-month stability: current month-to-date
- regression gate: `2025-12-19` through `2026-03-18`

Minimum questions this gate should answer:

- Did total realized P&L improve, hold, or regress?
- Did positive-day count improve, hold, or regress?
- Did a change help one month while breaking another?
- Did the validated March profile remain intact?

### 3. Loss-day replay review

Use this after the monthly/range gate whenever negative days remain or increase.

Command:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py losses \
  --start-date 2025-12-19 \
  --end-date 2026-03-18 \
  --underlyings SPY,QQQ,IWM
```

Default artifact location:

```text
tmp/replay_integration/losses/<start>_<end>/
```

Artifacts:

- `summary.txt`
  - number of negative days
  - explicit negative-date list
- `loss_day_analysis.json`
  - full selected-run and candidate diagnostics for each loss day
- `loss_day_details.tsv`
  - flattened table for spreadsheet analysis

This workflow is for refinement, not just reporting.

It is the standard way to inspect:

- selected losing trade
- higher-scoring alternatives
- profitable alternatives
- MFE and MAE
- hold-to-close outcome
- level context and level score
- whether the failure was wrong-direction, early-entry, weak context, or poor exit management

## Standard Refinement Loop

Use this process whenever refining selector logic, levels, or exits:

1. Run the range gate on the current baseline.
2. Save or note the baseline summary.
3. Run the loss review on the same date window.
4. Classify losses into buckets:
   - wrong direction
   - early but ultimately right
   - weak or missing level context
   - poor target room
   - stop/exit management issue
5. Make one narrow strategy change.
6. Re-run the same monthly/range gate.
7. Re-run the loss review if the change affects losing days.
8. Promote the change only if it improves the gate without breaking the validated profile.

Do not tune from one day alone. Use daily inspection to understand a session, but always validate promotions on the range gate.

## Standard Comparison Rules

For every proposed trading-logic change:

- keep the same date window for baseline and candidate
- keep the same underlying set
- compare day count, positive days, negative days, and realized P&L
- inspect every newly negative day
- inspect every previously negative day that improved

Prefer small, explainable changes over large retunes.

Examples:

- level-book lookback change
- selector weight change
- minimum target-room rule
- missing-level penalty
- stop-grace change
- exit-ladder logic change

## Interpreting Losses

Loss review is not only about finding bad trades. It is also about understanding trade quality.

Use these heuristics:

- `wrong`
  - poor MFE
  - weak price confirmation
  - poor hold-to-close result
  - better same-day alternatives exist
- `early`
  - meaningful MFE after entry
  - hold-to-close improved materially
  - stop-out happened before planned directional move completed
- `weak context`
  - low level strength
  - poor level score
  - missing qualifying level context
- `exit issue`
  - trade became profitable enough but gave back too much
  - hold-to-close or later trim path materially beats actual result

The objective is to promote only changes that fix repeated failure classes.

## Output Discipline

All standardized replay integration artifacts should live under:

```text
tmp/replay_integration/
```

Use:

- `daily/`
- `monthly/`
- `losses/`

Ad hoc research can still happen in `tmp/`, but if it becomes part of the recurring validation process it should be moved into `scripts/` and documented here.

## Recommended Operating Routine

### Daily

Run after strategy, selector, or level changes that need immediate spot-checking:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py daily \
  --session-date 2026-03-19
```

### Monthly

Run after any candidate refinement before promoting it:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py monthly \
  --start-date 2026-03-02 \
  --end-date 2026-03-31
```

### Regression gate

Run before considering a refinement complete:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py monthly \
  --start-date 2025-12-19 \
  --end-date 2026-03-18
```

### Loss review

Run after the regression gate whenever negative days remain:

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python scripts/replay_integration.py losses \
  --start-date 2025-12-19 \
  --end-date 2026-03-18
```

## Relationship To Unit Tests

Unit tests validate implementation correctness and regression safety for:

- selector logic
- replay engine behavior
- live order handling
- persistence

These replay integration workflows validate system behavior over real stored market sessions. They are the bridge between code correctness and trading-logic quality.

Both are required:

- unit tests prove code behavior
- integration replay testing proves strategy behavior
