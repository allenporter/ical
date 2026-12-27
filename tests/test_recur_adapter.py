"""Tests for matching edited instances against a recurrence expansion."""

from __future__ import annotations

import datetime
from itertools import islice
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.recur_adapter import FilteredRecurrenceIterable, items_by_uid, RecurAdapter
from ical.store import EventStore
from ical.timeline import generic_timeline, materialize_timeline
from ical.types.duration import Duration
from ical.types.period import Period
from ical.types.recur import Recur, RecurrenceId

_ICS = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:{component}
UID:series
DTSTAMP:20260901T000000Z
SUMMARY:Daily
{master}
RRULE:FREQ=DAILY;COUNT={count}
END:{component}
BEGIN:{component}
UID:series
DTSTAMP:20260901T000000Z
SUMMARY:Edited
STATUS:CANCELLED
{override}
END:{component}
END:VCALENDAR
"""

_FLOATING = "DTSTART:20261001T090000\nDTEND:20261001T093000"
_BERLIN = (
    "DTSTART;TZID=Europe/Berlin:20261001T090000\n"
    "DTEND;TZID=Europe/Berlin:20261001T093000"
)
_UTC = "DTSTART:20261001T090000Z\nDTEND:20261001T093000Z"
_ALL_DAY = "DTSTART;VALUE=DATE:20261001\nDTEND;VALUE=DATE:20261002"


def _timeline(master: str, override: str, count: int = 5) -> list[tuple[str, str]]:
    """Return (start, summary) for every instance on the calendar's timeline."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _ICS.format(component="VEVENT", master=master, override=override, count=count)
    )
    return [
        (event.start.isoformat(), event.summary or "")
        for event in calendar.timeline_tz(datetime.UTC)
    ]


@pytest.mark.parametrize(
    ("master", "override", "edited_start"),
    [
        (
            _FLOATING,
            "RECURRENCE-ID:20261003T090000\n"
            "DTSTART:20261003T090000\nDTEND:20261003T093000",
            "2026-10-03T09:00:00",
        ),
        (
            _BERLIN,
            "RECURRENCE-ID;TZID=Europe/Berlin:20261003T090000\n"
            "DTSTART;TZID=Europe/Berlin:20261003T090000\n"
            "DTEND;TZID=Europe/Berlin:20261003T093000",
            "2026-10-03T09:00:00+02:00",
        ),
        (
            _ALL_DAY,
            "RECURRENCE-ID;VALUE=DATE:20261003\n"
            "DTSTART;VALUE=DATE:20261003\nDTEND;VALUE=DATE:20261004",
            "2026-10-03",
        ),
        (
            _UTC,
            "RECURRENCE-ID:20261003T090000Z\n"
            "DTSTART:20261003T090000Z\nDTEND:20261003T093000Z",
            "2026-10-03T09:00:00+00:00",
        ),
        (
            _BERLIN,
            "RECURRENCE-ID:20261003T070000Z\n"
            "DTSTART:20261003T070000Z\nDTEND:20261003T073000Z",
            "2026-10-03T07:00:00+00:00",
        ),
        (
            _BERLIN,
            "RECURRENCE-ID;TZID=Europe/London:20261003T080000\n"
            "DTSTART;TZID=Europe/London:20261003T080000\n"
            "DTEND;TZID=Europe/London:20261003T083000",
            "2026-10-03T08:00:00+01:00",
        ),
        (
            _UTC,
            "RECURRENCE-ID;TZID=Europe/Berlin:20261003T110000\n"
            "DTSTART:20261003T090000Z\nDTEND:20261003T093000Z",
            "2026-10-03T09:00:00+00:00",
        ),
        (
            # The override moves the instance to the afternoon.
            _UTC,
            "RECURRENCE-ID:20261003T090000Z\n"
            "DTSTART:20261003T150000Z\nDTEND:20261003T153000Z",
            "2026-10-03T15:00:00+00:00",
        ),
        (
            # A floating series has no instant to compare, so a zoned
            # RECURRENCE-ID is matched by the wall time it was written in.
            _FLOATING,
            "RECURRENCE-ID;TZID=Europe/Berlin:20261003T090000\n"
            "DTSTART;TZID=Europe/Berlin:20261003T090000\n"
            "DTEND;TZID=Europe/Berlin:20261003T093000",
            "2026-10-03T09:00:00+02:00",
        ),
        (
            _FLOATING,
            "RECURRENCE-ID:20261003T090000Z\n"
            "DTSTART:20261003T090000Z\nDTEND:20261003T093000Z",
            "2026-10-03T09:00:00+00:00",
        ),
        (
            # A floating RECURRENCE-ID is read in the zone of the series.
            _BERLIN,
            "RECURRENCE-ID:20261003T090000\n"
            "DTSTART;TZID=Europe/Berlin:20261003T090000\n"
            "DTEND;TZID=Europe/Berlin:20261003T093000",
            "2026-10-03T09:00:00+02:00",
        ),
    ],
    ids=[
        "floating",
        "tzid",
        "all-day",
        "utc",
        "tzid-series-utc-override",
        "tzid-series-other-tzid-override",
        "utc-series-tzid-override",
        "utc-moved",
        "floating-series-tzid-override",
        "floating-series-utc-override",
        "tzid-series-floating-override",
    ],
)
def test_override_replaces_its_instance(
    master: str, override: str, edited_start: str
) -> None:
    """An edited instance replaces the occurrence it names, whatever its form."""
    timeline = _timeline(master, override)

    assert len(timeline) == 5
    assert [summary for _, summary in timeline].count("Edited") == 1
    assert (edited_start, "Edited") in timeline
    assert not [
        start for start, summary in timeline if summary == "Daily" and "-10-03" in start
    ]


@pytest.mark.parametrize(
    ("master", "override"),
    [
        (
            # 09:00Z is 11:00 in Berlin: not an instance of a 09:00 series.
            # Comparing the wall time with the Z dropped would match it.
            _BERLIN,
            "RECURRENCE-ID:20261003T090000Z\n"
            "DTSTART:20261003T090000Z\nDTEND:20261003T093000Z",
        ),
        (
            _UTC,
            "RECURRENCE-ID:20261003T080000Z\n"
            "DTSTART:20261003T080000Z\nDTEND:20261003T083000Z",
        ),
        (
            # A datetime never names an instance of an all-day series.
            _ALL_DAY,
            "RECURRENCE-ID:20261003T000000\n"
            "DTSTART:20261003T000000\nDTEND:20261003T010000",
        ),
        (
            # A date never names an instance of a timed series.
            _UTC,
            "RECURRENCE-ID;VALUE=DATE:20261003\n"
            "DTSTART;VALUE=DATE:20261003\nDTEND;VALUE=DATE:20261004",
        ),
    ],
    ids=[
        "tzid-series-other-instant",
        "utc-other-instant",
        "all-day-datetime",
        "timed-series-date",
    ],
)
def test_override_for_another_instant_does_not_replace(
    master: str, override: str
) -> None:
    """An override that names no instance of the series leaves it intact."""
    timeline = _timeline(master, override)

    assert len(timeline) == 6
    assert [summary for _, summary in timeline].count("Daily") == 5


