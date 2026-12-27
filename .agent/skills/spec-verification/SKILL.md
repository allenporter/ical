---
name: spec-verification
description: >-
  End-to-end workflow for adding or updating RFC status tracking, clean-room
  JSON invariants, checkers, policy modes, and live compliance tests in
  docs/rfcs/status/ and tests/spec/. Use when working on RFC compliance,
  spec invariants, oracle/policy.py, or burning down xfail spec defects.
---

# Clean-Room RFC Spec Verification Workflow

Follow this closed-loop 4-phase pipeline when moving from bundled RFC text (`tests/spec/rfcs/*.txt.gz`) to verified `ical` compliance:

1. **Phase 1 — RFC → Tracked Rules** (`docs/rfcs/status/rfc*.yaml`): mechanically enforced by `./script/check-rfc-coverage` (100% of normative `MUST`/`MUST NOT`/`SHALL`/`SHALL NOT`/`REQUIRED` sections accounted for via `sections`, `covers`, or `non_applicable_sections`, every primary-RFC invariant linked to a `REQ-*`, and `production_grade` requiring `status: implemented`).
2. **Phase 2 — Rules → Clean-Room JSON Invariants, Scenarios & Checkers** (`tests/spec/invariants/I-*.json`, `tests/spec/scenarios/L*.json`, `tests/spec/modes/*.json`, `tests/spec/checks/`): mechanically verified by `verify_citation()`, `verify_invariant()`, `verify_mode()`, JSON `positive_examples`/`negative_examples`, `./script/check-predicate-quality`, and RFC-citation matching in `./script/check-rfc-coverage`.
3. **Phase 3 — Invariants → Realistic Input Data & Live Drivers** (`tests/spec/compliance/`, `tests/spec/pbt/`, `tests/spec/ical_bridge.py`): mechanically verified by static AST live-test/`xfail` scanning and `Diff/PBT` tracking in `./script/check-rfc-coverage`, `@pytest.mark.spec_invariant(...)` collection and `production_grade` `xfail` gating in `tests/spec/harness/test_rfc_coverage.py`, plus `--runxfail` audits.
4. **Phase 4 — `xfail` Burndown → Implementation** (`ical/`): executed via `pr-loop` and graded by the `code-review` skill rubric; upgrade YAML `maturity` from `basic`/`experimental` to `production_grade` (with `status: implemented`) only after all linked invariants pass without `xfail`.

Semantic quality across Phases 1–3 is graded against [rubric.md](./references/rubric.md) (ship bar: **5–6/6 with no `0`s**).

## 1. Ground Requirements in Verbatim RFC Text (Phase 1)

- Read the bundled RFCs in `tests/spec/rfcs/*.txt.gz` and separate:
  1. Verbatim normative `MUST` / `MUST NOT` / `SHALL` / `SHALL NOT` / `REQUIRED` requirements (with exact section and 1-based line numbers).
  2. Genuine RFC-allowed variations (`SHOULD` / `SHOULD NOT` / `MAY`) and RFC-silent store behaviors where an implementation must choose a concrete policy (candidate `PolicyConfig` modes in `tests/spec/modes/*.json` and `tests/spec/oracle/policy.py`).
  3. Current `ical` implementation status (what passes today vs. what needs `xfail(strict=True)`).
- Update `docs/rfcs/status/rfc*.yaml` following `docs/rfcs/AGENTS.md`.

## 2. Hostile-Review Policy Modes Before Coding

- Only add or extend a `PolicyConfig` axis (`tests/spec/oracle/policy.py` and `tests/spec/modes/*.json`) for genuine RFC-allowed variations (`SHOULD` / `SHOULD NOT` / `MAY`) or RFC-silent editing semantics.
- Audit proposed modes before writing code to avoid false dichotomies:
  - Do not add a policy knob when an unconditional RFC `MUST` invariant suffices.
  - Prefer permissive option names when the RFC permits but does not require an alternative.
  - Keep policy-independent `MUST` rules unconditional (no `applies_under` restriction).

## 3. Author Invariants, Checkers, and Live Compliance Tests

- Add clean-room JSON specs in `tests/spec/invariants/I-<GROUP>-NNN.json` with multi-branch `positive_examples` and realistic failure `negative_examples`, and implement the checker predicate in `tests/spec/checks/`.
- **RFC citation gotcha:** `verify_citation()` splits `tests/spec/rfcs/*.txt.gz` with `str.splitlines()` (counting `\f` as a line break) and checks 1-based inclusive `line_start`/`line_end` and verbatim substring match. Copy quotes verbatim from that exact line span, preserving RFC line-wrap hyphens or spacing.
- **Bridge & wire gotchas:**
  - Never fix up or normalize `ical` output in `tests/spec/ical_bridge.py` (e.g., never append missing `Z` to `UNTIL`, relabel fixed-offset `tzinfo` as `TZID`, or map unknown enum/parameter values via fallback defaults).
  - Keep error boundaries narrow: catch only `ical.exceptions.StoreError` (`IcalStoreError`) as an expected store rejection — never bare `ValueError` or `Exception`.
  - Use explicit encoding options (such as `EncodeOptions(crlf=True)`) when testing strict RFC 5545 wire rules, and assert raw wire bytes/lines verbatim.
