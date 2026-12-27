"""Compositional Hypothesis temporal-matrix fuzzer for RFC 5545 calendars.

Crosses orthogonal calendar axes automatically to uncover pairwise and
higher-order interaction defects across parsing, wire round-tripping,
recurrence expansion, timeline queries, and alarm trigger resolution:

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
import itertools
from collections.abc import Sequence

from hypothesis import given, strategies as st

from ical.recurrence import as_rrule
from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.iter import SortableItemTimeline
from ical.list import todo_list_view
from ical.recur_adapter import RecurAdapter
from ical.timeline import generic_timeline
from ical.todo import Todo
from ical.types.period import Period
from ical.types.recur import Frequency, Recur
from ical.util import to_utc

from ..checked_timeline import CheckedTimeline, item_interval, _to_utc
from ..checks.timespan import (
    Interval,
    QueryKind,
    check_timeline_query,
    check_timeline_window_laws,
)
from .temporal_matrix_gen import (
    AnchorWindow,
    CALLER_TIMEZONES,
    CUSTOM_VTIMEZONE_BLOCK,
    CalendarSpec,
    ComponentKind,
    NY,
    OverrideKind,
    RdateKind,
    TimeKind,
    UTC,
    calendar_spec_strategy,
    render_ics,
)

_CRLF_OPTIONS = EncodeOptions(crlf=True)

# ---------------------------------------------------------------------------
# Invariant verification helpers
# ---------------------------------------------------------------------------


def _item_interval(item: Event | Todo, tzinfo: datetime.tzinfo) -> Interval:
    return item_interval(item, tzinfo)


def _todo_id(todo: Todo, tzinfo: datetime.tzinfo) -> str:
    interval = _item_interval(todo, tzinfo)
    uid = todo.uid or ""
    rid = str(todo.recurrence_id) if todo.recurrence_id else ""
    return (
        f"{uid}@{rid}|{interval.start_utc.isoformat()}|"
        f"{interval.end_utc.isoformat()}|{todo.summary or ''}"
    )


def _check_todo_timeline_laws(
    timeline: SortableItemTimeline[Todo],
    tzinfo: datetime.tzinfo,
) -> list[Todo]:
    """Verify non-inverted spans, monotonic sort order, and half-open query laws."""
    items = list(timeline)
    universe = tuple((_item_interval(t, tzinfo), _todo_id(t, tzinfo)) for t in items)

    for interval, item_id in universe:
        assert not interval.is_inverted, f"Inverted VTODO span: {item_id} ({interval})"

    for prev, curr in itertools.pairwise(universe):
        assert prev[0] <= curr[0], f"VTODO timeline unsorted: {prev} > {curr}"

    points = sorted({pt for iv, _ in universe for pt in (iv.start_utc, iv.end_utc)})[:6]
    if not points:
        return items

    one_sec = datetime.timedelta(seconds=1)
    one_hour = datetime.timedelta(hours=1)
    overlapping_map: dict[tuple[datetime.datetime, datetime.datetime], list[str]] = {}
    included_map: dict[tuple[datetime.datetime, datetime.datetime], list[str]] = {}
    at_instant_map: dict[datetime.datetime, list[str]] = {}
    zero_points: dict[datetime.datetime, list[str]] = {}
    for iv, item_id in universe:
        if iv.is_zero_duration:
            zero_points.setdefault(iv.start_utc, []).append(item_id)

    for pt in points:
        at_ids = [_todo_id(t, tzinfo) for t in timeline.at_instant(pt)]
        at_instant_map[pt] = at_ids
        assert not check_timeline_query(
            universe, QueryKind.AT_INSTANT, pt, None, at_ids
        )
        sa_ids = [_todo_id(t, tzinfo) for t in timeline.start_after(pt)]
        assert not check_timeline_query(
            universe, QueryKind.START_AFTER, pt, None, sa_ids
        )
        aa_ids = [_todo_id(t, tzinfo) for t in timeline.active_after(pt)]
        assert not check_timeline_query(
            universe, QueryKind.ACTIVE_AFTER, pt, None, aa_ids
        )
        for w_start, w_end in (
            (pt, pt),
            (pt, pt - one_sec),
            (pt - one_hour, pt),
            (pt, pt + one_hour),
        ):
            ov_ids = [_todo_id(t, tzinfo) for t in timeline.overlapping(w_start, w_end)]
            inc_ids = [_todo_id(t, tzinfo) for t in timeline.included(w_start, w_end)]
            overlapping_map[(w_start, w_end)] = ov_ids
            included_map[(w_start, w_end)] = inc_ids
            assert not check_timeline_query(
                universe, QueryKind.OVERLAPPING, w_start, w_end, ov_ids
            )
            assert not check_timeline_query(
                universe, QueryKind.INCLUDED, w_start, w_end, inc_ids
            )

    law_violations = check_timeline_window_laws(
        overlapping_map, included_map, at_instant_map, zero_points
    )
    assert not law_violations, "\n".join(law_violations)
    return items


def _event_alarm_utcs(
    events: Sequence[Event], tzinfo: datetime.tzinfo
) -> list[list[datetime.datetime]]:
    result: list[list[datetime.datetime]] = []
    for event in events:
        triggers = event.alarm_trigger_times(tzinfo)
        utcs = [to_utc(tr.time) for tr in triggers]
        assert utcs == sorted(utcs), f"Unsorted event alarm triggers: {triggers!r}"
        result.append(utcs)
    return result


def _todo_alarm_utcs(
    todos: Sequence[Todo], tzinfo: datetime.tzinfo
) -> list[list[datetime.datetime]]:
    result: list[list[datetime.datetime]] = []
    for todo in todos:
        triggers = todo.alarm_trigger_times(tzinfo)
        utcs = [to_utc(tr.time) for tr in triggers]
        assert utcs == sorted(utcs), f"Unsorted todo alarm triggers: {triggers!r}"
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
        if component == ComponentKind.VEVENT:
            tl1 = cal1.timeline_tz(caller_tz)
            tl2 = cal2.timeline_tz(caller_tz)
            items1 = list(tl1)
            items2 = list(tl2)

            for ev in items1:
                iv = _item_interval(ev, caller_tz)
                assert not iv.is_inverted, (
                    f"Inverted VEVENT span: {ev.start!r}..{ev.end!r}"
                )

            if check_raw_equality:
                raw1 = [(e.start, e.end, e.summary) for e in items1]
                raw2 = [(e.start, e.end, e.summary) for e in items2]
                assert raw1 == raw2, (
                    f"VEVENT raw round-trip drift:\n"
                    f"before={raw1!r}\nafter={raw2!r}\nwire=\n{wire}"
                )

            assert _timeline_tuples(items1, caller_tz) == _timeline_tuples(
                items2, caller_tz
            ), (
                f"VEVENT round-trip timeline drift:\n"
                f"before={_timeline_tuples(items1, caller_tz)!r}\n"
                f"after={_timeline_tuples(items2, caller_tz)!r}\n"
                f"wire=\n{wire}"
            )

            checked = CheckedTimeline(
                cal1.timeline_tz(caller_tz), caller_tz, max_items=60
            )
            checked.sweep_boundary_queries(max_points=3)
            alarms1 = _event_alarm_utcs(items1, caller_tz)
            alarms2 = _event_alarm_utcs(items2, caller_tz)
            assert alarms1 == alarms2, (
                f"VEVENT alarm round-trip drift: {alarms1} != {alarms2}"
            )
        else:
            tl1 = generic_timeline(cal1.todos, caller_tz)
            tl2 = generic_timeline(cal2.todos, caller_tz)
            items1 = _check_todo_timeline_laws(tl1, caller_tz)
            items2 = list(tl2)

            if check_raw_equality:
                raw1 = [(t.start, t.end, t.summary) for t in items1]
                raw2 = [(t.start, t.end, t.summary) for t in items2]
                assert raw1 == raw2, (
                    f"VTODO raw round-trip drift:\n"
                    f"before={raw1!r}\nafter={raw2!r}\nwire=\n{wire}"
                )

            assert _timeline_tuples(items1, caller_tz) == _timeline_tuples(
                items2, caller_tz
            ), (
                f"VTODO round-trip timeline drift:\n"
                f"before={_timeline_tuples(items1, caller_tz)!r}\n"
                f"after={_timeline_tuples(items2, caller_tz)!r}\n"
                f"wire=\n{wire}"
            )

            probe_dt = datetime.datetime(2026, 12, 31, 0, 0, tzinfo=caller_tz)
            _ = list(todo_list_view(cal1.todos, dtstart=probe_dt, tzinfo=caller_tz))
            alarms1 = _todo_alarm_utcs(items1, caller_tz)
            alarms2 = _todo_alarm_utcs(items2, caller_tz)
            assert alarms1 == alarms2, (
                f"VTODO alarm round-trip drift: {alarms1} != {alarms2}"
            )


# ---------------------------------------------------------------------------
# 1. Broad compositional VEVENT & VTODO matrix PBTs
# ---------------------------------------------------------------------------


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
    ics = render_ics(spec)
    _verify_calendar_invariants(
        ics, spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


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
    ics = render_ics(spec)
    _verify_calendar_invariants(
        ics, spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


# ---------------------------------------------------------------------------
# 2. Focused DST boundary x duration x VALARM matrix PBT
# ---------------------------------------------------------------------------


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
    ics = render_ics(spec)
    _verify_calendar_invariants(
        ics, spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


# ---------------------------------------------------------------------------
# 3. Focused RDATE;VALUE=PERIOD x EXDATE x RECURRENCE-ID override matrix PBT
# ---------------------------------------------------------------------------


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
    ics = render_ics(spec)
    _verify_calendar_invariants(
        ics, spec.component, (CALLER_TIMEZONES[spec.caller_tz_index],)
    )


# ---------------------------------------------------------------------------
# 4. Focused VTIMEZONE custom-TZID matrix PBT
# ---------------------------------------------------------------------------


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
    ics = render_ics(spec)
    # CPython PEP 495 datetime.__eq__ intentionally checks `tzinfo is tzinfo`
    # across distinct IcsTimezoneInfo parses (just like ZoneInfo.no_cache);
    # _timeline_tuples still asserts exact type, UTC instant, ISO wall/offset, and fold.
    _verify_calendar_invariants(
        ics,
        spec.component,
        (CALLER_TIMEZONES[spec.caller_tz_index],),
        check_raw_equality=False,
    )


# ---------------------------------------------------------------------------
# 5. Regression tests for discovered interaction bugs
#    (each paired with a passing control)
# ---------------------------------------------------------------------------


@given(
    period_hours=st.integers(min_value=1, max_value=2),
    shift_hours=st.integers(min_value=3, max_value=6),
)
def test_rdate_period_with_shift_dt_preserves_span(
    period_hours: int,
    shift_hours: int,
) -> None:
    """Shifting a Period RDATE occurrence forward via RecurAdapter preserves its span."""
    period_start = datetime.datetime(2026, 6, 17, 9, 0, tzinfo=UTC)
    event = Event(
        uid="pbt-1073@example.com",
        dtstart=datetime.datetime(2026, 6, 15, 9, 0, tzinfo=UTC),
        duration=datetime.timedelta(hours=1),
        rdate=[
            Period(
                start=period_start,
                duration=datetime.timedelta(hours=period_hours),
            )
        ],
    )
    adapter = RecurAdapter(
        event,
        tzinfo=UTC,
        shift_dt=lambda dt: dt + datetime.timedelta(hours=shift_hours),
    )
    item = adapter.get(period_start).item
    interval = _item_interval(item, UTC)
    assert not interval.is_inverted
    assert interval.end_utc - interval.start_utc == datetime.timedelta(
        hours=period_hours
    )


@given(period_hours=st.integers(min_value=1, max_value=4))
def test_control_rdate_period_without_shift_dt_preserves_span(
    period_hours: int,
) -> None:
    """Passing control for #1073: unshifted Period RDATE preserves exact non-inverted span."""
    period_start = datetime.datetime(2026, 6, 17, 9, 0, tzinfo=UTC)
    event = Event(
        uid="pbt-1073-ctrl@example.com",
        dtstart=datetime.datetime(2026, 6, 15, 9, 0, tzinfo=UTC),
        duration=datetime.timedelta(hours=1),
        rdate=[
            Period(
                start=period_start,
                duration=datetime.timedelta(hours=period_hours),
            )
        ],
    )
    adapter = RecurAdapter(event, tzinfo=UTC)
    item = adapter.get(period_start).item
    interval = _item_interval(item, UTC)
    assert not interval.is_inverted
    assert interval.end_utc - interval.start_utc == datetime.timedelta(
        hours=period_hours
    )