@pytest.mark.parametrize(
    ("recurrence_id", "replaced"),
    [
        # After 2026-10-25 Berlin is on CET (+01:00): 09:00 is 08:00Z.
        ("20261027T080000Z", True),
        # 07:00Z would be 09:00 with the summer offset of DTSTART.
        ("20261027T070000Z", False),
    ],
)
def test_utc_override_across_dst(recurrence_id: str, replaced: bool) -> None:
    """The instant is resolved in the zone of each instance, not of DTSTART."""
    timeline = _timeline(
        _BERLIN,
        f"RECURRENCE-ID:{recurrence_id}\n"
        f"DTSTART:{recurrence_id}\nDTEND:20261027T083000Z",
        count=30,
    )

    assert len(timeline) == (30 if replaced else 31)
    assert (("2026-10-27T09:00:00+01:00", "Daily") in timeline) is not replaced


def test_utc_override_on_todo() -> None:
    """To-dos share the expansion with events."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _ICS.format(
            component="VTODO",
            master="DTSTART:20261001T090000Z\nDUE:20261001T093000Z",
            override="RECURRENCE-ID:20261003T090000Z\n"
            "DTSTART:20261003T090000Z\nDUE:20261003T093000Z",
            count=5,
        )
    )

    todos = list(generic_timeline(calendar.todos, datetime.UTC))

    assert len(todos) == 5
    assert [todo.summary for todo in todos].count("Edited") == 1


def test_store_edit_of_utc_series() -> None:
    """Editing one instance through the store keeps a single copy of it."""
    calendar = Calendar()
    store = EventStore(calendar)
    store.add(
        Event(
            summary="Daily",
            start=datetime.datetime(2026, 10, 1, 9, tzinfo=datetime.UTC),
            end=datetime.datetime(2026, 10, 1, 9, 30, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    uid = calendar.events[0].uid
    assert uid

    store.edit(uid, Event(summary="Edited"), recurrence_id="20261003T090000Z")

    events = list(calendar.timeline_tz(datetime.UTC))
    assert len(events) == 5
    assert [event.summary for event in events].count("Edited") == 1


def test_unparsable_override_is_ignored() -> None:
    """A RECURRENCE-ID that is not a date or time names no instance."""
    timeline = _timeline(
        _UTC,
        "RECURRENCE-ID:not-a-date\nDTSTART:20261003T150000Z\nDTEND:20261003T153000Z",
    )

    assert len(timeline) == 6


def test_utc_override_of_rdate_in_another_zone() -> None:
    """An RDATE keeps its own zone, so its override is matched as an instant."""
    timeline = _timeline(
        f"{_BERLIN}\nRDATE:20261010T150000Z",
        "RECURRENCE-ID:20261010T150000Z\n"
        "DTSTART:20261010T150000Z\nDTEND:20261010T153000Z",
    )

    assert len(timeline) == 6
    assert ("2026-10-10T15:00:00+00:00", "Edited") in timeline
    assert ("2026-10-10T15:00:00+00:00", "Daily") not in timeline


def test_multi_override_same_wall_time_different_tzid() -> None:
    """Overrides sharing a wall time in different TZIDs exclude their distinct instants."""
    ics = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:VEVENT
UID:hourly-series
DTSTAMP:20260901T000000Z
SUMMARY:Hourly
DTSTART:20261003T060000Z
DTEND:20261003T063000Z
RRULE:FREQ=HOURLY;COUNT=10
END:VEVENT
BEGIN:VEVENT
UID:hourly-series
DTSTAMP:20260901T000000Z
SUMMARY:Berlin 09:00 (07:00Z)
RECURRENCE-ID;TZID=Europe/Berlin:20261003T090000
DTSTART:20261003T070000Z
DTEND:20261003T073000Z
END:VEVENT
BEGIN:VEVENT
UID:hourly-series
DTSTAMP:20260901T000000Z
SUMMARY:NY 09:00 (13:00Z)
RECURRENCE-ID;TZID=America/New_York:20261003T090000
DTSTART:20261003T130000Z
DTEND:20261003T133000Z
END:VEVENT
END:VCALENDAR
"""
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    events = list(calendar.timeline_tz(datetime.UTC))
    assert len(events) == 10
    by_start = {ev.start: ev.summary for ev in events}
    assert (
        by_start[datetime.datetime(2026, 10, 3, 7, 0, tzinfo=datetime.UTC)]
        == "Berlin 09:00 (07:00Z)"
    )
    assert (
        by_start[datetime.datetime(2026, 10, 3, 13, 0, tzinfo=datetime.UTC)]
        == "NY 09:00 (13:00Z)"
    )


