"""Tests for timeline related calendar eents."""

from __future__ import annotations

from collections.abc import Generator
import datetime
import logging
import re
import uuid
import zoneinfo
from unittest.mock import patch

import pytest
from freezegun import freeze_time

from ical.alarm import Alarm
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import enable_compat_mode
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.location import Location
from ical.parse_context import retain_raw_properties, with_timezones
from ical.parsing.property import ParsedProperty
from ical.timezone import IcsTimezoneInfo, Observance, Timezone
from ical.todo import Todo
from ical.types.date_time import DateTimeEncoder
from ical.types.extra import ExtraComponent, ExtraProperty, ExtraPropertyParameter
from ical.types.recur import Recur, RecurrenceId
from ical.types import Period, Uri, UtcOffset
from pathlib import Path


@pytest.fixture(name="calendar")
def mock_calendar() -> Calendar:
    """Fixture calendar with all day events to use in tests."""
    cal = Calendar()
    cal.events.extend(
        [
            Event(
                summary="second",
                start=datetime.date(2000, 2, 1),
                end=datetime.date(2000, 2, 2),
            ),
            Event(
                summary="fourth",
                start=datetime.date(2000, 4, 1),
                end=datetime.date(2000, 4, 2),
            ),
            Event(
                summary="third",
                start=datetime.date(2000, 3, 1),
                end=datetime.date(2000, 3, 2),
            ),
            Event(
                summary="first",
                start=datetime.date(2000, 1, 1),
                end=datetime.date(2000, 1, 2),
            ),
        ]
    )
    return cal


@pytest.fixture(name="calendar_times")
def mock_calendar_times() -> Calendar:
    """Fixture calendar with datetime based events to use in tests."""
    cal = Calendar()
    cal.events.extend(
        [
            Event(
                summary="first",
                start=datetime.datetime(2000, 1, 1, 11, 0),
                end=datetime.datetime(2000, 1, 1, 11, 30),
            ),
            Event(
                summary="second",
                start=datetime.datetime(2000, 1, 1, 12, 0),
                end=datetime.datetime(2000, 1, 1, 13, 0),
            ),
            Event(
                summary="third",
                start=datetime.datetime(2000, 1, 2, 12, 0),
                end=datetime.datetime(2000, 1, 2, 13, 0),
            ),
        ]
    )
    return cal


@pytest.fixture(name="calendar_mixed")
def mock_calendar_mixed() -> Calendar:
    """Fixture with a mix of all day and datetime based events."""
    cal = Calendar()
    cal.events.extend(
        [
            Event(
                summary="All Day",
                start=datetime.date(2000, 2, 1),
                end=datetime.date(2000, 2, 2),
            ),
            Event(
                summary="Event @ 7 UTC",
                start=datetime.datetime(2000, 2, 1, 7, 00, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2000, 2, 2, 7, 00, 0, tzinfo=datetime.UTC),
            ),
            Event(
                summary="Event @ 5UTC",
                start=datetime.datetime(2000, 2, 1, 5, 00, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2000, 2, 2, 5, 00, 0, tzinfo=datetime.UTC),
            ),
        ]
    )
    return cal


def test_iteration(calendar: Calendar) -> None:
    """Test chronological iteration of a timeline."""
    assert [e.summary for e in calendar.timeline] == [
        "first",
        "second",
        "third",
        "fourth",
    ]


@pytest.mark.parametrize(
    "when,expected_events",
    [
        (datetime.date(2000, 1, 1), ["first"]),
        (datetime.date(2000, 2, 1), ["second"]),
        (datetime.date(2000, 3, 1), ["third"]),
    ],
)
def test_on_date(
    calendar: Calendar, when: datetime.date, expected_events: list[str]
) -> None:
    """Test returning events on a particular day."""
    assert [e.summary for e in calendar.timeline.on_date(when)] == expected_events


def test_start_after(calendar: Calendar) -> None:
    """Test chronological iteration starting at a specific time."""
    assert [
        e.summary for e in calendar.timeline.start_after(datetime.date(2000, 1, 1))
    ] == ["second", "third", "fourth"]
    assert [
        e.summary
        for e in calendar.timeline.start_after(datetime.datetime(2000, 1, 1, 6, 0, 0))
    ] == ["second", "third", "fourth"]
    assert [
        e.summary
        for e in calendar.timeline.start_after(datetime.datetime(2000, 1, 15, 0, 0, 0))
    ] == ["second", "third", "fourth"]


def test_start_after_times(calendar_times: Calendar) -> None:
    """Test chronological iteration starting at a specific time."""
    assert [
        e.summary
        for e in calendar_times.timeline.start_after(datetime.date(2000, 1, 1))
    ] == ["first", "second", "third"]
    assert [
        e.summary
        for e in calendar_times.timeline.start_after(
            datetime.datetime(2000, 1, 1, 6, 0, 0)
        )
    ] == ["first", "second", "third"]


