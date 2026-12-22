"""Tests for the DTSTART/UNTIL type mismatch compatibility module.

Some calendar providers (notably Google Calendar) generate iCalendar files
where DTSTART is a DATE-TIME but RRULE UNTIL is a DATE, violating RFC 5545.
This module tests that the compat mode handles this gracefully.
"""

import datetime
import pathlib

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.compat import dtstart_until_compat, enable_compat_mode
from ical.exceptions import CalendarParseError

TESTDATA_PATH = pathlib.Path("tests/compat/testdata/")
GOOGLE_MISMATCH_ICS = TESTDATA_PATH / "google_dtstart_until_mismatch.ics"


# Minimal ICS with DTSTART as DATE-TIME and UNTIL as DATE
_DATETIME_DTSTART_DATE_UNTIL_ICS = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTART:20231005T090000Z
DTEND:20231005T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20231231
UID:test-dtstart-datetime-until-date@example.com
SUMMARY:Weekly Meeting
END:VEVENT
END:VCALENDAR"""

# ICS with DTSTART as DATE-TIME (with timezone) and UNTIL as DATE
_TZID_DTSTART_DATE_UNTIL_ICS = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTART;TZID=America/New_York:20231005T090000
DTEND;TZID=America/New_York:20231005T100000
RRULE:FREQ=WEEKLY;UNTIL=20231231
UID:test-tzid-dtstart-until-date@example.com
SUMMARY:Weekly Standup
END:VEVENT
END:VCALENDAR"""