def test_iter_after_fast_forward_excludes_utc_override() -> None:
    """Range queries using iter_after still suppress overridden instances."""
    ics = _ICS.format(
        component="VEVENT",
        master=_BERLIN,
        override=(
            "RECURRENCE-ID:20261003T070000Z\n"
            "DTSTART:20261003T070000Z\nDTEND:20261003T073000Z"
        ),
        count=5,
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    tl = calendar.timeline_tz(datetime.UTC)

    start = datetime.datetime(2026, 10, 3, 0, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2026, 10, 5, 0, 0, tzinfo=datetime.UTC)
    overlapping = [
        (ev.start.isoformat(), ev.summary) for ev in tl.overlapping(start, end)
    ]
    assert overlapping == [
        ("2026-10-03T07:00:00+00:00", "Edited"),
        ("2026-10-04T09:00:00+02:00", "Daily"),
    ]
    assert [(ev.start.isoformat(), ev.summary) for ev in tl.included(start, end)] == (
        overlapping
    )

    after = [
        ev.summary
        for ev in tl.start_after(
            datetime.datetime(2026, 10, 2, 12, 0, tzinfo=datetime.UTC)
        )
    ]
    assert after == ["Edited", "Daily", "Daily"]


def test_recurrence_id_from_value_dst_fallback_fold() -> None:
    """RecurrenceId.from_value keeps TZID for fold=0 and normalizes fold=1 to UTC."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)

    rid0 = RecurrenceId.from_value(fold0)
    rid1 = RecurrenceId.from_value(fold1)
    assert rid0 == "20261101T013000"
    assert rid0.tzinfo == ny
    assert rid1 == "20261101T063000Z"
    assert rid1.tzinfo == datetime.UTC


@pytest.mark.parametrize(("excluded_fold", "kept_fold"), [(0, 1), (1, 0)])
def test_dst_fallback_fold_exclusion(excluded_fold: int, kept_fold: int) -> None:
    """Overriding fold=0 or fold=1 leaves the other occurrence intact."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    excluded = fold0 if excluded_fold == 0 else fold1

    kept = list(
        FilteredRecurrenceIterable([fold0, fold1], [RecurrenceId.from_value(excluded)])
    )
    assert len(kept) == 1
    assert isinstance(kept[0], datetime.datetime)
    assert kept[0].fold == kept_fold


def test_floating_recurrence_id_excludes_only_fold0() -> None:
    """A floating RECURRENCE-ID matches fold=0 only per RFC 5545 §3.3.5."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)

    kept = list(
        FilteredRecurrenceIterable([fold0, fold1], [RecurrenceId("20261101T013000")])
    )
    assert kept == [fold1]
    assert isinstance(kept[0], datetime.datetime)
    assert kept[0].fold == 1


def test_floating_and_utc_recurrence_ids_target_distinct_folds() -> None:
    """Skipping floating match on fold=1 still checks UTC instant overrides."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)

    kept = list(
        FilteredRecurrenceIterable(
            [fold0, fold1],
            [RecurrenceId("20261101T013000"), RecurrenceId("20261101T063000Z")],
        )
    )
    assert kept == []


def test_floating_recurrence_id_timeline_across_dst_fallback() -> None:
    """Floating RECURRENCE-ID on timeline_tz replaces fold=0 and keeps fold=1."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    calendar = _ics_cal(
        "fallback-floating-rid",
        "SUMMARY:Hourly\n"
        "DTSTART;TZID=America/New_York:20261101T003000\n"
        "DTEND;TZID=America/New_York:20261101T010000\n"
        "RRULE:FREQ=HOURLY;COUNT=4",
        "SUMMARY:Edited\n"
        "RECURRENCE-ID:20261101T013000\n"
        "DTSTART;TZID=America/New_York:20261101T013000\n"
        "DTEND;TZID=America/New_York:20261101T020000",
    )
    assert [(ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(ny)] == [
        ("2026-11-01T00:30:00-04:00", "Hourly"),
        ("2026-11-01T01:30:00-04:00", "Edited"),
        ("2026-11-01T01:30:00-05:00", "Hourly"),
        ("2026-11-01T02:30:00-05:00", "Hourly"),
    ]


def test_boundary_overflow_recurrence_id_does_not_crash() -> None:
    """Boundary RECURRENCE-IDs that overflow UTC conversion do not crash."""
    timeline = _timeline(
        _UTC,
        "RECURRENCE-ID;TZID=America/New_York:99991231T235959\n"
        "DTSTART:20261003T150000Z\nDTEND:20261003T153000Z",
    )
    assert len(timeline) == 6


def test_null_utcoffset_tzinfo_does_not_crash() -> None:
    """Custom tzinfo returning utcoffset()=None does not crash exclusion matching."""

    class _NullOffsetTz(datetime.tzinfo):
        def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
            return None

        def dst(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
            return None

        def tzname(self, dt: datetime.datetime | None) -> str | None:
            return "NULL"

    null_rid = RecurrenceId("20261003T090000", tzinfo=_NullOffsetTz())
    dt_utc = datetime.datetime(2026, 10, 3, 9, 0, tzinfo=datetime.UTC)
    assert list(FilteredRecurrenceIterable([dt_utc], [null_rid])) == [dt_utc]


def test_rdate_only_component_not_treated_as_override() -> None:
    """A component with RECURRENCE-ID and RDATE is a recurring segment, not an override."""
    ics = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:VEVENT
UID:series
DTSTAMP:20260901T000000Z
SUMMARY:Daily
DTSTART:20261001T090000Z
DTEND:20261001T093000Z
RRULE:FREQ=DAILY;COUNT=3
END:VEVENT
BEGIN:VEVENT
UID:series
DTSTAMP:20260901T000000Z
SUMMARY:Extra Segment
RECURRENCE-ID:20261002T090000Z
DTSTART:20261005T090000Z
DTEND:20261005T093000Z
RDATE:20261006T090000Z
END:VEVENT
END:VCALENDAR
"""
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    summaries = [ev.summary for ev in calendar.timeline_tz(datetime.UTC)]
    assert summaries.count("Daily") == 3
    assert summaries.count("Extra Segment") == 2


def test_spring_forward_dst_gap_occurrence_and_end_time() -> None:
    """Timeline resolves spring-forward gap start and end times per RFC 5545 §3.3.5."""
    ics = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:VEVENT
UID:gap-start
DTSTAMP:20260301T000000Z
SUMMARY:Gap Start
DTSTART;TZID=America/New_York:20260307T023000
DTEND;TZID=America/New_York:20260307T033000
RRULE:FREQ=DAILY;COUNT=3
END:VEVENT
BEGIN:VEVENT
UID:gap-end
DTSTAMP:20260301T000000Z
SUMMARY:Gap End
DTSTART;TZID=America/New_York:20260307T013000
DTEND;TZID=America/New_York:20260307T023000
RRULE:FREQ=DAILY;COUNT=2
END:VEVENT
END:VCALENDAR
"""
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    ny = zoneinfo.ZoneInfo("America/New_York")
    events = list(calendar.timeline_tz(ny))
    by_uid: dict[str, list[tuple[str | None, str, str]]] = {}
    for ev in events:
        assert ev.uid is not None
        assert isinstance(ev.dtstart, datetime.datetime)
        assert isinstance(ev.dtend, datetime.datetime)
        by_uid.setdefault(ev.uid, []).append(
            (ev.recurrence_id, ev.dtstart.isoformat(), ev.dtend.isoformat())
        )

    assert by_uid["gap-start"] == [
        ("20260307T023000", "2026-03-07T02:30:00-05:00", "2026-03-07T03:30:00-05:00"),
        ("20260308T033000", "2026-03-08T03:30:00-04:00", "2026-03-08T04:30:00-04:00"),
        ("20260309T023000", "2026-03-09T02:30:00-04:00", "2026-03-09T03:30:00-04:00"),
    ]
    assert by_uid["gap-end"] == [
        ("20260307T013000", "2026-03-07T01:30:00-05:00", "2026-03-07T02:30:00-05:00"),
        ("20260308T013000", "2026-03-08T01:30:00-05:00", "2026-03-08T03:30:00-04:00"),
    ]


@pytest.mark.parametrize(
    ("master", "override", "expected"),
    [
        (
            _UTC,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
            "DTSTART:20261003T110000Z\nDTEND:20261003T120000Z",
            [
                ("2026-10-01T09:00:00+00:00", "Daily"),
                ("2026-10-02T09:00:00+00:00", "Daily"),
                ("2026-10-03T11:00:00+00:00", "Edited"),
                ("2026-10-04T11:00:00+00:00", "Edited"),
                ("2026-10-05T11:00:00+00:00", "Edited"),
            ],
        ),
        (
            _BERLIN,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T070000Z\n"
            "DTSTART;TZID=Europe/Berlin:20261003T110000\n"
            "DTEND;TZID=Europe/Berlin:20261003T113000",
            [
                ("2026-10-01T09:00:00+02:00", "Daily"),
                ("2026-10-02T09:00:00+02:00", "Daily"),
                ("2026-10-03T11:00:00+02:00", "Edited"),
                ("2026-10-04T11:00:00+02:00", "Edited"),
                ("2026-10-05T11:00:00+02:00", "Edited"),
            ],
        ),
        (
            _UTC,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
            "DTSTART:20261003T090000Z\nDTEND:20261003T093000Z",
            [
                ("2026-10-01T09:00:00+00:00", "Daily"),
                ("2026-10-02T09:00:00+00:00", "Daily"),
                ("2026-10-03T09:00:00+00:00", "Edited"),
                ("2026-10-04T09:00:00+00:00", "Edited"),
                ("2026-10-05T09:00:00+00:00", "Edited"),
            ],
        ),
        (
            _BERLIN,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000\n"
            "DTSTART;TZID=Europe/Berlin:20261003T110000\n"
            "DTEND;TZID=Europe/Berlin:20261003T113000",
            [
                ("2026-10-01T09:00:00+02:00", "Daily"),
                ("2026-10-02T09:00:00+02:00", "Daily"),
                ("2026-10-03T11:00:00+02:00", "Edited"),
                ("2026-10-04T11:00:00+02:00", "Edited"),
                ("2026-10-05T11:00:00+02:00", "Edited"),
            ],
        ),
        (
            _FLOATING,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000\n"
            "DTSTART:20261003T103000\nDTEND:20261003T110000",
            [
                ("2026-10-01T09:00:00", "Daily"),
                ("2026-10-02T09:00:00", "Daily"),
                ("2026-10-03T10:30:00", "Edited"),
                ("2026-10-04T10:30:00", "Edited"),
                ("2026-10-05T10:30:00", "Edited"),
            ],
        ),
        (
            _ALL_DAY,
            "RECURRENCE-ID;RANGE=THISANDFUTURE;VALUE=DATE:20261003\n"
            "DTSTART;VALUE=DATE:20261004\nDTEND;VALUE=DATE:20261005",
            [
                ("2026-10-01", "Daily"),
                ("2026-10-02", "Daily"),
                ("2026-10-04", "Edited"),
                ("2026-10-05", "Edited"),
                ("2026-10-06", "Edited"),
            ],
        ),
        (
            # Shifting earlier by 2 days interleaves with prior master instances
            # and must still be yielded in chronological order.
            _UTC,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261004T090000Z\n"
            "DTSTART:20261002T080000Z\nDTEND:20261002T083000Z",
            [
                ("2026-10-01T09:00:00+00:00", "Daily"),
                ("2026-10-02T08:00:00+00:00", "Edited"),
                ("2026-10-02T09:00:00+00:00", "Daily"),
                ("2026-10-03T08:00:00+00:00", "Edited"),
                ("2026-10-03T09:00:00+00:00", "Daily"),
            ],
        ),
    ],
    ids=[
        "utc-shift-later",
        "tzid-series-utc-rid",
        "utc-metadata-only",
        "tzid-series-floating-rid",
        "floating-shift-later",
        "all-day-shift-later",
        "utc-shift-earlier-interleaved",
    ],
)
def test_this_and_future_replaces_and_shifts_subsequent_instances(
    master: str, override: str, expected: list[tuple[str, str]]
) -> None:
    """RECURRENCE-ID;RANGE=THISANDFUTURE replaces and shifts all subsequent instances."""
    assert _timeline(master, override) == expected


def _ics_cal(uid: str, *vevents: str) -> Calendar:
    """Build a Calendar from VEVENT property blocks sharing `uid`."""
    blocks = "\n".join(
        f"BEGIN:VEVENT\nUID:{uid}\nDTSTAMP:20260901T000000Z\n{body}\nEND:VEVENT"
        for body in vevents
    )
    return IcsCalendarStream.calendar_from_ics(
        f"BEGIN:VCALENDAR\nPRODID:-//example//example//EN\nVERSION:2.0\n{blocks}\nEND:VCALENDAR\n"
    )


def test_this_and_future_preserves_recurrence_id_and_wall_time_across_dst() -> None:
    """Shifted THISANDFUTURE instances keep original RECURRENCE-ID and wall time across DST."""
    calendar = _ics_cal(
        "dst-taf",
        "SUMMARY:Daily\nDTSTART;TZID=Europe/Berlin:20261023T090000\n"
        "DTEND;TZID=Europe/Berlin:20261023T093000\nRRULE:FREQ=DAILY;COUNT=4",
        "SUMMARY:Shifted\nRECURRENCE-ID;RANGE=THISANDFUTURE;TZID=Europe/Berlin:20261024T090000\n"
        "DTSTART;TZID=Europe/Berlin:20261024T110000\nDTEND;TZID=Europe/Berlin:20261024T120000",
    )
    berlin = zoneinfo.ZoneInfo("Europe/Berlin")
    assert [
        (ev.recurrence_id, ev.start.isoformat(), ev.end.isoformat(), ev.summary)
        for ev in calendar.timeline_tz(berlin)
    ] == [
        (
            "20261023T090000",
            "2026-10-23T09:00:00+02:00",
            "2026-10-23T09:30:00+02:00",
            "Daily",
        ),
        (
            "20261024T090000",
            "2026-10-24T11:00:00+02:00",
            "2026-10-24T12:00:00+02:00",
            "Shifted",
        ),
        (
            "20261025T090000",
            "2026-10-25T11:00:00+01:00",
            "2026-10-25T12:00:00+01:00",
            "Shifted",
        ),
        (
            "20261026T090000",
            "2026-10-26T11:00:00+01:00",
            "2026-10-26T12:00:00+01:00",
            "Shifted",
        ),
    ]


def test_this_and_future_does_not_impact_separate_single_override() -> None:
    """Separate single-instance overrides are unaffected by RANGE=THISANDFUTURE (RFC 5545 §3.8.4.4)."""
    calendar = _ics_cal(
        "taf-single",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\nRRULE:FREQ=DAILY;COUNT=5",
        "SUMMARY:Future\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\nDTEND:20261003T120000Z",
        "SUMMARY:Special Oct 4\nRECURRENCE-ID:20261004T090000Z\n"
        "DTSTART:20261004T150000Z\nDTEND:20261004T160000Z",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T09:00:00+00:00", "Master"),
        ("2026-10-03T11:00:00+00:00", "Future"),
        ("2026-10-04T15:00:00+00:00", "Special Oct 4"),
        ("2026-10-05T11:00:00+00:00", "Future"),
    ]


def test_multiple_this_and_future_overrides_chain_in_order() -> None:
    """Multiple THISANDFUTURE overrides slice the series sequentially."""
    calendar = _ics_cal(
        "taf-chain",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\nRRULE:FREQ=DAILY;COUNT=6",
        "SEQUENCE:1\nSUMMARY:Phase 1\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\nDTEND:20261003T120000Z",
        "SEQUENCE:2\nSUMMARY:Phase 2\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261005T090000Z\n"
        "DTSTART:20261005T140000Z\nDTEND:20261005T150000Z",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T09:00:00+00:00", "Master"),
        ("2026-10-03T11:00:00+00:00", "Phase 1"),
        ("2026-10-04T11:00:00+00:00", "Phase 1"),
        ("2026-10-05T14:00:00+00:00", "Phase 2"),
        ("2026-10-06T14:00:00+00:00", "Phase 2"),
    ]


def test_this_and_future_on_unbounded_series_and_active_after() -> None:
    """Unbounded series terminates before THISANDFUTURE and active_after respects shift."""
    calendar = _ics_cal(
        "taf-unbounded",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\nRRULE:FREQ=DAILY",
        "SUMMARY:Shifted\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T140000Z\nDTEND:20261003T150000Z",
    )
    timeline = calendar.timeline_tz(datetime.UTC)
    assert [(ev.start.isoformat(), ev.summary) for ev in islice(timeline, 5)] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T09:00:00+00:00", "Master"),
        ("2026-10-03T14:00:00+00:00", "Shifted"),
        ("2026-10-04T14:00:00+00:00", "Shifted"),
        ("2026-10-05T14:00:00+00:00", "Shifted"),
    ]
    # 12:00Z is after the unshifted 09:00Z..10:00Z slot on Oct 3, but before shifted 14:00Z..15:00Z.
    after_noon = next(
        timeline.active_after(
            datetime.datetime(2026, 10, 3, 12, 0, tzinfo=datetime.UTC)
        )
    )
    assert after_noon.summary == "Shifted"
    assert after_noon.start == datetime.datetime(
        2026, 10, 3, 14, 0, tzinfo=datetime.UTC
    )


def test_this_and_future_with_own_rrule_truncates_master() -> None:
    """A recurring THISANDFUTURE component truncates the master before its boundary."""
    calendar = _ics_cal(
        "taf-rrule",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\nRRULE:FREQ=DAILY;COUNT=5",
        "SUMMARY:New Rule\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\nDTEND:20261003T120000Z\nRRULE:FREQ=DAILY;INTERVAL=2;COUNT=2",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T09:00:00+00:00", "Master"),
        ("2026-10-03T11:00:00+00:00", "New Rule"),
        ("2026-10-05T11:00:00+00:00", "New Rule"),
    ]


def test_orphan_this_and_future_without_master_is_preserved() -> None:
    """A RANGE=THISANDFUTURE component without a recurring master is still emitted."""
    calendar = _ics_cal(
        "taf-orphan",
        "SUMMARY:Orphan Future\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\nDTEND:20261003T120000Z",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [("2026-10-03T11:00:00+00:00", "Orphan Future")]


def test_this_and_future_recurring_segment_followed_by_non_recurring_override() -> None:
    """Master stops at a recurring THISANDFUTURE segment and does not duplicate later overrides."""
    calendar = _ics_cal(
        "taf-rec-then-ov",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\nRRULE:FREQ=DAILY;COUNT=6",
        "SUMMARY:Segment 2\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\nDTEND:20261003T120000Z\nRRULE:FREQ=DAILY;COUNT=4",
        "SUMMARY:Override 3\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261005T110000Z\n"
        "DTSTART:20261005T140000Z\nDTEND:20261005T150000Z",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T09:00:00+00:00", "Master"),
        ("2026-10-03T11:00:00+00:00", "Segment 2"),
        ("2026-10-04T11:00:00+00:00", "Segment 2"),
        ("2026-10-05T14:00:00+00:00", "Override 3"),
        ("2026-10-06T14:00:00+00:00", "Override 3"),
    ]


def test_this_and_future_hourly_preserves_dst_fallback_fold1() -> None:
    """Shifting an HOURLY series across fall-back DST preserves both fold=0 and fold=1."""
    calendar = _ics_cal(
        "taf-fold1",
        "SUMMARY:Hourly\nDTSTART;TZID=America/New_York:20261101T000000\n"
        "DTEND;TZID=America/New_York:20261101T003000\nRRULE:FREQ=HOURLY;COUNT=4",
        "SUMMARY:Shifted\nRECURRENCE-ID;RANGE=THISANDFUTURE;TZID=America/New_York:20261101T000000\n"
        "DTSTART;TZID=America/New_York:20261101T003000\nDTEND;TZID=America/New_York:20261101T010000",
    )
    ny = zoneinfo.ZoneInfo("America/New_York")
    assert [ev.start.isoformat() for ev in calendar.timeline_tz(ny)] == [
        "2026-11-01T00:30:00-04:00",
        "2026-11-01T01:30:00-04:00",
        "2026-11-01T01:30:00-05:00",
        "2026-11-01T02:30:00-05:00",
    ]


def test_this_and_future_mixed_floating_and_cross_zone_shift() -> None:
    """Floating RECURRENCE-ID + UTC DTSTART and UTC RECURRENCE-ID + floating DTSTART shift accurately."""
    cal1 = _ics_cal(
        "taf-mixed-1",
        "SUMMARY:Master\nDTSTART;TZID=Europe/Berlin:20261001T090000\n"
        "DTEND;TZID=Europe/Berlin:20261001T100000\nRRULE:FREQ=DAILY;COUNT=3",
        "SUMMARY:UTC Override\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261002T090000\n"
        "DTSTART:20261002T110000Z\nDTEND:20261002T120000Z",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in cal1.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+02:00", "Master"),
        ("2026-10-02T11:00:00+00:00", "UTC Override"),
        ("2026-10-03T11:00:00+00:00", "UTC Override"),
    ]

    cal2 = _ics_cal(
        "taf-mixed-2",
        "SUMMARY:Master\nDTSTART;TZID=America/New_York:20261001T090000\n"
        "DTEND;TZID=America/New_York:20261001T100000\nRRULE:FREQ=DAILY;COUNT=3",
        "SUMMARY:Floating Override\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261002T130000Z\n"
        "DTSTART:20261002T110000\nDTEND:20261002T120000",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in cal2.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00-04:00", "Master"),
        ("2026-10-02T11:00:00", "Floating Override"),
        ("2026-10-03T11:00:00", "Floating Override"),
    ]


def test_rdate_period_cross_zone() -> None:
    """Period RDATEs match occurrences by UTC instant across timezones."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    cal = _ics_cal(
        "period-tz",
        "SUMMARY:Master\n"
        "DTSTART;TZID=America/New_York:20261001T100000\n"
        "DTEND;TZID=America/New_York:20261001T110000\n"
        "RRULE:FREQ=DAILY;COUNT=2\n"
        "RDATE;VALUE=PERIOD:20261002T140000Z/PT2H",
    )
    events = list(cal.timeline_tz(ny))
    assert len(events) == 2
    assert events[1].computed_duration == datetime.timedelta(hours=2)


