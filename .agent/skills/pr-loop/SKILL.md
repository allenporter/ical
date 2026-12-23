---
name: pr-loop
description: >-
  Closed-loop engineering workflow for taking a GitHub issue (or focused code
  task) through Pick & Isolate, Deep Review & Mini-Plan, Hostile Plan Review,
  Implementation, Verification Gate, Hostile Diff Review, and PR creation.
---

# PR Engineering Loop

Follow this closed-loop procedure for each engineering GitHub issue or focused
code task. Never skip a gate. Every defect caught at a gate should tighten the
suite (test, invariant, or lint rule) so the defect class cannot recur.

*(For documentation/guide issues such as blog posts or `guides/*.md`, use the
`doc-review` skill instead.)*

## Stage 0: Pick & Isolate
1. If a dedicated git worktree and branch were already prepared for this task
   (e.g., by `pr-supervisor`), work exclusively inside that worktree and skip
   branch creation (never touch another worktree's checkout).
2. Otherwise, sync with `origin/main` without breaking worktree checkouts:
   - On a normal clone: `git checkout main && git pull --ff-only origin main`
   - In a worktree: `git fetch origin main` and branch from `origin/main`
3. Check both open issues and open PRs before starting (per `AGENTS.md` §2):
   ```bash
   gh issue list --state open --label "priority: high"
   gh pr list --state open
   ```
   Do not duplicate work already in flight on an open PR; if an overlapping PR
   exists, summarize the overlap and ask the user whether to build on, finish,
   or supersede it.
4. Pick **one** open issue and create a focused branch
   (`git checkout -b <type>/<slug> origin/main`, or
   `git worktree add -b <type>/<slug> ../<repo>-issue-<N> origin/main`).
5. Keep the PR strictly scoped to that single cohesive problem (no drive-by
   refactors or unrelated prerequisites).

## Stage 1: Deep Review & Mini-Plan
1. Read all affected production, spec, and test files (plus `ARCHITECTURE.md`
   and relevant `tests/spec/` invariants `I-W-*`, `I-C-*`, `I-K-*`, `I-T-*`
   when wire syntax, recurrence, or store behavior is touched).
2. Formulate a concise implementation plan listing:
   - Exact files to modify or create
   - Architectural boundaries & invariants:
     - `ical/parsing/` (wire syntax & folding) vs. `ical/component.py` and
       `ical/types/` (typed Pydantic models)
     - `ical/compat/` & `ical/parse_context.py` (opt-in `ContextVar`-scoped
       compatibility flags; strict RFC 5545 remains the default)
     - `ical/store.py` & `ical/_store_recur.py` (pure helpers returning updates,
       state changes applied explicitly at the caller boundary)
   - Edge cases (DST transitions, floating vs. aware datetimes, untrusted input
     bounds, RFC compliance) and exact tests to add.
3. **Scope & 90%-solution check (pause if needed):**
   - If a multi-part issue spans several independent areas (risking a large
     multi-concern PR), propose splitting it into smaller sequential PRs.
   - Prefer the minimal 90% solution that satisfies real callers today: challenge
     speculative "nice-to-have" bullets in an issue (such as extra warning logs
     + `caplog` plumbing, or rich error-reporting APIs with no consumer yet)
     rather than implementing them by default.
   - If unresolved API, scope, or behavioral tradeoffs remain, explain the
     options in plain English (`AGENTS.md` §5) and confirm with the user before
     writing code.
4. For non-trivial design, parsing, recurrence, timezone, or store changes, run
   a read-only `research` subagent to hostile-review the plan before coding.

## Stage 2: Implement & Test
1. Make minimal, idiomatic edits following `AGENTS.md` §3:
   - Zero `# type: ignore`, `# noqa`, or `# pylint: disable` suppressions — fix
     the underlying types or design instead.
   - Reuse existing public contracts and helpers rather than adding parallel
     hooks, defensive `getattr(...)` fallbacks, or gratuitous signature churn
     (e.g., changing a `@classmethod` to a module function without need).
   - Avoid unreachable fallback branches (they fail `codecov/patch`).
   - **Hot-path performance**: in `ical/parsing/`, `ical/iter.py`, and
     `ical/_iter_rrule.py`, avoid introducing per-line regexes where `str.find`
     or a single boundary check on the full input suffices.
   - **Concise, non-repetitive comments**: state historical/compat *why*
     rationale once in a brief inline comment at the behavior site (do not
     repeat version/issue numbers across docstrings, comments, and tests, and
     avoid decorative AI-style section-banner comments).
2. Add focused, self-contained tests following `AGENTS.md` §4:
   - Place tests in the matching module (`foo.py` -> `test_foo.py`) and add or
     extend clean-room / invariant tests in `tests/spec/` when spec or wire
     behavior changes.
   - Use `@pytest.mark.parametrize` for variants, avoid `_assert_*` wrappers,
     avoid `if/else` conditionals inside test bodies (split into separate
     focused tests instead), avoid `monkeypatch.setattr` on private helpers,
     and assert end-to-end observable outcomes (e.g., `calendar.timeline`,
     serialized `.ics`, or `EventStore`/`TodoStore` state).
   - Keep test runtime proportional to bug-finding ROI (check wall-clock impact
     when adding corpus, sweep, or fuzz tests).

## Stage 3: Automated Verification Gate
Always use the standardized `script/*` wrappers (per the `project_development`
skill and `AGENTS.md` §3 — never bypass them with raw `ruff`, `ty`, or
`pytest`, and run `./script/bootstrap` if `.venv` or dev tools are missing):

```bash
./script/lint
./script/test --cov=ical --cov-report=term-missing
```

Fix every lint, type, spelling, YAML, test, and patch-coverage issue before
advancing. Check `git diff --name-only` and revert any incidental `uv.lock`
changes (`git checkout -- uv.lock`) unless dependencies were intentionally
updated.

## Stage 4: Adversarial Code Review
1. Run the `code-review` skill (`.agent/skills/code-review/SKILL.md`) against
   `git diff origin/main` (ship bar: 9–10 with no `0`s).
2. Fix every **Blocking** and **High-Signal Non-Blocking** finding from the
   report, leave **Deferred / Skipped** items out of the PR, and re-run Stage 3.

## Stage 5: Ship & Close Issue
1. Review `git status` and `git diff origin/main` one final time.
2. Commit cleanly, push the branch, and open a PR against `main` via
   `gh pr create --base main` referencing `Closes #<issue>`.
3. **Write a plain-English PR description** aimed at a human reviewer:
   - Lead with `Closes #<issue>`.
   - Under **What changed / What this fixes**, explain in plain English what
     was broken or missing before ("Previously, ..."), what the change does
     behaviorally, and why this approach was chosen (including any tradeoffs)
     — avoid file-by-file symbol dumps.
   - If the PR is **test-only** (e.g., production code on `main` already
     handled the issue), state that clearly in the opening sentence so the
     reviewer knows why no production code changed.
   - Briefly summarize what the tests cover and any deliberate out-of-scope
     follow-ups.
4. Verify GitHub Actions CI passes (`gh pr checks --watch`). If any check
   fails, diagnose, fix, push, and re-verify until all checks are green before
   reporting the PR as ready for review.
5. Once merged, sync with `origin/main`, remove any temporary worktree/branch,
   and advance to the next open issue.