# Valid ICS where both DTSTART and UNTIL are DATE-TIME (no mismatch)
_VALID_DATETIME_UNTIL_ICS = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTART:20231005T090000Z
DTEND:20231005T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20231231T235959Z
UID:test-valid-until@example.com
SUMMARY:Weekly Meeting Valid
END:VEVENT
END:VCALENDAR"""

# Google Calendar PRODID ICS with DATE-TIME DTSTART and DATE UNTIL
_GOOGLE_PRODID_MISMATCH_ICS = """BEGIN:VCALENDAR
PRODID:-//Google Inc//Google Calendar 70.9054//EN
VERSION:2.0
BEGIN:VEVENT
DTSTART:20231005T090000Z
DTEND:20231005T100000Z
RRULE:FREQ=WEEKLY;UNTIL=20231231
UID:test-google-mismatch@google.com
SUMMARY:Google Recurring Event
END:VEVENT
END:VCALENDAR"""


def test_dtstart_until_compat_context_manager() -> None:
    """Test that the compat context manager properly enables/disables the mode."""
    assert not dtstart_until_compat.is_dtstart_until_compat_enabled()

    with dtstart_until_compat.enable_dtstart_until_compat():
        assert dtstart_until_compat.is_dtstart_until_compat_enabled()

    assert not dtstart_until_compat.is_dtstart_until_compat_enabled()


def test_dtstart_datetime_until_date_without_compat() -> None:
    """Test that DTSTART DATE-TIME with UNTIL DATE is coerced without compat.

    The DATE is read as the end of that day, so an occurrence on it is kept.
    """
    calendar = IcsCalendarStream.calendar_from_ics(_DATETIME_DTSTART_DATE_UNTIL_ICS)

    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until == datetime.datetime(
        2023, 12, 31, 23, 59, 59, tzinfo=datetime.UTC
    )


def test_dtstart_datetime_until_date_without_compat_tzid() -> None:
    """Test that the end of the UNTIL day is taken in the DTSTART zone."""
    calendar = IcsCalendarStream.calendar_from_ics(_TZID_DTSTART_DATE_UNTIL_ICS)

    event = calendar.events[0]
    assert event.rrule is not None
    # 2023-12-31 23:59:59 in New York is 2024-01-01 04:59:59 UTC
    assert event.rrule.until == datetime.datetime(
        2024, 1, 1, 4, 59, 59, tzinfo=datetime.UTC
    )


def test_dtstart_datetime_until_date_compat_utc() -> None:
    """Test that DTSTART DATE-TIME UTC with UNTIL DATE is handled with compat mode."""
    with dtstart_until_compat.enable_dtstart_until_compat():
        calendar = IcsCalendarStream.calendar_from_ics(_DATETIME_DTSTART_DATE_UNTIL_ICS)

    assert calendar is not None
    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until is not None
    # UNTIL should be converted to the end of the day in UTC
    assert isinstance(event.rrule.until, datetime.datetime)
    assert event.rrule.until == datetime.datetime(
        2023, 12, 31, 23, 59, 59, tzinfo=datetime.UTC
    )


def test_dtstart_datetime_until_date_compat_tzid() -> None:
    """Test that DTSTART DATE-TIME with TZID and UNTIL DATE is handled with compat mode.

    Per RFC 5545, UNTIL must be in UTC when DTSTART has a timezone. The UNTIL
    DATE becomes the end of that day in the DTSTART zone, converted to UTC.
    """
    with dtstart_until_compat.enable_dtstart_until_compat():
        calendar = IcsCalendarStream.calendar_from_ics(_TZID_DTSTART_DATE_UNTIL_ICS)

    assert calendar is not None
    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until is not None
    # UNTIL should be converted to a UTC datetime (RFC 5545 requires UTC for
    # UNTIL when DTSTART has a timezone)
    assert isinstance(event.rrule.until, datetime.datetime)
    assert event.rrule.until == datetime.datetime(
        2024, 1, 1, 4, 59, 59, tzinfo=datetime.UTC
    )


def test_valid_until_datetime_unaffected_by_compat() -> None:
    """Test that valid RRULE with UNTIL as DATE-TIME is unaffected by compat mode."""
    with dtstart_until_compat.enable_dtstart_until_compat():
        calendar = IcsCalendarStream.calendar_from_ics(_VALID_DATETIME_UNTIL_ICS)

    assert calendar is not None
    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until is not None
    assert isinstance(event.rrule.until, datetime.datetime)
    assert event.rrule.until == datetime.datetime(
        2023, 12, 31, 23, 59, 59, tzinfo=datetime.UTC
    )


def test_google_calendar_compat_mode_auto_enabled() -> None:
    """Test that enable_compat_mode auto-enables DTSTART/UNTIL compat for Google Calendar."""
    with enable_compat_mode(_GOOGLE_PRODID_MISMATCH_ICS) as compat_ics:
        assert dtstart_until_compat.is_dtstart_until_compat_enabled()
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert calendar is not None
    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until is not None
    assert isinstance(event.rrule.until, datetime.datetime)


def test_google_calendar_compat_not_enabled_for_other_prodid() -> None:
    """Test that DTSTART/UNTIL compat is NOT enabled for non-Google calendars."""
    non_google_ics = _GOOGLE_PRODID_MISMATCH_ICS.replace(
        "Google Inc//Google Calendar 70.9054", "Some Other Calendar"
    )
    with enable_compat_mode(non_google_ics):
        assert not dtstart_until_compat.is_dtstart_until_compat_enabled()


def test_google_calendar_ics_file_compat() -> None:
    """Test parsing a Google Calendar ICS file with DTSTART/UNTIL mismatch."""
    ics_content = GOOGLE_MISMATCH_ICS.read_text(encoding="utf-8")
    with enable_compat_mode(ics_content) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert calendar is not None
    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.summary == "Weekly Meeting (Google Calendar UNTIL mismatch)"
    assert event.rrule is not None
    assert event.rrule.until is not None
    # UNTIL should have been converted from DATE to DATE-TIME: the end of
    # 2023-12-31 in New York, in UTC
    assert isinstance(event.rrule.until, datetime.datetime)
    assert event.rrule.until == datetime.datetime(
        2024, 1, 1, 4, 59, 59, tzinfo=datetime.UTC
    )


_NAIVE_UNTIL_ICS = """BEGIN:VCALENDAR
PRODID:-//Google Inc//Google Calendar 70.9054//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20250715T100000Z
UID:1
DTSTART:20250715T140000Z
RRULE:FREQ=DAILY;UNTIL={until}
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""

