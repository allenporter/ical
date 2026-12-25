"""Tests for the extended timezone component."""

import datetime
import pathlib
import zoneinfo

import pytest
from syrupy import SnapshotAssertion

from ical.exceptions import CalendarParseError
from ical.calendar_stream import IcsCalendarStream
from ical.compat import enable_compat_mode, timezone_compat

TESTDATA_PATH = pathlib.Path("tests/compat/testdata/")
OFFICE_365_EXTENDED_TIMEZONE = TESTDATA_PATH / "office_365_extended_timezone.ics"
OFFICE_365_INVALID_TIMEZONE = TESTDATA_PATH / "office_365_invalid_timezone.ics"


def test_extended_timezone_fail() -> None:
    """Test Office 365 extended timezone."""

    with pytest.raises(
        CalendarParseError,
        match=r"Expected DATE-TIME TZID value 'W\. Europe Standard Time' to be valid timezone",
    ):
        IcsCalendarStream.calendar_from_ics(
            OFFICE_365_EXTENDED_TIMEZONE.read_text(encoding="utf-8")
        )


def test_extended_timezone_compat(snapshot: SnapshotAssertion) -> None:
    """Test Office 365 extended timezone with compat enabled."""
    with timezone_compat.enable_extended_timezones():
        calendar = IcsCalendarStream.calendar_from_ics(
            OFFICE_365_EXTENDED_TIMEZONE.read_text(encoding="utf-8")
        )
    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot


def test_invalid_timezone_fail() -> None:
    """Test Office 365 invalid timezone."""

    with pytest.raises(
        CalendarParseError,
        match="Expected DATE-TIME TZID value 'Customized Time Zone' to be valid timezone",
    ):
        IcsCalendarStream.calendar_from_ics(
            OFFICE_365_INVALID_TIMEZONE.read_text(encoding="utf-8")
        )


def test_invalid_timezone_compat(snapshot: SnapshotAssertion) -> None:
    """Test Office 365 invalid timezone."""

    with timezone_compat.enable_allow_invalid_timezones():
        calendar = IcsCalendarStream.calendar_from_ics(
            OFFICE_365_INVALID_TIMEZONE.read_text(encoding="utf-8")
        )
    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot


def test_windows_timezone_non_exchange_prodid_strict_vs_compat() -> None:
    """Windows TZID without VTIMEZONE works in compat mode for any PRODID."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Other CalDAV Server//EN\n"
        "BEGIN:VEVENT\n"
        "UID:outlook-classic-invite\n"
        "DTSTAMP:20260810T115442Z\n"
        "DTSTART;TZID=W. Europe Standard Time;VALUE=DATE-TIME:20260917T130000\n"
        "DTEND;TZID=W. Europe Standard Time;VALUE=DATE-TIME:20260917T140000\n"
        "SUMMARY:Outlook Classic Appointment\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    with pytest.raises(
        CalendarParseError,
        match=r"Expected DATE-TIME TZID value 'W\. Europe Standard Time' to be valid timezone",
    ):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert len(calendar.events) == 1
    assert isinstance(calendar.events[0].start, datetime.datetime)
    assert isinstance(calendar.events[0].start.tzinfo, zoneinfo.ZoneInfo)
    assert calendar.events[0].start.tzinfo.key == "Europe/Berlin"
    assert calendar.events[0].start == datetime.datetime(
        2026, 9, 17, 13, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin")
    )
    assert calendar.events[0].end == datetime.datetime(
        2026, 9, 17, 14, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin")
    )


def test_x_wr_timezone_extended_compat() -> None:
    """X-WR-TIMEZONE with a Windows alias resolves to ZoneInfo and builds VTIMEZONE."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Test//EN\n"
        "X-WR-TIMEZONE:Eastern Standard Time\n"
        "BEGIN:VEVENT\n"
        "UID:x-wr-windows-tz\n"
        "DTSTAMP:20260810T115442Z\n"
        "DTSTART:20260917T130000\n"
        "DTEND:20260917T140000\n"
        "SUMMARY:Floating with Windows X-WR-TIMEZONE\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    with timezone_compat.enable_extended_timezones():
        calendar = IcsCalendarStream.calendar_from_ics(ics)

    assert len(calendar.events) == 1
    assert isinstance(calendar.events[0].start, datetime.datetime)
    assert isinstance(calendar.events[0].start.tzinfo, zoneinfo.ZoneInfo)
    assert calendar.events[0].start.tzinfo.key == "America/New_York"
    assert [tz.tz_id for tz in calendar.timezones] == ["Eastern Standard Time"]