@given(tz=st.sampled_from(CALLER_TIMEZONES))
def test_aware_dtstart_floating_exdate_excludes_cleanly(
    tz: datetime.tzinfo,
) -> None:
    """Aware dtstart with floating exdate in as_rrule excludes without TypeError."""
    dtstart = datetime.datetime(2026, 6, 15, 9, 0, tzinfo=tz)
    floating_exdate = datetime.datetime(2026, 6, 16, 9, 0)
    recur = as_rrule(
        Recur(freq=Frequency.DAILY, count=3),
        [],
        [floating_exdate],
        dtstart,
    )
    assert recur is not None
    assert list(recur) == [
        datetime.datetime(2026, 6, 15, 9, 0, tzinfo=tz),
        datetime.datetime(2026, 6, 17, 9, 0, tzinfo=tz),
    ]


def test_aware_dtstart_floating_exdate_fallback_preserves_fold1() -> None:
    """Floating EXDATE on an ambiguous fall-back hour excludes only fold=0."""
    dtstart = datetime.datetime(2026, 11, 1, 0, 30, tzinfo=NY)
    recur = as_rrule(
        Recur(freq=Frequency.HOURLY, count=4),
        [],
        [datetime.datetime(2026, 11, 1, 1, 30, fold=1)],
        dtstart,
    )
    assert recur is not None
    assert [
        (dt.isoformat(), dt.fold) for dt in recur if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T00:30:00-04:00", 0),
        ("2026-11-01T01:30:00-05:00", 1),
        ("2026-11-01T02:30:00-05:00", 0),
    ]