def test_active_after(calendar: Calendar) -> None:
    """Test chronological iteration starting at a specific time."""
    assert [
        e.summary
        for e in calendar.timeline.start_after(datetime.datetime(2000, 1, 1, 12, 0, 0))
    ] == ["second", "third", "fourth"]
    assert [
        e.summary for e in calendar.timeline.start_after(datetime.date(2000, 1, 1))
    ] == ["second", "third", "fourth"]


def test_active_after_times(calendar_times: Calendar) -> None:
    """Test chronological iteration starting at a specific time."""
    assert [
        e.summary
        for e in calendar_times.timeline.start_after(
            datetime.datetime(2000, 1, 1, 12, 0, 0)
        )
    ] == ["third"]
    assert [
        e.summary
        for e in calendar_times.timeline.start_after(datetime.date(2000, 1, 1))
    ] == ["first", "second", "third"]


@pytest.mark.parametrize(
    "at_datetime,expected_events",
    [
        (datetime.datetime(2000, 1, 1, 11, 15), ["first"]),
        (datetime.datetime(2000, 1, 1, 11, 59), []),
        (datetime.datetime(2000, 1, 1, 12, 0), ["second"]),
        (datetime.datetime(2000, 1, 1, 12, 30), ["second"]),
        (datetime.datetime(2000, 1, 1, 12, 59), ["second"]),
        (datetime.datetime(2000, 1, 1, 13, 0), []),
    ],
)
def test_at_instant(
    calendar_times: Calendar, at_datetime: datetime.datetime, expected_events: list[str]
) -> None:
    """Test returning events at a specific time."""
    assert [
        e.summary for e in calendar_times.timeline.at_instant(at_datetime)
    ] == expected_events


@freeze_time("2000-01-01 12:30:00")
def test_now(calendar_times: Calendar) -> None:
    """Test events happening at the current time."""
    assert [e.summary for e in calendar_times.timeline.now()] == ["second"]


@freeze_time("2000-01-01 13:00:00")
def test_now_no_match(calendar_times: Calendar) -> None:
    """Test no events happening at the current time."""
    assert [e.summary for e in calendar_times.timeline.now()] == []


@freeze_time("2000-01-01 12:30:00")
def test_today(calendar_times: Calendar) -> None:
    """Test events active today."""
    assert [e.summary for e in calendar_times.timeline.today()] == ["first", "second"]


@pytest.mark.parametrize(
    "start,end,expected_events",
    [
        (
            datetime.datetime(2000, 1, 1, 10, 00),
            datetime.datetime(2000, 1, 2, 14, 00),
            ["first", "second", "third"],
        ),
        (
            datetime.datetime(2000, 1, 1, 10, 00),
            datetime.datetime(2000, 1, 1, 14, 00),
            ["first", "second"],
        ),
        (
            datetime.datetime(2000, 1, 1, 12, 00),
            datetime.datetime(2000, 1, 2, 14, 00),
            ["second", "third"],
        ),
        (
            datetime.datetime(2000, 1, 1, 12, 00),
            datetime.datetime(2000, 1, 1, 14, 00),
            ["second"],
        ),
    ],
)
def test_included(
    calendar_times: Calendar,
    start: datetime.datetime,
    end: datetime.datetime,
    expected_events: list[str],
) -> None:
    """Test calendar timeline inclusions."""
    assert [
        e.summary for e in calendar_times.timeline.included(start, end)
    ] == expected_events


def test_multiple_calendars(calendar: Calendar, calendar_times: Calendar) -> None:
    """Test multiple calendars have independent event lists."""
    assert len(calendar.events) == 4
    assert len(calendar_times.events) == 3
    assert len(Calendar().events) == 0


def test_multiple_iteration(calendar: Calendar) -> None:
    """Test iterating over a timeline multiple times."""
    line = calendar.timeline
    assert [e.summary for e in line] == [
        "first",
        "second",
        "third",
        "fourth",
    ]
    assert [e.summary for e in line] == [
        "first",
        "second",
        "third",
        "fourth",
    ]


TEST_ICS = """BEGIN:VCALENDAR
PRODID:-//hacksw/handcal//NONSGML v1.0//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:19970610T172345Z
UID:19970610T172345Z-AF23B2@example.com
DTSTART:19970714T170000Z
DTEND:19970715T040000Z
SUMMARY:Bastille Day Party
END:VEVENT
END:VCALENDAR"""


def test_calendar_serialization() -> None:
    """Test single calendar serialization."""
    calendar = IcsCalendarStream.calendar_from_ics(TEST_ICS)
    assert len(calendar.events) == 1
    assert calendar.events[0].summary == "Bastille Day Party"
    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert output_ics == TEST_ICS


def test_empty_calendar() -> None:
    """Test reading an empty calendar file."""
    calendar = IcsCalendarStream.calendar_from_ics("")
    assert len(calendar.events) == 0


@pytest.fixture(name="_uid")
def mock_uid() -> Generator[str, None, None]:
    """Patch out uuid creation with a fixed value."""
    value = str(uuid.uuid3(uuid.NAMESPACE_DNS, "fixed-name"))
    with patch(
        "ical.event.uid_factory",
        return_value=value,
    ):
        yield value