- Decorate every live compliance test with `@pytest.mark.spec_invariant(...)` (or `@pytest.mark.spec_invariant("ALL_STATE_TRANSITION")` for full `I-C-*`/`I-K-*`/`I-T-*` state/transition sweeps) so `tests/spec/harness/test_rfc_coverage.py` tracks coverage and enforces the `production_grade` `xfail` gate.
- Always pair `xfail(strict=True)` burndowns with non-xfail passing controls; never trap passing controls or safety/non-corruption checks inside an `xfail` test.

## 4. Audit Every `xfail(strict=True)` With `--runxfail`

Run:

```bash
./script/test --runxfail --tb=line tests/spec/<compliance_test_file>.py
```

Confirm every `xfail` fails for the exact documented `ical` defect and **not** a bug in the test fixture, `.ics` payload, bridge adapter, or assertion helper.

## 5. Run a Hostile Adversarial Review Against the Rubric Before Opening the PR

Review `git diff origin/main` and new files from a fresh-context adversarial perspective using [rubric.md](./references/rubric.md) (**ship bar: 5–6/6 with no `0`s**), explicitly auditing:

- **Phase 1 (Clause honesty & granularity):** `covers:` is narrow/cohesive (no new buckets > 3 sub-sections) and does not hide unimplemented or partial `MUST`s; `non_applicable_sections:` reasons are strictly boilerplate/IANA/informative/out-of-library-scope; YAML `status`/`maturity` matches actual code and live tests.
- **Phase 2 (Semantic fidelity & scope):** verbatim RFC citations, clean-room JSON (zero `ical` internals), narrow per-rule invariant scope (no new mixed `production_grade`/non-`production_grade` sharing), justified `PolicyConfig` modes, and multi-branch positive + realistic failure negative examples.
- **Phase 3 (Input matrix & wire fidelity):** full relevant coverage across `ical`'s Phase 3 Input-Matrix Checklist in [rubric.md](./references/rubric.md), zero-fixup bridge rules (`tests/spec/AGENTS.md`), `@pytest.mark.spec_invariant(...)` coverage, passing controls, and `--runxfail` failure reasons.

Fix all blocking findings and re-run `./script/check-rfc-coverage --details`, `./script/check-predicate-quality --module <module> --details` (for touched check modules), `./script/lint`, and `./script/test` before committing.

## 5b. Sampled Production-Mutation Probe (Major Subsystems, On-Demand)

`./script/check-predicate-quality` mutates *checkers* (`tests/spec/checks/`) to prove predicates are not vacuous. When landing a new or refactored core subsystem (e.g., native `rrule`, `store`, JSCalendar), run a sampled **production-mutation probe** against `tests/spec/` to verify the live suite actually kills real `ical/` bugs:

1. **Sample high-signal mutants (~15–25 per module):** Target semantic boundaries (`<`/`<=`, `==`/`!=`, `and`/`or`, off-by-one `+1`/`-1`, `fold=0/1`, fast-path seek/cache guards) — skip logging, docstrings, and type annotations.
2. **Two-stage execution:** Run the fast, module-relevant `tests/spec/` subset first (`-x --tb=no -q`, `HYPOTHESIS_PROFILE=ci`), and only run full `tests/spec/` on mutants that survive the fast subset. Always restore `ical/` in a `finally:` block.
3. **Triage survivors before writing tests:**
   - **(a) Unreached path:** Add a live spec test exercising the unreached public API or RFC scenario.
   - **(b) Spec blind spot (reached, not caught):** Strengthen PBT generators (weird calendar geometry, exact boundaries) or add fast-path == slow-path parity assertions.
   - **(c) Equivalent mutant:** Ignore — do not pad tests for noise.
4. **Keep it diagnostic:** Never wire production-mutation probes or heuristic coverage radars into `./script/lint`, and never record line-coupled mutation metrics in `docs/rfcs/status/*.yaml` or `tests/spec/invariants/*.json`.

## 6. Keep PRs Focused and Standalone

- Scope each PR to one cohesive RFC section group or invariant batch against `main` (see root `AGENTS.md`).
- Keep Phase 1–3 spec/rubric additions cleanly separated from unrelated Phase 4 implementation refactors.