def test_floating_recurrence_id_on_aware_fallback_hourly_excludes_fold0_preserves_fold1() -> (
    None
):
    """Floating RECURRENCE-ID at an ambiguous fall-back hour excludes fold=0 and preserves fold=1."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Spec//FloatingRidFallback//EN",
            "BEGIN:VEVENT",
            "UID:floating-rid-fallback@example.com",
            "DTSTAMP:20260101T000000Z",
            "SUMMARY:Master",
            "DTSTART;TZID=America/New_York:20261101T003000",
            "DURATION:PT30M",
            "RRULE:FREQ=HOURLY;COUNT=4",
            "END:VEVENT",
            "BEGIN:VEVENT",
            "UID:floating-rid-fallback@example.com",
            "DTSTAMP:20260101T000000Z",
            "RECURRENCE-ID:20261101T013000",
            "SUMMARY:Override",
            "DTSTART;TZID=America/New_York:20261101T040000",
            "DURATION:PT30M",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    actual = [
        (ev.start.isoformat(), ev.start.fold, ev.summary)
        for ev in cal.timeline_tz(NY)
        if isinstance(ev.start, datetime.datetime)
    ]
    assert actual == [
        ("2026-11-01T00:30:00-04:00", 0, "Master"),
        ("2026-11-01T01:30:00-05:00", 1, "Master"),
        ("2026-11-01T02:30:00-05:00", 0, "Master"),
        ("2026-11-01T04:00:00-05:00", 0, "Override"),
    ]


@given(tz=st.sampled_from(CALLER_TIMEZONES))
def test_control_aware_dtstart_matching_exdate_expands_cleanly(
    tz: datetime.tzinfo,
) -> None:
    """Passing control for #1075: aware dtstart with matching aware exdate expands cleanly."""
    dtstart = datetime.datetime(2026, 6, 15, 9, 0, tzinfo=tz)
    aware_exdate = datetime.datetime(2026, 6, 16, 9, 0, tzinfo=tz)
    recur = as_rrule(
        Recur(freq=Frequency.DAILY, count=3),
        [],
        [aware_exdate],
        dtstart,
    )
    assert recur is not None
    occurrences = list(recur)
    assert len(occurrences) == 2