@freeze_time("2000-01-01 12:30:00")
def test_create_and_serialize_calendar(
    _uid: str,
    mock_prodid: Generator[None, None, None],
) -> None:
    """Test creating a calendar manually then serializing."""
    cal = Calendar()
    cal.events.append(
        Event(
            summary="Event",
            start=datetime.date(2000, 2, 1),
            end=datetime.date(2000, 2, 2),
        )
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert re.split("\r?\n", ics) == [
        "BEGIN:VCALENDAR",
        "PRODID:-//example//1.2.3",
        "VERSION:2.0",
        "BEGIN:VEVENT",
        "DTSTAMP:20000101T123000Z",
        "UID:68e9e07c-7557-36e2-91c1-8febe7527841",
        "DTSTART;VALUE=DATE:20000201",
        "DTEND;VALUE=DATE:20000202",
        "SUMMARY:Event",
        "END:VEVENT",
        "END:VCALENDAR",
    ]


def test_mixed_iteration_order(calendar_mixed: Calendar) -> None:
    """Test iteration order of all day events based on the attendee timezone."""

    # UTC order
    assert [e.summary for e in calendar_mixed.timeline_tz(datetime.UTC)] == [
        "All Day",
        "Event @ 5UTC",
        "Event @ 7 UTC",
    ]

    # Attendee is in -6
    assert [
        e.summary
        for e in calendar_mixed.timeline_tz(zoneinfo.ZoneInfo("America/Regina"))
    ] == ["Event @ 5UTC", "All Day", "Event @ 7 UTC"]

    # Attendee is in -8
    assert [
        e.summary
        for e in calendar_mixed.timeline_tz(zoneinfo.ZoneInfo("America/Los_Angeles"))
    ] == ["Event @ 5UTC", "Event @ 7 UTC", "All Day"]


@pytest.mark.parametrize(
    "tzname,dt_before,dt_after",
    [
        (
            "America/Los_Angeles",  # UTC-8 in Feb
            datetime.datetime(2000, 2, 1, 7, 59, 59, tzinfo=datetime.UTC),
            datetime.datetime(2000, 2, 1, 8, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            "America/Regina",  # UTC-6 all year round
            datetime.datetime(2000, 2, 1, 5, 59, 59, tzinfo=datetime.UTC),
            datetime.datetime(2000, 2, 1, 6, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            "CET",  # UTC-1 in Feb
            datetime.datetime(2000, 1, 31, 22, 59, 59, tzinfo=datetime.UTC),
            datetime.datetime(2000, 1, 31, 23, 0, 0, tzinfo=datetime.UTC),
        ),
    ],
)
def test_all_day_with_local_timezone(
    tzname: str, dt_before: datetime.datetime, dt_after: datetime.datetime
) -> None:
    """Test iteration of all day events using local timezone override."""
    cal = Calendar()
    cal.events.extend(
        [
            Event(
                summary="event",
                start=datetime.date(2000, 2, 1),
                end=datetime.date(2000, 2, 2),
            ),
        ]
    )

    local_tz = zoneinfo.ZoneInfo(tzname)

    def start_after(dtstart: datetime.datetime) -> list[str | None]:
        nonlocal cal, local_tz
        return [e.summary for e in cal.timeline_tz(local_tz).start_after(dtstart)]

    local_before = dt_before.astimezone(local_tz)
    assert start_after(local_before) == ["event"]

    local_after = dt_after.astimezone(local_tz)
    assert not start_after(local_after)


@freeze_time(datetime.datetime(2023, 10, 25, 12, 0, 0, tzinfo=datetime.UTC))
def test_floating_time_with_timezone_propagation() -> None:
    """Test iteration of floating time events ensuring timezones are respected."""
    cal = Calendar()
    cal.events.extend(
        [
            Event(
                summary="Event 1",
                start=datetime.datetime(2023, 10, 25, 6, 40),
                end=datetime.datetime(2023, 10, 25, 6, 50),
                rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=WE,MO,TU,TH,FR"),
            ),
            Event(
                summary="Event 2",
                start=datetime.datetime(2023, 10, 25, 8, 30),
                end=datetime.datetime(2023, 10, 25, 8, 40),
                rrule=Recur.from_rrule("FREQ=DAILY"),
            ),
            Event(
                summary="Event 3",
                start=datetime.datetime(2023, 10, 25, 18, 30),
                end=datetime.datetime(2023, 10, 25, 18, 40),
                rrule=Recur.from_rrule("FREQ=DAILY"),
            ),
        ]
    )
    # Ensure there are no calls to fetch the local timezone, only using the provided
    # timezone information.
    with patch("ical.util.local_timezone", side_effect=ValueError("do not invoke")):
        it = iter(cal.timeline_tz(zoneinfo.ZoneInfo("Europe/Brussels")))
        for _ in range(0, 30):
            next(it)


def test_rfc7986_calendar_properties() -> None:
    """Test parsing and serialization of calendar-level RFC 7986 properties."""
    ics_path = (
        Path(__file__).parent / "parsing/testdata/valid/params_rfc7986_calendar.ics"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics_path.read_text())

    # Verify parsed fields
    assert calendar.name == ["My Calendar"]
    assert calendar.description == ["Description of the calendar"]
    assert calendar.uid == "calendar-unique-id-123"
    assert calendar.last_modified == datetime.datetime(
        2026, 7, 8, 14, 40, 0, tzinfo=datetime.UTC
    )
    assert calendar.url == Uri("http://example.com/calendar.ics")
    assert calendar.categories == ["WORK", "PROJECT"]
    assert calendar.refresh_interval == datetime.timedelta(hours=1)
    assert calendar.source == Uri("http://example.com/source.ics")
    assert calendar.color == "turquoise"

    # Verify images (one link, one binary)
    assert len(calendar.image) == 2
    img1, img2 = calendar.image

    assert img1.uri == Uri("http://example.com/badge.png")
    assert img1.content is None
    assert img1.format_type == "image/png"
    assert img1.display == "BADGE"

    assert img2.uri is None
    assert img2.content == b"hello"
    assert img2.format_type == "image/png"

    # Verify serialization
    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "NAME;LANGUAGE=en:My Calendar" in output_ics
    assert "DESCRIPTION;LANGUAGE=en:Description of the calendar" in output_ics
    assert "UID:calendar-unique-id-123" in output_ics
    assert "LAST-MODIFIED:20260708T144000Z" in output_ics
    assert "URL:http://example.com/calendar.ics" in output_ics
    assert "CATEGORIES:WORK" in output_ics
    assert "CATEGORIES:PROJECT" in output_ics
    assert "REFRESH-INTERVAL;VALUE=DURATION:PT1H" in output_ics
    assert "SOURCE:http://example.com/source.ics" in output_ics
    assert "COLOR:turquoise" in output_ics
    assert (
        "IMAGE;FMTTYPE=image/png;DISPLAY=BADGE;VALUE=URI:http://example.com/badge.pn\n g"
        in output_ics
    )
    assert (
        "IMAGE;ENCODING=BASE64;FMTTYPE=image/png;VALUE=BINARY:aGVsbG8=" in output_ics
        or "IMAGE;FMTTYPE=image/png;VALUE=BINARY;ENCODING=BASE64:aGVsbG8=" in output_ics
    )


def test_parsing_x_wr_timezone_propagation() -> None:
    """Verify floating DATE-TIME properties are promoted to X-WR-TIMEZONE timezone."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:America/New_York
BEGIN:VEVENT
UID:event1
DTSTART:20260709T090000
DTEND:20260709T100000
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.x_wr_timezone == "America/New_York"

    assert len(calendar.events) == 1
    event = calendar.events[0]

    expected_tz = zoneinfo.ZoneInfo("America/New_York")
    assert event.dtstart == datetime.datetime(2026, 7, 9, 9, 0, 0, tzinfo=expected_tz)
    assert event.dtend == datetime.datetime(2026, 7, 9, 10, 0, 0, tzinfo=expected_tz)


def test_parsing_preserves_explicit_tz() -> None:
    """Verify X-WR-TIMEZONE does not override explicit TZID parameters or UTC."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:America/New_York
BEGIN:VEVENT
UID:event2
DTSTART;TZID=America/Los_Angeles:20260709T090000
DTEND:20260709T170000Z
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.x_wr_timezone == "America/New_York"

    assert len(calendar.events) == 1
    event = calendar.events[0]

    assert event.dtstart == datetime.datetime(
        2026, 7, 9, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
    )
    assert event.dtend == datetime.datetime(2026, 7, 9, 17, 0, 0, tzinfo=datetime.UTC)


def test_parsing_no_impact_on_dates() -> None:
    """Verify X-WR-TIMEZONE has no impact on DATE values (which are timezone-independent)."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:America/New_York
BEGIN:VEVENT
UID:event3
DTSTART;VALUE=DATE:20260709
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.x_wr_timezone == "America/New_York"

    assert len(calendar.events) == 1
    event = calendar.events[0]

    assert event.dtstart == datetime.date(2026, 7, 9)


def test_auto_generate_vtimezone_on_serialization() -> None:
    """Verify VTIMEZONE block is auto-generated for compliance on serialization."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:America/New_York
BEGIN:VEVENT
UID:event4
DTSTART:20260709T090000
DTEND:20260709T100000
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics)

    # Verify the VTIMEZONE component was injected into calendar.timezones
    assert len(calendar.timezones) == 1
    assert calendar.timezones[0].tz_id == "America/New_York"

    serialized_ics = IcsCalendarStream.calendar_to_ics(calendar)

    # Assert VTIMEZONE block is present in the serialized output
    assert "BEGIN:VTIMEZONE" in serialized_ics
    assert "TZID:America/New_York" in serialized_ics
    assert "X-WR-TIMEZONE:America/New_York" in serialized_ics

    # Re-parsing should succeed and preserve the timezone
    calendar_reparsed = IcsCalendarStream.calendar_from_ics(serialized_ics)
    assert calendar_reparsed.x_wr_timezone == "America/New_York"
    assert len(calendar_reparsed.timezones) == 1
    assert calendar_reparsed.timezones[0].tz_id == "America/New_York"


def test_graceful_fallback_invalid_timezone(caplog: pytest.LogCaptureFixture) -> None:
    """Verify graceful fallback when X-WR-TIMEZONE value is invalid/unresolvable."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:Invalid/NonExistentZone
BEGIN:VEVENT
UID:event5
DTSTART:20260709T090000
END:VEVENT
END:VCALENDAR"""

    with caplog.at_level(logging.WARNING):
        calendar = IcsCalendarStream.calendar_from_ics(ics)

    assert calendar.x_wr_timezone == "Invalid/NonExistentZone"
    assert len(calendar.timezones) == 0

    # Verify warning was logged
    warnings = [
        rec.message
        for rec in caplog.records
        if "Could not resolve X-WR-TIMEZONE" in rec.message
    ]
    assert len(warnings) == 1
    assert "Invalid/NonExistentZone" in warnings[0]

    # Datetime should remain naive (floating)
    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.dtstart == datetime.datetime(2026, 7, 9, 9, 0, 0, tzinfo=None)


def test_programmatic_initialization_serialization() -> None:
    """Verify programmatic usage of x_wr_timezone works and serializes correctly."""
    calendar = Calendar()
    calendar.x_wr_timezone = "America/Chicago"

    # Add event with timezone matching x_wr_timezone
    tz = zoneinfo.ZoneInfo("America/Chicago")
    calendar.events.append(
        Event(
            uid="event6",
            dtstart=datetime.datetime(2026, 7, 9, 9, 0, 0, tzinfo=tz),
            dtend=datetime.datetime(2026, 7, 9, 10, 0, 0, tzinfo=tz),
        )
    )

    serialized_ics = IcsCalendarStream.calendar_to_ics(calendar)

    # Check that serialization contains X-WR-TIMEZONE and VTIMEZONE component
    assert "X-WR-TIMEZONE:America/Chicago" in serialized_ics

    # Parse back and check properties
    reparsed = IcsCalendarStream.calendar_from_ics(serialized_ics)
    assert reparsed.x_wr_timezone == "America/Chicago"
    assert len(reparsed.timezones) == 1
    assert reparsed.timezones[0].tz_id == "America/Chicago"

    assert len(reparsed.events) == 1
    assert reparsed.events[0].dtstart == datetime.datetime(
        2026, 7, 9, 9, 0, 0, tzinfo=tz
    )


def test_x_wr_timezone_with_native_vtimezone() -> None:
    """Verify X-WR-TIMEZONE promotes floating events even when native VTIMEZONE is present."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:America/New_York
BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:STANDARD
DTSTART:20071104T020000
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:20070311T020000
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:floating-with-vtimezone
SUMMARY:20260709T090000
DESCRIPTION:20260709T100000
DTSTART:20260709T090000
DTEND:20260709T100000
RRULE:FREQ=DAILY;UNTIL=20260711T130000Z
EXDATE:20260710T090000,20260711T090000
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert len(calendar.events) == 1
    event = calendar.events[0]
    expected_tz = zoneinfo.ZoneInfo("America/New_York")
    assert event.dtstart == datetime.datetime(2026, 7, 9, 9, 0, 0, tzinfo=expected_tz)
    assert event.dtend == datetime.datetime(2026, 7, 9, 10, 0, 0, tzinfo=expected_tz)
    assert event.summary == "20260709T090000"
    assert event.description == "20260709T100000"

    # Timeline should expand RRULE and apply comma-separated EXDATEs without crashing
    timeline_events = list(calendar.timeline)
    assert len(timeline_events) == 1
    assert timeline_events[0].dtstart == datetime.datetime(
        2026, 7, 9, 9, 0, 0, tzinfo=expected_tz
    )


def test_programmatic_calendar_with_vtimezone_and_vevent() -> None:
    """Verify programmatic Calendar construction with vtimezone and vevent objects."""
    tz = Timezone.from_tzif("America/New_York")
    ev = Event(
        uid="prog-1",
        summary="Meeting",
        dtstart=datetime.datetime(2026, 7, 9, 9, 0, 0),
        dtend=datetime.datetime(2026, 7, 9, 10, 0, 0),
    )
    cal = Calendar(vtimezone=[tz], vevent=[ev])
    assert len(cal.timezones) == 1
    assert len(cal.events) == 1


def test_vtimezone_parsed_once_without_mutating_parsed_properties() -> None:
    """Calendar parses VTIMEZONE once and leaves ParsedPropertyParameter.values as str."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//Test//EN",
            "BEGIN:VTIMEZONE",
            "TZID:Custom/MyZone",
            "BEGIN:STANDARD",
            "DTSTART:19700101T000000",
            "TZOFFSETFROM:+0200",
            "TZOFFSETTO:+0200",
            "END:STANDARD",
            "END:VTIMEZONE",
            "BEGIN:VEVENT",
            "UID:tz-once-1",
            "DTSTAMP:20260101T000000Z",
            "DTSTART;TZID=Custom/MyZone:20260709T090000",
            "DTEND;TZID=Custom/MyZone:20260709T100000",
            "SUMMARY:Custom TZ Event",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    orig_parse = Observance.__init__
    observance_calls = 0

    def counting_init(self: Observance, **data: object) -> None:
        nonlocal observance_calls
        observance_calls += 1
        orig_parse(self, **data)

    with patch.object(Observance, "__init__", counting_init), retain_raw_properties():
        cal = IcsCalendarStream.calendar_from_ics(ics)

    # VTIMEZONE observance was parsed once, not twice.
    assert observance_calls == 1
    assert len(cal.events) == 1
    assert cal.events[0].dtstart == datetime.datetime(
        2026, 7, 9, 9, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=2))
    )
    # ParsedPropertyParameter.values was not mutated into a tzinfo object.
    tzid_param = cal.events[0].raw_properties["dtstart"][0].get_parameter("TZID")
    assert tzid_param is not None
    assert tzid_param.values == ["Custom/MyZone"]


