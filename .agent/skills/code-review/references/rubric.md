# Code Review Rubric & Report Template

Score each dimension from 0 to 2 (10 points total). **Ship bar: 9–10 with no
`0`s.**

## Five-Point Grading Rubric

| Dimension | 0 (Needs Rework) | 1 (Acceptable, Gaps Remain) | 2 (Ship-Ready) |
| :--- | :--- | :--- | :--- |
| **1. Correctness & Edge-Case Safety** | Bug, RFC/invariant violation, or unsafe untrusted-input path | Works for main path; minor edge case or error-contract gap | Sound across DST, date/floating/aware, recurrence, and failure atomicity |
| **2. Architectural Fit & Layering** | Breaks module boundaries, introduces parallel object hierarchies, exposes competing public APIs, or smuggles mutable output state through read-only contexts | Mostly right layer, with a misplaced helper, magic sentinel key, or type-widening hack (`Any`) | Lives in the right layer, extends existing data objects cleanly with tight types, and exposes one cohesive public API |
| **3. Simplicity & Diff Tightness** | Speculative "last 10%" bloat, hot-path regressions, dead branches, suppressions, or oversized multi-concern churn | Tight overall with minor simplifiable code or gratuitous signature churn | Minimal, idiomatic 90%-solution diff with 100% meaningful patch coverage |
| **4. Docstrings & PR Context** | Leaks internal mechanics, decorative AI-slop banners, repeated version boilerplate, or diff-only PR description | Mostly clear; minor docstring weeds or thin PR rationale | Plain-English contracts in docstrings, single inline *why* comments, and PR description explaining context and rationale |
| **5. Test Quality & Proportionality** | Missing tests, `monkeypatch.setattr` on internals, conditional test bodies, or bloated/slow low-ROI tests | Good coverage but slightly verbose, slow, or overlapping | Fast, focused, proportional, end-to-end tests in the matching test modules |

## Report Template

```markdown
# Code Review Report

**Scope**: <PR or branch/files reviewed>
**Overall Score**: <X>/10 — <SHIP | REVISE>

## High-Level Summary
<1–3 plain-English sentences explaining what the change does, why it is needed, and the key behavioral impact.>

## Rubric Breakdown

| Dimension | Score | Notes |
| :--- | :---: | :--- |
| 1. Correctness & Edge-Case Safety | /2 | |
| 2. Architectural Fit & Layering | /2 | |
| 3. Simplicity & Diff Tightness | /2 | |
| 4. Docstrings & PR Context | /2 | |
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