def test_this_and_future_equal_bounds_picks_higher_sequence_without_leak() -> None:
    """Equal-bound THISANDFUTURE overrides pick highest SEQUENCE and do not leak duplicates."""
    cal = _ics_cal(
        "taf-seq-tie",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\n"
        "RRULE:FREQ=DAILY;COUNT=3",
        "SUMMARY:Older\nSEQUENCE:1\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261002T090000Z\n"
        "DTSTART:20261002T090000Z\nDTEND:20261002T100000Z",
        "SUMMARY:Newer\nSEQUENCE:2\nRECURRENCE-ID;RANGE=THISANDFUTURE:20261002T090000Z\n"
        "DTSTART:20261002T090000Z\nDTEND:20261002T100000Z",
    )
    assert [(ev.start.day, ev.summary) for ev in cal.timeline_tz(datetime.UTC)] == [
        (1, "Master"),
        (2, "Newer"),
        (3, "Newer"),
    ]


@pytest.mark.parametrize(
    ("master_times", "override_times", "expected_summary"),
    [
        (
            "DTSTART;VALUE=DATE:20261001\nDTEND;VALUE=DATE:20261002",
            "RECURRENCE-ID;VALUE=DATE;RANGE=THISANDFUTURE:20261010\n"
            "DTSTART;VALUE=DATE:20261010\nDTEND;VALUE=DATE:20261011",
            "Future",
        ),
        (
            "DTSTART:20261001T090000\nDTEND:20261001T100000",
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261010T090000\n"
            "DTSTART:20261010T090000\nDTEND:20261010T100000",
            "Future",
        ),
        (
            "DTSTART:20261001T090000Z\nDTEND:20261001T100000Z",
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261010T090000Z\n"
            "DTSTART:20261010T090000Z\nDTEND:20261010T100000Z",
            "Future",
        ),
    ],
    ids=["date", "floating", "utc"],
)
def test_this_and_future_range_query_before_slice_bound(
    master_times: str,
    override_times: str,
    expected_summary: str,
) -> None:
    """Querying overlapping() before a THISANDFUTURE bound clamps the slice seek."""
    cal = _ics_cal(
        "taf-clamp",
        f"SUMMARY:Master\n{master_times}\nRRULE:FREQ=DAILY;COUNT=12",
        f"SUMMARY:{expected_summary}\n{override_times}",
    )
    tl = cal.timeline_tz(datetime.UTC)
    early = list(
        tl.overlapping(
            datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC),
            datetime.datetime(2026, 10, 3, tzinfo=datetime.UTC),
        )
    )
    assert [ev.summary for ev in early] == ["Master", "Master"]
    late = list(
        tl.overlapping(
            datetime.datetime(2026, 10, 11, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2026, 10, 13, tzinfo=datetime.UTC),
        )
    )
    assert [ev.summary for ev in late] == [expected_summary, expected_summary]


