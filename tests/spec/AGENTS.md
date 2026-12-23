# Clean-Room Spec Suite: Architecture & Rules

## Why This Directory Is Structured This Way

`tests/spec/` is an RFC-grounded, clean-room specification and compliance suite maintained alongside `ical`:

- **`rfcs/*.txt.gz` and JSON `citations`:** Gzipped RFCs are committed so `schema.py` can machine-verify every `verbatim_quote` and line range in `rules/`, `invariants/`, and `modes/`. This keeps the spec anchored to exact RFC text during future edits instead of drifting into implementation details.
- **`rules/L*/*.json`:** Each rule pairs living documentation (`citations`, `rationale`, `store_implication`) with executable `scenarios` and `applies_under` policy filters that run against both `ReferenceStore` and real `ical` (`EventStore`/`TodoStore`).
- **`modes/*.json`:** Documents the 5 `PolicyConfig` axes where the RFCs leave behavior unspecified (spec gaps, citations, and option tradeoffs). `test_modes.py` cross-checks them against `oracle/policy.py` so the policy documentation and enum definitions stay in sync.
- **`invariants/I-*.json` and `checks/`:** Each JSON file records an invariant's RFC citations, scope, and `positive_examples`/`negative_examples` (unit tests for the checker predicate itself), while the predicate logic lives in Python (`checks/`) because timezone math, RRULE expansion, ABNF parsing, and transition diffs are too complex for declarative JSON. All state, transition, and wire invariants run against real `ical` via `test_ical_compliance.py` and `test_invariant_wire.py`.
- **`oracle/` vs. `ical_bridge.py`:** `oracle/` (`ReferenceStore`) is an independent, policy-parameterized reference model used to validate the spec and act as a differential oracle. `ical_bridge.py` adapts real `ical` to the same `StoreBackend` interface so scenarios, invariants, and differential checks run directly against `ical`.

## Verification Harness & Compliance Bridge Rules

- **No fixups in test bridges:** Never repair, normalize away, or default broken output from `ical` (e.g., never append missing `Z` to `UNTIL`, relabel fixed-offset `tzinfo` as `TZID`, or map unknown enum strings via `else` fallbacks). Emit outputs verbatim so invariants catch real bugs.
- **Keep error boundaries narrow:** Only catch the specific public store exception (`ical.exceptions.StoreError`, aliased as `IcalStoreError` in `ical_bridge.py`) as an expected store rejection—never bare `ValueError` or `Exception`—so bridge parsing errors and unexpected crashes fail loudly.
- **Avoid hidden defaults in test helpers:** Pass component types (`is_todo: bool`) and modes explicitly rather than defaulting to `False` / `VEVENT` / `NONE`.
- **Self-test new harnesses before trusting baselines:** Any new compliance adapter or codec must ship with:
  1. Independent round-trip tests (`dict -> Calendar -> dict` and `.ics` round-trip) over existing spec vectors without calling `EventStore`/`TodoStore`.
  2. Negative "canary" tests proving deliberate defects are preserved by the bridge and trip `I-*` invariants.
