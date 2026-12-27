"""Compositional Hypothesis temporal-matrix fuzzer for RFC 5545 calendars.

Crosses orthogonal calendar axes automatically (3-Axis Temporal Matrix) to
uncover pairwise and higher-order interaction defects across parsing, wire
round-tripping, recurrence expansion, timeline queries, and alarm trigger
resolution:

- Components: `VEVENT` and `VTODO` (with optional sibling UID component)
- Time kinds: `VALUE=DATE`, floating `DATE-TIME`, UTC `Z`, IANA `TZID`
  (`America/New_York`, `Europe/London`), and custom `VTIMEZONE` anchored
  around normal, spring-forward (`2026-03-08`, `2026-03-29`), and fall-back
  (`2026-11-01`, `2026-10-25`) windows
- Duration / end forms: omitted, `DTEND`/`DUE`, nominal `DURATION`
  (`P1D`, `P1W`), and exact `DURATION` (`PT2H`, `PT24H`)
- Recurrence & overrides: `RRULE` (`COUNT` and `UNTIL`), `RDATE`
  (date/date-time, `VALUE=PERIOD` with duration or explicit end, multi-period,
  and cross-TZ), `EXDATE` (matching, cross-TZ, and floating/aware mixed), and
  `RECURRENCE-ID` (single, `RANGE=THISANDFUTURE`, chained `THISANDFUTURE`,
  combo single + future, and recurring `THISANDFUTURE` split)
- Alarms: `VALARM` with `-PT15M`, `-P1D`, `PT0S`, `+PT30M`, absolute
  UTC `DATE-TIME`, `RELATED=START|END`, and `REPEAT`/`DURATION`
"""

from __future__ import annotations

import datetime
from collections.abc import Sequence

from hypothesis import given
import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.iter import SortableItemTimeline
from ical.list import todo_list_view
from ical.timeline import generic_timeline
from ical.todo import Todo
from ical.util import to_utc

from ..checked_timeline import CheckedTimeline, item_interval, _to_utc
from .temporal_matrix_gen import (
    AnchorWindow,
    CALLER_TIMEZONES,
    CalendarSpec,
    ComponentKind,
    OverrideKind,
    RdateKind,
    TimeKind,
    calendar_spec_strategy,
    render_ics,
)

_CRLF_OPTIONS = EncodeOptions(crlf=True)


def _alarm_utcs(
    items: Sequence[Event | Todo], tzinfo: datetime.tzinfo
) -> list[list[datetime.datetime]]:
    result: list[list[datetime.datetime]] = []
    for item in items:
        triggers = item.alarm_trigger_times(tzinfo)
        utcs = [to_utc(tr.time) for tr in triggers]
        assert utcs == sorted(utcs), f"Unsorted alarm triggers: {triggers!r}"
        result.append(utcs)
    return result


def _temporal_key(
    value: datetime.date | datetime.datetime | None,
    tzinfo: datetime.tzinfo,
) -> tuple[type, datetime.datetime | None, str | None, int]:
    """Strict representation key preserving type, UTC instant, wall/offset, and fold."""
    if value is None:
        return (type(None), None, None, 0)
    return (
        type(value),
        _to_utc(value, tzinfo),
        value.isoformat(),
        value.fold if isinstance(value, datetime.datetime) else 0,
    )


def _timeline_tuples(
    items: Sequence[Event | Todo],
    tzinfo: datetime.tzinfo,
) -> list[
    tuple[
        tuple[type, datetime.datetime | None, str | None, int],
        tuple[type, datetime.datetime | None, str | None, int],
        str | None,
    ]
]:
    return [
        (
            _temporal_key(item.start, tzinfo),
            _temporal_key(item.end, tzinfo),
            item.summary,
        )
        for item in items
    ]


def _verify_calendar_invariants(
    ics: str,
    component: ComponentKind,
    caller_tzs: Sequence[datetime.tzinfo],
    *,
    check_raw_equality: bool = True,
) -> None:
    """Run parse -> round-trip -> timeline -> half-open laws -> alarms."""
    cal1: Calendar = IcsCalendarStream.calendar_from_ics(ics)
    wire = IcsCalendarStream.calendar_to_ics(cal1, options=_CRLF_OPTIONS)
    cal2: Calendar = IcsCalendarStream.calendar_from_ics(wire)

    for caller_tz in caller_tzs:
        tl1: SortableItemTimeline[Event] | SortableItemTimeline[Todo]
        tl2: SortableItemTimeline[Event] | SortableItemTimeline[Todo]
        if component == ComponentKind.VEVENT:
            tl1 = cal1.timeline_tz(caller_tz)
            tl2 = cal2.timeline_tz(caller_tz)
        else:
            tl1 = generic_timeline(cal1.todos, caller_tz)
            tl2 = generic_timeline(cal2.todos, caller_tz)

        items1: list[Event | Todo] = list(tl1)
        items2: list[Event | Todo] = list(tl2)

        for item in items1:
            iv = item_interval(item, caller_tz)
            assert not iv.is_inverted, (
                f"Inverted {component} span: {item.start!r}..{item.end!r}"
            )

        if check_raw_equality:
            raw1 = [(i.start, i.end, i.summary) for i in items1]
            raw2 = [(i.start, i.end, i.summary) for i in items2]
            assert raw1 == raw2, (
                f"{component} raw round-trip drift:\n"
                f"before={raw1!r}\nafter={raw2!r}\nwire=\n{wire}"
            )

        assert _timeline_tuples(items1, caller_tz) == _timeline_tuples(
            items2, caller_tz
        ), (
            f"{component} round-trip timeline drift:\n"
            f"before={_timeline_tuples(items1, caller_tz)!r}\n"
            f"after={_timeline_tuples(items2, caller_tz)!r}\n"
            f"wire=\n{wire}"
        )

        CheckedTimeline(tl1, caller_tz, max_items=60).sweep_boundary_queries(
            max_points=3
        )
        if component == ComponentKind.VTODO:
            probe_dt = datetime.datetime(2026, 12, 31, 0, 0, tzinfo=caller_tz)
            _ = list(todo_list_view(cal1.todos, dtstart=probe_dt, tzinfo=caller_tz))

        alarms1 = _alarm_utcs(items1, caller_tz)
        alarms2 = _alarm_utcs(items2, caller_tz)
        assert alarms1 == alarms2, (
            f"{component} alarm round-trip drift: {alarms1} != {alarms2}"
        )