def test_non_iterable_vtimezone_raises_parse_error() -> None:
    """Non-iterable vtimezone input fails via CalendarParseError, not TypeError."""
    with pytest.raises(CalendarParseError, match="Input should be a valid list"):
        Calendar.model_validate({"vtimezone": 123})


def test_duplicate_x_wr_timezone_raises_parse_error() -> None:
    """Duplicate X-WR-TIMEZONE properties are rejected rather than silently truncated."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//Test//EN",
            "X-WR-TIMEZONE:America/New_York",
            "X-WR-TIMEZONE:Europe/London",
            "END:VCALENDAR",
        ]
    )
    with pytest.raises(CalendarParseError, match="Expected one value for field"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_default_tzinfo_matches_uppercase_property_name() -> None:
    """X-WR-TIMEZONE default_tzinfo applies even when ParsedProperty.name is uppercase."""
    ny_tz = zoneinfo.ZoneInfo("America/New_York")
    with with_timezones({}, default_tzinfo=ny_tz):
        dt = DateTimeEncoder.__parse_property_value__(
            ParsedProperty(name="DTSTART", value="20260709T090000")
        )
    assert dt == datetime.datetime(2026, 7, 9, 9, 0, tzinfo=ny_tz)


def test_propagate_timezones_uses_custom_vtimezone_for_x_wr_timezone() -> None:
    """X-WR-TIMEZONE resolves from a custom VTIMEZONE defined in the calendar."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//example//1.2.3\n"
        "VERSION:2.0\n"
        "X-WR-TIMEZONE:Custom/MyZone\n"
        "BEGIN:VTIMEZONE\n"
        "TZID:Custom/MyZone\n"
        "BEGIN:STANDARD\n"
        "DTSTART:19701101T020000\n"
        "TZOFFSETFROM:+0300\n"
        "TZOFFSETTO:+0200\n"
        "END:STANDARD\n"
        "END:VTIMEZONE\n"
        "BEGIN:VEVENT\n"
        "UID:custom-1\n"
        "DTSTART:20260501T090000\n"
        "DTEND:20260501T100000\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    dtstart = calendar.events[0].dtstart
    assert isinstance(dtstart, datetime.datetime)
    assert isinstance(dtstart.tzinfo, IcsTimezoneInfo)
    assert dtstart.utcoffset() == datetime.timedelta(hours=2)


