# Clean-Room Spec Suite: Architecture & Rules

## Why This Directory Is Structured This Way

`tests/spec/` is an RFC-grounded, clean-room specification and compliance suite maintained alongside `ical`:

- **`rfcs/*.txt.gz` and JSON `citations`:** Gzipped RFCs are committed so `schema.py` can machine-verify every `verbatim_quote` and line range in `invariants/` and `modes/`. This keeps the spec anchored to exact RFC text during future edits instead of drifting into implementation details.
- **`scenarios/L1..L5.json`:** Compact layer-grouped declarative scenario vectors with explicit `modes` pins that run against both `ReferenceStore` and real `ical` (`EventStore`/`TodoStore`).
- **`modes/*.json`:** Documents the 5 `PolicyConfig` axes where the RFCs leave behavior unspecified (spec gaps, citations, and option tradeoffs). `test_modes.py` cross-checks them against `oracle/policy.py` so the policy documentation and enum definitions stay in sync.
- **`invariants/I-*.json` and `checks/`:** Each JSON file records an invariant's RFC citations, scope, and `positive_examples`/`negative_examples` (unit tests for the checker predicate itself), while the predicate logic lives in Python (`checks/`) because timezone math, RRULE expansion, ABNF parsing, and transition diffs are too complex for declarative JSON. All state, transition, and wire invariants run against real `ical` via `compliance/test_ical_compliance.py` and `compliance/test_invariant_wire.py`.
- **Test layout (`compliance/`, `pbt/`, `harness/`):**
  - `compliance/` — live RFC and invariant compliance suites against real `ical`.
  - `pbt/` — Hypothesis property-based fuzzers (`test_pbt_*.py`).
  - `harness/` — self-tests for the spec schema, modes, invariant canaries, oracle, bridge, and RFC coverage ratchets.
- **`oracle/` vs. `ical_bridge.py`:** `oracle/` (`ReferenceStore`) is an independent, policy-parameterized reference model used to validate the spec and act as a differential oracle. `ical_bridge.py` adapts real `ical` to the same `StoreBackend` interface so scenarios, invariants, and differential checks run directly against `ical`.

## Verification Harness & Compliance Bridge Rules

- **Keep invariants clean-room and citations line-pinned:** Invariant and mode JSON files (`invariants/I-*.json`, `modes/*.json`) must describe calendar behavior in RFC terms — never internal `ical` symbols (`FORBIDDEN_IMPLEMENTATION_TERMS` in `schema.py`). Every RFC citation must pin 1-based `line_start`/`line_end` (via `str.splitlines()`) and matching `section` into `tests/spec/rfcs/*.txt.gz`, verified automatically by `verify_citation()` and `verify_invariant()`.
- **Model RFC ambiguities explicitly:** Keep unconditional RFC `MUST` rules mode-independent. Only add or extend `PolicyConfig` axes (`modes/*.json` and `oracle/policy.py`) for genuine RFC-allowed variations (`SHOULD`/`MAY`) or RFC-silent editing semantics.
- **Pair multi-branch positive and negative canaries:** Every `I-*.json` must pair multi-branch `positive_examples` with realistic protocol-failure `negative_examples` covering every checker branch (avoid single happy-path positive examples), and verify touched check modules with `./script/check-predicate-quality --module <name> --details`.
- **Mark all live compliance tests with `@pytest.mark.spec_invariant(...)`:** Every in-scope invariant linked from `docs/rfcs/status/` must be exercised by at least one non-skipped live compliance test carrying `@pytest.mark.spec_invariant(...)` (positional string IDs only, or `"ALL_STATE_TRANSITION"` for full `I-C-*`/`I-K-*`/`I-T-*` suites), and no `production_grade` requirement may depend on an `xfail`-marked test; enforced by `tests/spec/harness/test_rfc_coverage.py`.
- **Keep sections and invariants narrow and uncoupled across maturities:** Keep RFC YAML `covers:` lists narrow (`<= 3` sub-sections) and do not share a single invariant across mixed `production_grade` and non-`production_grade` `REQ-*` entries; enforced by the granularity ratchet in `tests/spec/harness/test_rfc_coverage.py`.
- **Syntax vs. Semantics gate:** When an RFC section defines runtime evaluation behavior beyond ABNF/wire grammar, a wire-only `I-W-*` invariant is insufficient to promote it to `production_grade` — add an explicit evaluation `REQ-*` and invariant covering the runtime semantics.
- **Anti-Shortcut / Type-Fidelity check:** Clean-room predicates and oracles must preserve RFC-distinct representations — never collapse nominal `P1D`/`P1W` vs. exact `PT24H`/`PT2H` into `datetime.timedelta`, `DATE` vs. `DATE-TIME`, floating vs. aware datetimes, or `fold=0/1`.
- **3-Axis Temporal Matrix:** For temporal and duration semantics, cross `{Event, Todo, Period, Alarm, RecurAdapter}` × `{DATE, floating, UTC, TZID, VTIMEZONE}` × `{normal, spring-forward, fall-back}` under `timeline_tz(caller_tz)`.
- **No fixups in test bridges:** Never repair, normalize away, or default broken output from `ical` (e.g., never append missing `Z` to `UNTIL`, relabel fixed-offset `tzinfo` as `TZID`, or map unknown enum strings via `else` fallbacks). Emit outputs verbatim so invariants catch real bugs.
- **Keep error boundaries narrow:** Only catch the specific public store exception (`ical.exceptions.StoreError`, aliased as `IcalStoreError` in `ical_bridge.py`) as an expected store rejection—never bare `ValueError` or `Exception`—so bridge parsing errors and unexpected crashes fail loudly.
- **Avoid hidden defaults in test helpers:** Pass component types (`is_todo: bool`) and modes explicitly rather than defaulting to `False` / `VEVENT` / `NONE`.
- **Self-test new harnesses before trusting baselines:** Any new compliance adapter or codec must ship with:
  1. Independent round-trip tests (`dict -> Calendar -> dict` and `.ics` round-trip) over existing spec vectors without calling `EventStore`/`TodoStore`.
  2. Negative "canary" tests proving deliberate defects are preserved by the bridge and trip `I-*` invariants.
- **Audit `xfail(strict=True)` with `--runxfail`:** Pair every `xfail(strict=True)` with passing controls, never trap passing controls or safety/non-corruption checks inside an `xfail` test, and run `./script/test --runxfail --tb=line <test_file>` to confirm every `xfail` fails for the exact documented `ical` defect rather than a test or fixture bug.
- **Cover the relevant Phase 3 input matrix and grade against the rubric:** Drive live compliance tests across all relevant components, recurrence mutations, temporal/TZ edge cases, and wire/parser fidelity cases, and grade spec PRs against `.agent/skills/spec-verification/references/rubric.md` (ship bar: **5–6/6 with no `0`s**).