def test_stray_rrule_on_single_instance_override_does_not_expand() -> None:
    """Single-instance override with a stray unbounded RRULE emits once and excludes master (#710)."""
    cal = _ics_cal(
        "stray-rrule-710",
        "SUMMARY:Weekly Dinner\n"
        "DTSTART;TZID=Europe/Amsterdam:20230829T180000\n"
        "DTEND;TZID=Europe/Amsterdam:20230830T000000\n"
        "RRULE:FREQ=WEEKLY;UNTIL=20260525T215959Z",
        "SUMMARY:Weekly Dinner (Moved)\n"
        "DTSTART;TZID=Europe/Amsterdam:20251020T180000\n"
        "DTEND;TZID=Europe/Amsterdam:20251021T000000\n"
        "RECURRENCE-ID;TZID=Europe/Amsterdam:20251021T180000\n"
        "RRULE:FREQ=WEEKLY",
    )
    ams = zoneinfo.ZoneInfo("Europe/Amsterdam")
    tl = cal.timeline_tz(ams)

    around_override = [
        (ev.recurrence_id, ev.start.isoformat(), ev.summary)
        for ev in tl.overlapping(
            datetime.datetime(2025, 10, 14, 0, 0, tzinfo=ams),
            datetime.datetime(2025, 10, 29, 0, 0, tzinfo=ams),
        )
    ]
    assert around_override == [
        ("20251014T180000", "2025-10-14T18:00:00+02:00", "Weekly Dinner"),
        ("20251021T180000", "2025-10-20T18:00:00+02:00", "Weekly Dinner (Moved)"),
        ("20251028T180000", "2025-10-28T18:00:00+01:00", "Weekly Dinner"),
    ]

    after_until = list(
        tl.overlapping(
            datetime.datetime(2026, 9, 1, 0, 0, tzinfo=ams),
            datetime.datetime(2026, 10, 1, 0, 0, tzinfo=ams),
        )
    )
    assert after_until == []