_NAIVE_UNTIL_TODO_ICS = """BEGIN:VCALENDAR
PRODID:-//Google Inc//Google Calendar 70.9054//EN
VERSION:2.0
BEGIN:VTODO
DTSTAMP:20250715T100000Z
UID:1
SUMMARY:Water the plants
DTSTART:20250715T140000Z
DUE:20250715T150000Z
RRULE:FREQ=DAILY;UNTIL=20250718T140000
END:VTODO
END:VCALENDAR
"""


def test_naive_until_read_as_utc_in_compat_mode() -> None:
    """A naive UNTIL under a UTC DTSTART is read as UTC, with or without compat."""
    ics = _NAIVE_UNTIL_ICS.format(until="20250718T140000")

    calendar = IcsCalendarStream.calendar_from_ics(
        ics.replace("Google Inc//Google Calendar 70.9054", "Some Other Calendar")
    )
    assert calendar.events[0].rrule is not None
    assert calendar.events[0].rrule.until == datetime.datetime(
        2025, 7, 18, 14, 0, tzinfo=datetime.UTC
    )

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until == datetime.datetime(
        2025, 7, 18, 14, 0, tzinfo=datetime.UTC
    )
    assert (
        len(
            list(
                calendar.timeline.included(
                    datetime.datetime(2025, 7, 1, tzinfo=datetime.UTC),
                    datetime.datetime(2025, 8, 1, tzinfo=datetime.UTC),
                )
            )
        )
        == 4
    )


def test_naive_until_compat_leaves_a_conforming_until_alone() -> None:
    """Compat must not rewrite what was already correct."""
    ics = _NAIVE_UNTIL_ICS.format(until="20250718T140000Z")

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until == datetime.datetime(
        2025, 7, 18, 14, 0, tzinfo=datetime.UTC
    )


def test_naive_until_read_as_utc_on_a_todo() -> None:
    """`validate_until_dtstart` is shared by VEVENT, VTODO and VJOURNAL."""
    with enable_compat_mode(_NAIVE_UNTIL_TODO_ICS) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    rrule = calendar.todos[0].rrule
    assert rrule is not None
    assert rrule.until == datetime.datetime(2025, 7, 18, 14, 0, tzinfo=datetime.UTC)


def test_floating_dtstart_with_utc_until_strict_vs_compat() -> None:
    """Floating DTSTART with UTC UNTIL fails strictly and strips tzinfo in compat mode."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Apple Inc.//Mac OS X 10.15.7//EN\n"
        "BEGIN:VEVENT\n"
        "DTSTAMP:20250715T100000Z\n"
        "UID:icloud-floating-until@example.com\n"
        "DTSTART:20250715T140000\n"
        "DTEND:20250715T150000\n"
        "RRULE:FREQ=DAILY;UNTIL=20250718T140000Z\n"
        "SUMMARY:Floating standup\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    with pytest.raises(
        CalendarParseError, match="DTSTART is date local but UNTIL was not"
    ):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    event = calendar.events[0]
    assert event.rrule is not None
    assert event.rrule.until == datetime.datetime(2025, 7, 18, 14, 0)
    assert (
        len(
            list(
                calendar.timeline.included(
                    datetime.datetime(2025, 7, 1),
                    datetime.datetime(2025, 8, 1),
                )
            )
        )
        == 4
    )

    # Re-serialized ICS drops the 'Z' on UNTIL and parses cleanly in strict mode.
    roundtripped_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "UNTIL=20250718T140000" in roundtripped_ics
    assert "UNTIL=20250718T140000Z" not in roundtripped_ics
    strict_calendar = IcsCalendarStream.calendar_from_ics(roundtripped_ics)
    assert strict_calendar.events[0].rrule is not None
    assert strict_calendar.events[0].rrule.until == datetime.datetime(
        2025, 7, 18, 14, 0
    )
