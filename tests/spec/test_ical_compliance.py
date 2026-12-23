"""Compliance, invariant, and differential test suite for ical's EventStore/TodoStore.

Runs all spec scenarios compatible with `ICAL_POLICY` against `IcalStoreBackend`:
1. Rule scenario vector compliance (`expected_components`, `expected_timeline`).
2. All `I-*` state and transition invariants via `CheckedStore(store_factory=IcalStoreBackend)`.
3. Differential timeline & `.ics` round-trip parity against `ReferenceStore(policy=ICAL_POLICY)`.
4. Bounded BFS multi-step model checking against `ReferenceStore(policy=ICAL_POLICY)`.
"""

from __future__ import annotations

from collections import Counter
import copy
import datetime
import pathlib
from collections import deque
from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import enable_compat_mode
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.recurrence import Recurrences
from ical.store import EventStore, TodoStore
from ical.timezone import IcsTimezoneInfo
from ical.todo import Todo
from ical.types import Period, Range

from .ical_bridge import (
    ICAL_ERROR_TYPES,
    ICAL_POLICY,
    IcalStoreBackend,
    execute_scenario_on_both,
    execute_scenario_on_ical,
    expand_ical_timeline,
    format_ical_dt,
    format_ical_rid,
    ical_compatible_scenarios,
    make_checked_ical_store,
    roundtrip_ical_calendar,
    serialize_ical_calendar,
)
from .checks.common import CheckContext, Transition
from .checks.harness import ALL_INVARIANTS
from .checks.registry import check_state, check_transition, run_state_check
from .operation_schema import scenario_operations
from .oracle.policy import StoreError
from .oracle.temporal import format_temporal_like, parse_temporal, shift_wall_clock
from .oracle.store import ReferenceStore
from .scenario_runner import dispatch_scenario_operations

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


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_rule_scenarios(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Execute each ICAL_POLICY-compatible scenario against IcalStoreBackend."""
    _backend, actual_comps, actual_tl = execute_scenario_on_ical(scenario)
    if scenario.get("expected_components") is not None:
        assert actual_comps == scenario["expected_components"], (
            f"{rule_id}[{idx}] ({name}) component mismatch"
        )
    if scenario.get("expected_timeline") is not None:
        assert actual_tl == scenario["expected_timeline"], (
            f"{rule_id}[{idx}] ({name}) timeline mismatch"
        )


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_invariants_on_scenarios(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Assert all I-* state and transition invariants on live IcalStoreBackend."""
    store = make_checked_ical_store(
        scenario.get("initial_components", []),
        legacy_input=bool(scenario.get("legacy_input")),
        strict=False,
    )
    dispatch_scenario_operations(
        store,
        scenario,
        error_types=ICAL_ERROR_TYPES,
        check_error_message=False,
        label="ical store",
    )
    assert not store.violations, (
        f"{rule_id}[{idx}] ({name}) invariant violations: {store.violations}"
    )


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_differential_timeline_and_roundtrip(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Compare expanded timeline and ICS round-trip parity against ReferenceStore."""
    backend, oracle = execute_scenario_on_both(scenario)
    oracle_tl = oracle.expand_timeline()
    ical_tl = backend.expand_timeline()
    assert ical_tl == oracle_tl, (
        f"{rule_id}[{idx}] ({name}) differential timeline mismatch"
    )
    rt_cal = roundtrip_ical_calendar(backend.calendar)
    assert serialize_ical_calendar(rt_cal) == backend.components, (
        f"{rule_id}[{idx}] ({name}) ICS round-trip component mismatch"
    )
    rt_tl = expand_ical_timeline(rt_cal)
    assert rt_tl == oracle_tl, (
        f"{rule_id}[{idx}] ({name}) ICS round-trip timeline mismatch"
    )
    tz_violations = _vtimezone_offset_violations(rt_cal, rt_tl)
    assert not tz_violations, (
        f"{rule_id}[{idx}] ({name}) VTIMEZONE fidelity violations: {tz_violations}"
    )


@pytest.mark.parametrize(
    ("rule_id", "idx", "name", "scenario"), VTODO_MIRROR_SCENARIO_PARAMS
)
def test_ical_vtodo_mirror_differential_and_invariants(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Mirror VEVENT spec scenarios to VTODO and verify TodoStore parity and invariants."""
    store = make_checked_ical_store(
        scenario.get("initial_components", []),
        legacy_input=bool(scenario.get("legacy_input")),
        strict=False,
    )
    dispatch_scenario_operations(
        store,
        scenario,
        error_types=ICAL_ERROR_TYPES,
        check_error_message=False,
        label="ical store",
    )
    assert not store.violations, (
        f"{rule_id}[{idx}] ({name}) VTODO invariant violations: {store.violations}"
    )

    backend, oracle = execute_scenario_on_both(scenario)
    oracle_tl = oracle.expand_timeline()
    ical_tl = backend.expand_timeline()
    assert ical_tl == oracle_tl, (
        f"{rule_id}[{idx}] ({name}) VTODO differential timeline mismatch"
    )
    rt_cal = roundtrip_ical_calendar(backend.calendar)
    assert serialize_ical_calendar(rt_cal) == backend.components, (
        f"{rule_id}[{idx}] ({name}) VTODO ICS round-trip component mismatch"
    )
    rt_tl = expand_ical_timeline(rt_cal)
    assert rt_tl == oracle_tl, (
        f"{rule_id}[{idx}] ({name}) VTODO ICS round-trip timeline mismatch"
    )
    tz_violations = _vtimezone_offset_violations(rt_cal, rt_tl)
    assert not tz_violations, (
        f"{rule_id}[{idx}] ({name}) VTODO VTIMEZONE fidelity violations: {tz_violations}"
    )


def _vtimezone_offset_violations(
    cal: Calendar,
    timeline: list[dict[str, Any]],
) -> list[str]:
    """Return RFC 5545 §3.6.5 offset mismatches between emitted VTIMEZONEs and ZoneInfo.

    Calendar._propagate_timezones prefers native ZoneInfo over embedded VTIMEZONEs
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


_BFS_SEEDS: dict[str, list[dict[str, Any]]] = {
    "floating_rrule_rdate_exdate": [
        {
            "type": "VEVENT",
            "uid": "e1",
            "dtstart": "2026-04-01T10:00:00",
            "dtend": "2026-04-01T11:00:00",
            "summary": "Base",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-04-06T10:00:00"],
            "exdate": ["2026-04-02T10:00:00"],
            "sequence": 0,
        },
    ],
    "ny_dst_spring_forward": [
        {
            "type": "VEVENT",
            "uid": "dst1",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "dtend": "2026-03-07T02:30:00-05:00[America/New_York]",
            "summary": "DST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "ny_dst_fall_back": [
        {
            "type": "VEVENT",
            "uid": "dst-fb",
            "dtstart": "2026-10-31T01:30:00-04:00[America/New_York]",
            "dtend": "2026-10-31T02:30:00-04:00[America/New_York]",
            "summary": "FallBack",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-11-01T01:30:00-05:00[America/New_York]"],
            "sequence": 0,
        },
    ],
    "ny_dst_hourly_fallback": [
        {
            "type": "VEVENT",
            "uid": "dst-hr",
            "dtstart": "2026-11-01T00:30:00-04:00[America/New_York]",
            "dtend": "2026-11-01T01:00:00-04:00[America/New_York]",
            "summary": "HourlyFB",
            "rrule": "FREQ=HOURLY;COUNT=4",
            "sequence": 0,
        },
    ],
    "all_day_count": [
        {
            "type": "VEVENT",
            "uid": "ad1",
            "dtstart": "2026-04-01",
            "dtend": "2026-04-02",
            "summary": "AllDay",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "duration_dst_recurring": [
        {
            "type": "VEVENT",
            "uid": "dur1",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "duration": "PT1H",
            "summary": "DurDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_recurring": [
        {
            "type": "VTODO",
            "uid": "t1",
            "dtstart": "2026-04-01T09:00:00Z",
            "due": "2026-04-01T10:00:00Z",
            "summary": "Task",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_floating_rrule_rdate_exdate": [
        {
            "type": "VTODO",
            "uid": "t-float",
            "dtstart": "2026-04-01T10:00:00",
            "due": "2026-04-01T11:00:00",
            "summary": "TodoBase",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-04-06T10:00:00"],
            "exdate": ["2026-04-02T10:00:00"],
            "sequence": 0,
        },
    ],
    "todo_dst_spring_forward": [
        {
            "type": "VTODO",
            "uid": "t-dst-sf",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "due": "2026-03-07T02:30:00-05:00[America/New_York]",
            "summary": "TodoDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_dst_fall_back": [
        {
            "type": "VTODO",
            "uid": "t-dst-fb",
            "dtstart": "2026-10-31T01:30:00-04:00[America/New_York]",
            "due": "2026-10-31T02:30:00-04:00[America/New_York]",
            "summary": "TodoFallBack",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-11-01T01:30:00-05:00[America/New_York]"],
            "sequence": 0,
        },
    ],
    "todo_dst_hourly_fallback": [
        {
            "type": "VTODO",
            "uid": "t-dst-hr",
            "dtstart": "2026-11-01T00:30:00-04:00[America/New_York]",
            "due": "2026-11-01T01:00:00-04:00[America/New_York]",
            "summary": "TodoHourlyFB",
            "rrule": "FREQ=HOURLY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_all_day": [
        {
            "type": "VTODO",
            "uid": "t-ad",
            "dtstart": "2026-04-01",
            "due": "2026-04-02",
            "summary": "TodoAllDay",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_duration_recurring": [
        {
            "type": "VTODO",
            "uid": "t-dur",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "duration": "PT1H",
            "summary": "TodoDurDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_no_due_recurring": [
        {
            "type": "VTODO",
            "uid": "t-nodue",
            "dtstart": "2026-04-01T09:00:00Z",
            "summary": "TodoNoDue",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_parent_child": [
        {
            "type": "VTODO",
            "uid": "tp1",
            "dtstart": "2026-04-01T10:00:00Z",
            "due": "2026-04-01T11:00:00Z",
            "summary": "TodoParent",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "tc1",
            "dtstart": "2026-04-01T12:00:00Z",
            "due": "2026-04-01T13:00:00Z",
            "summary": "TodoChild",
            "related_to": [{"uid": "tp1", "reltype": "PARENT"}],
            "sequence": 0,
        },
    ],
    "parent_child": [
        {
            "type": "VEVENT",
            "uid": "p1",
            "dtstart": "2026-04-01T10:00:00Z",
            "dtend": "2026-04-01T11:00:00Z",
            "summary": "Parent",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VEVENT",
            "uid": "c1",
            "dtstart": "2026-04-01T12:00:00Z",
            "dtend": "2026-04-01T13:00:00Z",
            "summary": "Child",
            "related_to": [{"uid": "p1", "reltype": "PARENT"}],
            "sequence": 0,
        },
    ],
}

_BfsAction = tuple[str, tuple[Any, ...]]


def _shift_temporal(val: str, hours: int) -> str:
    """Shift a canonical temporal string by days (for DATE) or hours."""
    pt = parse_temporal(val, "dtstart")
    delta = (
        datetime.timedelta(days=1) if pt.is_date else datetime.timedelta(hours=hours)
    )
    return format_temporal_like(shift_wall_clock(pt.value, delta), pt)


def _store_uids(store: Any) -> set[str]:
    """Return the set of non-empty component UIDs in a store."""
    return {c["uid"] for c in store.components if c.get("uid")}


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


def _bfs_state_sig(store: ReferenceStore) -> tuple[Any, ...]:
    """Return a hashable state signature for BFS deduplication."""
    return tuple(
        sorted(
            (
                c.get("type", "VEVENT"),
                c.get("uid") or "",
                c.get("recurrence_id") or "",
                c.get("dtstart") or "",
                c.get("dtend") or "",
                c.get("due") or "",
                c.get("duration") or "",
                c.get("summary") or "",
                c.get("status") or "",
                c.get("completed") or "",
                c.get("rrule") or "",
                tuple(c.get("rdate", [])),
                tuple(c.get("exdate", [])),
                tuple(
                    sorted(
                        (r["uid"], r.get("reltype", "PARENT"))
                        for r in c.get("related_to", [])
                    )
                ),
            )
            for c in store.components
            if c.get("type") != "VTIMEZONE"
        )
    )


_NY_TZ = zoneinfo.ZoneInfo("America/New_York")


def _edit(
    uid: str,
    patch: dict[str, Any],
    rid: str | None = None,
    rng: str | None = None,
) -> _BfsAction:
    return ("edit", (uid, patch, rid, rng))


def _ny_dt(day: datetime.date, hour: int) -> str:
    dt = datetime.datetime.combine(day, datetime.time(hour, 0), tzinfo=_NY_TZ)
    return f"{dt.isoformat()}[America/New_York]"


def _bfs_actions(oracle: ReferenceStore, step: int) -> list[_BfsAction]:
    """Generate deterministic representative actions for each UID in oracle."""
    actions: list[_BfsAction] = []
    by_uid: dict[str, list[dict[str, Any]]] = {}
    for occ in oracle.expand_timeline():
        by_uid.setdefault(occ["uid"], []).append(occ)

    for uid, occs in sorted(by_uid.items()):
        picks = occs[:2]
        first = occs[0]
        first_pt = parse_temporal(first["dtstart"], "dtstart")
        first_date = (
            first_pt.value.date()
            if isinstance(first_pt.value, datetime.datetime)
            else first_pt.value
        )
        first_date_str = first_date.isoformat()
        next_date_str = (first_date + datetime.timedelta(days=1)).isoformat()
        is_todo = first.get("type") == "VTODO"
        end_field = "due" if is_todo else "dtend"

        # Shift by +1h so America/New_York 01:30 lands on 02:30, exercising
        # RFC 5545 §3.3.5 spring-forward DST gap resolution (02:30 -> 03:30-04:00).
        actions.append(
            _edit(
                uid,
                {
                    "dtstart": _shift_temporal(first["dtstart"], hours=1),
                    "summary": f"AllShift-{step}",
                },
            )
        )
        dur_edit: dict[str, Any] = {
            "duration": "P2D" if first_pt.is_date else "PT2H",
            "summary": f"Dur-{step}",
        }
        if is_todo:
            # RFC 5545 §3.6.2: VTODO DURATION requires DTSTART on the model.
            dur_edit["dtstart"] = first["dtstart"]
            next_status = (
                "NEEDS-ACTION" if first.get("status") == "COMPLETED" else "COMPLETED"
            )
            actions.append(
                _edit(
                    uid,
                    {"status": next_status, "summary": f"Status-{step}"},
                )
            )
        actions.append(_edit(uid, dur_edit))

        to_date_patch = {
            "dtstart": first_date_str,
            end_field: next_date_str,
            "summary": f"ToDate-{step}",
        }
        if first_pt.is_date or first_pt.kind == "FLOATING":
            # Transition DATE/FLOATING -> TZID (and FLOATING -> DATE).
            actions.append(
                _edit(
                    uid,
                    {
                        "dtstart": _ny_dt(first_date, 10),
                        end_field: _ny_dt(first_date, 11),
                        "summary": f"ToTzid-{step}",
                    },
                )
            )
            if first_pt.kind == "FLOATING":
                actions.append(_edit(uid, to_date_patch))
        if first_pt.kind in ("UTC", "TZID"):
            # Cross-timezone RDATE registration (I-K-006), atomic rejection when
            # IANA dtstart pairs with fixed-offset end (I-T-008), and TZID/UTC
            # transitions to DATE and FLOATING.
            actions.extend(
                [
                    _edit(
                        uid,
                        {
                            "rdate": ["TZID=Europe/London:20260410T150000"],
                            "summary": f"TzRdate-{step}",
                        },
                    ),
                    _edit(
                        uid,
                        {
                            "dtstart": "TZID=Europe/Berlin:20260401T090000",
                            end_field: "2026-04-01T10:00:00+02:00",
                        },
                    ),
                    _edit(uid, to_date_patch),
                    _edit(
                        uid,
                        {
                            "dtstart": f"{first_date_str}T10:00:00",
                            end_field: f"{first_date_str}T11:00:00",
                            "summary": f"ToFloat-{step}",
                        },
                    ),
                ]
            )
        if len(occs) > 1:
            actions.extend(
                [
                    _edit(
                        uid,
                        {
                            "rrule": "FREQ=DAILY;INTERVAL=2;COUNT=3",
                            "summary": f"RRule-{step}",
                        },
                    ),
                    _edit(
                        uid,
                        {"exdate": [occs[1]["dtstart"]], "summary": f"Exdate-{step}"},
                    ),
                ]
            )
        actions.append(("delete", (uid, None, None)))

        for occ in picks:
            rid = occ.get("recurrence_id") or occ["dtstart"]
            shifted_occ = _shift_temporal(occ["dtstart"], hours=1)
            actions.append(
                _edit(
                    uid,
                    {"dtstart": shifted_occ, "summary": f"OneShift-{step}"},
                    rid,
                    "NONE",
                )
            )
            if is_todo:
                occ_next_status = (
                    "NEEDS-ACTION" if occ.get("status") == "COMPLETED" else "COMPLETED"
                )
                actions.append(
                    _edit(
                        uid,
                        {"status": occ_next_status, "summary": f"OneStatus-{step}"},
                        rid,
                        "NONE",
                    )
                )
            actions.append(
                _edit(
                    uid,
                    {"dtstart": shifted_occ, "summary": f"TafShift-{step}"},
                    rid,
                    "THIS_AND_FUTURE",
                )
            )
            if len(occs) > 1:
                actions.append(
                    _edit(
                        uid,
                        {"rrule": "FREQ=DAILY;COUNT=2", "summary": f"TafRRule-{step}"},
                        rid,
                        "THIS_AND_FUTURE",
                    )
                )
            actions.append(("delete", (uid, rid, "NONE")))
            actions.append(("delete", (uid, rid, "THIS_AND_FUTURE")))

    return actions


def _apply_bfs_action(
    store: Any,
    action: _BfsAction,
    err_types: tuple[type[Exception], ...],
    uid_map: dict[str, str],
) -> tuple[bool, str | None]:
    """Apply one BFS action to oracle or IcalStoreBackend, catching expected errors."""
    op, args = action
    try:
        if op == "edit":
            uid, patch, rid, rng = args
            store.edit(
                uid_map.get(uid, uid),
                dict(patch),
                recurrence_id=rid,
                recurrence_range=rng,
            )
        else:
            uid, rid, rng = args
            store.delete(
                uid_map.get(uid, uid),
                recurrence_id=rid,
                recurrence_range=rng,
            )
        return True, None
    except err_types as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _replay_and_check_trace(
    seed_name: str,
    seed: list[dict[str, Any]],
    trace: list[_BfsAction],
) -> ReferenceStore | None:
    """Replay trace on both stores, asserting invariants, error parity, and timeline.

    Returns the resulting ReferenceStore if the trace succeeded, or None if both
    stores rejected the final operation.
    """
    oracle = ReferenceStore(seed, policy=ICAL_POLICY)
    backend = make_checked_ical_store(seed, strict=False)
    o_to_b: dict[str, str] = {}
    b_to_o: dict[str, str] = {}

    for step_idx, step_action in enumerate(trace):
        o_uids_before = _store_uids(oracle)
        b_uids_before = _store_uids(backend)
        o_ok, o_err = _apply_bfs_action(oracle, step_action, (StoreError,), {})
        b_ok, b_err = _apply_bfs_action(backend, step_action, ICAL_ERROR_TYPES, o_to_b)
        prefix = trace[: step_idx + 1]
        assert not backend.violations, (
            f"{seed_name} step {step_idx + 1} trace={prefix} "
            f"invariant violations: {backend.violations}"
        )
        assert o_ok == b_ok, (
            f"{seed_name} step {step_idx + 1} trace={prefix} "
            f"error mismatch: oracle=({o_ok}, {o_err}) ical=({b_ok}, {b_err})"
        )
        if not o_ok:
            return None

        o_new = _store_uids(oracle) - o_uids_before
        b_new = _store_uids(backend) - b_uids_before
        if len(o_new) == 1 and len(b_new) == 1:
            oracle_uid = next(iter(o_new))
            backend_uid = next(iter(b_new))
            o_to_b[oracle_uid] = backend_uid
            b_to_o[backend_uid] = oracle_uid

    assert isinstance(backend.backend, IcalStoreBackend)
    ical_tl = expand_ical_timeline(backend.backend.calendar)
    expected_timeline = _timeline_key(oracle, {})
    assert _timeline_key_from_entries(ical_tl, b_to_o) == expected_timeline, (
        f"{seed_name} trace={trace} timeline mismatch"
    )
    rt_cal = roundtrip_ical_calendar(backend.backend.calendar)
    rt_tl = expand_ical_timeline(rt_cal)
    assert _timeline_key_from_entries(rt_tl, b_to_o) == expected_timeline, (
        f"{seed_name} trace={trace} ICS round-trip timeline mismatch"
    )
    rt_violations = check_state(ALL_INVARIANTS, serialize_ical_calendar(rt_cal))
    assert not rt_violations, (
        f"{seed_name} trace={trace} ICS round-trip invariant violations: "
        f"{rt_violations}"
    )
    return oracle


@pytest.mark.parametrize(
    ("seed_name", "seed"),
    list(_BFS_SEEDS.items()),
    ids=list(_BFS_SEEDS.keys()),
)
def test_ical_bfs_bounded_model_check(
    seed_name: str, seed: list[dict[str, Any]]
) -> None:
    """Explore multi-step sequences via BFS, checking invariants and parity."""
    max_depth = 3
    max_states = 15
    queue: deque[list[_BfsAction]] = deque([[]])
    visited: set[tuple[Any, ...]] = set()
    states_explored = 0

    while queue and states_explored < max_states:
        trace = queue.popleft()
        oracle = ReferenceStore(seed, policy=ICAL_POLICY)
        for step_action in trace:
            _apply_bfs_action(oracle, step_action, (StoreError,), {})

        sig = _bfs_state_sig(oracle)
        if sig in visited:
            continue
        visited.add(sig)
        states_explored += 1

        if len(trace) >= max_depth:
            continue

        for action in _bfs_actions(oracle, len(trace) + 1):
            new_trace = [*trace, action]
            next_oracle = _replay_and_check_trace(seed_name, seed, new_trace)
            if next_oracle is not None and _bfs_state_sig(next_oracle) not in visited:
                queue.append(new_trace)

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


_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_UNTIL_MATCHES_DTSTART = _INV_BY_ID["I-C-007"]
_INV_EXDATE_RDATE_ALIGN = _INV_BY_ID["I-C-011"]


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


# ---------------------------------------------------------------------------
# Compat and real-world example corpus invariant sweeps (#928)
# ---------------------------------------------------------------------------

_CORPUS_SWEEP_CASES = [
    *[
        pytest.param(path, True, id=f"compat/{path.stem}")
        for path in sorted(pathlib.Path("tests/compat/testdata").glob("*.ics"))
    ],
    *[
        pytest.param(path, False, id=f"examples/{path.stem}")
        for path in sorted(pathlib.Path("tests/examples/testdata").glob("*.ics"))
    ],
]

# Fixtures referencing standard IANA TZIDs without embedding a VTIMEZONE block.
_MISSING_VTIMEZONE_TZIDS: dict[str, frozenset[str]] = {
    "tests/compat/testdata/google_dtstart_until_mismatch.ics": frozenset(
        {"America/New_York"}
    ),
    "tests/compat/testdata/office_365_extended_timezone.ics": frozenset(
        {"Europe/Berlin"}
    ),
    "tests/examples/testdata/icloud_stray_rrule_overrides.ics": frozenset(
        {"Europe/Amsterdam"}
    ),
    "tests/examples/testdata/store_edit_bugs.ics": frozenset({"Europe/Amsterdam"}),
}

# Legacy fixtures that intentionally carry stray RRULEs on RECURRENCE-ID overrides.
_LEGACY_STRAY_RRULE_FIXTURES = frozenset(
    {"tests/examples/testdata/icloud_stray_rrule_overrides.ics"}
)

# Exchange fixtures with custom non-IANA VTIMEZONE names that the clean-room oracle
# (stdlib ZoneInfo) cannot resolve, causing targeted I-C-011/I-C-012/I-T-010 reports.
_NON_IANA_TZIDS: dict[str, frozenset[str]] = {
    "tests/compat/testdata/office_356_custom_timezone.ics": frozenset(
        {"Central European Standard Time"}
    ),
    "tests/compat/testdata/office_360_nz_tz.ics": frozenset(
        {"New Zealand Standard Time"}
    ),
}


def _parse_corpus_fixture(fixture_path: pathlib.Path, *, use_compat: bool) -> Calendar:
    """Read and parse a corpus fixture strictly or under ``enable_compat_mode()``."""
    ics_in = fixture_path.read_text("utf-8")
    if use_compat:
        with enable_compat_mode(ics_in) as compat_ics:
            return IcsCalendarStream.calendar_from_ics(compat_ics)
    return IcsCalendarStream.calendar_from_ics(ics_in)


def _next_stamp(cal: Calendar, *, offset_minutes: int) -> datetime.datetime:
    """Return a UTC timestamp strictly after every DTSTAMP/LAST-MODIFIED in ``cal``."""
    stamps = [
        val
        for item in (*cal.events, *cal.todos)
        for val in (item.dtstamp, item.last_modified)
        if isinstance(val, datetime.datetime)
    ]
    base = max(stamps, default=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC))
    return base + datetime.timedelta(minutes=offset_minutes)


def _unexpected_state_errors(
    fixture_key: str, cal: Calendar, errors: list[str]
) -> list[str]:
    """Return state errors excluding exact known missing-VTIMEZONE and non-IANA TZID gaps."""
    missing_tzids = _MISSING_VTIMEZONE_TZIDS.get(fixture_key, frozenset())
    allowed_missing = {
        f"[I-K-006] no VTIMEZONE for referenced TZID {tzid!r}" for tzid in missing_tzids
    }
    custom_tzids = _NON_IANA_TZIDS.get(fixture_key, frozenset())
    custom_tz_uids = {
        ev.uid
        for ev in cal.events
        if isinstance(ev.dtstart, datetime.datetime)
        and str(ev.dtstart.tzinfo) in custom_tzids
    }
    unexpected: list[str] = []
    for err in errors:
        if err in allowed_missing:
            continue
        if (
            custom_tzids
            and err.startswith("[I-C-012]")
            and "malformed or fixed-offset " in err
            and any(err.endswith(f"[{tzid}]'") for tzid in custom_tzids)
        ):
            continue
        if (
            custom_tz_uids
            and err.startswith(("[I-C-011]", "[I-C-012]"))
            and err.endswith(
                ("exdate requires a valid dtstart", "rrule requires a valid dtstart")
            )
            and any(f"uid={uid!r}" in err for uid in custom_tz_uids)
        ):
            continue
        unexpected.append(err)
    return unexpected


def _unexpected_transition_errors(fixture_key: str, errors: list[str]) -> list[str]:
    """Filter only the known clean-room ZoneInfo expansion gap on custom VTIMEZONE fixtures."""
    custom_tzids = _NON_IANA_TZIDS.get(fixture_key)
    if not custom_tzids:
        return errors
    return [
        err
        for err in errors
        if not (
            err.startswith("[I-T-010] state cannot be expanded: Unknown IANA timezone")
            and any(f"'{tzid}'" in err for tzid in custom_tzids)
        )
    ]


def _check_store_step(
    fixture_key: str,
    before: list[dict[str, Any]],
    operation: dict[str, Any],
    after: list[dict[str, Any]],
    initial_state_errors: list[str],
    ctx: CheckContext,
) -> tuple[list[str], list[str]]:
    """Evaluate state-error drift (with multiplicity) and transition invariants."""
    after_state_errors = check_state(ALL_INVARIANTS, after, ctx)
    state_drift = list(
        (Counter(after_state_errors) - Counter(initial_state_errors)).elements()
    )
    trans_errors = _unexpected_transition_errors(
        fixture_key,
        check_transition(
            ALL_INVARIANTS,
            Transition(before=before, operation=operation, after=after),
        ),
    )
    return state_drift, trans_errors


@pytest.mark.parametrize(("fixture_path", "use_compat"), _CORPUS_SWEEP_CASES)
def test_corpus_synthetic_event_lifecycle_preserves_originals(
    fixture_path: pathlib.Path,
    use_compat: bool,
) -> None:
    """Adding, editing, and deleting a synthetic event restores originals and satisfies active I-C/I-K/I-T checks.

    Checks I-T-005, I-T-006, and I-T-010 (except the clean-room ZoneInfo gap on
    custom VTIMEZONE fixtures); I-T-001/002/003/004/007/008/009 do not apply to
    these single-step non-failing, unpermuted probes.
    """
    fixture_key = str(fixture_path)
    cal = _parse_corpus_fixture(fixture_path, use_compat=use_compat)
    ctx = CheckContext(legacy_input=fixture_key in _LEGACY_STRAY_RRULE_FIXTURES)

    initial_comps = serialize_ical_calendar(cal)
    initial_state_errors = check_state(ALL_INVARIANTS, initial_comps, ctx)
    assert not _unexpected_state_errors(fixture_key, cal, initial_state_errors)

    syn_uid = "corpus-sweep-probe-ev"
    t1 = _next_stamp(cal, offset_minutes=1)
    EventStore(cal, dtstamp_fn=lambda: t1).add(
        Event(
            uid=syn_uid,
            summary="Probe",
            dtstart=datetime.datetime(2026, 6, 10, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2026, 6, 10, 10, 0, tzinfo=datetime.UTC),
            dtstamp=t1,
        )
    )
    after_add = serialize_ical_calendar(cal)
    add_state_drift, add_trans = _check_store_step(
        fixture_key,
        initial_comps,
        {"op": "add", "item": {"uid": syn_uid}},
        after_add,
        initial_state_errors,
        ctx,
    )
    assert not add_state_drift, f"{fixture_key} add state: {add_state_drift}"
    assert not add_trans, f"{fixture_key} add trans: {add_trans}"

    t2 = _next_stamp(cal, offset_minutes=2)
    EventStore(cal, dtstamp_fn=lambda: t2).edit(
        syn_uid,
        Event(summary="Probe edited", dtstamp=t2),
    )
    after_edit = serialize_ical_calendar(cal)
    edit_state_drift, edit_trans = _check_store_step(
        fixture_key,
        after_add,
        {"op": "edit", "uid": syn_uid, "patch": {"summary": "Probe edited"}},
        after_edit,
        initial_state_errors,
        ctx,
    )
    assert not edit_state_drift, f"{fixture_key} edit state: {edit_state_drift}"
    assert not edit_trans, f"{fixture_key} edit trans: {edit_trans}"

    t3 = _next_stamp(cal, offset_minutes=3)
    EventStore(cal, dtstamp_fn=lambda: t3).delete(syn_uid)
    after_del = serialize_ical_calendar(cal)
    assert after_del == initial_comps
    del_state_drift, del_trans = _check_store_step(
        fixture_key,
        after_edit,
        {"op": "delete", "uid": syn_uid},
        after_del,
        initial_state_errors,
        ctx,
    )
    assert not del_state_drift, f"{fixture_key} delete state: {del_state_drift}"
    assert not del_trans, f"{fixture_key} delete trans: {del_trans}"


@pytest.mark.parametrize(("fixture_path", "use_compat"), _CORPUS_SWEEP_CASES)
def test_corpus_existing_item_metadata_edit_preserves_invariants(
    fixture_path: pathlib.Path,
    use_compat: bool,
) -> None:
    """Editing summary on an existing item preserves I-C/I-K and active I-T checks and round-trips.

    Checks I-T-005, I-T-006, I-T-010 (except the clean-room ZoneInfo gap on
    custom VTIMEZONE fixtures), and I-T-001 when the first event is an override;
    I-T-002/003/004/007/008/009 do not apply to this metadata-only probe.
    """
    fixture_key = str(fixture_path)
    cal = _parse_corpus_fixture(fixture_path, use_compat=use_compat)
    ctx = CheckContext(legacy_input=fixture_key in _LEGACY_STRAY_RRULE_FIXTURES)

    initial_comps = serialize_ical_calendar(cal)
    initial_state_errors = check_state(ALL_INVARIANTS, initial_comps, ctx)
    assert not _unexpected_state_errors(fixture_key, cal, initial_state_errors)

    t1 = _next_stamp(cal, offset_minutes=1)
    if cal.events:
        ev0 = cal.events[0]
        target_uid = ev0.uid
        target_rid = ev0.recurrence_id
        EventStore(cal, dtstamp_fn=lambda: t1).edit(
            target_uid,
            Event(summary="Sweep Edited", dtstamp=t1),
            recurrence_id=target_rid,
        )
        op: dict[str, Any] = {
            "op": "edit",
            "uid": target_uid,
            "recurrence_id": format_ical_rid(target_rid, stored=True),
            "patch": {"summary": "Sweep Edited"},
        }
        if target_rid is not None and target_rid.range != Range.NONE:
            op["range"] = target_rid.range.value
    else:
        assert cal.todos
        td0 = cal.todos[0]
        target_uid = td0.uid
        TodoStore(cal, dtstamp_fn=lambda: t1).edit(
            target_uid,
            Todo(summary="Sweep Edited", dtstamp=t1),
        )
        op = {
            "op": "edit",
            "uid": target_uid,
            "patch": {"summary": "Sweep Edited"},
        }

    after_meta = serialize_ical_calendar(cal)
    state_drift, trans_errors = _check_store_step(
        fixture_key, initial_comps, op, after_meta, initial_state_errors, ctx
    )
    assert not state_drift, f"{fixture_key} meta edit state: {state_drift}"
    assert not trans_errors, f"{fixture_key} meta edit trans: {trans_errors}"

    re_parsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal)
    )
    assert serialize_ical_calendar(re_parsed) == after_meta
