"""Tests for all compatibility modules."""

import pathlib
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import pytest
from freezegun import freeze_time
from syrupy import SnapshotAssertion

from ical.exceptions import CalendarParseError
from ical.calendar_stream import IcsCalendarStream
from ical.compat import (
    date_compat,
    dtstart_dtend_compat,
    duration_compat,
    duration_dtend_compat,
    enable_compat_mode,
    same_day_dtend_compat,
    timezone_compat,
)
from ical.parse_context import get_parse_context

TESTDATA_PATH = pathlib.Path("tests/compat/testdata/")

# Separate test files by type
OFFICE_FILES = sorted(TESTDATA_PATH.glob("office_*.ics"))
OFFICE_IDS = [x.stem for x in OFFICE_FILES]

CALENDAR_LABS_FILES = sorted(TESTDATA_PATH.glob("calendar_labs_*.ics"))
CALENDAR_LABS_IDS = [x.stem for x in CALENDAR_LABS_FILES]


@pytest.fixture(name="frozen_time", autouse=True)
def mock_frozen_time() -> Generator[Any, None, None]:
    """Fixture to freeze time to a specific point."""
    with (
        freeze_time("2026-01-03T21:29:07") as freeze,
        patch("ical.event.dtstamp_factory", new=freeze),
    ):
        yield freeze


@pytest.mark.parametrize("filename", OFFICE_FILES, ids=OFFICE_IDS)
def test_make_compat_office(
    filename: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Test Microsoft Office/Exchange Server compatibility."""
    with filename.open(encoding="utf-8") as ics_file:
        ics = ics_file.read()
        with enable_compat_mode(ics) as compat_ics:
            assert timezone_compat.is_allow_invalid_timezones_enabled()
            assert timezone_compat.is_extended_timezones_enabled()
            calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    new_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert new_ics == snapshot

    # The output content can be parsed back correctly
    IcsCalendarStream.calendar_from_ics(new_ics)


@pytest.mark.parametrize("filename", CALENDAR_LABS_FILES, ids=CALENDAR_LABS_IDS)
def test_make_compat_calendar_labs(
    filename: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Test Calendar Labs same-day DTEND compatibility."""
    with filename.open(encoding="utf-8") as ics_file:
        ics = ics_file.read()
        with enable_compat_mode(ics) as compat_ics:
            calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    new_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert new_ics == snapshot

    # The output content can be parsed back correctly
    IcsCalendarStream.calendar_from_ics(new_ics)


OFFICE_FAILURE_FILES = [
    TESTDATA_PATH / "office_365_extended_timezone.ics",
    TESTDATA_PATH / "office_365_invalid_timezone.ics",
]
OFFICE_FAILURE_IDS = [x.stem for x in OFFICE_FAILURE_FILES]


@pytest.mark.parametrize("filename", OFFICE_FAILURE_FILES, ids=OFFICE_FAILURE_IDS)
def test_parse_failure_office(filename: pathlib.Path) -> None:
    """Test that Office files fail parsing without compat mode."""
    with filename.open(encoding="utf-8") as ics_file:
        ics = ics_file.read()
        with pytest.raises(CalendarParseError):
            IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize("filename", CALENDAR_LABS_FILES, ids=CALENDAR_LABS_IDS)
def test_parse_success_calendar_labs(filename: pathlib.Path) -> None:
    """Test that Calendar Labs files parse successfully without compat mode.

    Calendar Labs same-day DTEND files should parse successfully even without
    compat mode, but will have incorrect DTEND (same as DTSTART).
    """
    with filename.open(encoding="utf-8") as ics_file:
        ics = ics_file.read()
        calendar = IcsCalendarStream.calendar_from_ics(ics)
        assert calendar is not None


@pytest.mark.parametrize(
    "ics",
    [
        "invalid",
        "PRODID:not-exchange",
        "BEGIN:VCALENDAR\nPRODID:not-exchange\nVERSION:2.0\nEND:VCALENDAR",
    ],
)
def test_make_compat_not_enabled(ics: str) -> None:
    """Test that Exchange-specific compat flags are not enabled for other PRODIDs."""
    with enable_compat_mode(ics) as compat_ics:
        assert compat_ics == ics
        assert not timezone_compat.is_allow_invalid_timezones_enabled()
        assert not get_parse_context().compat.exchange_midnight_recurrence_id


def test_make_compat_always_enabled_flags() -> None:
    """Test that global compat flags are always enabled in enable_compat_mode."""
    with enable_compat_mode("invalid"):
        assert same_day_dtend_compat.is_same_day_dtend_compat_enabled()
        assert date_compat.is_allow_invalid_dates_enabled()
        assert duration_compat.is_duration_compat_enabled()
        assert duration_dtend_compat.is_duration_dtend_compat_enabled()
        assert dtstart_dtend_compat.is_dtstart_dtend_compat_enabled()
        assert timezone_compat.is_extended_timezones_enabled()
        assert get_parse_context().compat.allow_missing_alarm_description
        assert get_parse_context().compat.floating_dtstart_until


def test_non_iana_timezone_roundtrip() -> None:
    """Verify that parsed non-IANA timezones round-trip back to ICS with preserved names."""
    ics_content = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:Microsoft Exchange Server 2010
BEGIN:VTIMEZONE
TZID:Central European Standard Time
BEGIN:STANDARD
DTSTART:16010101T030000
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:event-1
SUMMARY:Test Event
DTSTART;TZID=Central European Standard Time:20241025T090000
DTEND;TZID=Central European Standard Time:20241025T100000
END:VEVENT
END:VCALENDAR"""

    # 1. Parse using compatibility mode
    with enable_compat_mode(ics_content) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    # 2. Serialize calendar back to ICS
    output_ics = IcsCalendarStream.calendar_to_ics(calendar)

    # 3. Verify original non-IANA timezone names are preserved in properties
    assert "DTSTART;TZID=Central European Standard Time" in output_ics
    assert "DTEND;TZID=Central European Standard Time" in output_ics

    # 4. Verify standard/non-compat parser parses output successfully
    new_calendar = IcsCalendarStream.calendar_from_ics(output_ics)
    assert new_calendar is not None


def test_prodid_does_not_match_across_newlines() -> None:
    """Test that PRODID regex only inspects the PRODID line and not subsequent lines."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "PRODID:-//Other//Product//EN\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "SUMMARY:Mention of Microsoft Exchange Server in summary\n"
        "END:VEVENT\n"
        "END:VCALENDAR"
    )
    with enable_compat_mode(ics):
        assert not timezone_compat.is_allow_invalid_timezones_enabled()
        assert not get_parse_context().compat.exchange_midnight_recurrence_id
