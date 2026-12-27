# Spec Verification Phase Rubric & Report Template

Use this rubric during fresh-context hostile reviews of RFC status YAML updates (`docs/rfcs/status/rfc*.yaml`), clean-room JSON invariants/scenarios/modes, checkers, and live compliance tests (`tests/spec/`).

**Why this exists:** Mechanical CI checks (`./script/check-rfc-coverage`, `verify_citation()`, `verify_invariant()`, `@pytest.mark.spec_invariant(...)` collection and `production_grade` `xfail` gating in `tests/spec/harness/test_rfc_coverage.py`, and `--runxfail`) enforce structural completeness. This rubric scores the **semantic judgments** that scripts cannot enforce across Phases 1–3. *(Phase 4 — implementation fixes and `xfail` burndowns in `ical/` — is graded by the `code-review` skill rubric.)*

Score each phase touched by the change from `0` to `2` (`6` points total when all three phases apply). **Ship bar: 5–6/6 (or 100% of applicable phases >= 1, at most one `1`) with no `0`s.**

---

## Phase 1–3 Grading Rubric

| Phase | 0 (Needs Rework) | 1 (Acceptable, Gaps Remain) | 2 (Ship-Ready) |
| :--- | :--- | :--- | :--- |
| **1. RFC → Tracked Rules** (`docs/rfcs/status/rfc*.yaml`) | `covers:` hides an unimplemented or partial `MUST` under an `implemented`/`production_grade` parent, exceeds `<= 3` sub-sections on an active (`implemented`/`partial`) section, `non_applicable_sections:` punts a real library `MUST`, promotes a section with runtime evaluation semantics to `production_grade` via a wire-only `I-W-*` invariant, or `status`/`maturity` contradicts actual `ical` code or live test results | All normative sections honestly classified within the active `covers <= 3` cap; minor wording imprecision or missing `details:`/issue link on a known `partial` gap | Every normative `MUST` in scope is honestly reflected in `status` (`implemented`/`partial`/`not_implemented`/`out_of_scope`) and `maturity` (`production_grade`/`basic`/`experimental`/`none`), 1 `REQ-*` maps to 1 independently promotable unit, active `covers:` bundles `<= 3` cohesive clauses of matching status (coarse `not_implemented` bundles split before promotion), `non_applicable_sections:` reasons are strictly boilerplate/IANA/informative/out-of-scope, sections with runtime evaluation semantics carry an explicit evaluation REQ & invariant (**Syntax vs. Semantics gate**), and gaps document rationale or tracking issues |
| **2. Rules → JSON Invariants & Checkers** (`tests/spec/invariants/I-*.json`, `tests/spec/scenarios/`, `tests/spec/modes/`, `tests/spec/checks/`) | Checker tests a watered-down subset of the `MUST`, collapses RFC-distinct types (e.g., nominal `P1D`/`P1W` vs. exact `PT24H`/`PT2H` into `timedelta`, `DATE` vs. `DATE-TIME`, floating vs. aware, or `fold=0/1`), bakes in an implicit assumption instead of a `PolicyConfig` mode for a `SHOULD`/`MAY`/silent choice, bundles unrelated failure domains into one mega-invariant that blocks sibling `production_grade` REQs, leaks `ical` internals into JSON, or has trivial/missing negative examples | Core `MUST` captured and examples pass, but thin positive/negative branch coverage (e.g., single happy-path positive example) or one minor edge-case branch untested | Checker faithfully encodes every cited normative `MUST`, preserves RFC-distinct representations without type-collapsing shortcuts (**Anti-Shortcut / Type-Fidelity check**), scopes each invariant to one cohesive failure domain, models RFC-allowed or silent choices cleanly via `PolicyConfig` modes, stays 100% clean-room with verbatim line-pinned citations, and pairs multi-branch `positive_examples` with realistic protocol-failure `negative_examples` |
| **3. Invariants → Input Data & Live Drivers** (`tests/spec/compliance/`, `tests/spec/pbt/`, `tests/spec/ical_bridge.py`) | Only drives a single happy-path fixture (missing obvious components, recurrence mutations, temporal/TZ cases, or wire edge cases), silently normalizes output in `ical_bridge.py`, traps passing controls or safety checks inside `xfail`, omits `@pytest.mark.spec_invariant(...)`, or has an `xfail` failing for a test-fixture bug | Exercises main paths with `@pytest.mark.spec_invariant(...)` and passing controls alongside `xfail(strict=True)`, but misses one secondary input dimension from the checklist below | Drives the full relevant input matrix below against real `ical` with zero bridge fixups, marks every live compliance test with `@pytest.mark.spec_invariant(...)`, pairs every `xfail(strict=True)` with passing controls, and `--runxfail` confirms every `xfail` fails for the exact documented `ical` defect |

