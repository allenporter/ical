# Declarative Spec Scenarios (`L1..L5.json`)

This directory holds clean-room, layer-grouped store mutation scenarios (`ScenarioVector` JSON lists) used to specify and verify iCalendar recurrence, override, and store semantics independent of `ical`'s internal implementation.

## Layer Organization

- **`L1.json`** — Baseline recurrence expansion, single-component CRUD, `RDATE`/`EXDATE`, and `VTIMEZONE` fundamentals.
- **`L2.json`** — Single-instance overrides and deletions (`RANGE=NONE`, `RECURRENCE-ID`, `EXDATE` alignment).
- **`L3.json`** — Series splits (`RANGE=THISANDFUTURE`), truncation, UID minting, and DST boundary realignment.
- **`L4.json`** — Whole-series edits (`recurrence_id=null`), component order independence, and override pruning/retention.
- **`L5.json`** — Cross-component lifecycle, `VTODO` specifics, `RELATED-TO` parent/child cascades, and validation errors.

## How `modes` Pins & Alternative Policy Vectors Work

Where the RFCs leave store editing behavior ambiguous, the competing options and their verbatim RFC citations are recorded in [`../modes/*.json`](../modes/). Each scenario may pin one or more `modes` (e.g. `"parent_delete_cascade_mode": "DETACH_CHILDREN"`).

`ical` locks a single concrete policy (`ICAL_POLICY` in [`../ical_bridge.py`](../ical_bridge.py)):

- `series_edit_override_mode`: `MASTER_ONLY`
- `single_edit_exdate_mode`: `RFC_OVERRIDE_ONLY`
- `series_reschedule_exception_mode`: `PRUNE_INVALID`
- `split_future_override_mode`: `DISCARD`
- `parent_delete_cascade_mode`: `CASCADE_DELETE`

### What Runs Against What

General CRUD, edit, split, and delete state-space exploration runs via the stateful Hypothesis differential model in [`../pbt/test_pbt_store_state_machine.py`](../pbt/test_pbt_store_state_machine.py). The scenarios in `L1..L5.json` complement that PBT with deterministic edge-case pins (DST boundaries, `RDATE`/`EXDATE` interactions, legacy `RANGE=THISANDFUTURE` expansion, `VTIMEZONE` registration, and error cases) plus worked examples for every `PolicyConfig` option.

| Scenario Subset | Verified By |
|---|---|
| **All scenarios** (`ICAL_POLICY` + alternative policy vectors) | `test_spec_schema.py` (strict `ScenarioVector` schema), `test_modes.py` (every mode option has a worked vector), `test_invariants.py::test_scenario_vectors_satisfy_invariants` (all `I-C-*`, `I-K-*`, `I-T-*` state & transition invariants on `initial_components -> expected_components`), and `test_ical_bridge.py` (`dict <-> Calendar <-> .ics` round-trip codec). |
| **`ICAL_POLICY`-compatible scenarios** | All of the above **plus** live execution against `ReferenceStore` (`test_oracle_scenarios.py`, `test_invariants.py::test_oracle_states_satisfy_invariants`) and real `ical` (`EventStore`/`TodoStore` + differential parity + wire invariants in `test_ical_compliance.py` and `test_abnf_grammar.py`). |

The alternative-policy scenarios (covering `PROPAGATE_PATCH`, `LEGACY_DUAL_EXDATE`, `SHIFT_WITH_SERIES`, `MIGRATE_TO_FUTURE_SERIES`, `DETACH_CHILDREN`, and `LEAVE_DANGLING`) are intentionally **not** executed by `ReferenceStore` or `ical`. They remain here as schema- and invariant-verified worked examples of the alternative policies documented in `../modes/*.json`, without requiring `ReferenceStore` to maintain dead execution branches for policies `ical` does not ship.
