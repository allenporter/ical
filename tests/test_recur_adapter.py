"""Tests for matching edited instances against a recurrence expansion."""

from __future__ import annotations

import datetime
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.recur_adapter import FilteredRecurrenceIterable, _recurrence_id_for
from ical.store import EventStore
from ical.timeline import generic_timeline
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
        for event in calendar.timeline_tz(datetime.timezone.utc)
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
            # The timeline only replaces the instance itself for a range; that
            # is unchanged here, but the instance must still be matched.
            _UTC,
            "RECURRENCE-ID;RANGE=THISANDFUTURE:20261003T090000Z\n"
            "DTSTART:20261003T090000Z\nDTEND:20261003T093000Z",
            "2026-10-03T09:00:00+00:00",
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
        "utc-this-and-future",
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

    todos = list(generic_timeline(calendar.todos, datetime.timezone.utc))

    assert len(todos) == 5
    assert [todo.summary for todo in todos].count("Edited") == 1


def test_store_edit_of_utc_series() -> None:
    """Editing one instance through the store keeps a single copy of it."""
    calendar = Calendar()
    store = EventStore(calendar)
    store.add(
        Event(
            summary="Daily",
            start=datetime.datetime(2026, 10, 1, 9, tzinfo=datetime.timezone.utc),
            end=datetime.datetime(2026, 10, 1, 9, 30, tzinfo=datetime.timezone.utc),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    uid = calendar.events[0].uid
    assert uid

    store.edit(uid, Event(summary="Edited"), recurrence_id="20261003T090000Z")

    events = list(calendar.timeline_tz(datetime.timezone.utc))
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
    events = list(calendar.timeline_tz(datetime.timezone.utc))
    assert len(events) == 10
    by_start = {ev.start: ev.summary for ev in events}
    assert (
        by_start[datetime.datetime(2026, 10, 3, 7, 0, tzinfo=datetime.timezone.utc)]
        == "Berlin 09:00 (07:00Z)"
    )
    assert (
        by_start[datetime.datetime(2026, 10, 3, 13, 0, tzinfo=datetime.timezone.utc)]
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
    tl = calendar.timeline_tz(datetime.timezone.utc)

    start = datetime.datetime(2026, 10, 3, 0, 0, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(2026, 10, 5, 0, 0, tzinfo=datetime.timezone.utc)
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
            datetime.datetime(2026, 10, 2, 12, 0, tzinfo=datetime.timezone.utc)
        )
    ]
    assert after == ["Edited", "Daily", "Daily"]


def test_recurrence_id_for_dst_fallback_fold() -> None:
    """_recurrence_id_for keeps TZID for fold=0 and normalizes fold=1 to UTC."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)

    rid0 = _recurrence_id_for(fold0)
    rid1 = _recurrence_id_for(fold1)
    assert rid0 == "20261101T013000"
    assert rid0.tzinfo == ny
    assert rid1 == "20261101T063000Z"
    assert rid1.tzinfo == datetime.timezone.utc


@pytest.mark.parametrize(("excluded_fold", "kept_fold"), [(0, 1), (1, 0)])
def test_dst_fallback_fold_exclusion(excluded_fold: int, kept_fold: int) -> None:
    """Overriding fold=0 or fold=1 leaves the other occurrence intact."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    excluded = fold0 if excluded_fold == 0 else fold1

    kept = list(
        FilteredRecurrenceIterable([fold0, fold1], [_recurrence_id_for(excluded)])
    )
    assert len(kept) == 1
    assert isinstance(kept[0], datetime.datetime)
    assert kept[0].fold == kept_fold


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
    dt_utc = datetime.datetime(2026, 10, 3, 9, 0, tzinfo=datetime.timezone.utc)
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
    summaries = [ev.summary for ev in calendar.timeline_tz(datetime.timezone.utc)]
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
