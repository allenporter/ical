"""Tests for Event component."""

from __future__ import annotations

from typing import Any
from datetime import date, datetime, timedelta, timezone, UTC
from unittest.mock import patch
import zoneinfo

import pytest
from freezegun import freeze_time
from pydantic import ValidationError

from ical.alarm import Alarm, Related
from ical.calendar import Calendar
from ical.calendar_stream import CalendarStream, IcsCalendarStream
from ical.compat import enable_compat_mode
from ical.event import Event, EventStatus
from ical.exceptions import CalendarParseError
from ical.parse_context import CompatOptions, with_compat_options
from ical.types.recur import Recur
from ical.types import Period, Uri
from ical.util import elapsed_duration
from pathlib import Path

SUMMARY = "test summary"
LOS_ANGELES = zoneinfo.ZoneInfo("America/Los_Angeles")


@pytest.mark.parametrize(
    "begin,end,duration",
    [
        (
            datetime.fromisoformat("2022-09-16 12:00"),
            datetime.fromisoformat("2022-09-16 12:30"),
            timedelta(minutes=30),
        ),
        (
            date.fromisoformat("2022-09-16"),
            date.fromisoformat("2022-09-17"),
            timedelta(hours=24),
        ),
        (
            datetime.fromisoformat("2022-09-16 06:00"),
            datetime.fromisoformat("2022-09-17 08:30"),
            timedelta(days=1, hours=2, minutes=30),
        ),
    ],
)
def test_start_end_duration(
    begin: datetime, end: datetime, duration: timedelta
) -> None:
    """Test event duration calculation."""
    event = Event(summary=SUMMARY, start=begin, end=end)
    assert event.computed_duration == duration
    assert not event.duration


@pytest.mark.parametrize(
    "event1_start,event1_end,event2_start,event2_end",
    [
        (date(2022, 9, 6), date(2022, 9, 7), date(2022, 9, 8), date(2022, 9, 10)),
        (
            datetime(2022, 9, 6, 6, 0, 0),
            datetime(2022, 9, 6, 7, 0, 0),
            datetime(2022, 9, 6, 8, 0, 0),
            datetime(2022, 9, 6, 8, 30, 0),
        ),
        (
            datetime(2022, 9, 6, 6, 0, 0, tzinfo=UTC),
            datetime(2022, 9, 6, 7, 0, 0, tzinfo=UTC),
            datetime(2022, 9, 6, 8, 0, 0, tzinfo=UTC),
            datetime(2022, 9, 6, 8, 30, 0, tzinfo=UTC),
        ),
        (
            datetime(2022, 9, 6, 6, 0, 0, tzinfo=LOS_ANGELES),
            datetime(2022, 9, 6, 7, 0, 0, tzinfo=LOS_ANGELES),
            datetime(2022, 9, 7, 8, 0, 0, tzinfo=UTC),
            datetime(2022, 9, 7, 8, 30, 0, tzinfo=UTC),
        ),
        (
            datetime(2022, 9, 6, 6, 0, 0, tzinfo=LOS_ANGELES),
            datetime(2022, 9, 6, 7, 0, 0, tzinfo=LOS_ANGELES),
            datetime(2022, 9, 8, 8, 0, 0),
            datetime(2022, 9, 8, 8, 30, 0),
        ),
        (
            datetime(2022, 9, 6, 6, 0, 0, tzinfo=LOS_ANGELES),
            datetime(2022, 9, 6, 7, 0, 0, tzinfo=LOS_ANGELES),
            date(2022, 9, 8),
            date(2022, 9, 9),
        ),
        (
            date(2022, 9, 6),
            date(2022, 9, 7),
            datetime(2022, 9, 6, 8, 0, 1, tzinfo=UTC),
            datetime(2022, 9, 6, 8, 30, 0, tzinfo=UTC),
        ),
    ],
)
def test_comparisons(
    event1_start: datetime | date,
    event1_end: datetime | date,
    event2_start: datetime | date,
    event2_end: datetime | date,
) -> None:
    """Test event comparison methods."""
    event1 = Event(summary=SUMMARY, start=event1_start, end=event1_end)
    event2 = Event(summary=SUMMARY, start=event2_start, end=event2_end)
    assert event1 < event2
    assert event1 <= event2
    assert event2 >= event1
    assert event2 > event1

    assert event1 <= event2
    assert event2 >= event1
    assert event2 > event1


def test_invalid_comparisons() -> None:
    """Test event comparisons that are not valid."""
    event1 = Event(summary=SUMMARY, start=date(2022, 9, 6), end=date(2022, 9, 7))

    with pytest.raises(TypeError):
        assert event1 < "example"

    with pytest.raises(TypeError):
        assert event1 <= "example"

    with pytest.raises(TypeError):
        assert event1 > "example"

    with pytest.raises(TypeError):
        assert event1 >= "example"


