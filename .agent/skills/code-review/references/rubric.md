# Code Review Rubric & Report Template

Score each dimension from 0 to 2 (10 points total). **Ship bar: 9–10 with no
`0`s.**

## Five-Point Grading Rubric

| Dimension | 0 (Needs Rework) | 1 (Acceptable, Gaps Remain) | 2 (Ship-Ready) |
| :--- | :--- | :--- | :--- |
| **1. Correctness & Edge-Case Safety** | Bug, RFC/invariant violation, or unsafe untrusted-input path | Works for main path; minor edge case or error-contract gap | Sound across DST, date/floating/aware, recurrence, and failure atomicity |
| **2. Architectural Fit & Layering** | Breaks module boundaries or adds parallel shims duplicating contracts | Mostly right layer with a small misplaced helper | Lives in the right layer and reuses existing contracts cleanly |
| **3. Simplicity & Diff Tightness** | Speculative helpers, dead branches, suppressions, or unrelated churn | Tight overall with minor simplifiable code | Minimal, idiomatic diff with 100% meaningful patch coverage |
| **4. Docstrings & Contracts** | Leaks internal mechanics, stale claims, or missing non-obvious *why* | Mostly clear; a few implementation weeds in docstrings | Plain-English caller contracts in docstrings; brief inline *why* comments |
| **5. Test Quality & Proportionality** | Missing tests, brittle mocks, or bloated duplicate/synthetic stub tests | Good coverage but slightly verbose or overlapping | Focused, proportional, end-to-end tests in the matching test modules |

## Report Template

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
