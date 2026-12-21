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
1. **Bootstrap**: Run `./script/bootstrap` first if `.venv` or dev tools (`pre-commit`, `ruff`, `ty`, `freezegun`) are missing (e.g., in a new git worktree) instead of working around missing tools.
2. **Implement**: Make your changes to the code.
3. **Lint**: Run `./script/lint` before committing to catch `ruff`, `ty`, `codespell`, and `yamllint` issues locally.
4. **Test & Coverage**: Run `./script/test` (or `./script/test --cov=ical --cov-report=term-missing` to check patch coverage locally before pushing).

### Notes
- All scripts live in `script/` and are designed to be run from the project root.
- Scripts automatically use `uv` when installed and fall back to `python3`/`pip`/`pytest`/`pre-commit` otherwise.
