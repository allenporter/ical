---
name: code-review
description: >-
  Step-by-step workflow for reviewing code PRs and diffs against ical's
  architecture boundaries, RFC and calendar edge cases, AGENTS.md hygiene,
  docstring contracts, and test proportionality using a 5-point rubric.
---

# Code Review Skill

Use this workflow to review an open PR, a local branch diff, or the output of
`pr-loop` Stage 4. Always check `AGENTS.md`, `ARCHITECTURE.md`, and the 1,000 ft
API Reference rules in `.agent/rules/documentation-style.md`.

*(For documentation-only PRs such as `README.md` or `guides/*.md`, use the
`doc-review` skill instead.)*

## Step 1: Scope, Focus, and Architecture Check

1. Inspect the changed files and full diff (`git diff --stat origin/main...HEAD`
   and `git diff origin/main...HEAD`, or `gh pr diff <pr>`).
2. Check PR hygiene (`AGENTS.md` §1–§2):
   - Solves one cohesive problem (no drive-by refactors or unrelated prerequisites).
   - No incidental `uv.lock` changes unless dependencies were intentionally updated.
3. Verify architectural boundaries (`ARCHITECTURE.md`):
   - `ical/parsing/` (wire syntax & folding) vs. `ical/component.py` and
     `ical/types/` (typed Pydantic models).
   - `ical/tzif/` (Pydantic-free binary TZif / POSIX rules) vs.
     `ical/timezone.py` (`Timezone` / `IcsTimezoneInfo`).
   - `ical/compat/` & `ical/parse_context.py` (`ContextVar`-scoped opt-in flags;
     strict RFC 5545 remains the default).
   - `ical/store.py` & `ical/_store_recur.py` (pure helpers returning updates,
     state changes applied explicitly at the caller boundary).
4. Ask whether any new logic belongs in a lower or sibling module (for example,
   a `Timezone` factory in `ical/timezone.py` rather than buried in
   `_store_recur.py`) and whether existing helpers or public contracts can be
   reused instead of adding parallel shims.

## Step 2: Fresh-Context Adversarial & Correctness Audit

Invoke a fresh read-only `research` subagent (no authoring bias) against the
diff to audit:

1. **RFC 5545 / 8536 / 9073 & calendar edge cases**: DST fall-back folds and
   spring-forward gaps, all-day `DATE` vs. floating vs. aware `DATE-TIME`,
   recurrence overrides, `VTIMEZONE` coverage, and atomic store failures
   (`I-T-008`).
2. **Untrusted-input safety**: bounds on memory, CPU, and nesting, plus clean
   documented exception contracts.
3. **Code cleanliness & patch coverage**: dead state, silent fallbacks,
   unreachable branches (`codecov/patch`), or `# type: ignore` / `# noqa` /
   `# pylint: disable` suppressions.
4. **Contract consistency**: flag speculative helpers or special-case checks
   that diverge from existing module contracts (for example, duplicating or
   tightening a check differently from how encoders already behave).

## Step 3: Docstring, Comment, and Test Proportionality Audit

1. **Docstrings & comments** (per `AGENTS.md` §3 and the 1,000 ft API Reference
   tier in `.agent/rules/documentation-style.md`):
   - Public and method docstrings state the caller-facing contract in plain
     English — no internal cache fields, copying strategy, or loop mechanics,
     no restating obvious syntax, and no AI writing tells.
   - Internal *why* rationale (invariants, DST/RFC constraints, cache
     invalidation) lives in brief inline comments.
2. **Tests** (`AGENTS.md` §4):
   - Placed in the matching module (`foo.py` -> `test_foo.py`) and `tests/spec/`
     when wire or spec behavior changes.
   - Focused single-behavior tests using `@pytest.mark.parametrize`, end-to-end
     observable assertions (`calendar.timeline`, serialized `.ics`, store
     state), and no `_assert_*` wrappers.
   - Proportional to the production diff: extends or complements existing tests
     rather than duplicating them, and avoids synthetic stub/subclass tests for
     contrived edge cases unless they guard a real failure mode or a required
     patch-coverage branch.

## Step 4: Verification & Finding Triage

1. Confirm local checks pass (`./script/lint` and
   `./script/test --cov=ical --cov-report=term-missing`) or inspect PR CI
   status (`gh pr checks <pr>`).
2. Classify every finding before editing:
   - **Blocking**: real bugs, RFC/invariant violations, regressions, layer
     violations, or failing CI/coverage. Must be fixed.
   - **High-Signal Non-Blocking**: clear simplifications, plain-English
     docstring fixes, or removing redundant/bloated tests. Fix cleanly.
   - **Skip / Defer**: contrived edge cases that would require speculative shims
     or synthetic stub tests, or out-of-scope follow-ups. Note briefly rather
     than bloating the PR.

## Step 5: Score Against the 5-Point Rubric & Produce Report

Score each dimension from 0 to 2 (10 points total). **Ship bar: 9–10 with no
`0`s.**

| Dimension | 0 (Needs Rework) | 1 (Acceptable, Gaps Remain) | 2 (Ship-Ready) |
| :--- | :--- | :--- | :--- |
| **1. Correctness & Edge-Case Safety** | Bug, RFC/invariant violation, or unsafe untrusted-input path | Works for main path; minor edge case or error-contract gap | Sound across DST, date/floating/aware, recurrence, and failure atomicity |
| **2. Architectural Fit & Layering** | Breaks module boundaries or adds parallel shims duplicating contracts | Mostly right layer with a small misplaced helper | Lives in the right layer and reuses existing contracts cleanly |
| **3. Simplicity & Diff Tightness** | Speculative helpers, dead branches, suppressions, or unrelated churn | Tight overall with minor simplifiable code | Minimal, idiomatic diff with 100% meaningful patch coverage |
| **4. Docstrings & Contracts** | Leaks internal mechanics, stale claims, or missing non-obvious *why* | Mostly clear; a few implementation weeds in docstrings | Plain-English caller contracts in docstrings; brief inline *why* comments |
| **5. Test Quality & Proportionality** | Missing tests, brittle mocks, or bloated duplicate/synthetic stub tests | Good coverage but slightly verbose or overlapping | Focused, proportional, end-to-end tests in the matching test modules |

Use this report template in your review summary:

```markdown
# Code Review Report

**Scope**: <PR or branch/files reviewed>
**Overall Score**: <X>/10 — <SHIP | REVISE>

## Rubric Breakdown

| Dimension | Score | Notes |
| :--- | :---: | :--- |
| 1. Correctness & Edge-Case Safety | /2 | |
| 2. Architectural Fit & Layering | /2 | |
| 3. Simplicity & Diff Tightness | /2 | |
| 4. Docstrings & Contracts | /2 | |
| 5. Test Quality & Proportionality | /2 | |

## Verification
- `./script/lint`: <PASS/FAIL>
- `./script/test` & patch coverage: <PASS/FAIL + summary>

## Blocking Findings
1. ...

## High-Signal Non-Blocking Findings
1. ...

## Deferred / Skipped
1. ...
```
