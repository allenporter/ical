"""Tests for the first-class invariant layer (`invariants/I-*.json`).

* Every invariant validates, cites the bundled RFCs byte-for-byte, and maps 1:1 onto
  an executable clean-room predicate.
* Every positive example passes and every negative example fails its predicate.
* COMPONENT/CALENDAR invariants hold for every scenario's initial and expected
  components; TRANSITION invariants hold for every scenario's (initial -> expected).
* All invariants hold on the live oracle state for every scenario (including
  atomicity on failure and order-independence via permuted replays).
"""

from __future__ import annotations

import ast
from typing import Any

import pytest

from ..checks.common import CheckContext, Transition
from ..checks.harness import (
    ALL_INVARIANTS,
    CheckedStore,
    check_scenario_vectors,
    get_invariant,
)
from ..checks.registry import (
    REGISTRY_SCOPES,
    check_transition,
    run_example,
    run_state_check,
    run_transition_check,
    run_wire_check,
)
from ..checks.wire import WirePair
from ..checks.schema import InvariantExample, SpecInvariant, verify_invariants
from ..checks.timeline import expand_occurrences
from ..ical_bridge import ICAL_POLICY, ical_compatible_scenarios
from ..oracle.policy import StoreError, policy_from_modes
from ..oracle.store import ReferenceStore
from ..scenario_runner import dispatch_scenario_operations, load_scenarios
from ..schema import FORBIDDEN_IMPLEMENTATION_TERMS, SPEC_DIR

ALL_SCENARIOS = load_scenarios()

# Explicit clean-room scope: checks/, oracle/, and clean-room top-level modules.
# (schema.py defines FORBIDDEN_IMPLEMENTATION_TERMS; ical_bridge.py and
# checked_timeline.py wrap `ical`; test_*.py files are outside this list so
# adding new compliance/PBT tests never modifies test_invariants.py.)
_CLEANROOM_DIRS = ("checks", "oracle")
_CLEANROOM_TOP_LEVEL_MODULES = (
    "operation_schema.py",
    "scenario_runner.py",
)
CLEANROOM_FILES = sorted(
    [
        *(
            p.relative_to(SPEC_DIR).as_posix()
            for dirname in _CLEANROOM_DIRS
            for p in (SPEC_DIR / dirname).rglob("*.py")
            if p.name != "__init__.py"
        ),
        *_CLEANROOM_TOP_LEVEL_MODULES,
    ]
)


def _scenario_params(
    scenarios: list[tuple[str, int, str, dict[str, Any]]] = ALL_SCENARIOS,
) -> list[Any]:
    return [
        pytest.param(scen, id=f"{rule_id}[{idx}]-{name}")
        for rule_id, idx, name, scen in scenarios
    ]


def _examples(positive: bool) -> list[Any]:
    return [
        pytest.param(inv, ex, id=f"{inv.id}-{ex.name}")
        for inv in ALL_INVARIANTS
        for ex in (inv.positive_examples if positive else inv.negative_examples)
    ]


def test_invariant_definitions_verify() -> None:
    """All invariants validate, cite correctly, are clean-room and cover the registry."""
    assert ALL_INVARIANTS
    assert {inv.check for inv in ALL_INVARIANTS} == set(REGISTRY_SCOPES)
    assert not verify_invariants(ALL_INVARIANTS, REGISTRY_SCOPES)


def test_registry_runners_reject_scope_mismatch_and_support_id_lookup() -> None:
    """Single-invariant runners raise ValueError on scope mismatch and get_invariant resolves IDs."""
    assert get_invariant("I-W-001").id == "I-W-001"
    with pytest.raises(KeyError):
        get_invariant("I-DOES-NOT-EXIST")

    with pytest.raises(ValueError, match="WIRE scope"):
        run_wire_check(get_invariant("I-C-001"), WirePair(ics_after=""))
    with pytest.raises(ValueError, match="COMPONENT or CALENDAR scope"):
        run_state_check(get_invariant("I-W-001"), [], CheckContext())
    with pytest.raises(ValueError, match="TRANSITION scope"):
        run_transition_check(get_invariant("I-W-001"), Transition([], {}, [], False))


