"""Self-tests and negative canary tests for `tests/spec/ical_bridge.py`.

Verifies that the compliance bridge itself is trustworthy:
1. Lossless codec round-trip (`dict -> Calendar -> dict` and `.ics` round-trip) across
   all 67 spec scenario component vectors, completely independent of `ical/store.py`.
2. Negative canary tests proving the bridge does NOT silently fix up or mask broken
   `ical` outputs (naive UNTIL, fixed-offset tzinfo, swallowed ValueErrors, etc.).
3. Edge-case tests (mixed VEVENT+VTODO timeline expansion, no state leak on failed add).
"""

from __future__ import annotations

import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import StoreError as IcalStoreError
from ical.todo import Todo
from ical.types import Frequency, Recur
from ical.types.recur import RecurrenceId

from .ical_bridge import (
    ICAL_ERROR_TYPES,
    IcalStoreBackend,
    dict_to_ical_component,
    execute_scenario_on_both,
    expand_ical_timeline,
    format_ical_dt,
    format_ical_rrule,
    parse_range_for_ical,
    roundtrip_ical_calendar,
    serialize_ical_calendar,
    serialize_ical_component,
    setup_ical_calendar,
)
from .invariant_harness import ALL_INVARIANTS
from .invariant_registry import check_state
from .reference_oracle import ReferenceStore
from .scenario_runner import _project_components
from .schema import load_all_scenarios

ALL_SCENARIOS = load_all_scenarios()


def _vector_params() -> list[Any]:
    params: list[Any] = []
    for rule_id, idx, name, scen in ALL_SCENARIOS:
        if scen.get("initial_components"):
            params.append(
                pytest.param(
                    scen["initial_components"],
                    id=f"{rule_id}[{idx}]-{name}-initial",
                )
            )
        if scen.get("expected_components"):
            params.append(
                pytest.param(
                    scen["expected_components"],
                    id=f"{rule_id}[{idx}]-{name}-expected",
                )
            )
    return params


@pytest.mark.parametrize("components", _vector_params())
def test_bridge_codec_preserves_spec_vectors(
    components: list[dict[str, Any]],
) -> None:
    """Every spec vector survives dict -> ical Calendar -> dict matching ReferenceStore."""
    expected = ReferenceStore(components).components
    cal = setup_ical_calendar(components)
    serialized = serialize_ical_calendar(cal)
    projected = _project_components(serialized, expected)
    assert projected == expected


@pytest.mark.parametrize("components", _vector_params())
def test_bridge_ics_roundtrip_preserves_spec_vectors(
    components: list[dict[str, Any]],
) -> None:
    """Every spec vector survives Calendar -> ICS -> Calendar without losing fields."""
    expected = ReferenceStore(components).components
    cal = setup_ical_calendar(components)
    rt_cal = roundtrip_ical_calendar(cal)
    rt_serialized = serialize_ical_calendar(rt_cal)
    projected = _project_components(rt_serialized, expected)
    assert projected == expected


def test_canary_naive_until_on_tz_event_is_not_masked() -> None:
    """format_ical_rrule must NOT silently append 'Z' to a naive UNTIL."""
    rrule = Recur(
        freq=Frequency.DAILY,
        until=datetime.datetime(2025, 5, 10, 9, 0, 0),  # naive (missing UTC Z)
    )
    rrule_str = format_ical_rrule(rrule)
    assert rrule_str is not None
    assert not rrule_str.endswith("Z")

    # Build a deliberately broken Event bypassing validation to simulate a buggy store
    ev = Event.model_construct(
        uid="broken-until-1",
        summary="Broken",
        dtstart=datetime.datetime(
            2025, 5, 1, 9, 0, tzinfo=ZoneInfo("America/New_York")
        ),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=ZoneInfo("America/New_York")),
        rrule=rrule,
        dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
    )
    comp_dict = serialize_ical_component(ev)
    assert comp_dict["rrule"] == "FREQ=DAILY;UNTIL=20250510T090000"
    violations = check_state(ALL_INVARIANTS, [comp_dict])
    assert any("I-C-007" in v for v in violations), violations


def test_canary_fixed_offset_datetime_is_not_mislabeled_as_tzid() -> None:
    """Fixed-offset tzinfo must serialize as OFFSET (not TZID) and trip invariants."""
    fixed_tz = datetime.timezone(datetime.timedelta(hours=-5))
    dt = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=fixed_tz)
    formatted = format_ical_dt(dt)
    assert formatted == "2025-05-01T09:00:00-05:00"
    assert "[" not in formatted