@pytest.mark.parametrize(
    "component_block",
    [
        pytest.param(
            "BEGIN:VEVENT\r\nUID:p1\r\nDTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\nATTENDEE:mailto:bob@example.com\r\nEND:VEVENT\r\n",
            id="vevent",
        ),
        pytest.param(
            "BEGIN:VTODO\r\nUID:p2\r\nDTSTAMP:20250501T080000Z\r\n"
            "ATTENDEE:mailto:bob@example.com\r\nEND:VTODO\r\n",
            id="vtodo",
        ),
        pytest.param(
            "BEGIN:VJOURNAL\r\nUID:p3\r\nDTSTAMP:20250501T080000Z\r\n"
            "ATTENDEE:mailto:bob@example.com\r\nEND:VJOURNAL\r\n",
            id="vjournal",
        ),
        pytest.param(
            "BEGIN:VFREEBUSY\r\nUID:p4\r\nDTSTAMP:20250501T080000Z\r\n"
            "ATTENDEE:mailto:bob@example.com\r\nEND:VFREEBUSY\r\n",
            id="vfreebusy",
        ),
    ],
)
def test_method_publish_rejects_attendee_across_components(
    component_block: str,
) -> None:
    """RFC 5545 §3.8.4.1 rejects ATTENDEE in top-level components when METHOD is PUBLISH."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "METHOD: publish \r\n"
        f"{component_block}"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="METHOD is PUBLISH"):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    ("method_line", "component_block"),
    [
        pytest.param(
            "METHOD:REQUEST\r\n",
            "BEGIN:VEVENT\r\nUID:ok1\r\nDTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\nATTENDEE:mailto:bob@example.com\r\nEND:VEVENT\r\n",
            id="method-request-vevent",
        ),
        pytest.param(
            "",
            "BEGIN:VEVENT\r\nUID:ok2\r\nDTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\nATTENDEE:mailto:bob@example.com\r\nEND:VEVENT\r\n",
            id="no-method-vevent",
        ),
        pytest.param(
            "METHOD:PUBLISH\r\n",
            "BEGIN:VEVENT\r\nUID:ok3\r\nDTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\nBEGIN:VALARM\r\nACTION:EMAIL\r\n"
            "TRIGGER:-PT5M\r\nSUMMARY:S\r\nDESCRIPTION:D\r\n"
            "ATTENDEE:mailto:bob@example.com\r\nEND:VALARM\r\nEND:VEVENT\r\n",
            id="publish-vevent-email-valarm",
        ),
        pytest.param(
            "METHOD:PUBLISH\r\n",
            "BEGIN:VTODO\r\nUID:ok4\r\nDTSTAMP:20250501T080000Z\r\n"
            "BEGIN:VALARM\r\nACTION:EMAIL\r\nTRIGGER:-PT5M\r\nSUMMARY:S\r\n"
            "DESCRIPTION:D\r\nATTENDEE:mailto:bob@example.com\r\n"
            "END:VALARM\r\nEND:VTODO\r\n",
            id="publish-vtodo-email-valarm",
        ),
    ],
)
def test_method_and_valarm_attendee_allowed(
    method_line: str, component_block: str
) -> None:
    """ATTENDEE is permitted under non-PUBLISH methods and inside EMAIL VALARM under PUBLISH."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        f"{method_line}"
        f"{component_block}"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.events or cal.todos