@pytest.mark.parametrize(("inv", "example"), _examples(positive=True))
def test_positive_example_passes(inv: SpecInvariant, example: InvariantExample) -> None:
    """A positive example MUST satisfy its invariant."""
    assert not run_example(inv, example)


@pytest.mark.parametrize(("inv", "example"), _examples(positive=False))
def test_negative_example_fails(inv: SpecInvariant, example: InvariantExample) -> None:
    """A negative example MUST violate its invariant (no check is vacuous)."""
    assert run_example(inv, example)


@pytest.mark.parametrize("scenario", _scenario_params())
def test_scenario_vectors_satisfy_invariants(scenario: dict[str, Any]) -> None:
    """Initial/expected components and initial->expected satisfy every invariant."""
    errors = check_scenario_vectors(scenario)
    assert not errors, errors


@pytest.mark.parametrize("scenario", _scenario_params(ical_compatible_scenarios()))
def test_oracle_states_satisfy_invariants(scenario: dict[str, Any]) -> None:
    """The live oracle state satisfies every invariant before and after the operation."""
    store = CheckedStore(
        scenario["initial_components"],
        policy_from_modes(scenario.get("modes")),
        legacy_input=bool(scenario.get("legacy_input")),
        strict=False,
    )
    dispatch_scenario_operations(store, scenario, label="oracle")
    assert not store.violations, store.violations


def test_cleanroom_scope_targets_exist() -> None:
    """Explicit clean-room directories and top-level modules all exist on disk."""
    for dirname in _CLEANROOM_DIRS:
        dir_path = SPEC_DIR / dirname
        assert dir_path.is_dir(), f"Missing clean-room directory: {dirname}"
        assert any(p.name != "__init__.py" for p in dir_path.rglob("*.py")), (
            f"Empty clean-room directory: {dirname}"
        )
    for fname in _CLEANROOM_TOP_LEVEL_MODULES:
        assert (SPEC_DIR / fname).is_file(), f"Missing clean-room module: {fname}"


@pytest.mark.parametrize("fname", CLEANROOM_FILES)
def test_cleanroom_modules_have_no_implementation_imports(fname: str) -> None:
    """Clean-room spec/oracle/invariant modules import nothing from `ical` and name no implementation symbol."""
    text = (SPEC_DIR / fname).read_text(encoding="utf-8")
    assert "import ical" not in text
    assert "from ical" not in text
    for term in FORBIDDEN_IMPLEMENTATION_TERMS:
        assert term not in text, f"{fname}: forbidden term {term!r}"


def test_floating_and_zoned_series_transitions_satisfy_invariants() -> None:
    """Whole-series floating <-> TZID transitions satisfy I-K-004 and I-T-005."""
    store = CheckedStore(policy=ICAL_POLICY)
    store.add(
        {
            "uid": "fl-tz-1",
            "summary": "Standup",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T09:30:00",
            "rrule": "FREQ=DAILY;UNTIL=20250503T090000",
            "rdate": ["2025-05-05T09:00:00"],
        }
    )
    store.delete("fl-tz-1", "20250502T090000", "NONE")
    store.edit("fl-tz-1", {"summary": "Ov"}, recurrence_id="20250503T090000")
    store.edit(
        "fl-tz-1",
        {
            "dtstart": "2025-05-01T09:00:00-04:00[America/New_York]",
            "dtend": "2025-05-01T09:30:00-04:00[America/New_York]",
        },
    )
    assert len(store.expand_timeline()) == 3
    store.edit("fl-tz-1", {"summary": "Zoned Ov"}, recurrence_id="20250502T090000")
    store.edit(
        "fl-tz-1",
        {"dtstart": "2025-05-01T10:00:00", "dtend": "2025-05-01T10:30:00"},
    )
    assert len(store.expand_timeline()) == 2