def test_within_and_includes() -> None:
    """Test more complex comparison methods."""
    event1 = Event(summary=SUMMARY, start=date(2022, 9, 6), end=date(2022, 9, 10))
    event2 = Event(summary=SUMMARY, start=date(2022, 9, 7), end=date(2022, 9, 8))
    event3 = Event(summary=SUMMARY, start=date(2022, 9, 9), end=date(2022, 9, 11))

    assert not event1.starts_within(event2)
    assert not event1.starts_within(event3)
    assert event2.starts_within(event1)
    assert not event2.starts_within(event3)
    assert event3.starts_within(event1)
    assert not event3.starts_within(event2)

    assert not event1.ends_within(event2)
    assert event1.ends_within(event3)
    assert event2.ends_within(event1)
    assert not event2.ends_within(event3)
    assert not event3.ends_within(event1)
    assert not event3.ends_within(event2)
    assert event2 > event1

    assert event1.includes(event2)
    assert not event1.includes(event3)
    assert not event2.includes(event1)
    assert not event2.includes(event3)
    assert not event3.includes(event1)
    assert not event3.includes(event2)

    assert not event1.is_included_in(event2)
    assert not event1.is_included_in(event3)
    assert event2.is_included_in(event1)
    assert not event2.is_included_in(event3)
    assert not event3.is_included_in(event1)
    assert not event3.is_included_in(event2)


def test_start_end_same_type() -> None:
    """Verify that the start and end value are the same type."""

    with pytest.raises(CalendarParseError):
        Event(
            summary=SUMMARY, start=date(2022, 9, 9), end=datetime(2022, 9, 9, 11, 0, 0)
        )

    with pytest.raises(CalendarParseError):
        Event(
            summary=SUMMARY, start=datetime(2022, 9, 9, 10, 0, 0), end=date(2022, 9, 9)
        )


def test_no_end_time_or_dur() -> None:
    """Verify that events with no end time or duration will use correct defaults."""

    day_event = Event(summary=SUMMARY, dtstart=date(2022, 9, 9))
    assert day_event.end == date(2022, 9, 10)
    assert day_event.duration is None
    assert day_event.computed_duration == timedelta(days=1)

    time_event = Event(summary=SUMMARY, dtstart=datetime(2022, 9, 9, 10, 0, 0))
    assert time_event.end == datetime(2022, 9, 9, 10, 0, 0)
    assert time_event.duration is None
    assert time_event.computed_duration == timedelta()


def test_start_end_local_time() -> None:
    """Verify that the start and end value are the same type."""

    # Valid
    Event(
        summary=SUMMARY,
        start=datetime(2022, 9, 9, 10, 0, 0),
        end=datetime(2022, 9, 9, 11, 0, 0),
    )
    Event(
        summary=SUMMARY,
        start=datetime(2022, 9, 9, 10, 0, 0, tzinfo=UTC),
        end=datetime(2022, 9, 9, 11, 0, 0, tzinfo=UTC),
    )

    with pytest.raises(CalendarParseError):
        Event(
            summary=SUMMARY,
            start=datetime(2022, 9, 9, 10, 0, 0, tzinfo=UTC),
            end=datetime(2022, 9, 9, 11, 0, 0),
        )

    with pytest.raises(CalendarParseError):
        Event(
            summary=SUMMARY,
            start=datetime(2022, 9, 9, 10, 0, 0),
            end=datetime(2022, 9, 9, 11, 0, 0, tzinfo=UTC),
        )


def test_start_and_duration() -> None:
    """Verify event created with a duration instead of explicit end time."""

    event = Event(summary=SUMMARY, start=date(2022, 9, 9), duration=timedelta(days=3))
    assert event.start == date(2022, 9, 9)
    assert event.end == date(2022, 9, 12)

    with pytest.raises(CalendarParseError):
        Event(summary=SUMMARY, start=date(2022, 9, 9), duration=timedelta(days=-3))

    with pytest.raises(CalendarParseError):
        Event(summary=SUMMARY, start=date(2022, 9, 9), duration=timedelta(seconds=60))

    event = Event(
        summary=SUMMARY,
        start=datetime(2022, 9, 9, 10, 0, 0),
        duration=timedelta(seconds=60),
    )
    assert event.start == datetime(2022, 9, 9, 10, 0, 0)
    assert event.end == datetime(2022, 9, 9, 10, 1, 0)
    assert event.duration == timedelta(seconds=60)
    assert event.computed_duration == timedelta(seconds=60)


@pytest.mark.parametrize(
    "range1,range2,expected",
    [
        (
            (date(2022, 8, 1), date(2022, 8, 2)),
            (date(2022, 8, 1), date(2022, 8, 2)),
            True,
        ),
        (
            (date(2022, 8, 1), date(2022, 8, 4)),
            (date(2022, 8, 2), date(2022, 8, 3)),
            True,
        ),
        (
            (date(2022, 8, 1), date(2022, 8, 3)),
            (date(2022, 8, 2), date(2022, 8, 4)),
            True,
        ),
        (
            (date(2022, 8, 2), date(2022, 8, 3)),
            (date(2022, 8, 1), date(2022, 8, 4)),
            True,
        ),
        (
            (date(2022, 8, 3), date(2022, 8, 4)),
            (date(2022, 8, 1), date(2022, 8, 4)),
            True,
        ),
        (
            (date(2022, 8, 2), date(2022, 8, 4)),
            (date(2022, 8, 1), date(2022, 8, 4)),
            True,
        ),
        (
            (date(2022, 8, 1), date(2022, 8, 2)),
            (date(2022, 8, 3), date(2022, 8, 4)),
            False,
        ),
        (
            (date(2022, 8, 3), date(2022, 8, 4)),
            (date(2022, 8, 1), date(2022, 8, 2)),
            False,
        ),
        (
            (date(2022, 8, 1), date(2022, 8, 2)),
            (date(2022, 8, 2), date(2022, 8, 3)),
            False,
        ),
        (
            (date(2022, 8, 2), date(2022, 8, 3)),
            (date(2022, 8, 1), date(2022, 8, 2)),
            False,
        ),
    ],
)
def test_date_intersects(
    range1: tuple[date, date],
    range2: tuple[date, date],
    expected: bool,
) -> None:
    """Test event intersection with date-type start/end values."""
    event1 = Event(summary=SUMMARY, start=range1[0], end=range1[1])
    event2 = Event(summary=SUMMARY, start=range2[0], end=range2[1])
    assert event1.intersects(event2) == expected