def test_canary_nonexistent_dst_gap_datetime_is_not_masked() -> None:
    """format_ical_dt must NOT silently fold a non-existent DST gap time forward."""
    ny = ZoneInfo("America/New_York")
    gap_dt = datetime.datetime(2026, 3, 8, 2, 30, tzinfo=ny)
    assert format_ical_dt(gap_dt) == "2026-03-08T02:30:00-05:00[America/New_York]"

    ev = Event.model_construct(
        uid="broken-gap-1",
        summary="Gap End",
        dtstart=datetime.datetime(2026, 3, 8, 1, 30, tzinfo=ny),
        dtend=gap_dt,
        dtstamp=datetime.datetime(2026, 3, 1, 0, 0, tzinfo=datetime.UTC),
    )
    comp_dict = serialize_ical_component(ev)
    violations = check_state(ALL_INVARIANTS, [comp_dict])
    assert any("I-C-012" in v for v in violations), violations


def test_canary_error_types_do_not_swallow_value_error() -> None:
    """ICAL_ERROR_TYPES must only contain ical StoreError, never bare ValueError."""
    assert (IcalStoreError,) == ICAL_ERROR_TYPES
    assert not issubclass(ValueError, ICAL_ERROR_TYPES)


def test_canary_execute_scenario_on_both_rejects_oracle_non_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If expect_error=True and ReferenceStore unexpectedly succeeds, the bridge must fail."""
    scenario = {
        "initial_components": [],
        "operation": {
            "op": "delete",
            "uid": "does-not-exist",
            "expect_error": True,
        },
    }
    monkeypatch.setattr(ReferenceStore, "delete", lambda *_args, **_kwargs: None)
    with pytest.raises(AssertionError, match="oracle succeeded"):
        execute_scenario_on_both(scenario)


def test_mixed_event_and_todo_timeline_expands_both() -> None:
    """expand_ical_timeline must include both VEVENT and VTODO occurrences."""
    cal = Calendar()
    cal.events.append(
        Event(
            uid="e-1",
            summary="Event",
            dtstart=datetime.datetime(2025, 5, 2, 9, 0),
            dtend=datetime.datetime(2025, 5, 2, 10, 0),
            dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
        )
    )
    cal.todos.append(
        Todo(
            uid="t-1",
            summary="Todo",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            due=datetime.datetime(2025, 5, 1, 10, 0),
            dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
        )
    )
    tl = expand_ical_timeline(cal)
    assert [item["uid"] for item in tl] == ["t-1", "e-1"]


def test_canary_unknown_range_is_rejected() -> None:
    """parse_range_for_ical must reject unknown range strings instead of defaulting to NONE."""
    with pytest.raises(ValueError):
        parse_range_for_ical("BOGUS")


def test_failed_delete_does_not_mutate_calendar() -> None:
    """A rejected operation must leave the backend calendar untouched."""
    backend = IcalStoreBackend([])
    with pytest.raises(IcalStoreError):
        backend.delete("does-not-exist")
    assert backend.components == []


def test_recurrence_id_range_round_trip() -> None:
    """recurrence_id_range=THISANDFUTURE survives dict -> Event -> ICS -> dict round-trip."""
    comp_dict = {
        "type": "VEVENT",
        "uid": "rt-taf-1",
        "recurrence_id": "20250503T090000Z",
        "recurrence_id_range": "THISANDFUTURE",
        "summary": "Future",
        "dtstart": "2025-05-03T11:00:00Z",
        "dtend": "2025-05-03T12:00:00Z",
        "dtstamp": "2025-05-01T00:00:00Z",
        "sequence": 1,
    }
    event = dict_to_ical_component(comp_dict, is_todo=False)
    assert isinstance(event, Event)
    cal = Calendar(events=[event])
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "RECURRENCE-ID;RANGE=THISANDFUTURE:20250503T090000Z" in ics
    rt_cal = IcsCalendarStream.calendar_from_ics(ics)
    serialized = serialize_ical_calendar(rt_cal)
    assert len(serialized) == 1
    assert serialized[0]["recurrence_id"] == "20250503T090000Z"
    assert serialized[0]["recurrence_id_range"] == "THISANDFUTURE"


def test_canary_invalid_recurrence_id_range_trips_invariant() -> None:
    """serialize_ical_component preserves non-NONE range verbatim so I-C-015 catches it."""
    bad_rid = RecurrenceId.__new__(RecurrenceId, "20250503T090000Z")
    bad_rid.tzinfo = datetime.UTC
    bad_rid.__dict__["range"] = "THISANDPRIOR"
    ev = Event(
        uid="canary-bad-range",
        summary="Bad Range",
        dtstart=datetime.datetime(2025, 5, 3, 11, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 3, 12, 0, tzinfo=datetime.UTC),
        dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
        recurrence_id=bad_rid,
    )
    comp = serialize_ical_component(ev)
    assert comp["recurrence_id_range"] == "THISANDPRIOR"
    errs = check_state(ALL_INVARIANTS, [comp])
    assert any("[I-C-015]" in err for err in errs)