@pytest.mark.spec_invariant("I-C-008", "I-C-011", "I-W-007")
@given(
    spec=calendar_spec_strategy(
        components=(ComponentKind.VEVENT,),
        time_kinds=(
            TimeKind.DATE,
            TimeKind.FLOATING,
            TimeKind.UTC,
            TimeKind.TZID_NY,
            TimeKind.TZID_LONDON,
        ),
    )
)
def test_pbt_vevent_compositional_matrix(spec: CalendarSpec) -> None:
    """Compositional VEVENT calendars preserve crash-freedom, half-open laws, and round-trip equivalence."""
    _verify_calendar_invariants(
        render_ics(spec), spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


@pytest.mark.spec_invariant("I-C-008", "I-C-011", "I-W-007")
@given(
    spec=calendar_spec_strategy(
        components=(ComponentKind.VTODO,),
        time_kinds=(
            TimeKind.DATE,
            TimeKind.FLOATING,
            TimeKind.UTC,
            TimeKind.TZID_NY,
            TimeKind.TZID_LONDON,
        ),
    )
)
def test_pbt_vtodo_compositional_matrix(spec: CalendarSpec) -> None:
    """Compositional VTODO calendars preserve crash-freedom, half-open laws, and round-trip equivalence."""
    _verify_calendar_invariants(
        render_ics(spec), spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


@pytest.mark.spec_invariant("I-C-008", "I-W-007")
@given(
    spec=calendar_spec_strategy(
        time_kinds=(
            TimeKind.DATE,
            TimeKind.FLOATING,
            TimeKind.TZID_NY,
            TimeKind.TZID_LONDON,
        ),
        anchors=(
            AnchorWindow.US_SPRING,
            AnchorWindow.US_FALL,
            AnchorWindow.UK_SPRING,
            AnchorWindow.UK_FALL,
        ),
        hours=(0, 1, 2, 3),
        min_alarms=1,
    )
)
def test_pbt_dst_boundary_duration_and_alarm_matrix(spec: CalendarSpec) -> None:
    """DST transition windows with durations and VALARMs hold across caller timezones."""
    _verify_calendar_invariants(
        render_ics(spec), spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


@pytest.mark.spec_invariant("I-C-008", "I-C-011")
@given(
    spec=calendar_spec_strategy(
        time_kinds=(
            TimeKind.FLOATING,
            TimeKind.UTC,
            TimeKind.TZID_NY,
            TimeKind.TZID_LONDON,
        ),
        rdates=(
            RdateKind.PERIOD_DURATION,
            RdateKind.PERIOD_EXPLICIT,
            RdateKind.PERIOD_ZERO,
            RdateKind.PERIOD_MULTI,
            RdateKind.CROSS_TZ_UTC,
        ),
        overrides=(
            OverrideKind.SINGLE,
            OverrideKind.SINGLE_UTC_RID,
            OverrideKind.THISANDFUTURE,
            OverrideKind.THISANDFUTURE_CHAINED,
            OverrideKind.COMBO_SINGLE_AND_FUTURE,
            OverrideKind.THISANDFUTURE_RECURRING,
        ),
    )
)
def test_pbt_rdate_period_and_override_matrix(spec: CalendarSpec) -> None:
    """RDATE;VALUE=PERIOD crossed with EXDATE and RECURRENCE-ID overrides preserves timeline invariants."""
    _verify_calendar_invariants(
        render_ics(spec), spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


@pytest.mark.spec_invariant("I-W-007")
@given(
    spec=calendar_spec_strategy(
        time_kinds=(TimeKind.VTIMEZONE_CUSTOM,),
        anchors=(
            AnchorWindow.NORMAL,
            AnchorWindow.US_SPRING,
            AnchorWindow.US_FALL,
        ),
    )
)
def test_pbt_vtimezone_compositional_matrix(spec: CalendarSpec) -> None:
    """Embedded VTIMEZONE calendars preserve half-open laws and round-trip equivalence."""
    # CPython PEP 495 datetime.__eq__ intentionally checks `tzinfo is tzinfo`
    # across distinct IcsTimezoneInfo parses (just like ZoneInfo.no_cache);
    # _timeline_tuples still asserts exact type, UTC instant, ISO wall/offset, and fold.
    _verify_calendar_invariants(
        render_ics(spec),
        spec.component,
        (CALLER_TIMEZONES[spec.caller_tz_index],),
        check_raw_equality=False,
    )