def test_vtimezone_fallback_fold_roundtrip_preserves_fold_and_instant() -> None:
    """Round-tripping a custom VTIMEZONE fall-back fold preserves instant, wall/offset, and fold."""
    ics = (
        "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//example//pbt-vtz-fold//EN",
                *CUSTOM_VTIMEZONE_BLOCK,
                "BEGIN:VEVENT",
                "UID:pbt-vtz-fold@example.com",
                "DTSTAMP:20260101T000000Z",
                "SUMMARY:FallBackFold",
                "DTSTART;TZID=X-PBT-Eastern:20261031T010000",
                "DURATION:P1D",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
        + "\r\n"
    )
    cal1 = IcsCalendarStream.calendar_from_ics(ics)
    wire = IcsCalendarStream.calendar_to_ics(cal1, options=_CRLF_OPTIONS)
    cal2 = IcsCalendarStream.calendar_from_ics(wire)

    events1 = list(cal1.timeline_tz(UTC))
    events2 = list(cal2.timeline_tz(UTC))
    assert len(events1) == len(events2) == 1
    ev1, ev2 = events1[0], events2[0]
    assert isinstance(ev1.start, datetime.datetime)
    assert isinstance(ev1.end, datetime.datetime)
    assert isinstance(ev2.start, datetime.datetime)
    assert isinstance(ev2.end, datetime.datetime)

    # CPython PEP 495 datetime.__eq__ intentionally checks `tzinfo is tzinfo`
    # across distinct parses (just like ZoneInfo.no_cache), so assert exact
    # semantic equivalence on start and end.
    for dt1, dt2 in ((ev1.start, ev2.start), (ev1.end, ev2.end)):
        assert (to_utc(dt1), dt1.isoformat(), dt1.fold, dt1.utcoffset()) == (
            to_utc(dt2),
            dt2.isoformat(),
            dt2.fold,
            dt2.utcoffset(),
        )


def test_control_vtimezone_non_fold_roundtrip_datetime_equality() -> None:
    """Passing control: VTIMEZONE calendar outside fall-back fold passes raw == round-trip."""
    ics = (
        "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//example//pbt-vtz-normal//EN",
                *CUSTOM_VTIMEZONE_BLOCK,
                "BEGIN:VEVENT",
                "UID:pbt-vtz-normal@example.com",
                "DTSTAMP:20260101T000000Z",
                "SUMMARY:NormalWindow",
                "DTSTART;TZID=X-PBT-Eastern:20260615T090000",
                "DURATION:P1D",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
        + "\r\n"
    )
    cal1 = IcsCalendarStream.calendar_from_ics(ics)
    wire = IcsCalendarStream.calendar_to_ics(cal1, options=_CRLF_OPTIONS)
    cal2 = IcsCalendarStream.calendar_from_ics(wire)
    tl1 = [(e.start, e.end, e.summary) for e in cal1.timeline_tz(UTC)]
    tl2 = [(e.start, e.end, e.summary) for e in cal2.timeline_tz(UTC)]
    assert tl1 == tl2
