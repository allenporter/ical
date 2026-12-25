---
name: code-review
description: >-
  Reviews code PRs and local diffs in ical against architecture boundaries,
  RFC/calendar edge cases, AGENTS.md hygiene, docstring contracts, and test
  proportionality using a 5-point rubric. Use when reviewing an open PR,
  auditing a local branch diff, or running pr-loop Stage 4. Do not use for
  documentation-only PRs (use doc-review instead).
---

# Code Review Skill

Follow this workflow to review an open PR, a local branch diff, or a `pr-loop`
Stage 4 diff in `ical`. Refer to `AGENTS.md`, `ARCHITECTURE.md`,
`.agent/rules/python-architecture.md`, and the
1,000 ft API Reference tier in `.agent/rules/documentation-style.md` rather
than duplicating their rules here.

## Step 1: Map Scope & Check Layering

1. Inspect the diff and file list:
   ```bash
   git diff --stat origin/main...HEAD
   git diff origin/main...HEAD
   ```
   *(For an open GitHub PR, use `gh pr diff <pr>` and `gh pr view <pr>`.)*
2. Verify focus and repo hygiene (`AGENTS.md` §1–§2): single cohesive change,
   no unrelated refactors, no oversized multi-concern PRs that should be split,
   no speculative "last 10%" complexity (unrequested warning logs, unused
   error-reporting surfaces, or gratuitous signature churn), and no incidental
   `uv.lock` diffs.
3. Check module boundaries against `ARCHITECTURE.md`:
   - Confirm new logic lives in the right layer (for example, `ical/tzif/`
     stays Pydantic-free, `Timezone` factories belong in `ical/timezone.py`,
     and store helpers in `ical/_store_recur.py` stay pure).
   - **Extend existing data models over parallel structures**: question new
     parallel types or pipelines when extending existing domain or parse
     objects would solve the problem directly.
   - **Public API cohesion**: verify a new capability uses one idiomatic,
     consistent pattern across sibling entry points rather than mixing
     competing styles or mutating out-parameters.
   - **Clean data flow & type precision**: flag side-effecting output channels
     smuggled through read-only contexts, magic sentinel keys, or widened
     `Any` types used to pass metadata across layers.

## Step 2: Run Fresh-Context Adversarial Audit

Invoke a fresh read-only `research` subagent (no authoring bias) against the
diff to check:

1. **Calendar & RFC correctness**: RFC 5545 / 8536 / 9073 compliance, DST
   fall-back folds and spring-forward gaps, `DATE` vs. floating vs. aware
   `DATE-TIME`, recurrence overrides, `VTIMEZONE` coverage, and atomic store
   failures (`I-T-008`).
2. **Untrusted-input safety & hot-path performance**: bounded memory, CPU, and
   nesting with clean documented exception contracts; flag hot-path regressions
   in `ical/parsing/` or recurrence iteration (e.g., replacing `str.find` with
   per-line regexes when a single input-boundary check suffices).
3. **Contract consistency & patch coverage**: no dead state, silent fallbacks,
   unreachable branches (`codecov/patch`), suppressions (`# type: ignore`,
   `# noqa`, `# pylint: disable`), widened `Any` signatures / sentinel keys,
   mutable state in read-only contexts, competing public APIs, or speculative
   checks that diverge from how existing encoders/models behave.
4. **Pydantic lifecycle & sibling parity (`.agent/rules/python-architecture.md`)**:
   no `model_dump()` stripping nested types in update paths, no re-entrant
   `self.<field> = ...` inside `mode="after"` validators, `PrivateAttr` caches
   reset on copy/deepcopy, no identity-hashed object graphs in global LRU
   caches, and consistent strict-vs-compat behavior across sibling components
   (`Event`/`Todo`/`Journal`/`FreeBusy`, `Attachment`/`Image`).

## Step 3: Audit Docstrings, PR Description & Test Proportionality

1. **Docstrings & comments**: Verify public/method docstrings follow the
   1,000 ft API Reference contract in `.agent/rules/documentation-style.md`
   and `AGENTS.md` §3 — plain-English caller contracts without internal
   mechanics, with non-obvious *why* rationale stated once in a brief inline
   comment (flag decorative section-banner "AI-slop" comments and repeated
   version/issue boilerplate across code, docs, and tests).
2. **PR description**: When reviewing an open PR (skipped for pre-PR local
   diffs), verify the description gives plain-English context and rationale
   (what was broken or missing before, why this approach was chosen, and any
   tradeoffs) rather than just narrating the diff or dumping file-by-file
   symbol lists.
3. **Tests (`AGENTS.md` §4)**: Verify tests live in the matching
   `test_<module>.py` (and `tests/spec/` for wire/spec changes), assert
   end-to-end outcomes, avoid `if/else` conditionals inside test bodies and
   `monkeypatch.setattr` on private internals, and stay proportional in both
   diff size and wall-clock runtime to their bug-finding ROI (extending
   existing tests rather than duplicating them or adding synthetic stub
   subclasses for contrived edge cases).

## Step 4: Verify & Triage Findings

1. Validate build, lint, tests, and coverage:
   - Local branch: run `./script/lint` and
     `./script/test --cov=ical --cov-report=term-missing`; confirm zero lint
     errors, passing snapshots, and covered diff lines.
   - Open PR: run `gh pr checks <pr>` and confirm all CI and `codecov/patch`
     checks pass.
2. Classify each finding before making or requesting edits:
   - **Blocking**: bugs, RFC/invariant violations, regressions, layer
     violations, architectural or API design flaws (parallel object
     hierarchies, competing public APIs, mutating out-parameters, or mutable
     output state in read-only contexts), hot-path performance regressions,
     oversized multi-concern PRs that should be split, or failing CI/coverage.
   - **High-Signal Non-Blocking**: clear simplifications, cutting speculative
     "last 10%" bloat (e.g., noisy warnings + `caplog` plumbing, gratuitous
     signature churn), plain-English docstring/comment cleanup, or trimming
     redundant/slow/conditional tests.
   - **Deferred / Skipped**: contrived edge cases requiring speculative shims
     or synthetic stub tests, or out-of-scope follow-ups.

## Step 5: Score & Produce Report

Score the diff against the 5-point rubric (0–2 per dimension, ship bar 9–10
with no `0`s) and format the output using the scoring table and report template
in [references/rubric.md](./references/rubric.md).