def test_stray_rrule_on_all_day_override_suppresses_master() -> None:
    """All-day single-instance override with stray RRULE suppresses master and emits once."""
    cal = _ics_cal(
        "stray-rrule-date",
        "SUMMARY:Holiday\n"
        "DTSTART;VALUE=DATE:20261001\n"
        "DTEND;VALUE=DATE:20261002\n"
        "RRULE:FREQ=DAILY;COUNT=3",
        "SUMMARY:Moved Holiday\n"
        "RECURRENCE-ID;VALUE=DATE:20261002\n"
        "DTSTART;VALUE=DATE:20261004\n"
        "DTEND;VALUE=DATE:20261005\n"
        "RRULE:FREQ=DAILY;COUNT=5",
    )
    events = [
        (ev.recurrence_id, ev.dtstart, ev.summary)
        for ev in cal.timeline_tz(datetime.UTC)
    ]
    assert events == [
        ("20261001", datetime.date(2026, 10, 1), "Holiday"),
        ("20261003", datetime.date(2026, 10, 3), "Holiday"),
        ("20261002", datetime.date(2026, 10, 4), "Moved Holiday"),
    ]


def test_stray_rrule_override_alongside_this_and_future() -> None:
    """A stray-RRULE single-instance override coexists with a RANGE=THISANDFUTURE override."""
    cal = _ics_cal(
        "stray-rrule-taf",
        "SUMMARY:Master\n"
        "DTSTART:20261001T090000Z\n"
        "DTEND:20261001T100000Z\n"
        "RRULE:FREQ=DAILY;COUNT=4",
        "SUMMARY:Future\n"
        "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\n"
        "DTEND:20261003T120000Z",
        "SUMMARY:Moved Day 2\n"
        "RECURRENCE-ID:20261002T090000Z\n"
        "DTSTART:20261002T150000Z\n"
        "DTEND:20261002T160000Z\n"
        "RRULE:FREQ=DAILY;COUNT=5",
    )
    events = [
        (ev.recurrence_id, ev.start.isoformat(), ev.summary)
        for ev in cal.timeline_tz(datetime.UTC)
    ]
    assert events == [
        ("20261001T090000Z", "2026-10-01T09:00:00+00:00", "Master"),
        ("20261002T090000Z", "2026-10-02T15:00:00+00:00", "Moved Day 2"),
        ("20261003T090000Z", "2026-10-03T11:00:00+00:00", "Future"),
        ("20261004T090000Z", "2026-10-04T11:00:00+00:00", "Future"),
    ]


def test_legacy_shared_uid_split_segment_still_expands_after_truncated_master() -> None:
    """When master is truncated strictly before RECURRENCE-ID, the split segment still expands."""
    cal = _ics_cal(
        "legacy-split-ok",
        "SUMMARY:Prior\n"
        "DTSTART:20261001T090000Z\n"
        "DTEND:20261001T100000Z\n"
        "RRULE:FREQ=DAILY;UNTIL=20261002T090000Z",
        "SUMMARY:Future Split\n"
        "RECURRENCE-ID:20261003T090000Z\n"
        "DTSTART:20261003T110000Z\n"
        "DTEND:20261003T120000Z\n"
        "RRULE:FREQ=DAILY;COUNT=2",
    )
    events = [
        (ev.recurrence_id, ev.start.isoformat(), ev.summary)
        for ev in cal.timeline_tz(datetime.UTC)
    ]
    assert events == [
        ("20261001T090000Z", "2026-10-01T09:00:00+00:00", "Prior"),
        ("20261002T090000Z", "2026-10-02T09:00:00+00:00", "Prior"),
        ("20261003T110000Z", "2026-10-03T11:00:00+00:00", "Future Split"),
        ("20261004T110000Z", "2026-10-04T11:00:00+00:00", "Future Split"),
    ]