def test_canonical_rrule_duration_and_minted_uid_avoid_false_positives() -> None:
    """Serializer re-ordering (RRULE/DURATION) and fresh split UUIDs pass transitions."""
    before = [
        {
            "type": "VEVENT",
            "uid": "u1",
            "summary": "Sync",
            "dtstart": "2025-05-05T09:00:00",
            "duration": "PT60M",
            "rrule": "FREQ=WEEKLY;BYDAY=WE,MO;COUNT=4",
            "sequence": 0,
            "created": "2025-05-01T00:00:00Z",
            "dtstamp": "2025-05-01T00:00:00Z",
        }
    ]
    after = [
        {
            **before[0],
            "duration": "PT1H",
            "rrule": "COUNT=4;BYDAY=MO,WE;FREQ=WEEKLY",
        }
    ]
    assert not check_transition(
        ALL_INVARIANTS,
        Transition(before=before, operation={"op": "edit", "uid": "u1"}, after=after),
    )

    split_before = [
        {
            "type": "VEVENT",
            "uid": "s1",
            "summary": "Daily",
            "dtstart": "2025-05-01T09:00:00",
            "duration": "PT1H",
            "rrule": "FREQ=DAILY;COUNT=5",
            "exdate": ["2025-05-02T09:00:00", "2025-05-03T09:00:00"],
            "sequence": 0,
        }
    ]

    def _split_state(new_uid: str, exdates: list[str]) -> list[dict[str, Any]]:
        return [
            {
                "type": "VEVENT",
                "uid": "s1",
                "summary": "Daily",
                "dtstart": "2025-05-01T09:00:00",
                "duration": "PT1H",
                "rrule": "FREQ=DAILY;UNTIL=20250504T085959",
                "exdate": exdates,
                "sequence": 1,
                "related_to": [{"uid": new_uid, "reltype": "NEXT"}],
            },
            {
                "type": "VEVENT",
                "uid": new_uid,
                "summary": "Renamed",
                "dtstart": "2025-05-04T09:00:00",
                "duration": "PT1H",
                "rrule": "FREQ=DAILY;COUNT=2",
                "sequence": 0,
                "related_to": [{"uid": "s1", "reltype": "FIRST"}],
            },
        ]

    t_split = Transition(
        before=split_before,
        operation={
            "op": "edit",
            "uid": "s1",
            "recurrence_id": "20250504T090000",
            "range": "THIS_AND_FUTURE",
            "patch": {"summary": "Renamed"},
        },
        after=_split_state(
            "uuid-run-1", ["2025-05-02T09:00:00", "2025-05-03T09:00:00"]
        ),
        permuted_afters=[
            _split_state("uuid-run-2", ["2025-05-03T09:00:00", "2025-05-02T09:00:00"])
        ],
    )
    assert not check_transition(ALL_INVARIANTS, t_split)


def test_live_transition_rejects_stripped_metadata_and_missing_override_dtstart() -> (
    None
):
    """Stripping SEQUENCE/CREATED/DTSTAMP on live transitions or override DTSTART fails."""
    before = [
        {
            "type": "VEVENT",
            "uid": "u1",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "sequence": 2,
            "created": "2025-05-01T00:00:00Z",
            "dtstamp": "2025-05-01T00:00:00Z",
        }
    ]
    stripped = [
        {
            "type": "VEVENT",
            "uid": "u1",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
        }
    ]
    errs = check_transition(
        ALL_INVARIANTS,
        Transition(
            before=before, operation={"op": "edit", "uid": "u1"}, after=stripped
        ),
    )
    assert any("I-T-005" in e and "sequence decreased" in e for e in errs)
    assert any("I-T-005" in e and "created changed" in e for e in errs)
    assert any("I-T-006" in e and "dtstamp removed" in e for e in errs)

    with pytest.raises(StoreError, match="missing dtstart"):
        expand_occurrences(
            [
                {
                    "type": "VEVENT",
                    "uid": "s1",
                    "dtstart": "2025-05-01T09:00:00",
                    "duration": "PT1H",
                    "rrule": "FREQ=DAILY;COUNT=2",
                },
                {
                    "type": "VEVENT",
                    "uid": "s1",
                    "recurrence_id": "20250502T09:00:00",
                },
            ]
        )


