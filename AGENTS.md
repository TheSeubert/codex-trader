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