@pytest.mark.parametrize(
    ("tz", "series_fmt", "other_fmt"),
    [
        (datetime.UTC, ";VALUE=DATE:2026100{d}", ";VALUE=DATE:2026100{d}"),
        (datetime.UTC, ":2026100{d}T090000", ":2026100{d}T090000"),
        (
            zoneinfo.ZoneInfo("America/New_York"),
            ";TZID=America/New_York:2026100{d}T090000",
            ":2026100{d}T130000Z",
        ),
    ],
    ids=["date", "floating", "zoned"],
)
def test_this_and_future_recurring_segment_ignores_earlier_and_same_bounds(
    tz: datetime.tzinfo,
    series_fmt: str,
    other_fmt: str,
) -> None:
    """A recurring THISANDFUTURE segment skips earlier and equal-bound overrides across kinds."""
    cal = _ics_cal(
        "taf-seg-bounds",
        f"SUMMARY:Master\nDTSTART{series_fmt.format(d=1)}\nRRULE:FREQ=DAILY;COUNT=6",
        f"SUMMARY:Earlier\nSEQUENCE:1\nRECURRENCE-ID;RANGE=THISANDFUTURE{series_fmt.format(d=2)}\n"
        f"DTSTART{series_fmt.format(d=2)}",
        f"SUMMARY:Same Bound\nSEQUENCE:1\nRECURRENCE-ID;RANGE=THISANDFUTURE{other_fmt.format(d=3)}\n"
        f"DTSTART{other_fmt.format(d=3)}",
        f"SUMMARY:Segment\nSEQUENCE:2\nRECURRENCE-ID;RANGE=THISANDFUTURE{series_fmt.format(d=3)}\n"
        f"DTSTART{series_fmt.format(d=3)}\nRRULE:FREQ=DAILY;COUNT=4",
        f"SUMMARY:Later\nSEQUENCE:3\nRECURRENCE-ID;RANGE=THISANDFUTURE{other_fmt.format(d=5)}\n"
        f"DTSTART{other_fmt.format(d=5)}",
    )
    assert [(ev.start.day, ev.summary) for ev in cal.timeline_tz(tz)] == [
        (1, "Master"),
        (2, "Earlier"),
        (3, "Segment"),
        (4, "Segment"),
        (5, "Later"),
        (6, "Later"),
    ]


def test_unknown_rscale_hides_overrides() -> None:
    """Overrides of a series that can't be expanded stay stored but leave the timeline."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                uid="series",
                summary="Yearly",
                dtstart=datetime.date(2024, 3, 24),
                rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
            ),
            Event(
                uid="series",
                summary="Moved",
                dtstart=datetime.date(2025, 3, 15),
                recurrence_id="20250314",
            ),
        ]
    )
    assert [event.dtstart for event in calendar.timeline] == [
        datetime.date(2024, 3, 24)
    ]
    assert len(calendar.events) == 2


def test_hebrew_rscale_applies_overrides() -> None:
    """Overrides of a series a calendar system can expand replace their instance."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                uid="series",
                summary="Purim",
                dtstart=datetime.date(2024, 3, 24),
                rrule=Recur.from_rrule("RSCALE=HEBREW;FREQ=YEARLY;COUNT=2"),
            ),
            Event(
                uid="series",
                summary="Moved",
                dtstart=datetime.date(2025, 3, 15),
                recurrence_id="20250314",
            ),
        ]
    )
    assert [(event.dtstart, event.summary) for event in calendar.timeline] == [
        (datetime.date(2024, 3, 24), "Purim"),
        (datetime.date(2025, 3, 15), "Moved"),
    ]


@pytest.mark.parametrize(
    "method_line",
    ["", "METHOD:REQUEST\r\n"],
    ids=["no-method", "method-request"],
)
def test_undated_event_omitted_from_timeline(method_line: str) -> None:
    """An Event without DTSTART stays in cal.events and is omitted from timeline queries (#1057)."""
    cal = IcsCalendarStream.calendar_from_ics(
        f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//T//T//EN\r\n{method_line}"
        "BEGIN:VEVENT\r\nUID:no-dtstart\r\nDTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:No start\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    assert len(cal.events) == 1
    assert cal.events[0].dtstart is None

    tl = cal.timeline_tz(datetime.UTC)
    start = datetime.datetime(2026, 1, 1, 0, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2026, 1, 2, 0, 0, tzinfo=datetime.UTC)
    assert list(tl) == []
    assert list(generic_timeline(cal.events, datetime.UTC)) == []
    assert list(tl.overlapping(start, end)) == []
    assert list(tl.included(start, end)) == []
    assert list(tl.at_instant(start)) == []
    assert list(tl.on_date(datetime.date(2026, 1, 1))) == []
    assert list(tl.start_after(start)) == []
    assert list(tl.active_after(start)) == []
    assert list(materialize_timeline(tl, start, stop=end)) == []


def test_undated_event_skipped_while_dated_events_preserved() -> None:
    """Undated events do not prevent dated events from appearing in order on the timeline."""
    cal = Calendar(
        events=[
            Event(uid="undated", summary="No start"),
            Event(
                uid="second",
                summary="Second",
                dtstart=datetime.datetime(2026, 10, 2, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2026, 10, 2, 10, 0, tzinfo=datetime.UTC),
            ),
            Event(
                uid="first",
                summary="First",
                dtstart=datetime.datetime(2026, 10, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2026, 10, 1, 10, 0, tzinfo=datetime.UTC),
            ),
        ]
    )
    assert len(cal.events) == 3
    assert [ev.summary for ev in cal.timeline_tz(datetime.UTC)] == ["First", "Second"]


def test_undated_single_instance_override_preserves_master() -> None:
    """An undated RECURRENCE-ID override is omitted without deleting the master occurrence."""
    cal = _ics_cal(
        "undated-ov",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\n"
        "RRULE:FREQ=DAILY;COUNT=3",
        "SUMMARY:Undated Override\nRECURRENCE-ID:20261002T090000Z",
    )
    assert len(cal.events) == 2
    assert [
        (ev.start.isoformat(), ev.summary) for ev in cal.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T09:00:00+00:00", "Master"),
        ("2026-10-03T09:00:00+00:00", "Master"),
    ]


def test_undated_this_and_future_override_preserves_master_and_dated_override() -> None:
    """An undated THISANDFUTURE override neither crashes nor supersedes a dated one."""
    cal = _ics_cal(
        "undated-taf",
        "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\n"
        "RRULE:FREQ=DAILY;COUNT=3",
        "SUMMARY:Dated Future\nSEQUENCE:1\n"
        "RECURRENCE-ID;RANGE=THISANDFUTURE:20261002T090000Z\n"
        "DTSTART:20261002T110000Z\nDTEND:20261002T120000Z",
        "SUMMARY:Undated Future\nSEQUENCE:2\n"
        "RECURRENCE-ID;RANGE=THISANDFUTURE:20261002T090000Z",
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in cal.timeline_tz(datetime.UTC)
    ] == [
        ("2026-10-01T09:00:00+00:00", "Master"),
        ("2026-10-02T11:00:00+00:00", "Dated Future"),
        ("2026-10-03T11:00:00+00:00", "Dated Future"),
    ]


def test_orphan_undated_this_and_future_omitted() -> None:
    """A standalone RANGE=THISANDFUTURE Event without DTSTART yields an empty timeline."""
    cal = _ics_cal(
        "undated-taf-orphan",
        "SUMMARY:Orphan Undated Future\n"
        "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z",
    )
    assert len(cal.events) == 1
    assert list(cal.timeline_tz(datetime.UTC)) == []


@pytest.mark.parametrize(
    "vevents",
    [
        ("RRULE:FREQ=DAILY;COUNT=2",),
        ("RDATE:20261002T090000Z",),
        (
            "SUMMARY:Master\nDTSTART:20261001T090000Z\nDTEND:20261001T100000Z\n"
            "RRULE:FREQ=DAILY;COUNT=3",
            "SUMMARY:Stray Undated\nRECURRENCE-ID:20261002T090000Z\n"
            "RRULE:FREQ=DAILY;COUNT=2",
        ),
    ],
    ids=["rrule-only", "rdate-only", "stray-rrule-override"],
)
def test_undated_recurring_event_raises_calendar_parse_error(
    vevents: tuple[str, ...],
) -> None:
    """Recurring Events without DTSTART still fail with CalendarParseError."""
    cal = _ics_cal("undated-recurring", *vevents)
    with pytest.raises(
        CalendarParseError, match="Event must have a start date to be recurring"
    ):
        list(cal.timeline_tz(datetime.UTC))


def test_items_by_uid_missing_uid_raises() -> None:
    """items_by_uid raises a component-generic ValueError when UID is None."""
    event = Event.model_construct(uid=None)
    with pytest.raises(ValueError, match="Component must have a UID"):
        items_by_uid([event])


@pytest.mark.parametrize(
    ("uid", "dtstart", "dtend", "expected_dur", "expected_day2_end"),
    [
        pytest.param(
            "flt-spring",
            "20260308T010000",
            "20260308T043000",
            datetime.timedelta(hours=2, minutes=30),
            datetime.datetime(2026, 3, 9, 3, 30),
            id="starts-on-spring-forward",
        ),
        pytest.param(
            "flt-before-spring",
            "20260307T010000",
            "20260307T043000",
            datetime.timedelta(hours=3, minutes=30),
            datetime.datetime(2026, 3, 8, 5, 30),
            id="day-before-spring-forward",
        ),
        pytest.param(
            "flt-fall",
            "20261101T000000",
            "20261101T030000",
            datetime.timedelta(hours=4),
            datetime.datetime(2026, 11, 2, 4, 0),
            id="starts-on-fall-back",
        ),
    ],
)
def test_floating_recurring_dtend_uses_viewer_tzinfo_across_dst(
    uid: str,
    dtstart: str,
    dtend: str,
    expected_dur: datetime.timedelta,
    expected_day2_end: datetime.datetime,
) -> None:
    """Floating recurring DTEND keeps exact elapsed duration in viewer's tzinfo across DST."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    cal = _ics_cal(
        uid,
        f"SUMMARY:{uid}\nDTSTART:{dtstart}\nDTEND:{dtend}\nRRULE:FREQ=DAILY;COUNT=2",
    )
    occs = list(cal.timeline_tz(ny))
    assert [ev.timespan_of(ny).duration for ev in occs] == [expected_dur, expected_dur]
    assert occs[1].dtend == expected_day2_end


def test_recurring_nominal_p1d_across_spring_forward() -> None:
    """Recurring TZID DURATION:P1D spans 23h on spring-forward day."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    cal_spring = _ics_cal(
        "rec-p1d-spring",
        "SUMMARY:Nominal\nDTSTART;TZID=America/New_York:20260307T000000\n"
        "DURATION:P1D\nRRULE:FREQ=DAILY;COUNT=3",
    )
    assert [ev.timespan_of(ny).duration for ev in cal_spring.timeline_tz(ny)] == [
        datetime.timedelta(hours=24),
        datetime.timedelta(hours=23),
        datetime.timedelta(hours=24),
    ]