def test_method_publish_compat_mode_allows_attendee() -> None:
    """Compat mode allows ATTENDEE on METHOD:PUBLISH feeds (e.g. Google/Outlook)."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "METHOD:PUBLISH\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:pub-compat-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "ATTENDEE:mailto:bob@example.com\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with enable_compat_mode(ics) as compat_ics:
        cal = IcsCalendarStream.calendar_from_ics(compat_ics)
    assert len(cal.events[0].attendees) == 1


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(
            ["NAME;LANGUAGE=en:First", "NAME;LANGUAGE=EN:Second"],
            id="name-case-insensitive-duplicate",
        ),
        pytest.param(
            ["DESCRIPTION:First", "DESCRIPTION:Second"],
            id="description-duplicate-omitted",
        ),
    ],
)
def test_calendar_rejects_duplicate_localized_text_languages(
    lines: list[str],
) -> None:
    """Multiple VCALENDAR NAME/DESCRIPTION properties require distinct LANGUAGE values."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//EN",
            *lines,
            "END:VCALENDAR",
        ]
    )
    with pytest.raises(CalendarParseError, match="LANGUAGE"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_calendar_allows_omitted_plus_tagged_language() -> None:
    """One unlocalized NAME plus one LANGUAGE-tagged NAME is accepted."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//EN",
            "NAME:Default",
            "NAME;LANGUAGE=fr:Nom",
            "END:VCALENDAR",
        ]
    )
    assert IcsCalendarStream.calendar_from_ics(ics).name == ["Default", "Nom"]


def test_calendar_allows_programmatic_name_and_description_lists() -> None:
    """Programmatic list[str] values without wire parameters are not rejected."""
    cal = Calendar(name=["First", "Second"], description=["A", "B"])
    assert cal.name == ["First", "Second"]
    assert cal.description == ["A", "B"]


def test_prune_unused_timezones_keeps_referenced_component_tzids() -> None:
    """prune_unused_timezones keeps TZIDs referenced across Event, Todo, and Journal fields."""
    ny, la, chi, den, phx, london, paris = (
        zoneinfo.ZoneInfo(z)
        for z in (
            "America/New_York",
            "America/Los_Angeles",
            "America/Chicago",
            "America/Denver",
            "America/Phoenix",
            "Europe/London",
            "Europe/Paris",
        )
    )
    custom_tz = Timezone(
        tzid="Custom/Zone",
        standard=[
            Observance(
                dtstart=datetime.datetime(2020, 1, 1, 0, 0),
                tz_offset_from=UtcOffset(offset=datetime.timedelta(hours=2)),
                tz_offset_to=UtcOffset(offset=datetime.timedelta(hours=2)),
                tz_name=["CUS"],
            )
        ],
    )
    tz_names = (
        "America/New_York",
        "America/Los_Angeles",
        "America/Chicago",
        "America/Denver",
        "America/Phoenix",
        "Europe/London",
        "Europe/Paris",
        "Asia/Tokyo",
    )
    cal = Calendar(
        timezones=[*(Timezone.from_tzif(z) for z in tz_names), custom_tz],
        events=[
            Event(
                uid="ev-1",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=ny),
                dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=la),
                rdate=[
                    Period(
                        start=datetime.datetime(2026, 5, 2, 9, 0, tzinfo=chi),
                        end=datetime.datetime(2026, 5, 2, 10, 0, tzinfo=chi),
                    )
                ],
                exdate=[datetime.datetime(2026, 5, 3, 9, 0, tzinfo=phx)],
            )
        ],
        todos=[
            Todo(
                uid="td-1",
                dtstart=datetime.datetime(2026, 5, 4, 8, 0, tzinfo=den),
                due=datetime.datetime(2026, 5, 5, 9, 0, tzinfo=london),
            )
        ],
        journal=[
            Journal(
                uid="jr-1",
                dtstart=datetime.datetime(
                    2026, 5, 5, 9, 0, tzinfo=IcsTimezoneInfo.from_timezone(custom_tz)
                ),
                recurrence_id=RecurrenceId.from_value(
                    datetime.datetime(2026, 5, 5, 9, 0, tzinfo=paris)
                ),
            )
        ],
    )
    original_list = cal.timezones
    cal.prune_unused_timezones()
    assert cal.timezones is original_list
    assert [tz.tz_id for tz in cal.timezones] == [*tz_names[:-1], "Custom/Zone"]


def test_prune_unused_timezones_keeps_x_wr_timezone_and_extra_tzids() -> None:
    """prune_unused_timezones keeps TZIDs referenced by X-WR-TIMEZONE and extras."""

    def _tz_extra(name: str, tzid: str) -> ExtraProperty:
        return ExtraProperty(
            name=name,
            value="20260501T090000",
            params=[ExtraPropertyParameter(name="TZID", values=[tzid])],
        )

    tz_names = (
        "America/New_York",
        "America/Chicago",
        "America/Denver",
        "America/Phoenix",
        "Europe/London",
        "Europe/Paris",
        "Europe/Berlin",
        "Europe/Rome",
        "Asia/Tokyo",
    )
    cal = Calendar(
        x_wr_timezone="America/New_York",
        timezones=[Timezone.from_tzif(z) for z in tz_names],
        extras=[_tz_extra("x-cal-dt", "America/Chicago")],
        extra_components=[
            ExtraComponent(
                name="x-custom",
                components=[
                    ExtraComponent(
                        name="x-nested",
                        properties=[_tz_extra("dtstart", "America/Denver")],
                    )
                ],
            )
        ],
        events=[
            Event(
                uid="ev-ext",
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Ping",
                        trigger=datetime.timedelta(minutes=-5),
                        extras=[_tz_extra("x-ev-alarm", "America/Phoenix")],
                    )
                ],
                locations=[
                    Location(
                        uid="loc-1",
                        extras=[_tz_extra("x-loc", "Europe/London")],
                    )
                ],
            )
        ],
        todos=[
            Todo(
                uid="td-ext",
                alarms=[
                    Alarm(
                        action="DISPLAY",
                        description="Due",
                        trigger=datetime.timedelta(minutes=-5),
                        extras=[_tz_extra("x-td-alarm", "Europe/Paris")],
                    )
                ],
            )
        ],
        freebusy=[
            FreeBusy(
                uid="fb-ext",
                extras=[_tz_extra("x-fb", "Europe/Berlin")],
                locations=[
                    Location(
                        uid="loc-2",
                        extras=[_tz_extra("x-fb-loc", "Europe/Rome")],
                    )
                ],
            )
        ],
    )
    cal.prune_unused_timezones()
    assert [tz.tz_id for tz in cal.timezones] == list(tz_names[:-1])


def test_prune_unused_timezones_ignores_fixed_offset_and_utc() -> None:
    """prune_unused_timezones does not treat UTC or colliding fixed-offset tzinfo as TZID refs."""
    colliding = datetime.timezone(datetime.timedelta(hours=-5), name="America/New_York")
    cal = Calendar(
        timezones=[Timezone.from_tzif("America/New_York")],
        events=[
            Event(
                uid="ev-utc",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC),
            ),
            Event(uid="ev-naive", dtstart=datetime.datetime(2026, 5, 1, 10, 0)),
            Event(
                uid="ev-fixed",
                dtstart=datetime.datetime(2026, 5, 1, 11, 0, tzinfo=colliding),
            ),
        ],
    )
    cal.prune_unused_timezones()
    assert cal.timezones == []


def test_prune_unused_timezones_empty_and_plain_rdate() -> None:
    """prune_unused_timezones handles empty timezones and keeps item extras and plain RDATE."""
    empty = Calendar()
    empty.prune_unused_timezones()
    assert empty.timezones == []

    la = zoneinfo.ZoneInfo("America/Los_Angeles")
    cal = Calendar(
        timezones=[
            Timezone.from_tzif(z)
            for z in ("America/Los_Angeles", "America/Chicago", "Asia/Tokyo")
        ],
        journal=[
            Journal(
                uid="jr-rdate",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC),
                rdate=[datetime.datetime(2026, 5, 2, 9, 0, tzinfo=la)],
                extras=[
                    ExtraProperty(
                        name="x-note-dt",
                        value="20260503T090000",
                        params=[
                            ExtraPropertyParameter(
                                name="TZID", values=["America/Chicago"]
                            )
                        ],
                    )
                ],
            )
        ],
    )
    cal.prune_unused_timezones()
    assert [tz.tz_id for tz in cal.timezones] == [
        "America/Los_Angeles",
        "America/Chicago",
    ]
