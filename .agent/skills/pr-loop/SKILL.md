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
1. Sync with `origin/main` without breaking worktree checkouts:
   - On a normal clone: `git checkout main && git pull --ff-only origin main`
   - In a worktree: `git fetch origin main` and branch from `origin/main`
2. Check both open issues and open PRs before starting (per `AGENTS.md` §2):
   ```bash
   gh issue list --state open --label "priority: high"
   gh pr list --state open
   ```
   Do not duplicate work already in flight on an open PR; if an overlapping PR
   exists, summarize the overlap and ask the user whether to build on, finish,
   or supersede it.
3. Pick **one** open issue and create a focused branch
   (`git checkout -b <type>/<slug> origin/main`).
4. Keep the PR strictly scoped to that single cohesive problem (no drive-by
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
3. **Design-tradeoff pause:** If the issue contains unresolved API or behavioral
   tradeoffs (for example, public API shape or error vs. coercion semantics),
   explain the options in plain English (`AGENTS.md` §5) and confirm with the
   user before writing code.
4. For non-trivial design, parsing, recurrence, timezone, or store changes, run
   a read-only `research` subagent to hostile-review the plan before coding.

## Stage 2: Implement & Test
1. Make minimal, idiomatic edits following `AGENTS.md` §3:
   - Zero `# type: ignore`, `# noqa`, or `# pylint: disable` suppressions — fix
     the underlying types or design instead.
   - Reuse existing public contracts and helpers rather than adding parallel
     hooks or defensive `getattr(...)` fallbacks.
   - Avoid unreachable fallback branches (they fail `codecov/patch`).
2. Add focused, self-contained tests following `AGENTS.md` §4:
   - Place tests in the matching module (`foo.py` -> `test_foo.py`) and add or
     extend clean-room / invariant tests in `tests/spec/` when spec or wire
     behavior changes.
   - Use `@pytest.mark.parametrize` for variants, avoid `_assert_*` wrappers,
     and assert end-to-end observable outcomes (e.g., `calendar.timeline`,
     serialized `.ics`, or `EventStore`/`TodoStore` state).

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

## Stage 4: Hostile Adversarial Diff Review
1. Invoke a fresh read-only `research` subagent against `git diff origin/main`
   to audit:
   - RFC 5545 / 8536 / 9073 correctness and subtle calendar edge cases (DST
     folds/gaps, all-day `DATE` vs. `DATE-TIME`, floating times, recurrence
     overrides)
   - Untrusted-input safety (bounds on memory, CPU, nesting, and clean
     documented exception contracts)
   - Dead state, silent fallbacks, or unreachable branches (`codecov/patch`)
   - Test quality (no silent normalization, no coupling to temporary bugs,
     end-to-end assertions)
   - Compliance with `AGENTS.md` and CI checks (`ruff`, `ty`, `codespell`,
     `yamllint`).
2. Fix **every BLOCKING finding** and only high-signal non-blocking findings,
   then re-run Stage 3. Do not add speculative shims or bespoke helpers for
   contrived edge cases when matching existing codebase contracts is simpler,
   and keep added tests proportional rather than writing one synthetic stub
   test per review bullet.

## Stage 5: Ship & Close Issue
1. Review `git status` and `git diff origin/main` one final time.
2. Commit cleanly, push the branch, and open a PR against `main` via
   `gh pr create --base main` referencing `Closes #<issue>`.
3. Once merged, sync with `origin/main`, clean up the merged branch/worktree,
   and advance to the next open issue.
