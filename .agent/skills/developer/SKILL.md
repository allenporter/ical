---
name: project_development
description: Use standardized scripts to bootstrap the ical environment, run tests with coverage, and run all CI linters locally.
---

# Project Development Skill

This skill teaches you how to interact with the `ical` codebase using standardized scripts, following the "Scripts to Rule Them All" pattern.

## Core Scripts

| Script | When to use |
| :--- | :--- |
| `script/bootstrap` | In a fresh clone, a new git worktree without `.venv`, or when dependencies change. |
| `script/setup` | When setting up and activating a virtual environment before development. |
| `script/test` | Before submitting changes or to verify functionality (forwards args to `pytest`). |
| `script/lint` | Before committing — runs `pre-commit run --all-files` (`ruff`, `ty`, `codespell`, `yamllint`). |
| `script/update` | When the repo is stale and there are changes to sync down from git. |

## Usage Patterns

### Standard Development Flow
1. **Bootstrap**: Run `./script/bootstrap` first if `.venv` is missing, dev tools (`pre-commit`, `ruff`, `ty`, `freezegun`, `pytest-benchmark`) are missing, or tool versions are skewed (e.g., `pytest: unrecognized arguments: --benchmark-skip`, `syrupy` snapshot formatting diffs, or `ruff` version mismatch with `requirements_dev.txt` / `.pre-commit-config.yaml`).
2. **Implement**: Make your changes to the code.
3. **Lint**: Run `./script/lint` before committing to catch `ruff`, `ty`, `codespell`, and `yamllint` issues locally.
4. **Test & Coverage**: Run `./script/test` (or `./script/test --cov=ical --cov-report=term-missing` to check patch coverage locally before pushing).
5. **Benchmarks**: Benchmarks are skipped by default in `pytest.ini`; run them explicitly with `./script/test <test_file> --benchmark-only --benchmark-columns=min,mean,median,rounds`.

### Guardrails
- **Do not bypass `script/*`**: Always run `./script/lint` and `./script/test` instead of calling system-installed `ruff`, `ty`, or `pytest` directly. System binaries frequently lag behind the versions pinned in `requirements_dev.txt` and `.pre-commit-config.yaml`.
- **Never work around environment drift**: Do not pass ad-hoc overrides like `pytest -o addopts=""` or exclude failing snapshot tests to mask outdated dependencies. Fix the environment with `./script/bootstrap` (or report the blocker).
- **Non-login shell `PATH`**: If `uv` or `pre-commit` is not found in a fresh shell, prepend `.venv/bin` and `$HOME/.local/bin` to `PATH` before running `./script/*`.
- **Revert incidental `uv.lock` diffs**: Running `uv run` via `./script/*` can modify `uv.lock`; revert it with `git checkout -- uv.lock` before committing unless intentionally updating dependencies.

### Notes
- All scripts live in `script/` and are designed to be run from the project root.
- Scripts automatically use `uv` when installed and fall back to `python3`/`pip`/`pytest`/`pre-commit` otherwise.
