"""Tests for RFC 7953 VAVAILABILITY, AVAILABLE, and BUSYTYPE components."""

from __future__ import annotations

import datetime
import zoneinfo

import pytest

from ical.availability import Availability, Available, BusyType
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.types import Frequency, Recur


def test_busytype_values_and_rejection() -> None:
    """Test BusyType standard values, x-name extension, and FREE rejection."""
    assert BusyType("busy") == BusyType.BUSY
    assert BusyType("BUSY-UNAVAILABLE") == BusyType.BUSY_UNAVAILABLE
    assert BusyType("BUSY-TENTATIVE") == BusyType.BUSY_TENTATIVE
    assert BusyType("X-FOCUS") == "X-FOCUS"

    with pytest.raises(ValueError):
        BusyType("FREE")
    with pytest.raises(ValueError):
        BusyType("free")
    with pytest.raises(ValueError):
        BusyType("INVALID VALUE")


def test_availability_and_available_roundtrip() -> None:
    """Test programmatic Availability and Available serialization and parsing."""
    tz = zoneinfo.ZoneInfo("America/Montreal")
    cal = Calendar(
        availability=[
            Availability(
                uid="va-1",
                busytype=BusyType.BUSY,
                priority=1,
                dtstart=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=tz),
                dtend=datetime.datetime(2025, 5, 8, 0, 0, tzinfo=tz),
                summary="Work week",
                available=[
                    Available(
                        uid="av-1",
                        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=tz),
                        duration=datetime.timedelta(hours=8),
                        rrule=Recur(freq=Frequency.DAILY),
                        summary="Business hours",
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "BEGIN:VAVAILABILITY" in ics
    assert "BEGIN:AVAILABLE" in ics
    assert "BUSYTYPE:BUSY" in ics

    # Parse back with a matching VTIMEZONE
    vtz = (
        "BEGIN:VTIMEZONE\r\n"
        "TZID:America/Montreal\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:20071104T020000\r\n"
        "TZOFFSETFROM:-0400\r\n"
        "TZOFFSETTO:-0500\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
    )
    ics_with_tz = ics.replace("BEGIN:VAVAILABILITY", vtz + "BEGIN:VAVAILABILITY")
    parsed = IcsCalendarStream.calendar_from_ics(ics_with_tz)
    assert len(parsed.availability) == 1
    va = parsed.availability[0]
    assert va.uid == "va-1"
    assert va.busytype == BusyType.BUSY
    assert va.priority == 1
    assert len(va.available) == 1
    assert va.available[0].uid == "av-1"
    assert va.available[0].duration == datetime.timedelta(hours=8)


def test_availability_validation_errors() -> None:
    """Test RFC 7953 §3.1 validation errors on Availability."""
    utc_start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    utc_end = datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC)
    naive = datetime.datetime(2025, 5, 1, 9, 0)

    with pytest.raises(CalendarParseError, match="floating time"):
        Availability(dtstart=naive)

    with pytest.raises(CalendarParseError, match="both DTEND and DURATION"):
        Availability(
            dtstart=utc_start, dtend=utc_end, duration=datetime.timedelta(hours=8)
        )

    with pytest.raises(CalendarParseError, match="DURATION requires DTSTART"):
        Availability(duration=datetime.timedelta(hours=8))

    with pytest.raises(CalendarParseError, match="non-negative"):
        Availability(dtstart=utc_start, duration=datetime.timedelta(hours=-1))

    with pytest.raises(CalendarParseError, match="equal to or after DTSTART"):
        Availability(dtstart=utc_end, dtend=utc_start)


def test_available_validation_errors() -> None:
    """Test RFC 7953 §3.1 validation errors on Available."""
    utc_start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    utc_end = datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC)
    naive = datetime.datetime(2025, 5, 1, 9, 0)

    with pytest.raises(CalendarParseError, match="floating time"):
        Available(dtstart=naive)

    with pytest.raises(CalendarParseError, match="both DTEND and DURATION"):
        Available(
            dtstart=utc_start, dtend=utc_end, duration=datetime.timedelta(hours=8)
        )

    with pytest.raises(CalendarParseError, match="non-negative"):
        Available(dtstart=utc_start, duration=datetime.timedelta(hours=-1))

    with pytest.raises(CalendarParseError, match="equal to or after DTSTART"):
        Available(dtstart=utc_end, dtend=utc_start)


@pytest.mark.parametrize(
    "bad_block",
    [
        pytest.param(
            "BEGIN:VAVAILABILITY\r\n"
            "UID:va-bad-child\r\n"
            "DTSTAMP:20250501T000000Z\r\n"
            "BEGIN:VALARM\r\n"
            "ACTION:DISPLAY\r\n"
            "TRIGGER:-PT5M\r\n"
            "DESCRIPTION:Nope\r\n"
            "END:VALARM\r\n"
            "END:VAVAILABILITY\r\n",
            id="valarm-inside-vavailability",
        ),
        pytest.param(
            "BEGIN:VAVAILABILITY\r\n"
            "UID:va-bad-avail-child\r\n"
            "DTSTAMP:20250501T000000Z\r\n"
            "BEGIN:AVAILABLE\r\n"
            "UID:av-1\r\n"
            "DTSTAMP:20250501T000000Z\r\n"
            "DTSTART:20250501T090000Z\r\n"
            "BEGIN:VALARM\r\n"
            "ACTION:DISPLAY\r\n"
            "TRIGGER:-PT5M\r\n"
            "DESCRIPTION:Nope\r\n"
            "END:VALARM\r\n"
            "END:AVAILABLE\r\n"
            "END:VAVAILABILITY\r\n",
            id="valarm-inside-available",
        ),
    ],
)
def test_disallowed_nested_subcomponents_rejected(bad_block: str) -> None:
    """Test disallowed subcomponents inside VAVAILABILITY or AVAILABLE are rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        f"{bad_block}"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="Unsupported component"):
        IcsCalendarStream.calendar_from_ics(ics)
