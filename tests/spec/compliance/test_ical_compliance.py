"""Compliance, invariant, and differential test suite for ical's EventStore/TodoStore.

Runs all spec scenarios compatible with `ICAL_POLICY` against `IcalStoreBackend`:
1. Unified single-pass compliance per scenario (`expected_components`/`expected_timeline`,
   `I-C/K/T` state and transition invariants via `CheckedStore`, differential parity against
   `ReferenceStore(policy=ICAL_POLICY)`, `.ics` round-trip and VTIMEZONE offset fidelity,
   and `I-W-002..008` wire invariants).
2. `VTODO` mirror pass verifying `TodoStore` parity, invariants, and `.ics` round-trip.
3. Bounded BFS multi-step model checking against `ReferenceStore(policy=ICAL_POLICY)`.
"""

from __future__ import annotations

import copy
import datetime
import os
from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.recurrence import Recurrences
from ical.timezone import IcsTimezoneInfo
from ical.types import Period

from ..ical_bridge import (
    IcalStoreBackend,
    execute_scenario_on_both,
    expand_ical_timeline,
    format_ical_dt,
    ical_compatible_scenarios,
    make_checked_ical_store,
    roundtrip_ical_calendar,
    serialize_ical_calendar,
)
from ..checks.common import CheckContext
from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import check_state, run_state_check, run_wire_check
from ..checks.wire import WirePair
from ..operation_schema import scenario_operations
from ..oracle.temporal import parse_temporal
from ..scenario_runner import _project_components, _project_timeline
from ..state_explorer import BFS_SEEDS, ExploredState, bfs_explore

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_UNTIL_MATCHES_DTSTART = _INV_BY_ID["I-C-007"]
_INV_EXDATE_RDATE_ALIGN = _INV_BY_ID["I-C-011"]
_WIRE_PAIR_INVARIANTS = (
    _INV_BY_ID["I-W-002"],
    _INV_BY_ID["I-W-003"],
    _INV_BY_ID["I-W-004"],
)
_WIRE_SINGLE_INVARIANTS = (
    _INV_BY_ID["I-W-005"],
    _INV_BY_ID["I-W-006"],
    _INV_BY_ID["I-W-007"],
    _INV_BY_ID["I-W-008"],
)

COMPATIBLE_SCENARIOS = ical_compatible_scenarios()
SCENARIO_PARAMS = [
    pytest.param(rule_id, idx, name, scen, id=f"{rule_id}[{idx}]-{name}")
    for rule_id, idx, name, scen in COMPATIBLE_SCENARIOS
]


def _mirror_component_to_vtodo(
    comp: dict[str, Any], *, is_patch: bool
) -> dict[str, Any]:
    """Convert a spec VEVENT component or patch dict into its VTODO equivalent."""
    if comp.get("type") == "VTIMEZONE":
        return copy.deepcopy(comp)
    out: dict[str, Any] = {}
    for key, val in comp.items():
        if key == "type":
            out[key] = "VTODO"
        elif key == "dtend":
            out["due"] = copy.deepcopy(val)
        else:
            out[key] = copy.deepcopy(val)
    if not is_patch:
        out["type"] = "VTODO"
    return out


def _mirror_scenario_to_vtodo(scenario: dict[str, Any]) -> dict[str, Any]:
    """Mirror a VEVENT spec scenario to VTODO (`VEVENT` -> `VTODO`, `dtend` -> `due`)."""
    mirrored = copy.deepcopy(scenario)
    mirrored["initial_components"] = [
        _mirror_component_to_vtodo(c, is_patch=False)
        for c in mirrored.get("initial_components", [])
    ]
    for op in scenario_operations(mirrored):
        if op.get("op") == "add":
            op["default_type"] = "VTODO"
        if isinstance(op.get("item"), dict):
            op["item"] = _mirror_component_to_vtodo(op["item"], is_patch=False)
        if isinstance(op.get("patch"), dict):
            op["patch"] = _mirror_component_to_vtodo(op["patch"], is_patch=True)
    return mirrored


def _dict_is_vtodo(comp: dict[str, Any], default_type: str | None) -> bool:
    ctype = comp.get("type") or default_type
    if ctype == "VTODO":
        return True
    if ctype == "VEVENT":
        return False
    return any(key in comp for key in ("due", "status", "completed"))


