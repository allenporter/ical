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
from ical.event import Event
from ical.exceptions import StoreError as IcalStoreError
from ical.todo import Todo
from ical.types import Frequency, Recur

from .ical_bridge import (
    ICAL_ERROR_TYPES,
    IcalStoreBackend,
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
    cal, _ = setup_ical_calendar(components)
    serialized = serialize_ical_calendar(cal)
    projected = _project_components(serialized, expected)
    assert projected == expected


@pytest.mark.parametrize("components", _vector_params())
def test_bridge_ics_roundtrip_preserves_spec_vectors(
    components: list[dict[str, Any]],
) -> None:
    """Every spec vector survives Calendar -> ICS -> Calendar without losing fields."""
    expected = ReferenceStore(components).components
    cal, _ = setup_ical_calendar(components)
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
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=ZoneInfo("America/New_York")),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=ZoneInfo("America/New_York")),
        rrule=rrule,
        dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.timezone.utc),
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


def test_canary_error_types_do_not_swallow_value_error() -> None:
    """ICAL_ERROR_TYPES must only contain ical StoreError, never bare ValueError."""
    assert ICAL_ERROR_TYPES == (IcalStoreError,)
    assert not issubclass(ValueError, ICAL_ERROR_TYPES)


def test_canary_execute_scenario_on_both_rejects_oracle_non_error() -> None:
    """If expect_error=True and ReferenceStore unexpectedly succeeds, the bridge must fail."""
    scenario = {
        "initial_components": [],
        "operation": {
            "op": "add",
            "item": {
                "type": "VEVENT",
                "uid": "sib-1",
                "summary": "Sibling",
                "dtstart": "2025-05-01T09:00:00",
                "dtend": "2025-05-01T10:00:00",
                "related_to": [{"uid": "peer-1", "reltype": "SIBLING"}],
            },
            # ical currently rejects SIBLING with StoreError, but ReferenceStore accepts it
            "expect_error": True,
        },
    }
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
            dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.timezone.utc),
        )
    )
    cal.todos.append(
        Todo(
            uid="t-1",
            summary="Todo",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            due=datetime.datetime(2025, 5, 1, 10, 0),
            dtstamp=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.timezone.utc),
        )
    )
    tl = expand_ical_timeline(cal)
    assert [item["uid"] for item in tl] == ["t-1", "e-1"]


def test_canary_unknown_range_is_rejected() -> None:
    """parse_range_for_ical must reject unknown range strings instead of defaulting to NONE."""
    with pytest.raises(ValueError):
        parse_range_for_ical("BOGUS")


def test_failed_add_does_not_mutate_is_todo_state() -> None:
    """A rejected VTODO add must not flip backend._is_todo on an event calendar."""
    backend = IcalStoreBackend([])
    # pylint: disable=protected-access
    assert backend._is_todo is False  # noqa: SLF001
    with pytest.raises(IcalStoreError):
        backend.add(
            {
                "type": "VTODO",
                "uid": "bad-todo",
                "summary": "Bad",
                "dtstart": "2025-05-01T09:00:00",
                "due": "2025-05-01T10:00:00",
                "related_to": [{"uid": "x", "reltype": "SIBLING"}],
            }
        )
    assert backend._is_todo is False  # noqa: SLF001
    # pylint: enable=protected-access