def test_recurring_nominal_p1d_fall_back_and_active_after() -> None:
    """Recurring TZID DURATION:P1D spans 25h on fall-back and active_after does not skip it."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    cal_fall = _ics_cal(
        "rec-p1d-fall",
        "SUMMARY:Nominal Fall\nDTSTART;TZID=America/New_York:20261031T000000\n"
        "DURATION:P1D\nRRULE:FREQ=DAILY;COUNT=3",
    )
    occs_fall = list(cal_fall.timeline_tz(ny))
    assert [ev.timespan_of(ny).duration for ev in occs_fall] == [
        datetime.timedelta(hours=24),
        datetime.timedelta(hours=25),
        datetime.timedelta(hours=24),
    ]
    # Query during the 25th hour of the fall-back day (23:30 EST): must not skip Nov 1.
    active = list(
        cal_fall.timeline_tz(ny).active_after(
            datetime.datetime(2026, 11, 1, 23, 30, tzinfo=ny)
        )
    )
    assert active[0].dtstart == datetime.datetime(2026, 11, 1, 0, 0, tzinfo=ny)


def test_floating_period_rdate_exact_duration_across_fallback() -> None:
    """Floating RDATE;VALUE=PERIOD with /PT2H computes exact 2h in viewer's tzinfo."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    cal = _ics_cal(
        "flt-period",
        "SUMMARY:Period\nDTSTART:20261101T003000\n"
        "RDATE;VALUE=PERIOD:20261101T003000/PT2H",
    )
    occs = list(cal.timeline_tz(ny))
    assert len(occs) == 1
    span = occs[0].timespan_of(ny)
    assert span.duration == datetime.timedelta(hours=2)
    assert span.end.isoformat() == "2026-11-01T01:30:00-05:00"
    assert span.end.fold == 1


@pytest.mark.parametrize(
    ("period", "expected_end"),
    [
        pytest.param(
            Period(
                start=datetime.datetime(2026, 6, 17, 9, 0, tzinfo=datetime.UTC),
                duration=datetime.timedelta(hours=2),
            ),
            datetime.datetime(2026, 6, 17, 15, 0, tzinfo=datetime.UTC),
            id="duration-period",
        ),
        pytest.param(
            Period(
                start=datetime.datetime(2026, 6, 17, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2026, 6, 17, 11, 0, tzinfo=datetime.UTC),
            ),
            datetime.datetime(2026, 6, 17, 15, 0, tzinfo=datetime.UTC),
            id="explicit-end-period",
        ),
    ],
)
def test_recur_adapter_shift_dt_preserves_period_span(
    period: Period, expected_end: datetime.datetime
) -> None:
    """Shifting a Period RDATE forward preserves its span instead of inverting dtend."""
    event = Event(
        uid="shift-period",
        dtstart=datetime.datetime(2026, 6, 15, 9, 0, tzinfo=datetime.UTC),
        duration=datetime.timedelta(hours=1),
        rdate=[period],
    )
    adapter = RecurAdapter(
        event,
        tzinfo=datetime.UTC,
        shift_dt=lambda dt: dt + datetime.timedelta(hours=4),
    )
    item = adapter.get(period.start).item
    assert item.dtstart == datetime.datetime(2026, 6, 17, 13, 0, tzinfo=datetime.UTC)
    assert item.dtend == expected_end


def test_recur_adapter_shift_dt_preserves_nominal_period_duration_across_dst() -> None:
    """Shifting a nominal P1D Period RDATE onto spring-forward preserves wall-clock end."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    period_start = datetime.datetime(2026, 3, 7, 9, 0, tzinfo=ny)
    period = Period(start=period_start, duration=Duration(nominal_days=1))
    event = Event(
        uid="shift-period-dst",
        dtstart=datetime.datetime(2026, 3, 6, 9, 0, tzinfo=ny),
        duration=datetime.timedelta(hours=1),
        rdate=[period],
    )
    adapter = RecurAdapter(
        event,
        tzinfo=ny,
        shift_dt=lambda dt: (
            datetime.datetime(2026, 3, 8, 1, 0, tzinfo=ny)
            if isinstance(dt, datetime.datetime)
            else dt
        ),
    )
    item = adapter.get(period_start).item
    assert item.dtstart == datetime.datetime(2026, 3, 8, 1, 0, tzinfo=ny)
    assert item.dtend == datetime.datetime(2026, 3, 9, 1, 0, tzinfo=ny)