def test_checked_store_supports_pluggable_store_factory() -> None:
    """CheckedStore can wrap an external store factory without inheriting its state."""
    store = CheckedStore(store_factory=lambda comps: ReferenceStore(comps))
    store.add(
        {
            "uid": "ext-1",
            "summary": "Pluggable",
            "dtstart": "2025-05-01T09:00:00Z",
            "dtend": "2025-05-01T10:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=3",
        }
    )
    store.edit("ext-1", {"summary": "One"}, recurrence_id="20250502T090000Z")
    store.delete("ext-1", "20250503T090000Z", "NONE")
    assert not store.violations
    assert len(store.components) == 2


def test_expand_occurrences_this_and_future_rfc5545_lifecycle() -> None:
    """Verify RFC 5545 §3.8.4.4 RANGE=THISANDFUTURE laws in clean-room expansion."""
    comps: list[dict[str, Any]] = [
        {
            "type": "VEVENT",
            "uid": "rfc-taf",
            "summary": "Master",
            "dtstart": "2025-05-01T09:00:00Z",
            "dtend": "2025-05-01T10:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=6",
            "sequence": 0,
        },
        {
            "type": "VEVENT",
            "uid": "rfc-taf",
            "recurrence_id": "20250503T090000Z",
            "recurrence_id_range": "THISANDFUTURE",
            "summary": "Phase 1",
            "dtstart": "2025-05-03T11:00:00Z",
            "dtend": "2025-05-03T12:30:00Z",
            "sequence": 1,
        },
        {
            "type": "VEVENT",
            "uid": "rfc-taf",
            "recurrence_id": "20250504T090000Z",
            "summary": "Separate Override",
            "dtstart": "2025-05-04T15:00:00Z",
            "dtend": "2025-05-04T16:00:00Z",
            "sequence": 1,
        },
        {
            "type": "VEVENT",
            "uid": "rfc-taf",
            "recurrence_id": "20250505T090000Z",
            "recurrence_id_range": "THISANDFUTURE",
            "summary": "Phase 2",
            "status": "CANCELLED",
            "dtstart": "2025-05-05T14:00:00Z",
            "dtend": "2025-05-05T14:30:00Z",
            "sequence": 2,
        },
    ]
    occs = expand_occurrences(comps)
    # All 6 slots keep their original unshifted RECURRENCE-ID keys.
    assert sorted(occs) == [("rfc-taf", f"2025050{d}T090000Z") for d in range(1, 7)]
    # Prior occurrences (May 1-2) are untouched.
    assert occs[("rfc-taf", "20250502T090000Z")].start.hour == 9
    assert ("summary", "'Master'") in occs[("rfc-taf", "20250502T090000Z")].content
    # Phase 1 (May 3) shifts +2h and adopts 90m duration.
    may3 = occs[("rfc-taf", "20250503T090000Z")]
    assert may3.start.hour == 11
    assert may3.end is not None and (may3.end - may3.start).total_seconds() == 5400
    assert ("summary", "'Phase 1'") in may3.content
    # Separate Range.NONE override (May 4) is unaffected by THISANDFUTURE.
    may4 = occs[("rfc-taf", "20250504T090000Z")]
    assert may4.start.hour == 15
    assert ("summary", "'Separate Override'") in may4.content
    # Phase 2 (May 5-6) shifts relative to original 09:00Z (not stacking +2h) and propagates STATUS.
    may6 = occs[("rfc-taf", "20250506T090000Z")]
    assert may6.start.hour == 14
    assert may6.end is not None and (may6.end - may6.start).total_seconds() == 1800
    assert ("summary", "'Phase 2'") in may6.content
    assert ("status", "'CANCELLED'") in may6.content


