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

UTC_START = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
UTC_END = datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC)
NAIVE_DT = datetime.datetime(2025, 5, 1, 9, 0)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("busy", BusyType.BUSY, id="busy-lowercase"),
        pytest.param(
            "BUSY-UNAVAILABLE", BusyType.BUSY_UNAVAILABLE, id="busy-unavailable"
        ),
        pytest.param("BUSY-TENTATIVE", BusyType.BUSY_TENTATIVE, id="busy-tentative"),
        pytest.param("X-FOCUS", "X-FOCUS", id="x-name-extension"),
    ],
)
def test_busytype_valid_values(raw: str, expected: str) -> None:
    """Test BusyType accepts standard and extension values."""
    assert BusyType(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("FREE", id="free-uppercase"),
        pytest.param("free", id="free-lowercase"),
        pytest.param("INVALID VALUE", id="invalid-token"),
    ],
)
def test_busytype_rejects_invalid_values(raw: str) -> None:
    """Test BusyType rejects FREE and malformed tokens."""
    with pytest.raises(ValueError):
        BusyType(raw)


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


def test_availability_rejects_floating_dtstart() -> None:
    """Test Availability rejects naive/floating DTSTART."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Availability(dtstart=NAIVE_DT)


def test_availability_rejects_dtend_and_duration() -> None:
    """Test Availability rejects specifying both DTEND and DURATION."""
    with pytest.raises(CalendarParseError, match="both DTEND and DURATION"):
        Availability(
            dtstart=UTC_START, dtend=UTC_END, duration=datetime.timedelta(hours=8)
        )


def test_availability_rejects_duration_without_dtstart() -> None:
    """Test Availability rejects DURATION when DTSTART is omitted."""
    with pytest.raises(CalendarParseError, match="DURATION requires DTSTART"):
        Availability(duration=datetime.timedelta(hours=8))


def test_availability_rejects_negative_duration() -> None:
    """Test Availability rejects negative DURATION."""
    with pytest.raises(CalendarParseError, match="non-negative"):
        Availability(dtstart=UTC_START, duration=datetime.timedelta(hours=-1))


def test_availability_rejects_dtend_before_dtstart() -> None:
    """Test Availability rejects DTEND earlier than DTSTART."""
    with pytest.raises(CalendarParseError, match="equal to or after DTSTART"):
        Availability(dtstart=UTC_END, dtend=UTC_START)


def test_available_rejects_floating_dtstart() -> None:
    """Test Available rejects naive/floating DTSTART."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Available(dtstart=NAIVE_DT)


def test_available_rejects_dtend_and_duration() -> None:
    """Test Available rejects specifying both DTEND and DURATION."""
    with pytest.raises(CalendarParseError, match="both DTEND and DURATION"):
        Available(
            dtstart=UTC_START, dtend=UTC_END, duration=datetime.timedelta(hours=8)
        )


def test_available_rejects_negative_duration() -> None:
    """Test Available rejects negative DURATION."""
    with pytest.raises(CalendarParseError, match="non-negative"):
        Available(dtstart=UTC_START, duration=datetime.timedelta(hours=-1))


def test_available_rejects_dtend_before_dtstart() -> None:
    """Test Available rejects DTEND earlier than DTSTART."""
    with pytest.raises(CalendarParseError, match="equal to or after DTSTART"):
        Available(dtstart=UTC_END, dtend=UTC_START)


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
