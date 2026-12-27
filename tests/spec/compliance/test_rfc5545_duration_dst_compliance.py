"""Live RFC 5545 §3.3.6 compliance tests for `I-W-025` (nominal vs. exact DURATION & floating DST).

Verifies non-DST controls alongside DST transitions across `Event`, `Todo`,
`Period` (`RDATE;VALUE=PERIOD`), and recurring floating series under
`calendar.timeline_tz(caller_tz)`.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.types.duration import Duration, add_duration

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_INV_DURATION_DST = {inv.id: inv for inv in ALL_INVARIANTS}["I-W-025"]
_NY = ZoneInfo("America/New_York")
_UTC = datetime.UTC


def _materialize_event_timeline_ics(cal: Calendar, caller_tz: ZoneInfo) -> str:
    """Serialize `cal.timeline_tz(caller_tz)` spans verbatim as materialized VEVENTs."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Spec//EN",
        f"X-EVAL-TZID:{caller_tz.key}",
    ]
    for ev in cal.timeline_tz(caller_tz):
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{ev.uid}",
                "DTSTAMP:20260101T000000Z",
            ]
        )
        if isinstance(ev.start, datetime.date) and not isinstance(
            ev.start, datetime.datetime
        ):
            assert isinstance(ev.end, datetime.date)
            lines.append(f"DTSTART;VALUE=DATE:{ev.start.strftime('%Y%m%d')}")
            lines.append(f"DTEND;VALUE=DATE:{ev.end.strftime('%Y%m%d')}")
        else:
            ts = ev.timespan_of(caller_tz)
            start_utc = ts.start.astimezone(_UTC).strftime("%Y%m%dT%H%M%SZ")
            end_utc = ts.end.astimezone(_UTC).strftime("%Y%m%dT%H%M%SZ")
            lines.append(f"DTSTART:{start_utc}")
            lines.append(f"DTEND:{end_utc}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _materialize_todo_timeline_ics(cal: Calendar, caller_tz: ZoneInfo) -> str:
    """Serialize `cal.todos` spans evaluated in `caller_tz` verbatim as materialized VTODOs."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Spec//EN",
        f"X-EVAL-TZID:{caller_tz.key}",
    ]
    for todo in cal.todos:
        ts = todo.timespan_of(caller_tz)
        start_utc = ts.start.astimezone(_UTC).strftime("%Y%m%dT%H%M%SZ")
        end_utc = ts.end.astimezone(_UTC).strftime("%Y%m%dT%H%M%SZ")
        lines.extend(
            [
                "BEGIN:VTODO",
                f"UID:{todo.uid}",
                "DTSTAMP:20260101T000000Z",
                f"DTSTART:{start_utc}",
                f"DUE:{end_utc}",
                "END:VTODO",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------------------
# Passing controls: non-DST days, UTC durations, aware TZID + exact durations
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-025")
@pytest.mark.parametrize(
    ("uid", "dtstart_line", "duration", "expected_end_utc"),
    [
        pytest.param(
            "ctrl-normal-p1d",
            "DTSTART;TZID=America/New_York:20260115T090000",
            "P1D",
            datetime.datetime(2026, 1, 16, 14, 0, tzinfo=_UTC),
            id="non-dst-tzid-p1d",
        ),
        pytest.param(
            "ctrl-normal-pt24h",
            "DTSTART;TZID=America/New_York:20260115T090000",
            "PT24H",
            datetime.datetime(2026, 1, 16, 14, 0, tzinfo=_UTC),
            id="non-dst-tzid-pt24h",
        ),
        pytest.param(
            "ctrl-normal-floating-pt2h",
            "DTSTART:20260115T090000",
            "PT2H",
            datetime.datetime(2026, 1, 15, 16, 0, tzinfo=_UTC),
            id="non-dst-floating-pt2h",
        ),
        pytest.param(
            "ctrl-utc-spring-p1d",
            "DTSTART:20260308T000000Z",
            "P1D",
            datetime.datetime(2026, 3, 9, 0, 0, tzinfo=_UTC),
            id="utc-spring-p1d",
        ),
        pytest.param(
            "ctrl-utc-fall-pt24h",
            "DTSTART:20261101T000000Z",
            "PT24H",
            datetime.datetime(2026, 11, 2, 0, 0, tzinfo=_UTC),
            id="utc-fall-pt24h",
        ),
        pytest.param(
            "ctrl-tzid-spring-pt24h",
            "DTSTART;TZID=America/New_York:20260308T000000",
            "PT24H",
            datetime.datetime(2026, 3, 9, 5, 0, tzinfo=_UTC),
            id="aware-tzid-spring-pt24h",
        ),
        pytest.param(
            "ctrl-tzid-fall-pt24h",
            "DTSTART;TZID=America/New_York:20261101T000000",
            "PT24H",
            datetime.datetime(2026, 11, 2, 4, 0, tzinfo=_UTC),
            id="aware-tzid-fall-pt24h",
        ),
        pytest.param(
            "ctrl-tzid-fall-pt2h",
            "DTSTART;TZID=America/New_York:20261101T000000",
            "PT2H",
            datetime.datetime(2026, 11, 1, 6, 0, tzinfo=_UTC),
            id="aware-tzid-fall-pt2h-fold1",
        ),
    ],
)
def test_rfc5545_duration_passing_controls(
    uid: str,
    dtstart_line: str,
    duration: str,
    expected_end_utc: datetime.datetime,
) -> None:
    """Passing controls: non-DST, UTC, and aware TZID + exact-time durations satisfy I-W-025."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        f"{dtstart_line}\r\n"
        f"DURATION:{duration}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    events = list(cal.timeline_tz(_NY))
    assert len(events) == 1
    assert events[0].timespan_of(_NY).end.astimezone(_UTC) == expected_end_utc

    ics_after = _materialize_event_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-025")
def test_rfc5545_all_day_date_duration_control() -> None:
    """Passing control: VALUE=DATE + P1D / P1W preserves nominal calendar dates across DST."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:allday-spring-p1d\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260308\r\n"
        "DURATION:P1D\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:allday-spring-p1w\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260308\r\n"
        "DURATION:P1W\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    by_uid = {ev.uid: (ev.start, ev.end) for ev in cal.timeline_tz(_NY)}
    assert by_uid["allday-spring-p1d"] == (
        datetime.date(2026, 3, 8),
        datetime.date(2026, 3, 9),
    )
    assert by_uid["allday-spring-p1w"] == (
        datetime.date(2026, 3, 8),
        datetime.date(2026, 3, 15),
    )

    ics_after = _materialize_event_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-025")
def test_rfc5545_vtodo_non_dst_duration_control() -> None:
    """Passing control: VTODO with aware TZID + P1D on a non-DST day satisfies I-W-025."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-normal-p1d\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=America/New_York:20260115T090000\r\n"
        "DURATION:P1D\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    ics_after = _materialize_todo_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


# ---------------------------------------------------------------------------
# DST & floating DURATION compliance tests (all 4 root causes from #1051)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-025")
@pytest.mark.parametrize(
    ("uid", "dtstart_local", "duration", "expected_end"),
    [
        pytest.param(
            "dst-spring-p1d",
            "20260308T000000",
            "P1D",
            datetime.datetime(2026, 3, 9, 0, 0, tzinfo=_NY),
            id="spring-forward-p1d-23h",
        ),
        pytest.param(
            "dst-spring-p1w",
            "20260308T000000",
            "P1W",
            datetime.datetime(2026, 3, 15, 0, 0, tzinfo=_NY),
            id="spring-forward-p1w-167h",
        ),
        pytest.param(
            "dst-fall-p1d",
            "20261101T000000",
            "P1D",
            datetime.datetime(2026, 11, 2, 0, 0, tzinfo=_NY),
            id="fall-back-p1d-25h",
        ),
        pytest.param(
            "dst-spring-p1dt2h",
            "20260308T000000",
            "P1DT2H",
            datetime.datetime(2026, 3, 9, 2, 0, tzinfo=_NY),
            id="spring-forward-p1dt2h-days-first",
        ),
    ],
)
def test_rfc5545_tzid_nominal_duration_across_dst(
    uid: str,
    dtstart_local: str,
    duration: str,
    expected_end: datetime.datetime,
) -> None:
    """Root cause 1 (#1051): TZID + nominal P1D/P1W across DST MUST preserve local wall-clock time."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        f"DTSTART;TZID=America/New_York:{dtstart_local}\r\n"
        f"DURATION:{duration}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    ev = next(iter(cal.timeline_tz(_NY)))
    assert ev.timespan_of(_NY).end == expected_end

    ics_after = _materialize_event_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-025")
def test_rfc5545_vtodo_nominal_p1d_across_spring_forward() -> None:
    """Root cause 1 (#1051, VTODO): TZID=America/New_York 2026-03-08T00:00 + P1D yields 2026-03-09T00:00-04:00."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-spring-p1d\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=America/New_York:20260308T000000\r\n"
        "DURATION:P1D\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    ics_after = _materialize_todo_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-025")
@pytest.mark.parametrize(
    ("uid", "duration", "expected_elapsed"),
    [
        pytest.param(
            "float-fall-pt24h",
            "PT24H",
            datetime.timedelta(hours=24),
            id="floating-fall-back-pt24h",
        ),
        pytest.param(
            "float-fall-pt2h",
            "PT2H",
            datetime.timedelta(hours=2),
            id="floating-fall-back-pt2h-fold1",
        ),
    ],
)
def test_rfc5545_floating_exact_duration_across_fall_back(
    uid: str,
    duration: str,
    expected_elapsed: datetime.timedelta,
) -> None:
    """Root cause 2 (#1051): Floating 2026-11-01T00:00 + PT24H/PT2H in NY MUST elapse 24h/2h."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20261101T000000\r\n"
        f"DURATION:{duration}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    ev = next(iter(cal.timeline_tz(_NY)))
    ts = ev.timespan_of(_NY)
    assert ts.end.astimezone(_UTC) - ts.start.astimezone(_UTC) == expected_elapsed

    ics_after = _materialize_event_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-025")
@pytest.mark.parametrize(
    ("uid", "dtstart_line", "rdate_line"),
    [
        pytest.param(
            "rdate-tzid-p1d",
            "DTSTART;TZID=America/New_York:20260301T000000",
            "RDATE;VALUE=PERIOD;TZID=America/New_York:20260308T000000/P1D",
            id="rdate-period-tzid-spring-p1d",
        ),
        pytest.param(
            "rdate-float-pt2h",
            "DTSTART:20261025T000000",
            "RDATE;VALUE=PERIOD:20261101T000000/PT2H",
            id="rdate-period-floating-fall-pt2h",
        ),
    ],
)
def test_rfc5545_rdate_period_duration_across_dst(
    uid: str,
    dtstart_line: str,
    rdate_line: str,
) -> None:
    """Root cause 3 (#1051): RDATE;VALUE=PERIOD respects nominal /P1D and floating /PT2H in caller_tz."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        f"{dtstart_line}\r\n"
        "DURATION:PT1H\r\n"
        f"{rdate_line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    ics_after = _materialize_event_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-025")
def test_rfc5545_recurring_floating_dtstart_dtend_across_spring_forward() -> None:
    """Root cause 4 (#1051): Recurring floating 01:00..04:30 across spring-forward inherits 2h30m elapsed."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:recur-float-spring\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260308T010000\r\n"
        "DTEND:20260308T043000\r\n"
        "RRULE:FREQ=DAILY;COUNT=2\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    occurrences = list(cal.timeline_tz(_NY))
    assert len(occurrences) == 2
    day2_ts = occurrences[1].timespan_of(_NY)
    assert day2_ts.end.astimezone(_UTC) - day2_ts.start.astimezone(
        _UTC
    ) == datetime.timedelta(hours=2, minutes=30)

    ics_after = _materialize_event_timeline_ics(cal, _NY)
    errors = run_wire_check(
        _INV_DURATION_DST, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


# ---------------------------------------------------------------------------
# Duration arithmetic, DST gap/fold handling, and canonical wire encoding
# ---------------------------------------------------------------------------


def test_add_duration_resolves_floating_spring_forward_gap() -> None:
    """Floating datetime inside a spring-forward gap shifts forward when anchored in tzinfo."""
    gap_floating = datetime.datetime(2026, 3, 8, 2, 30)
    result = add_duration(gap_floating, Duration(0, 0), tzinfo=_NY)
    assert result == datetime.datetime(2026, 3, 8, 3, 30, tzinfo=_NY)
    assert result.hour == 3
    assert result.utcoffset() == datetime.timedelta(hours=-4)


def test_add_duration_nominal_day_onto_fall_back_uses_fold_zero() -> None:
    """Adding nominal P1D onto a fall-back ambiguous wall-clock time selects fold=0 (EDT)."""
    start = datetime.datetime(2026, 10, 31, 1, 30, tzinfo=_NY)
    result = add_duration(start, Duration(nominal_days=1))
    assert result == datetime.datetime(2026, 11, 1, 1, 30, fold=0, tzinfo=_NY)
    assert result.fold == 0
    assert result.utcoffset() == datetime.timedelta(hours=-4)


@pytest.mark.parametrize(
    ("nominal_days", "elapsed_seconds"),
    [
        pytest.param(1, -3600, id="positive-days-negative-seconds"),
        pytest.param(-1, 3600, id="negative-days-positive-seconds"),
    ],
)
def test_duration_rejects_opposite_signs(
    nominal_days: int,
    elapsed_seconds: int,
) -> None:
    """Duration rejects mixed-sign nominal_days and elapsed_seconds."""
    with pytest.raises(ValueError, match="opposite signs"):
        Duration(nominal_days, elapsed_seconds)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(Duration(-1, 0), Duration(1, 0), id="negative-days"),
        pytest.param(Duration(0, -60), Duration(0, 60), id="negative-seconds"),
    ],
)
def test_duration_abs_negates_single_component_durations(
    value: Duration,
    expected: Duration,
) -> None:
    """abs(Duration) returns a positive Duration for day-only and time-only negatives."""
    result = abs(value)
    assert isinstance(result, Duration)
    assert result == expected
    assert result.nominal_days == expected.nominal_days
    assert result.elapsed_seconds == expected.elapsed_seconds


def test_duration_int_multiplication_preserves_duration_type() -> None:
    """Multiplying a Duration by an int preserves Duration type and nominal_days."""
    scaled = Duration(1, 0) * 2
    assert isinstance(scaled, Duration)
    assert scaled.nominal_days == 2
    assert scaled.elapsed_seconds == 0


def test_pure_time_duration_encodes_without_zero_day_prefix() -> None:
    """Pure-time Duration(0, 3600) serializes canonically as DURATION:PT1H without P0D."""
    event = Event(
        uid="pure-time-dur",
        summary="One hour",
        dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
        duration=Duration(0, 3600),
    )
    ics = IcsCalendarStream.calendar_to_ics(Calendar(events=[event]))
    assert "DURATION:PT1H" in ics.splitlines()
    assert "DURATION:P0DT" not in ics