---

## Phase 3 Input-Matrix Checklist (`ical`)

Before grading Phase 3 a `2`, verify the live compliance tests cover every dimension relevant to the RFC section under test:

- **Components**: `VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`, `VALARM`, `VTIMEZONE`, and `VLOCATION` (all component types governed by the clause).
- **Recurrence & mutations**: `RRULE`, `RDATE`, `EXDATE`, `RECURRENCE-ID` single-instance overrides and `RANGE=THISANDFUTURE` splits/edits, and `RELATED-TO` (including `RELTYPE` and split/parent-child links).
- **Temporal & TZ (3-Axis Temporal Matrix)**: Cross `{Event, Todo, Period, Alarm, RecurAdapter}` × `{DATE, floating, UTC, TZID, VTIMEZONE}` × `{normal, spring-forward, fall-back}` under `timeline_tz(caller_tz)`, including ambiguous (`fold=0/1`) and non-existent local times, and TZif v2/v3 inputs where timezone loading applies.
- **Wire & parser fidelity**: CRLF 75-octet UTF-8 line folding/unfolding, RFC 6868 `^n`/`^'`/`^^` parameter escaping, `TEXT` value escaping, standard/`VALUE`/`X-*` parameter round-trips, and malformed or real-world compatibility `.ics` payloads.
- **Bridge & `xfail` hygiene**: zero-fixup bridges (`tests/spec/ical_bridge.py`) with negative canary tests, passing controls beside every `xfail(strict=True)`, and a mandatory `./script/test --runxfail --tb=line` audit confirming each `xfail` fails for the exact documented `ical` defect.
- **PBT geometry & fast-path parity**: When PBT or seek/bisect/cache optimizations apply, generators cover weird calendar geometry (30-min DST `Australia/Lord_Howe`, half-hour offset `America/St_Johns`, `UNTIL == DTSTART`, `fold=1` seeds, days 29–31, multi-era `VTIMEZONE` `UNTIL=...Z`), and every fast path has a differential PBT against a full scan across `COUNT`+`BY*` and days 29–31.
- **Production-mutation probe (major subsystems)**: For new or refactored core subsystems (e.g., native `rrule`, `store`, JSCalendar), verify a sampled production-mutation probe against `tests/spec/` was run alongside `./script/check-predicate-quality` (which only mutates checkers).

---

## Report Template

```markdown
# Spec Verification Review Report

**Scope**: <PR or branch/files reviewed>
**Overall Score**: <X>/6 — <SHIP | REVISE>

## Phase Breakdown

| Phase | Score | Notes |
| :--- | :---: | :--- |
| 1. RFC → Tracked Rules | /2 | |
| 2. Rules → JSON Invariants & Checkers | /2 | |
| 3. Invariants → Input Data & Live Drivers | /2 | |

## Mechanical Verification
- `./script/check-rfc-coverage --details`: <PASS/FAIL + summary>
- `./script/check-predicate-quality --module <module> --details`: <kill rate / uncovered count for touched check modules>
- `./script/test tests/spec/`: <PASS/FAIL>
- `./script/test --runxfail --tb=line <compliance_file>`: <verified xfail reasons / N/A>

## Blocking Findings
1. ...

## High-Signal Non-Blocking Findings
1. ...
```