@pytest.mark.parametrize(
    "range1,range2,expected",
    [
        # Overlapping datetime events (UTC)
        (
            (
                datetime(2022, 8, 1, 9, 0, tzinfo=UTC),
                datetime(2022, 8, 1, 10, 0, tzinfo=UTC),
            ),
            (
                datetime(2022, 8, 1, 9, 30, tzinfo=UTC),
                datetime(2022, 8, 1, 11, 0, tzinfo=UTC),
            ),
            True,
        ),
        # Non-overlapping datetime events (UTC)
        (
            (
                datetime(2022, 8, 1, 9, 0, tzinfo=UTC),
                datetime(2022, 8, 1, 10, 0, tzinfo=UTC),
            ),
            (
                datetime(2022, 8, 1, 11, 0, tzinfo=UTC),
                datetime(2022, 8, 1, 12, 0, tzinfo=UTC),
            ),
            False,
        ),
        # Exact boundary — adjacent events do NOT intersect (half-open intervals)
        (
            (
                datetime(2022, 8, 1, 9, 0, tzinfo=UTC),
                datetime(2022, 8, 1, 10, 0, tzinfo=UTC),
            ),
            (
                datetime(2022, 8, 1, 10, 0, tzinfo=UTC),
                datetime(2022, 8, 1, 11, 0, tzinfo=UTC),
            ),
            False,
        ),
        # Cross-timezone: same instant, different tzinfo — should intersect
        (
            (
                datetime(2022, 8, 1, 9, 0, tzinfo=UTC),
                datetime(2022, 8, 1, 10, 0, tzinfo=UTC),
            ),
            (
                datetime(2022, 8, 1, 2, 0, tzinfo=timezone(timedelta(hours=-7))),
                datetime(2022, 8, 1, 3, 30, tzinfo=timezone(timedelta(hours=-7))),
            ),
            True,
        ),
    ],
)
def test_datetime_intersects(
    range1: tuple[datetime, datetime],
    range2: tuple[datetime, datetime],
    expected: bool,
) -> None:
    """Test event intersection with datetime-type (aware) start/end values."""
    event1 = Event(summary=SUMMARY, start=range1[0], end=range1[1])
    event2 = Event(summary=SUMMARY, start=range2[0], end=range2[1])
    assert event1.intersects(event2) == expected


@pytest.mark.parametrize(
    "start_str,end_str,start,end",
    [
        (
            "2022-09-16 12:00",
            "2022-09-16 12:30",
            datetime(2022, 9, 16, 12, 0, 0),
            datetime(2022, 9, 16, 12, 30, 0),
        ),
        (
            "2022-09-16",
            "2022-09-17",
            date(2022, 9, 16),
            date(2022, 9, 17),
        ),
        (
            "2022-09-16 06:00",
            "2022-09-17 08:30",
            datetime(2022, 9, 16, 6, 0, 0),
            datetime(2022, 9, 17, 8, 30, 0),
        ),
        (
            "2022-09-16T06:00",
            "2022-09-17T08:30",
            datetime(2022, 9, 16, 6, 0, 0),
            datetime(2022, 9, 17, 8, 30, 0),
        ),
        (
            "2022-09-16T06:00Z",
            "2022-09-17T08:30Z",
            datetime(2022, 9, 16, 6, 0, 0, tzinfo=UTC),
            datetime(2022, 9, 17, 8, 30, 0, tzinfo=UTC),
        ),
        (
            "2022-09-16T06:00+00:00",
            "2022-09-17T08:30+00:00",
            datetime(2022, 9, 16, 6, 0, 0, tzinfo=UTC),
            datetime(2022, 9, 17, 8, 30, 0, tzinfo=UTC),
        ),
        (
            "2022-09-16T06:00-07:00",
            "2022-09-17T08:30-07:00",
            datetime(2022, 9, 16, 6, 0, 0, tzinfo=timezone(offset=timedelta(hours=-7))),
            datetime(
                2022, 9, 17, 8, 30, 0, tzinfo=timezone(offset=timedelta(hours=-7))
            ),
        ),
    ],
)
def test_parse_event_timezones(
    start_str: str, end_str: str, start: datetime | date, end: datetime | date
) -> None:
    """Test parsing date/times from strings."""
    event = Event.model_validate(
        {
            "summary": SUMMARY,
            "start": start_str,
            "end": end_str,
        }
    )
    assert event.start == start
    assert event.end == end


