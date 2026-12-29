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
- Format Python docstrings as Markdown for `pdoc` using single backticks (`` `name` ``) for code and symbols — do not use reStructuredText double backticks (`` ``name`` ``) or Sphinx roles (`:meth:`, `:attr:`) in new or updated docstrings, and match the surrounding module's comment style.
- Write docstrings in plain English describing the caller-facing contract rather than implementation mechanics (e.g., avoid mentioning internal helpers, cache fields, or copying strategy in public/method docstrings); put internal *why* rationale in brief inline comments instead.
- Check existing docstrings, public contracts, and internal helpers before adding new constructor hooks, wrapper flags, or `if/else` shims (e.g., reuse `item.uid` or `as_rrule` directly rather than inventing parallel options).
- Prefer standard-library primitives over bespoke caching, locking, or multi-mode state machines unless benchmarks justify the added complexity.
- Before implementing performance optimizations, check how real callers use the API and validate changes with before/after benchmarks.
- Prefer direct attribute access and accurate type annotations over defensive `getattr(...)` or unreachable fallback branches.
- Use `Enum` rather than magic string tags for internal categories, and omit default parameter values on private helpers with only 1–2 call sites so each caller's intent is explicit.
- Fix the underlying types or design rather than adding `# type: ignore`, `# pylint: disable`, or `# noqa` suppressions (especially `protected-access`).
- Prefer pure helpers that return updates or new values rather than mutating domain objects or caller inputs in place; apply state changes explicitly at the caller boundary.
- Prefer straightforward `if` statements over dense multi-line expressions, and extract small, single-purpose helpers when a method stacks multiple distinct phases.
- Give non-obvious helpers and edge-case branches a brief docstring or comment explaining *why* they exist, and preserve still-valid rationale when refactoring or replacing old comments.
- Before pushing, review the full diff for silent fallbacks, dead state, unreachable branches (for `codecov/patch`), or simplifiable APIs.
- Always verify changes with `./script/lint` and `./script/test` rather than invoking raw `ruff`, `ty`, or `pytest` directly. Never work around missing or version-skewed tools with ad-hoc flags (e.g., `pytest -o addopts=""` or skipping failing snapshot tests); run `./script/bootstrap` to sync pinned dev dependencies, or report the environment blocker if bootstrap fails.

## 4. Write Focused, Self-Contained Tests
- Every PR must include tests for its own changes in the matching test module named for the module under test (e.g., `foo.py` -> `test_foo.py`, rather than creating ad-hoc feature files like `test_foo_bar_baz.py`).
- Keep each test method minimal and focused on a single behavior; avoid test methods that bundle multiple separable scenarios or use `if/else` conditionals inside test bodies (split into separate focused tests instead).
- Keep test diffs proportional to the change: extend or complement existing tests rather than duplicating them, and avoid writing synthetic stub/subclass tests for contrived edge cases unless they guard a real failure mode or required patch-coverage branch.
- Avoid `_assert_*` test helper wrappers; prefer pure helpers returning data or violations with direct `assert` statements in the test, or split into separate focused tests.
- Prefer standard-library configuration mechanisms over reaching into package internals (or using `monkeypatch.setattr` on private helpers) in test fixtures.
- Assert end-to-end observable outcomes (e.g., `calendar.timeline` or serialized output) in addition to internal fields so behavioral regressions aren't masked.
- Use `@pytest.mark.parametrize` (with readable IDs) where appropriate for input variants and matrices instead of looping inside a single test method.
- Never couple tests to a temporary unfixed bug in the codebase; trigger expected errors via permanent API/spec errors or explicit mocks.

## 5. Communicate Tradeoffs in Plain English
- When presenting design options or tradeoffs, explain each choice and its practical implications in plain English rather than dense technical summaries.