def test_this_and_future_dst_gap_chained_legacy_and_range_validation() -> None:
    """Verify DST gap folding, chained legacy recurring segments, and I-C-015 rejection."""
    # Spring-forward DST gap: shifting 01:30 + 1h on 2026-03-08 (America/New_York)
    # lands on non-existent 02:30 and must fold forward to 03:30 EDT cleanly.
    gap_comps: list[dict[str, Any]] = [
        {"type": "VTIMEZONE", "tz_id": "America/New_York"},
        {
            "type": "VEVENT",
            "uid": "dst-gap-taf",
            "summary": "Early",
            "dtstart": "2026-03-06T01:30:00-05:00[America/New_York]",
            "dtend": "2026-03-06T02:00:00-05:00[America/New_York]",
            "rrule": "FREQ=DAILY;COUNT=4",
        },
        {
            "type": "VEVENT",
            "uid": "dst-gap-taf",
            "recurrence_id": "TZID=America/New_York:20260307T013000",
            "recurrence_id_range": "THISANDFUTURE",
            "summary": "Shifted",
            "dtstart": "2026-03-07T02:30:00-05:00[America/New_York]",
            "dtend": "2026-03-07T03:00:00-05:00[America/New_York]",
        },
    ]
    gap_occs = expand_occurrences(gap_comps)
    # 03:30 EDT (-04:00) == 07:30 UTC
    assert gap_occs[("dst-gap-taf", "20260308T013000")].start.hour == 7
    assert gap_occs[("dst-gap-taf", "20260308T013000")].start.minute == 30

    # Chained legacy recurring THISANDFUTURE segments: F1 (May 4) must NOT wipe out F2 (May 7).
    chained_legacy: list[dict[str, Any]] = [
        {
            "type": "VEVENT",
            "uid": "legacy-chain",
            "summary": "Master",
            "dtstart": "2025-05-01T09:00:00Z",
            "dtend": "2025-05-01T10:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=9",
        },
        {
            "type": "VEVENT",
            "uid": "legacy-chain",
            "recurrence_id": "20250504T090000Z",
            "recurrence_id_range": "THISANDFUTURE",
            "summary": "F1",
            "dtstart": "2025-05-04T10:00:00Z",
            "dtend": "2025-05-04T11:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=6",
        },
        {
            "type": "VEVENT",
            "uid": "legacy-chain",
            "recurrence_id": "20250507T090000Z",
            "recurrence_id_range": "THISANDFUTURE",
            "summary": "F2",
            "dtstart": "2025-05-07T12:00:00Z",
            "dtend": "2025-05-07T13:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=2",
        },
    ]
    legacy_occs = expand_occurrences(chained_legacy)
    assert ("summary", "'F1'") in legacy_occs[
        ("legacy-chain", "20250505T100000Z")
    ].content
    assert ("summary", "'F2'") in legacy_occs[
        ("legacy-chain", "20250507T120000Z")
    ].content
    assert ("summary", "'F2'") in legacy_occs[
        ("legacy-chain", "20250508T120000Z")
    ].content

    # ReferenceStore rejects invalid recurrence_id_range instead of silently dropping it.
    store = ReferenceStore()
    with pytest.raises(StoreError, match="I-C-015"):
        store.add(
            {
                "uid": "bad-range-1",
                "summary": "Bad",
                "dtstart": "2025-05-01T09:00:00Z",
                "dtend": "2025-05-01T10:00:00Z",
                "recurrence_id": None,
                "recurrence_id_range": "THISANDFUTURE",
            }
        )
    with pytest.raises(StoreError, match="I-C-015"):
        store.add(
            {
                "uid": "bad-range-2",
                "summary": "Bad",
                "dtstart": "2025-05-01T09:00:00Z",
                "dtend": "2025-05-01T10:00:00Z",
                "recurrence_id": "20250501T090000Z",
                "recurrence_id_range": "THISANDPRIOR",
            }
        )


def test_rrule_oracle_has_zero_dateutil_imports() -> None:
    """`checks/rrule_oracle.py` must depend solely on Python stdlib (no `dateutil`)."""
    oracle_path = SPEC_DIR / "checks" / "rrule_oracle.py"
    source = oracle_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(oracle_path))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".")[0])

    assert "dateutil" not in imported_roots
    code_after_docstring = source.split('"""', 2)[-1]
    assert "dateutil" not in code_after_docstring