def _scenario_is_already_vtodo(scenario: dict[str, Any]) -> bool:
    """Return True if the scenario already targets a VTODO component."""
    comps = scenario.get("initial_components", [])
    return any(
        c.get("type") != "VTIMEZONE" and _dict_is_vtodo(c, None) for c in comps
    ) or any(
        isinstance(op.get("item"), dict)
        and _dict_is_vtodo(op["item"], op.get("default_type"))
        for op in scenario_operations(scenario)
    )


VTODO_MIRROR_SCENARIO_PARAMS = [
    pytest.param(
        rule_id,
        idx,
        name,
        _mirror_scenario_to_vtodo(scen),
        id=f"{rule_id}[{idx}]-{name}-vtodo",
    )
    for rule_id, idx, name, scen in COMPATIBLE_SCENARIOS
    if not _scenario_is_already_vtodo(scen)
]


def test_ical_compatible_scenarios_discovered() -> None:
    """Ensure ICAL_POLICY selects compatible rule scenarios."""
    assert COMPATIBLE_SCENARIOS


def _wire_invariant_violations(ics1: str, ics2: str) -> list[str]:
    """Return I-W-002 through I-W-008 violations for a serialized ICS round-trip."""
    pair = WirePair(ics_before=ics1, ics_after=ics2)
    single = WirePair(ics_after=ics1)
    violations: list[str] = []
    for inv in _WIRE_PAIR_INVARIANTS:
        errors = run_wire_check(inv, pair)
        if errors:
            violations.append(f"{inv.id}: {errors}")
    for inv in _WIRE_SINGLE_INVARIANTS:
        errors = run_wire_check(inv, single)
        if errors:
            violations.append(f"{inv.id}: {errors}")
    return violations


