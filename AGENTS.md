# AGENTS instructions

## Environment Setup

- Python `3.14.3` is provided by `pyenv`
- Install and always use python venv: `uv venv`
- Install python pip packages using: `uv pip`
- **Never run pytest or python commands directly on the host** — always use `uv`.
- Place temporary scripts in `tmp/`

## Commands

`<target_branch>` is the branch the PR will be merged into — usually `main`.

- **Run a single test:** `uv run pytest path/to/test.py::TestClass::test_method -xvs`
- **Run a test file:** `uv run pytest path/to/test.py -xvs`
- **Run all tests in package:** `uv run pytest path/to/package -xvs`
- **Run a Python script:** `uv run python dev/my_script.py`


SQLite is the default database backend. 

## Repository Structure

UV workspace monorepo. Organize as you see fit in a logical manner, example:

- `data/`: databases and persistent storage, excluded by gitignore
- `logs/`: logs for any services or scripts, exclided by gitignore
- `api/`: api backend code, if present
- `frontend/`: frontend code, if present
- `tests/`: testing framework
- `docs/`: documentation in Markdown format
- `tmp/`: temporary build files or testing material, excluded by gitignore
- `scripts/`: project scripts for various tasks or management purposes



# Shared libraries

- shared libraries provide implementation of some common utilities like logging, configuration where the code should be reused in different distributions (potentially in different versions)
- each of the libraries has it's own src, tests, pyproject.toml and dependencies
- tests for the libraries (internal) are in the shared distribution's test and can be run from the shared distributions
- tests of the consumers using the shared libraries are present in the distributions that use the libraries and can be run from there

## Coding Standards

- **Always format and check Python files with ruff immediately after writing or editing them:** `uv run ruff format <file_path>` and `uv run ruff check --fix <file_path>`. Do this for every Python file you create or modify, before moving on to the next step.
- No `assert` in production code.
- Imports at top of file. Valid exceptions: circular imports, lazy loading for worker isolation, `TYPE_CHECKING` blocks.
- DRY coding standards and code reusability across api, frontend. scripts or other areas to promote standardization of the most common tasks.


## Testing Standards

- Add tests for new behavior — cover success, failure, and edge cases.
- Use pytest patterns, not `unittest.TestCase`.
- Use `spec`/`autospec` when mocking.
- Use `time_machine` for time-dependent tests.
- Use `@pytest.mark.parametrize` for multiple similar inputs.


## Commits and PRs

Write commit messages focused on user impact, not implementation details.

- **Good:** `Fix airflow dags test command failure without serialized Dags`
- **Good:** `UI: Fix Grid view not refreshing after task actions`
- **Bad:** `Initialize DAG bundles in CLI get_dag function`

While in development pre MVP phase, we can commit directly to main once a feature branch is fully stable.
This is for code maintenance and hygine.

## Boundaries

- **Ask first**
  - New dependencies with broad impact.
  - Destructive data or migration changes.
- **Never**
  - Commit secrets, credentials, or tokens.
  - Edit generated files by hand when a generation workflow exists.
  - Use destructive git operations unless explicitly requested.

## Recommended Subagents

Local agent definitions are available in `/Users/justin/.codex/agents`. For this repository, the most effective roles are below.

### Core execution roles

- `code-mapper`: Use first for non-trivial changes. Best for tracing CLI -> service -> repository -> broker/data adapter paths before editing.
- `python-pro`: Use for scoped Python implementation in `src/` and `tests/`. Best default write-capable specialist for services, adapters, reporting, and storage fixes.
- `code-reviewer`: Use after non-trivial changes, especially live-engine, replay, database, and order-state work. Best for regression, state-machine, and maintainability review.
- `reviewer`: Use for stricter PR-style correctness/security review when the main need is findings, not design discussion.

### Trading and strategy roles

- `quant-analyst`: Use for replay analysis, P&L decomposition, loss-day review, selector tuning, and risk/reward threshold evaluation.
- `trend-analyst`: Use for evaluating level relevance, trade-plan quality, early-vs-wrong trade behavior, and price-action alignment with the strategy.
- `risk-manager`: Use for live-trading safety, shutdown-close logic, residual-position handling, order-replace logic, and operational/financial risk review.
- `research-analyst`: Use for deeper investigation when the question crosses strategy logic, implementation behavior, and evidence synthesis.
- `data-researcher`: Use when the work is mainly about metrics, dataset quality, coverage gaps, or evidence-backed quantitative questions.

### Workflow and planning roles

- `context-manager`: Use before delegating a large task so downstream agents share the same repo constraints, file anchors, and assumptions.
- `project-manager`: Use for turning broad goals into sequenced implementation tasks and for updating `PROJECT.md` with realistic completion state.
- `workflow-orchestrator`: Use when a task needs a staged plan across discovery, implementation, validation, and integration.
- `agent-organizer`: Use when the main problem is choosing the right subagents and separating boundaries cleanly.
- `task-distributor`: Use when one large objective needs to be split into concrete parallel sub-tasks with explicit ownership.

### Targeted specialists

- `cli-developer`: Use for `typer` command UX, flag/default behavior, output contracts, and shell-facing workflow changes.
- `documentation-engineer`: Use for `README.md`, `PROJECT.md`, `docs/`, and operator workflow documentation that must stay aligned to current code.
- `docs-researcher`: Use when external API/framework behavior must be verified from official docs before coding.
- `error-detective`: Use for log/trace analysis on a single failure path.
- `error-coordinator`: Use when several failures may share one root cause and need triage before implementation.
- `websocket-engineer`: Use for Alpaca stream lifecycle, subscription, reconnect, ordering, and trade-update/quote stream correctness.
- `tooling-engineer`: Use for local scripts, validation commands, automation glue, and developer workflow utilities.
- `sql-pro`: Use for SQLite schema, migrations, query correctness, and reporting/backfill SQL review.

### Repo-specific defaults

- Start with `code-mapper` before changing live trading, replay, storage, or reporting logic.
- Prefer `python-pro` for implementation once the owning path is known.
- Use `code-reviewer` on any change touching order management, fills, session state, or database persistence.
- Use `quant-analyst` plus `trend-analyst` together for strategy refinement and loss-day analysis.
- Use `risk-manager` whenever a change can affect real-money behavior, open-position handling, or broker parity.
- Use `workflow-orchestrator` or `project-manager` when a task spans research, code changes, tests, and documentation.

### Low-priority for this repo

- UI-focused roles such as `ui-designer`, `ui-fixer`, and `ux-researcher` are only useful if a frontend/operator dashboard becomes part of the repo.
- `api-designer` and `backend-developer` are lower priority unless this project grows a service/API boundary beyond the current CLI-first architecture.