def test_all_day_timezones_default() -> None:
    """Test behavior of all day events interacting with timezones."""
    with patch(
        "ical.util.local_timezone", return_value=zoneinfo.ZoneInfo("America/Regina")
    ):
        event = Event(summary=SUMMARY, start=date(2022, 8, 1), end=date(2022, 8, 2))
        assert event.start_datetime == datetime(2022, 8, 1, 6, 0, 0, tzinfo=UTC)
        assert event.end_datetime == datetime(2022, 8, 2, 6, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "dtstart,dtend",
    [
        (
            datetime(2022, 8, 1, 0, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Regina")),
            datetime(2022, 8, 2, 0, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Regina")),
        ),
        (
            datetime(
                2022, 8, 1, 0, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            datetime(
                2022, 8, 2, 0, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
        ),
    ],
)
def test_all_day_timespan_timezone_explicit(dtstart: datetime, dtend: datetime) -> None:
    """Test behavior of all day events interacting with timezones specified explicitly."""
    event = Event(summary=SUMMARY, start=date(2022, 8, 1), end=date(2022, 8, 2))
    assert dtstart.tzinfo
    timespan = event.timespan_of(dtstart.tzinfo)
    assert timespan.start == dtstart
    assert timespan.end == dtend


def test_validate_assignment_1() -> None:
    """Test date type validations."""
    event = Event(summary=SUMMARY, start=date(2022, 9, 6), end=date(2022, 9, 7))

    # Validation on assignment ensures the start/end types can't be mismatched
    with pytest.raises(ValidationError):
        event.dtstart = datetime(2022, 9, 6, 6, 0, 0)


def test_validate_assignment_2() -> None:
    """Test date type validations."""
    event = Event(summary=SUMMARY, start=date(2022, 9, 6), end=date(2022, 9, 7))

    # Validation on assignment ensures the start/end types can't be mismatched
    with pytest.raises(ValidationError):
        event.dtend = datetime(2022, 9, 10, 6, 0, 0)


def test_validate_assignment_3() -> None:
    """Test date type validations."""
    event = Event(summary=SUMMARY, start=date(2022, 9, 6), end=date(2022, 9, 7))

    # But updates that are valid are OK
    event.dtstart = date(2022, 9, 5)
    event.dtend = date(2022, 9, 10)


@pytest.mark.parametrize(
    ("params"),
    [
        ({}),
        (
            {
                "end": datetime(2022, 9, 6, 6, 0, 0),
            }
        ),
        (
            {
                "duration": timedelta(hours=1),
            }
        ),
    ],
)
def test_validate_rrule_required_fields(params: dict[str, Any]) -> None:
    """Test that an event with an rrule requires a dtstart."""
    event = Event(
        summary="Event 1",
        rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=WE,MO,TU,TH,FR;COUNT=3"),
        **params,
    )
    with pytest.raises(CalendarParseError):
        event.as_rrule()


def test_multiple_request_status() -> None:
    """Test parsing an event with multiple REQUEST-STATUS properties."""
    ics = """BEGIN:VCALENDAR
PRODID:-//example//1.2.3
VERSION:2.0
BEGIN:VEVENT
UID:event-id
DTSTAMP:20220916T060000
DTSTART:20220916T060000
REQUEST-STATUS:2.0;Success
REQUEST-STATUS:3.1;Invalid property value;DTSTART:96-Apr-01
END:VEVENT
END:VCALENDAR"""

    calendar = CalendarStream.from_ics(ics)
    assert len(calendar.calendars) == 1
    assert len(calendar.calendars[0].events) == 1
    event = calendar.calendars[0].events[0]
    assert len(event.request_status) == 2
    assert event.request_status[0].statcode == "2.0"
    assert event.request_status[0].statdesc == "Success"
    assert event.request_status[1].statcode == "3.1"
    assert event.request_status[1].statdesc == "Invalid property value"
    assert event.request_status[1].exdata == "DTSTART:96-Apr-01"

    # Verify serialization
    out_ics = calendar.ics()
    assert "REQUEST-STATUS:2.0;Success" in out_ics
    assert "REQUEST-STATUS:3.1;Invalid property value;DTSTART:96-Apr-01" in out_ics


def test_escaped_delimiters_roundtrip() -> None:
    """Test parsing and round-trip serialization of escaped delimiters in CATEGORIES, RESOURCES, and REQUEST-STATUS."""
    ics = r"""BEGIN:VCALENDAR
PRODID:-//example//1.2.3
VERSION:2.0
BEGIN:VEVENT
UID:event-id
DTSTAMP:20220916T060000
DTSTART:20220916T060000
CATEGORIES:Meeting\, Urgent,Project\\,Subproject
RESOURCES:Room A\, Bldg 1,Projector
REQUEST-STATUS:2.0;Success\, fallback\; ok;KEY=VAL\;OTHER=1
END:VEVENT
END:VCALENDAR"""

    calendar = CalendarStream.from_ics(ics)
    event = calendar.calendars[0].events[0]
    assert event.categories == ["Meeting, Urgent", "Project\\", "Subproject"]
    assert event.resources == ["Room A, Bldg 1", "Projector"]
    assert len(event.request_status) == 1
    assert event.request_status[0].statcode == "2.0"
    assert event.request_status[0].statdesc == "Success, fallback; ok"
    assert event.request_status[0].exdata == "KEY=VAL;OTHER=1"

    roundtripped = CalendarStream.from_ics(calendar.ics())
    rt_event = roundtripped.calendars[0].events[0]
    assert rt_event.categories == event.categories
    assert rt_event.resources == event.resources
    assert rt_event.request_status == event.request_status


def test_event_recurrence_expansion_period() -> None:
    """Test that event recurrence expansion uses the period's duration."""
    event = Event(
        summary="Test Event",
        dtstart=datetime(2022, 8, 7, 9, 0, 0),
        dtend=datetime(2022, 8, 7, 10, 0, 0),  # 1 hour default duration
        rdate=[
            # This instance should override duration to 2 hours
            Period(
                start=datetime(2022, 8, 8, 10, 0, 0),
                end=datetime(2022, 8, 8, 12, 0, 0),
            ),
            # This instance should override duration to 3 hours
            Period(
                start=datetime(2022, 8, 9, 10, 0, 0),
                duration=timedelta(hours=3),
            ),
            # Also support standard datetime RDATE (should use default 1 hour duration)
            datetime(2022, 8, 10, 10, 0, 0),
        ],
    )

    # Expand recurrence using timeline (dtstart is the first instance)
    calendar = Calendar(vevent=[event])
    timeline = calendar.timeline
    events = list(timeline)

    assert len(events) == 4

    # 1. The dtstart instance (uses default 1 hour)
    assert events[0].dtstart == datetime(2022, 8, 7, 9, 0, 0)
    assert events[0].dtend == datetime(2022, 8, 7, 10, 0, 0)

    # 2. Period instance with explicit end (2 hours)
    assert events[1].dtstart == datetime(2022, 8, 8, 10, 0, 0)
    assert events[1].dtend == datetime(2022, 8, 8, 12, 0, 0)

    # 3. Period instance with duration (3 hours)
    assert events[2].dtstart == datetime(2022, 8, 9, 10, 0, 0)
    assert events[2].dtend == datetime(2022, 8, 9, 13, 0, 0)

    # 4. Standard datetime instance (uses default 1 hour)
    assert events[3].dtstart == datetime(2022, 8, 10, 10, 0, 0)
    assert events[3].dtend == datetime(2022, 8, 10, 11, 0, 0)


def test_rdate_without_rrule_includes_dtstart() -> None:
    """Test that an RDATE only event keeps its DTSTART occurrence (#691)."""
    calendar = IcsCalendarStream.calendar_from_ics(
        "\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//repro//EN",
                "BEGIN:VEVENT",
                "UID:dish-1",
                "DTSTAMP:20260901T000000Z",
                "DTSTART;VALUE=DATE:20260922",
                "RDATE;VALUE=DATE:20261027,20261201",
                "SUMMARY:Meatloaf",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        )
    )
    assert [event.start for event in calendar.timeline] == [
        date(2026, 9, 22),
        date(2026, 10, 27),
        date(2026, 12, 1),
    ]


def test_event_duration_recurrence_expansion_period() -> None:
    """Test that an RDATE Period overrides a master Event's duration."""
    event = Event(
        summary="Duration Event",
        dtstart=datetime(2022, 8, 7, 9, 0, 0),
        duration=timedelta(hours=1),
        rdate=[
            Period(
                start=datetime(2022, 8, 8, 10, 0, 0),
                end=datetime(2022, 8, 8, 13, 0, 0),
            ),
        ],
    )
    calendar = Calendar(vevent=[event])
    events = list(calendar.timeline)
    assert len(events) == 2

    # The dtstart instance keeps the master's duration
    assert events[0].dtstart == datetime(2022, 8, 7, 9, 0, 0)
    assert events[0].computed_duration == timedelta(hours=1)

    # The Period instance overrides it
    assert events[1].dtstart == datetime(2022, 8, 8, 10, 0, 0)
    assert events[1].dtend == datetime(2022, 8, 8, 13, 0, 0)
    assert events[1].duration is None
    assert events[1].end == datetime(2022, 8, 8, 13, 0, 0)
    assert events[1].computed_duration == timedelta(hours=3)


def test_rfc7986_event_properties() -> None:
    """Test parsing and serialization of event-level RFC 7986 properties."""
    ics_path = (
        Path(__file__).parent / "parsing/testdata/valid/params_rfc7986_component.ics"
    )

    calendar = IcsCalendarStream.calendar_from_ics(ics_path.read_text())

    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.color == "blue"

    assert len(event.image) == 2
    assert event.image[0].uri == Uri("http://example.com/event.jpg")
    assert event.image[0].display == "THUMBNAIL"
    assert event.image[0].format_type == "image/jpeg"
    assert event.image[1].uri == Uri("http://example.com/custom.jpg")
    assert event.image[1].display == "x-custom-display"

    assert len(event.conference) == 2
    assert event.conference[0].uri == Uri("https://zoom.us/j/123456")
    assert event.conference[0].feature == ["AUDIO", "VIDEO"]
    assert event.conference[0].label == "Zoom Meeting"
    assert event.conference[1].uri == Uri("https://custom-conf.com")
    assert event.conference[1].feature == ["x-custom-feature"]

    # Verify serialization
    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "COLOR:blue" in output_ics
    assert (
        "IMAGE;FMTTYPE=image/jpeg;DISPLAY=THUMBNAIL;VALUE=URI:http://example.com/eve\n nt.jpg"
        in output_ics
    )
    assert (
        "IMAGE;DISPLAY=x-custom-display;VALUE=URI:http://example.com/custom.jpg"
        in output_ics
    )
    assert (
        "CONFERENCE;VALUE=URI;FEATURE=AUDIO,VIDEO;LABEL=Zoom Meeting:https://zoom.us\n /j/123456"
        in output_ics
    )
    assert (
        "CONFERENCE;VALUE=URI;FEATURE=x-custom-feature:https://custom-conf.com"
        in output_ics
    )


def test_event_rdate_freezegun() -> None:
    """Test parsing/validation of Event rdate with freezegun active."""
    with freeze_time("2026-07-19T12:00:00Z"):
        now = datetime.now(UTC)
        # now is a FakeDatetime object
        event = Event(
            summary="Freezegun Event",
            start=now,
            end=now + timedelta(hours=1),
            rdate=[now],
        )
        assert len(event.rdate) == 1
        assert event.rdate[0] == now


def test_event_zero_duration() -> None:
    """Test Event with duration=timedelta(0) and conflict with dtend."""
    with pytest.raises(
        CalendarParseError,
        match=r"Only one of dtend or duration may be set\.",
    ):
        Event(
            dtstart=date(2025, 5, 1),
            dtend=date(2025, 5, 2),
            duration=timedelta(0),
        )

    event = Event(dtstart=date(2025, 5, 1), duration=timedelta(0))
    assert event.end == date(2025, 5, 1)
    assert event.computed_duration == timedelta(0)


@pytest.mark.parametrize(
    ("raw_status", "expected"),
    [
        ("CONFIRMED", EventStatus.CONFIRMED),
        ("Confirmed", EventStatus.CONFIRMED),
        ("confirmed", EventStatus.CONFIRMED),
        ("Tentative", EventStatus.TENTATIVE),
        ("cancelled", EventStatus.CANCELLED),
    ],
)
def test_event_status_case_insensitive(raw_status: str, expected: EventStatus) -> None:
    """Test that Event STATUS values are parsed case-insensitively per RFC 5545."""
    ics = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//ddaysoftware.com//NONSGML DDay.iCal 1.0//EN
BEGIN:VEVENT
UID:repro-1@example.invalid
DTSTAMP:20261015T080000Z
DTSTART:20261020T090000Z
DTEND:20261020T100000Z
SUMMARY:Test event
STATUS:{raw_status}
END:VEVENT
END:VCALENDAR"""
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert len(calendar.events) == 1
    assert calendar.events[0].status == expected
    assert f"STATUS:{expected.value}" in IcsCalendarStream.calendar_to_ics(calendar)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        pytest.param(
            datetime(2026, 3, 8, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York")),
            datetime(2026, 3, 8, 3, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York")),
            timedelta(hours=1),
            id="spring-forward-1h",
        ),
        pytest.param(
            datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=0
            ),
            datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=1
            ),
            timedelta(hours=1),
            id="fall-back-1h",
        ),
    ],
)
def test_event_computed_duration_across_dst(
    start: datetime,
    end: datetime,
    expected: timedelta,
) -> None:
    """Event.computed_duration computes elapsed UTC duration across DST transitions."""
    event = Event(summary="DST", dtstart=start, dtend=end)
    assert event.computed_duration == expected


@pytest.mark.parametrize(
    ("start", "duration", "expected_iso", "expected_fold"),
    [
        pytest.param(
            datetime(2026, 3, 8, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York")),
            timedelta(hours=1),
            "2026-03-08T03:30:00-04:00",
            0,
            id="spring-forward-1h",
        ),
        pytest.param(
            datetime(
                2026, 11, 1, 0, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=0
            ),
            timedelta(hours=2),
            "2026-11-01T01:30:00-05:00",
            1,
            id="fall-back-2h-into-fold1",
        ),
    ],
)
def test_event_end_from_duration_across_dst(
    start: datetime,
    duration: timedelta,
    expected_iso: str,
    expected_fold: int,
) -> None:
    """Event.end adds elapsed UTC duration across DST transitions."""
    event = Event(summary="DST", dtstart=start, duration=duration)
    assert isinstance(event.end, datetime)
    assert event.end.isoformat() == expected_iso
    assert event.end.fold == expected_fold


_ALARM_START = datetime(2025, 7, 15, 14, 0, tzinfo=UTC)
_ALARM_END = datetime(2025, 7, 15, 15, 0, tzinfo=UTC)

_ALARM_ICS = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20250715T100000Z
UID:1
DTSTART:20250715T140000Z
DTEND:20250715T150000Z
RRULE:FREQ=DAILY;COUNT=3
SUMMARY:Dentist
BEGIN:VALARM
TRIGGER;RELATED=END:-PT5M
ACTION:DISPLAY
DESCRIPTION:leaving
END:VALARM
END:VEVENT
END:VCALENDAR
"""


def _display_alarm(**kwargs: Any) -> Alarm:
    """Build the smallest valid DISPLAY alarm."""
    return Alarm(action="DISPLAY", description="x", **kwargs)


def test_alarm_trigger_times_sorts_across_alarms() -> None:
    """The convenience API sorts across alarms, not just within one."""
    event = Event(
        summary=SUMMARY,
        start=_ALARM_START,
        end=_ALARM_END,
        alarm=[
            _display_alarm(trigger=timedelta(minutes=-15)),
            _display_alarm(trigger=timedelta(hours=-2)),
        ],
    )

    triggers = event.alarm_trigger_times()

    assert [trigger.time for trigger in triggers] == [
        datetime(2025, 7, 15, 12, 0, tzinfo=UTC),
        datetime(2025, 7, 15, 13, 45, tzinfo=UTC),
    ]
    assert all(trigger.alarm in event.alarm for trigger in triggers)


def test_alarm_trigger_times_without_alarms() -> None:
    """An event with no alarms resolves to nothing rather than failing."""
    event = Event(summary=SUMMARY, start=_ALARM_START, end=_ALARM_END)

    assert event.alarm_trigger_times() == []


def test_alarm_trigger_times_always_has_an_end_to_resolve_against() -> None:
    """`Event.end` falls back to the start, so RELATED=END cannot fail here."""
    event = Event(
        summary=SUMMARY,
        start=_ALARM_START,
        alarm=[
            _display_alarm(trigger=timedelta(minutes=-5), trigger_related=Related.END)
        ],
    )

    assert event.alarm_trigger_times()[0].time == datetime(
        2025, 7, 15, 13, 55, tzinfo=UTC
    )


def test_alarm_trigger_times_keeps_a_naive_absolute_trigger_comparable() -> None:
    """Mixing a naive absolute trigger with a relative one broke sorting."""
    event = Event(
        summary=SUMMARY,
        start=_ALARM_START,
        end=_ALARM_END,
        alarm=[
            _display_alarm(trigger=datetime(2025, 7, 15, 12, 0)),
            _display_alarm(trigger=timedelta(hours=-2)),
        ],
    )

    triggers = event.alarm_trigger_times()

    assert len(triggers) == 2
    assert all(trigger.time.tzinfo is not None for trigger in triggers)


def test_alarm_trigger_times_for_each_occurrence() -> None:
    """The point of the API: a recurring event alarms on every occurrence."""
    calendar = IcsCalendarStream.calendar_from_ics(_ALARM_ICS)

    times = [
        trigger.time
        for event in calendar.timeline.included(
            datetime(2025, 7, 14, tzinfo=UTC),
            datetime(2025, 7, 20, tzinfo=UTC),
        )
        for trigger in event.alarm_trigger_times()
    ]

    assert times == [
        datetime(2025, 7, 15, 14, 55, tzinfo=UTC),
        datetime(2025, 7, 16, 14, 55, tzinfo=UTC),
        datetime(2025, 7, 17, 14, 55, tzinfo=UTC),
    ]


def test_alarm_trigger_times_with_explicit_tzinfo_for_floating_event() -> None:
    """Event.alarm_trigger_times(tzinfo) anchors floating start and duration-based end."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    event = Event(
        summary=SUMMARY,
        start=datetime(2026, 3, 8, 1, 0),
        duration=timedelta(hours=2),
        alarm=[
            _display_alarm(trigger=timedelta(minutes=-15)),
            _display_alarm(trigger=timedelta(minutes=-15), trigger_related=Related.END),
        ],
    )
    triggers = event.alarm_trigger_times(tzinfo=ny)
    assert [t.time.isoformat() for t in triggers] == [
        "2026-03-08T00:45:00-05:00",
        "2026-03-08T03:45:00-04:00",
    ]


def test_event_dst_fallback_dtend_disambiguated_to_fold1() -> None:
    """ICS DTSTART/DTEND straddling DST fall-back disambiguates DTEND to fold=1 (#769)."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:across-fold@example.com\r\n"
        "SUMMARY:30m Across Fall-Back\r\n"
        "DTSTART;TZID=America/Los_Angeles:20231105T014500\r\n"
        "DTEND;TZID=America/Los_Angeles:20231105T011500\r\n"
        "DTSTAMP:20231101T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    event = cal.events[0]
    assert isinstance(event.dtstart, datetime)
    assert isinstance(event.dtend, datetime)
    assert event.dtstart.fold == 0
    assert event.dtend.fold == 1
    assert event.computed_duration == timedelta(minutes=30)
    assert event.dtstart.astimezone(UTC) == datetime(2023, 11, 5, 8, 45, tzinfo=UTC)
    assert event.dtend.astimezone(UTC) == datetime(2023, 11, 5, 9, 15, tzinfo=UTC)


def test_event_floating_rdate_period_promoted_across_dst_fallback() -> None:
    """Floating RDATE;VALUE=PERIOD promoted to aware dtstart.tzinfo disambiguates fold=1."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:floating-rdate@example.com\r\n"
        "SUMMARY:Floating RDATE Period\r\n"
        "DTSTART;TZID=America/Los_Angeles:20231105T014500\r\n"
        "DTEND;TZID=America/Los_Angeles:20231105T011500\r\n"
        "RDATE;VALUE=PERIOD:20231105T014500/20231105T011500\r\n"
        "DTSTAMP:20231101T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    event = cal.events[0]
    period = event.rdate[0]
    assert isinstance(period, Period)
    assert period.end is not None
    assert period.start.fold == 0
    assert period.end.fold == 1
    assert period.end.astimezone(UTC) - period.start.astimezone(UTC) == timedelta(
        minutes=30
    )


def test_event_mixed_floating_utc_rdate_period_rejected() -> None:
    """Mixed floating/UTC RDATE;VALUE=PERIOD is rejected rather than silently re-tagged."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:mixed-rdate-period@example.com\r\n"
        "SUMMARY:Mixed RDATE Period\r\n"
        "DTSTART;TZID=America/New_York:20250501T090000\r\n"
        "DTEND;TZID=America/New_York:20250501T100000\r\n"
        "RDATE;VALUE=PERIOD:20250501T100000/20250501T110000Z\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(
        CalendarParseError,
        match="Period start and end must both be timezone-aware or both be naive",
    ):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param(date(2025, 5, 2), date(2025, 5, 1), id="date"),
        pytest.param(
            datetime(2025, 5, 1, 10, 0),
            datetime(2025, 5, 1, 9, 0),
            id="naive-datetime",
        ),
        pytest.param(
            datetime(2025, 5, 1, 10, 0, tzinfo=UTC),
            datetime(2025, 5, 1, 9, 0, tzinfo=UTC),
            id="aware-utc",
        ),
        pytest.param(
            datetime(2025, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")),
            datetime(2025, 5, 1, 10, 0, tzinfo=UTC),
            id="cross-timezone-inverted",
        ),
    ],
)
def test_event_rejects_dtend_before_dtstart(
    start: date | datetime,
    end: date | datetime,
) -> None:
    """Event rejects dtend earlier than dtstart (#705)."""
    with pytest.raises(CalendarParseError, match="must not be earlier than start time"):
        Event(summary="Inverted", start=start, end=end)


def test_event_ics_inverted_dtend_strict_vs_compat() -> None:
    """ICS VEVENT with DTEND < DTSTART fails in strict mode and drops DTEND in compat mode."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:inverted-dt@example.com\r\n"
        "SUMMARY:Inverted Datetime\r\n"
        "DTSTART:20250501T100000Z\r\n"
        "DTEND:20250501T090000Z\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:inverted-date@example.com\r\n"
        "SUMMARY:Inverted Date\r\n"
        "DTSTART;VALUE=DATE:20250502\r\n"
        "DTEND;VALUE=DATE:20250501\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="must not be earlier than start time"):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics) as compat_ics:
        cal = IcsCalendarStream.calendar_from_ics(compat_ics)
    assert len(cal.events) == 2
    assert cal.events[0].dtend is None
    assert cal.events[0].computed_duration == timedelta(0)
    assert cal.events[1].dtend is None
    assert cal.events[1].computed_duration == timedelta(days=1)


def test_event_validate_assignment_rejects_inverted_dtend() -> None:
    """Assigning dtend earlier than dtstart raises ValidationError."""
    event = Event(
        summary="Meeting",
        start=datetime(2025, 5, 1, 9, 0, tzinfo=UTC),
        end=datetime(2025, 5, 1, 10, 0, tzinfo=UTC),
    )
    with pytest.raises(ValidationError, match="must not be earlier than start time"):
        event.dtend = datetime(2025, 5, 1, 8, 0, tzinfo=UTC)


def test_event_after_validator_repair_does_not_revalidate_recursively() -> None:
    """Repairing dtend inside mode='after' validators must not trigger recursive validation."""
    with (
        with_compat_options(CompatOptions(same_day_dtend=True)),
        patch(
            "ical.event.elapsed_duration",
            wraps=elapsed_duration,
        ) as mock_elapsed,
    ):
        event = Event(dtstart=date(2025, 5, 1), dtend=date(2025, 5, 1))
    assert event.dtend == date(2025, 5, 2)
    assert mock_elapsed.call_count == 1


@pytest.mark.parametrize("raw_dur", ["PT24H", "P1DT0H", "PT0S"])
def test_event_date_dtstart_rejects_time_unit_duration(raw_dur: str) -> None:
    """DATE VEVENT rejects DURATION values carrying a time part per RFC 5545 §3.8.2.5."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:date-time-dur\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260308\r\n"
        f"DURATION:{raw_dur}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="duration in days only"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_event_date_p0d_roundtrips_without_error() -> None:
    """DATE VEVENT with DURATION:P0D serializes as P0D and re-parses cleanly."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:date-p0d\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260308\r\n"
        "DURATION:P0D\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    out = IcsCalendarStream.calendar_to_ics(cal)
    assert "DURATION:P0D" in out
    reparsed = IcsCalendarStream.calendar_from_ics(out)
    assert reparsed.events[0].end == date(2026, 3, 8)


def test_event_floating_duration_timespan_and_end_datetime_across_dst() -> None:
    """Floating Event with PT24H computes exact 24h in timespan_of, timespan, and end_datetime."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:flt-pt24h\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20261101T000000\r\n"
        "DURATION:PT24H\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    event = IcsCalendarStream.calendar_from_ics(ics).events[0]
    assert event.timespan_of(ny).end.isoformat() == "2026-11-01T23:00:00-05:00"
    assert event.timespan_of(ny).duration == timedelta(hours=24)
    with patch("ical.util.local_timezone", return_value=ny):
        assert event.timespan.duration == timedelta(hours=24)
        assert event.end_datetime == datetime(2026, 11, 2, 4, 0, tzinfo=UTC)