@pytest.mark.spec_invariant(
    "ALL_STATE_TRANSITION",
    "I-W-002",
    "I-W-003",
    "I-W-004",
    "I-W-005",
    "I-W-006",
    "I-W-007",
    "I-W-008",
)
@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_scenario_compliance(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Verify vectors, I-C/K/T invariants, oracle parity, round-trip, and I-W-002..008."""
    label = f"{rule_id}[{idx}] ({name})"
    checked, oracle = execute_scenario_on_both(scenario)
    assert isinstance(checked.backend, IcalStoreBackend)
    backend = checked.backend

    # Stage 1: State and transition invariants (I-C/K/T)
    assert not checked.violations, f"{label} [invariants]: {checked.violations}"

    # Stage 2: Declarative rule vector expectations
    ical_comps = backend.components
    ical_tl = backend.expand_timeline()
    if scenario.get("expected_components") is not None:
        projected_comps = _project_components(
            ical_comps, scenario["expected_components"]
        )
        assert projected_comps == scenario["expected_components"], (
            f"{label} [rule-vectors] component mismatch"
        )
    if scenario.get("expected_timeline") is not None:
        projected_tl = _project_timeline(ical_tl, scenario["expected_timeline"])
        assert projected_tl == scenario["expected_timeline"], (
            f"{label} [rule-vectors] timeline mismatch"
        )

    # Stage 3: Differential parity against ReferenceStore(policy=ICAL_POLICY)
    oracle_tl = oracle.expand_timeline()
    assert ical_tl == oracle_tl, f"{label} [differential] timeline mismatch"

    # Stage 4: ICS serialization round-trip and VTIMEZONE offset fidelity
    ics1 = IcsCalendarStream.calendar_to_ics(backend.calendar)
    rt_cal = IcsCalendarStream.calendar_from_ics(ics1)
    assert serialize_ical_calendar(rt_cal) == ical_comps, (
        f"{label} [roundtrip] ICS component mismatch"
    )
    rt_tl = expand_ical_timeline(rt_cal)
    assert rt_tl == oracle_tl, f"{label} [roundtrip] ICS timeline mismatch"
    tz_violations = _vtimezone_offset_violations(rt_cal, rt_tl)
    assert not tz_violations, f"{label} [roundtrip] VTIMEZONE fidelity: {tz_violations}"

    # Stage 5: Wire invariants (I-W-002 through I-W-008)
    ics2 = IcsCalendarStream.calendar_to_ics(rt_cal)
    wire_violations = _wire_invariant_violations(ics1, ics2)
    assert not wire_violations, f"{label} [wire]: {wire_violations}"


@pytest.mark.spec_invariant("ALL_STATE_TRANSITION")
@pytest.mark.parametrize(
    ("rule_id", "idx", "name", "scenario"), VTODO_MIRROR_SCENARIO_PARAMS
)
def test_ical_vtodo_mirror_differential_and_invariants(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Mirror VEVENT spec scenarios to VTODO and verify TodoStore parity and invariants."""
    label = f"{rule_id}[{idx}] ({name}) VTODO"
    checked, oracle = execute_scenario_on_both(scenario)
    assert isinstance(checked.backend, IcalStoreBackend)
    backend = checked.backend

    assert not checked.violations, f"{label} [invariants]: {checked.violations}"

    oracle_tl = oracle.expand_timeline()
    ical_tl = backend.expand_timeline()
    assert ical_tl == oracle_tl, f"{label} [differential] timeline mismatch"

    ical_comps = backend.components
    rt_cal = roundtrip_ical_calendar(backend.calendar)
    assert serialize_ical_calendar(rt_cal) == ical_comps, (
        f"{label} [roundtrip] ICS component mismatch"
    )
    rt_tl = expand_ical_timeline(rt_cal)
    assert rt_tl == oracle_tl, f"{label} [roundtrip] ICS timeline mismatch"
    tz_violations = _vtimezone_offset_violations(rt_cal, rt_tl)
    assert not tz_violations, f"{label} [roundtrip] VTIMEZONE fidelity: {tz_violations}"


def _vtimezone_offset_violations(
    cal: Calendar,
    timeline: list[dict[str, Any]],
) -> list[str]:
    """Return RFC 5545 §3.6.5 offset mismatches between emitted VTIMEZONEs and ZoneInfo.

    Calendar._from_parsed_component prefers native ZoneInfo over embedded VTIMEZONEs
    on parse, so round-tripping through ical alone cannot detect broken VTIMEZONE
    definitions. Evaluating IcsTimezoneInfo.from_timezone directly closes that gap.
    """
    available = zoneinfo.available_timezones()
    violations: list[str] = []
    vtz_map: dict[str, IcsTimezoneInfo] = {}
    for vtz in cal.timezones:
        if (
            vtz.standard
            and vtz.daylight
            and vtz.standard[0].tz_offset_from.offset
            != vtz.daylight[0].tz_offset_to.offset
        ):
            violations.append(
                f"VTIMEZONE {vtz.tz_id!r} STD TZOFFSETFROM != DST TZOFFSETTO"
            )
        if vtz.tz_id in available:
            vtz_map[vtz.tz_id] = IcsTimezoneInfo.from_timezone(vtz)

    for occ in timeline:
        for field in ("dtstart", "dtend", "due"):
            raw = occ.get(field)
            if not raw:
                continue
            pt = parse_temporal(raw, field)
            if pt.kind != "TZID" or pt.tzid not in vtz_map:
                continue
            assert isinstance(pt.value, datetime.datetime)
            local_dt = pt.value.replace(tzinfo=None)
            ics_offset = vtz_map[pt.tzid].utcoffset(local_dt)
            zi_offset = zoneinfo.ZoneInfo(pt.tzid).utcoffset(local_dt)
            if ics_offset != zi_offset:
                violations.append(
                    f"VTIMEZONE {pt.tzid!r} on {field}={raw}: "
                    f"VTIMEZONE={ics_offset} != ZoneInfo={zi_offset}"
                )
    return violations


def _temporal_instant_key(raw: str | None) -> str:
    """Normalize a temporal string to UTC instant (for aware) or verbatim (date/floating)."""
    if not raw:
        return ""
    pt = parse_temporal(raw, "temporal")
    if isinstance(pt.value, datetime.datetime) and pt.value.tzinfo is not None:
        return pt.value.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return raw


def _timeline_key_from_entries(
    entries: list[dict[str, Any]], uid_reverse_map: dict[str, str]
) -> list[tuple[str, str, str, str, str, str, str]]:
    """Return a canonical, UID-mapped instant timeline key from expanded entries."""
    return sorted(
        (
            uid_reverse_map.get(occ["uid"], occ["uid"]),
            _temporal_instant_key(occ["dtstart"]),
            _temporal_instant_key(occ.get("dtend")),
            _temporal_instant_key(occ.get("due")),
            occ.get("summary") or "",
            occ.get("status") or "",
            _temporal_instant_key(occ.get("completed")),
        )
        for occ in entries
    )


def _timeline_key(
    store: Any, uid_reverse_map: dict[str, str]
) -> list[tuple[str, str, str, str, str, str, str]]:
    """Return a canonical, UID-mapped timeline key for differential comparison."""
    return _timeline_key_from_entries(store.expand_timeline(), uid_reverse_map)


@pytest.mark.parametrize(
    ("seed_name", "seed"),
    list(BFS_SEEDS.items()),
    ids=list(BFS_SEEDS.keys()),
)
def test_ical_bfs_bounded_model_check(
    seed_name: str, seed: list[dict[str, Any]]
) -> None:
    """Explore multi-step sequences via BFS, checking invariants and parity."""
    max_depth = 3
    max_states = 25 if os.environ.get("ICAL_EXHAUSTIVE_SPEC") == "1" else 12

    def _check_state(state: ExploredState) -> None:
        assert isinstance(state.backend.backend, IcalStoreBackend)
        ical_tl = expand_ical_timeline(state.backend.backend.calendar)
        expected_timeline = _timeline_key(state.oracle, {})
        assert (
            _timeline_key_from_entries(ical_tl, state.backend_to_oracle_uid)
            == expected_timeline
        ), f"{seed_name} trace={state.trace} timeline mismatch"
        rt_cal = roundtrip_ical_calendar(state.backend.backend.calendar)
        rt_tl = expand_ical_timeline(rt_cal)
        assert (
            _timeline_key_from_entries(rt_tl, state.backend_to_oracle_uid)
            == expected_timeline
        ), f"{seed_name} trace={state.trace} ICS round-trip timeline mismatch"
        rt_violations = check_state(ALL_INVARIANTS, serialize_ical_calendar(rt_cal))
        assert not rt_violations, (
            f"{seed_name} trace={state.trace} ICS round-trip invariant violations: "
            f"{rt_violations}"
        )

    states_explored = bfs_explore(
        seed, max_depth=max_depth, max_states=max_states, on_state=_check_state
    )
    assert states_explored == max_states


_THIS_AND_FUTURE_EVENT_SEED: list[dict[str, Any]] = [
    {
        "type": "VEVENT",
        "uid": "taf-seed",
        "summary": "Master",
        "dtstart": "2025-05-01T09:00:00Z",
        "dtend": "2025-05-01T10:00:00Z",
        "rrule": "FREQ=DAILY;COUNT=4",
        "sequence": 0,
    },
    {
        "type": "VEVENT",
        "uid": "taf-seed",
        "summary": "Future Series",
        "recurrence_id": "20250502T090000Z",
        "recurrence_id_range": "THISANDFUTURE",
        "dtstart": "2025-05-02T10:00:00Z",
        "dtend": "2025-05-02T11:00:00Z",
        "sequence": 1,
    },
]

_THIS_AND_FUTURE_TODO_SEED: list[dict[str, Any]] = [
    {
        "type": "VTODO",
        "uid": "taf-seed",
        "summary": "Master",
        "dtstart": "2025-05-01T09:00:00Z",
        "due": "2025-05-01T10:00:00Z",
        "rrule": "FREQ=DAILY;COUNT=4",
        "sequence": 0,
    },
    {
        "type": "VTODO",
        "uid": "taf-seed",
        "summary": "Future Series",
        "recurrence_id": "20250502T090000Z",
        "recurrence_id_range": "THISANDFUTURE",
        "dtstart": "2025-05-02T10:00:00Z",
        "due": "2025-05-02T11:00:00Z",
        "sequence": 1,
    },
]


@pytest.mark.parametrize(
    "seed",
    [
        pytest.param(_THIS_AND_FUTURE_EVENT_SEED, id="vevent"),
        pytest.param(_THIS_AND_FUTURE_TODO_SEED, id="vtodo"),
    ],
)
@pytest.mark.parametrize(
    ("op", "recurrence_id", "recurrence_range", "patch", "expected_timeline"),
    [
        pytest.param(
            "edit",
            "20250502T090000Z",
            "NONE",
            {"summary": "Day 2 Only"},
            [
                ("2025-05-01T09:00:00Z", "Master"),
                ("2025-05-02T10:00:00Z", "Day 2 Only"),
                ("2025-05-03T10:00:00Z", "Future Series"),
                ("2025-05-04T10:00:00Z", "Future Series"),
            ],
            id="none_edit_at_boundary",
        ),
        pytest.param(
            "delete",
            "20250502T090000Z",
            "NONE",
            None,
            [
                ("2025-05-01T09:00:00Z", "Master"),
                ("2025-05-03T10:00:00Z", "Future Series"),
                ("2025-05-04T10:00:00Z", "Future Series"),
            ],
            id="none_delete_at_boundary",
        ),
        pytest.param(
            "edit",
            "20250503T090000Z",
            "NONE",
            {"location": "Room B"},
            [
                ("2025-05-01T09:00:00Z", "Master"),
                ("2025-05-02T10:00:00Z", "Future Series"),
                ("2025-05-03T10:00:00Z", "Future Series"),
                ("2025-05-04T10:00:00Z", "Future Series"),
            ],
            id="none_edit_after_boundary",
        ),
        pytest.param(
            "delete",
            "20250503T090000Z",
            "NONE",
            None,
            [
                ("2025-05-01T09:00:00Z", "Master"),
                ("2025-05-02T10:00:00Z", "Future Series"),
                ("2025-05-04T10:00:00Z", "Future Series"),
            ],
            id="none_delete_after_boundary",
        ),
        pytest.param(
            "edit",
            "20250503T090000Z",
            "THIS_AND_FUTURE",
            {"summary": "Day 3+"},
            [
                ("2025-05-01T09:00:00Z", "Master"),
                ("2025-05-02T10:00:00Z", "Future Series"),
                ("2025-05-03T10:00:00Z", "Day 3+"),
                ("2025-05-04T10:00:00Z", "Day 3+"),
            ],
            id="taf_edit_after_boundary",
        ),
    ],
)
def test_ical_store_mutations_with_range_this_and_future_override(
    seed: list[dict[str, Any]],
    op: str,
    recurrence_id: str,
    recurrence_range: str,
    patch: dict[str, Any] | None,
    expected_timeline: list[tuple[str, str]],
) -> None:
    """Store edits/deletes on a calendar with RANGE=THISANDFUTURE satisfy all invariants."""
    backend = make_checked_ical_store(seed, strict=False)
    if op == "edit":
        assert patch is not None
        backend.edit(
            "taf-seed",
            patch,
            recurrence_id=recurrence_id,
            recurrence_range=recurrence_range,
        )
    else:
        backend.delete(
            "taf-seed",
            recurrence_id=recurrence_id,
            recurrence_range=recurrence_range,
        )
    assert not backend.violations, f"invariant violations: {backend.violations}"
    assert isinstance(backend.backend, IcalStoreBackend)
    actual = [
        (occ["dtstart"], occ["summary"] or "")
        for occ in expand_ical_timeline(backend.backend.calendar)
    ]
    assert actual == expected_timeline


def _recurrences_to_spec_components(rec: Recurrences) -> list[dict[str, Any]]:
    """Project a Recurrences model verbatim into spec component dicts (no fixups)."""
    base: dict[str, Any] = {
        "type": "VEVENT",
        "uid": "recurrences-check",
        "dtstart": format_ical_dt(rec.dtstart),
        "rdate": [
            format_ical_dt(val.start if isinstance(val, Period) else val)
            for val in rec.rdate
        ],
        "exdate": [format_ical_dt(val) for val in rec.exdate],
    }
    if not rec.rrule:
        return [base]
    return [{**base, "rrule": rule.as_rrule_str()} for rule in rec.rrule]


@pytest.mark.parametrize(
    "contentlines",
    [
        pytest.param(
            [
                "DTSTART:20250501T090000Z",
                "RRULE:FREQ=DAILY;UNTIL=20250503T090000Z",
                "EXDATE:20250502T090000Z",
                "RDATE:20250505T090000Z",
            ],
            id="valid-utc",
        ),
        pytest.param(
            [
                "DTSTART;TZID=America/New_York:20250501T090000",
                "RRULE:FREQ=DAILY;UNTIL=20250503T130000Z",
                "EXDATE;TZID=America/New_York:20250502T090000",
                "RDATE:20250505T130000Z",
            ],
            id="valid-tzid",
        ),
        pytest.param(
            [
                "DTSTART:20250501T090000",
                "RRULE:FREQ=DAILY;UNTIL=20250503T090000",
                "EXDATE:20250502T090000",
                "RDATE:20250505T090000",
            ],
            id="valid-floating",
        ),
        pytest.param(
            [
                "DTSTART;VALUE=DATE:20250501",
                "RRULE:FREQ=DAILY;UNTIL=20250503",
                "EXDATE;VALUE=DATE:20250502",
                "RDATE;VALUE=DATE:20250505",
            ],
            id="valid-date",
        ),
        pytest.param(
            [
                "DTSTART:20250501T090000Z",
                "RRULE:FREQ=DAILY;COUNT=3",
                "EXDATE:20250502T090000",
            ],
            id="utc-dtstart-floating-exdate",
        ),
        pytest.param(
            [
                "DTSTART;TZID=America/New_York:20250501T090000",
                "RRULE:FREQ=DAILY;COUNT=3",
                "EXDATE:20250502T090000",
            ],
            id="tzid-dtstart-floating-exdate",
        ),
        pytest.param(
            [
                "DTSTART;TZID=America/New_York:20250501T090000",
                "RDATE:20250505T090000",
            ],
            id="tzid-dtstart-floating-rdate",
        ),
        pytest.param(
            [
                "DTSTART;TZID=America/New_York:20250501T090000",
                "RDATE;VALUE=PERIOD:20250505T090000/PT1H",
            ],
            id="tzid-dtstart-floating-rdate-period",
        ),
        pytest.param(
            [
                "DTSTART;TZID=America/New_York:20250501T090000",
                "RRULE:FREQ=DAILY;UNTIL=20250503T090000",
            ],
            id="tzid-dtstart-floating-until",
        ),
        pytest.param(
            [
                "DTSTART:20250501T090000Z",
                "RRULE:FREQ=DAILY;COUNT=3",
                "EXDATE;VALUE=DATE:20250502",
            ],
            id="utc-dtstart-date-exdate",
        ),
        pytest.param(
            [
                "DTSTART:20250501T090000Z",
                "RDATE;VALUE=DATE:20250505",
            ],
            id="utc-dtstart-date-rdate",
        ),
        pytest.param(
            [
                "DTSTART:20250501T090000Z",
                "RRULE:FREQ=DAILY;UNTIL=20250503",
            ],
            id="utc-dtstart-date-until",
        ),
        pytest.param(
            [
                "DTSTART;VALUE=DATE:20250501",
                "RRULE:FREQ=DAILY;UNTIL=20250503T090000",
            ],
            id="date-dtstart-datetime-until",
        ),
        pytest.param(
            [
                "DTSTART;VALUE=DATE:20250501",
                "RRULE:FREQ=DAILY;COUNT=3",
                "EXDATE:20250502T090000",
            ],
            id="date-dtstart-datetime-exdate",
        ),
    ],
)
def test_recurrences_align_until_exdate_rdate_with_dtstart(
    contentlines: list[str],
) -> None:
    """Recurrences keeps UNTIL, EXDATE, and RDATE aligned with DTSTART (#699).

    RFC 5545 §3.3.10 (I-C-007) requires RRULE UNTIL to match DTSTART's value
    type and to be UTC whenever DTSTART has a timezone (or floating when
    DTSTART is floating). RFC 5545 §3.8.5.1 / §3.8.5.2 (I-C-011) requires
    EXDATE and RDATE entries to match DTSTART's date vs date-time type and
    floating vs timezone-aware form so recurrence expansion succeeds cleanly.
    """
    rec = Recurrences.from_basic_contentlines(contentlines)
    comps = _recurrences_to_spec_components(rec)
    ctx = CheckContext()
    errors = [
        *run_state_check(_INV_UNTIL_MATCHES_DTSTART, comps, ctx),
        *run_state_check(_INV_EXDATE_RDATE_ALIGN, comps, ctx),
    ]
    assert not errors, errors
    assert list(rec.as_rrule())


@pytest.mark.parametrize(
    "contentlines",
    [
        pytest.param(
            [
                "DTSTART:20250501T090000",
                "RRULE:FREQ=DAILY;UNTIL=20250503T090000Z",
            ],
            id="floating-dtstart-utc-until",
        ),
        pytest.param(
            [
                "DTSTART;VALUE=DATE:20250501",
                "RDATE;VALUE=PERIOD:20250503T090000/PT1H",
            ],
            id="date-dtstart-period-rdate",
        ),
    ],
)
def test_recurrences_rejects_invalid_until_and_rdate_combinations(
    contentlines: list[str],
) -> None:
    """Recurrences rejects RFC 5545 §3.3.10 / §3.8.5.2 invalid combinations (#699).

    A floating DTSTART cannot be paired with a UTC UNTIL (I-C-007), and a
    DATE DTSTART cannot be paired with an RDATE PERIOD value.
    """
    with pytest.raises(CalendarParseError):
        Recurrences.from_basic_contentlines(contentlines)
