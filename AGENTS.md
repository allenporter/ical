# Engineering & PR Hygiene

## 1. Keep PRs Focused on One Cohesive Change
- Each PR should solve one logical problem and stand on its own.
- Do not bundle unrelated prerequisites for future work or drive-by refactors into an open PR; split independent changes into separate PRs.
- Prefer landing small, independently reviewable PRs over large multi-concern batches.

## 2. Check Current State Before Editing or Rebasing
- Before modifying or rebasing an existing branch or PR, check:
  - recent commits on the default branch (if part of the PR is already landed or conflicts with a merged decision, drop the superseded changes or flag the conflict to the user before proceeding),
  - overlapping open PRs (summarize the overlap and ask the user whether to build on, merge first, or supersede them rather than silently duplicating the work), and
  - all comments and review threads on the PR (address unresolved feedback or confirm behavioral tradeoffs with the user before pushing).

## 3. Prefer Minimal, Idiomatic Changes
- Keep diffs tight: avoid reformatting unrelated docstrings or comments, and avoid adding speculative behavior or formats that neither the specification nor callers require.
- Prefer direct attribute access and accurate type annotations over defensive `getattr(...)` or unreachable fallback branches.
- Fix the underlying types or design rather than adding `# type: ignore`, `# pylint: disable`, or `# noqa` suppressions (especially `protected-access`).
- Prefer straightforward `if` statements over dense multi-line expressions.
- Before pushing, review the full diff for silent fallbacks, dead state, or simplifiable APIs, and run `script/lint` (or available linters/formatters; if `ruff` is unavailable locally, check line wrapping and style manually).

## 4. Write Focused, Self-Contained Tests
- Every PR must include tests for its own changes in the matching test module named for the module under test (e.g., `foo.py` -> `test_foo.py`, rather than creating ad-hoc feature files like `test_foo_bar_baz.py`).
- Keep each test method minimal and focused on a single behavior; avoid test methods that bundle multiple separable scenarios.
- Use `@pytest.mark.parametrize` (with readable IDs) where appropriate for input variants and matrices instead of looping inside a single test method.
- Never couple tests to a temporary unfixed bug in the codebase; trigger expected errors via permanent API/spec errors or explicit mocks.
