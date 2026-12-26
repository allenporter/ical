"""Tests for Free/Busy component."""

from __future__ import annotations

import datetime
import zoneinfo
from collections.abc import Generator
from unittest.mock import patch

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.parse_context import CompatOptions, with_compat_options
from ical.types import FreeBusyType, Period


@pytest.fixture(autouse=True)
def local_timezone() -> Generator[None, None, None]:
    """Fixture to set a local timezone to use during tests."""
    with patch(
        "ical.util.local_timezone", return_value=zoneinfo.ZoneInfo("America/Regina")
    ):
        yield


def test_empty() -> None:
    """Test that no fields are required."""
    freebusy = FreeBusy()
    assert not freebusy.sequence
    assert not freebusy.start
    assert not freebusy.start_datetime
    assert not freebusy.end
    assert not freebusy.end_datetime
    assert not freebusy.computed_duration


def test_freebusy() -> None:
    """Test a valid Journal object."""
    freebusy = FreeBusy(sequence=1)
    assert freebusy.sequence == 1


def test_start_datetime() -> None:
    """Test FreeBusy with a start datetime and no end."""

    freebusy = FreeBusy(
        start=datetime.datetime(2022, 8, 7, 5, 0, 0, tzinfo=datetime.UTC)
    )
    assert freebusy.start
    assert freebusy.start.isoformat() == "2022-08-07T05:00:00+00:00"
    assert freebusy.start_datetime
    assert freebusy.start_datetime.isoformat() == "2022-08-07T05:00:00+00:00"
    assert not freebusy.end
    assert not freebusy.end_datetime


def test_start_date() -> None:
    """Test FreeBusy with a start date and no end."""

    freebusy = FreeBusy(start=datetime.date(2022, 8, 7))
    assert freebusy.start is not None
    assert freebusy.start.isoformat() == "2022-08-07"
    # Use local timezone
    assert freebusy.start_datetime
    assert freebusy.start_datetime.isoformat() == "2022-08-07T06:00:00+00:00"

    assert not freebusy.end
    assert not freebusy.end_datetime


def test_start_end_date() -> None:
    """Test freebusy start date conversions."""

    freebusy = FreeBusy(start=datetime.date(2022, 8, 7), end=datetime.date(2022, 8, 10))
    assert freebusy.start
    assert freebusy.start.isoformat() == "2022-08-07"
    assert freebusy.end
    assert freebusy.end.isoformat() == "2022-08-10"
    assert freebusy.computed_duration == datetime.timedelta(days=3)

    # Use local timezone
    assert freebusy.start_datetime
    assert freebusy.start_datetime.isoformat() == "2022-08-07T06:00:00+00:00"
    assert freebusy.end_datetime
    assert freebusy.end_datetime.isoformat() == "2022-08-10T06:00:00+00:00"


def test_free_busy() -> None:
    """Test freebusy start date conversions."""
    freebusy = FreeBusy(
        start=datetime.date(2022, 8, 7),
        end=datetime.date(2022, 8, 10),
        freebusy=[
            Period(
                start=datetime.datetime(2022, 8, 7, 5, 0, 0, tzinfo=datetime.UTC),
                duration=datetime.timedelta(hours=2),
                FBTYPE=FreeBusyType.BUSY,
            ),
            Period(
                start=datetime.datetime(2022, 8, 7, 10, 0, 0, tzinfo=datetime.UTC),
                duration=datetime.timedelta(minutes=30),
                FBTYPE=FreeBusyType.BUSY,
            ),
        ],
    )
    assert freebusy.start
    assert freebusy.start.isoformat() == "2022-08-07"
    assert freebusy.end
    assert freebusy.end.isoformat() == "2022-08-10"
    assert len(freebusy.freebusy) == 2


def test_free_busy_requires_utc() -> None:
    """Test freebusy start date conversions."""
    with pytest.raises(
        CalendarParseError, match=r"Freebusy time must be in UTC format.*"
    ):
        FreeBusy(
            start=datetime.date(2022, 8, 7),
            end=datetime.date(2022, 8, 10),
            freebusy=[
                Period(
                    start=datetime.datetime(2022, 8, 7, 5, 0, 0),
                    duration=datetime.timedelta(hours=2),
                    FBTYPE=FreeBusyType.BUSY,
                ),
            ],
        )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {
                "start": datetime.datetime(2022, 8, 7, 5, 0, 0),
                "end": datetime.datetime(2022, 8, 7, 6, 0, 0, tzinfo=datetime.UTC),
            },
            "Freebusy start time must be in UTC format",
            id="naive-start",
        ),
        pytest.param(
            {
                "start": datetime.datetime(2022, 8, 7, 5, 0, 0, tzinfo=datetime.UTC),
                "end": datetime.datetime(
                    2022, 8, 7, 6, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
                ),
            },
            "Freebusy end time must be in UTC format",
            id="non-utc-end",
        ),
        pytest.param(
            {
                "start": datetime.date(2022, 8, 7),
                "end": datetime.datetime(2022, 8, 8, 0, 0, 0, tzinfo=datetime.UTC),
            },
            "Freebusy start and end must both be date or both be datetime",
            id="date-vs-datetime",
        ),
        pytest.param(
            {
                "start": datetime.datetime(
                    2025, 1, 15, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("Europe/London")
                ),
                "end": datetime.datetime(
                    2025, 1, 15, 10, 0, 0, tzinfo=zoneinfo.ZoneInfo("Europe/London")
                ),
            },
            "Freebusy start time must be in UTC format",
            id="zero-offset-non-utc-zoneinfo",
        ),
        pytest.param(
            {
                "start": datetime.datetime(2022, 8, 7, 6, 0, 0, tzinfo=datetime.UTC),
                "end": datetime.datetime(2022, 8, 7, 5, 0, 0, tzinfo=datetime.UTC),
            },
            "must be later than start time",
            id="inverted-datetimes",
        ),
        pytest.param(
            {
                "start": datetime.datetime(2022, 8, 7, 5, 0, 0, tzinfo=datetime.UTC),
                "end": datetime.datetime(2022, 8, 7, 5, 0, 0, tzinfo=datetime.UTC),
            },
            "must be later than start time",
            id="equal-datetimes",
        ),
        pytest.param(
            {
                "start": datetime.date(2022, 8, 10),
                "end": datetime.date(2022, 8, 7),
            },
            "must be later than start time",
            id="inverted-dates",
        ),
    ],
)
def test_freebusy_dtstart_dtend_validation(
    kwargs: dict[str, datetime.date | datetime.datetime],
    match: str,
) -> None:
    """FreeBusy validates dtstart/dtend UTC, type parity, and ordering (#705)."""
    with pytest.raises(CalendarParseError, match=match):
        FreeBusy(**kwargs)


@pytest.mark.parametrize(
    ("period", "match"),
    [
        pytest.param(
            Period(
                start=datetime.datetime(2025, 1, 15, 9, 0, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(
                    2025, 1, 15, 10, 0, 0, tzinfo=zoneinfo.ZoneInfo("UTC")
                ),
            ),
            r"Freebusy time must be in UTC format",
            id="end-zoneinfo-utc",
        ),
        pytest.param(
            Period(
                start=datetime.datetime(
                    2025, 1, 15, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("Europe/London")
                ),
                end=datetime.datetime(
                    2025, 1, 15, 10, 0, 0, tzinfo=zoneinfo.ZoneInfo("Europe/London")
                ),
            ),
            r"Freebusy time must be in UTC format",
            id="zero-offset-london-winter",
        ),
        pytest.param(
            Period(
                start=datetime.datetime(2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 9, 0, 0, tzinfo=datetime.UTC),
            ),
            r"Freebusy period end must be later than start",
            id="inverted-period",
        ),
        pytest.param(
            Period(
                start=datetime.datetime(2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC),
            ),
            r"Freebusy period end must be later than start",
            id="zero-length-period-end",
        ),
        pytest.param(
            Period(
                start=datetime.datetime(2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC),
                duration=datetime.timedelta(0),
            ),
            r"Freebusy period duration must be positive",
            id="zero-duration-period",
        ),
        pytest.param(
            Period(
                start=datetime.datetime(2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC),
                duration=datetime.timedelta(minutes=-30),
            ),
            r"Freebusy period duration must be positive",
            id="negative-duration-period",
        ),
    ],
)
def test_freebusy_period_validation(period: Period, match: str) -> None:
    """FreeBusy rejects non-UTC and non-positive FREEBUSY periods (#705)."""
    with pytest.raises(CalendarParseError, match=match):
        FreeBusy(freebusy=[period])


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("X-CUSTOM", FreeBusyType.BUSY),
        ("OTHER-1", FreeBusyType.BUSY),
        ("free", FreeBusyType.FREE),
        ("Busy-Tentative", FreeBusyType.BUSY_TENTATIVE),
    ],
)
def test_freebusy_type_parameter(token: str, expected: FreeBusyType) -> None:
    """Unknown FBTYPE tokens count as BUSY under RFC 5545 section 3.2.9."""
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\nUID:1\r\nDTSTAMP:20260101T000000Z\r\n"
        f"FREEBUSY;FBTYPE={token}:20260101T000000Z/PT1H\r\n"
        "END:VFREEBUSY\r\nEND:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.freebusy[0].freebusy[0].free_busy_type == expected
    assert f"FREEBUSY;FBTYPE={expected}:20260101T000000Z/PT1H" in (
        IcsCalendarStream.calendar_to_ics(calendar)
    )


def test_freebusy_ics_roundtrip_and_tzid_rejection() -> None:
    """VFREEBUSY round-trips UTC periods and rejects TZID even at 0 offset (#705)."""
    cal = Calendar(
        freebusy=[
            FreeBusy(
                uid="fb-1",
                start=datetime.datetime(2025, 5, 1, 8, 0, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 12, 0, 0, tzinfo=datetime.UTC),
                freebusy=[
                    Period(
                        start=datetime.datetime(
                            2025, 5, 1, 9, 0, 0, tzinfo=datetime.UTC
                        ),
                        end=datetime.datetime(
                            2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC
                        ),
                    )
                ],
            )
        ]
    )
    assert cal.freebusy[0].computed_duration == datetime.timedelta(hours=4)
    ics = IcsCalendarStream.calendar_to_ics(cal)
    rt = IcsCalendarStream.calendar_from_ics(ics)
    assert rt.freebusy[0].computed_duration == datetime.timedelta(hours=4)
    assert rt.freebusy[0].freebusy[0].end == datetime.datetime(
        2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC
    )

    bad_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-bad\r\n"
        "DTSTAMP:20250115T000000Z\r\n"
        "DTSTART;TZID=Europe/London:20250115T090000\r\n"
        "DTEND;TZID=Europe/London:20250115T100000\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(
        CalendarParseError, match="Freebusy start time must be in UTC format"
    ):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.parametrize(
    "param",
    [
        pytest.param('CN="Bob"', id="cn"),
        pytest.param("CUTYPE=INDIVIDUAL", id="cutype"),
        pytest.param('DELEGATED-FROM="mailto:a@example.com"', id="delegated-from"),
        pytest.param('DELEGATED-TO="mailto:a@example.com"', id="delegated-to"),
        pytest.param('DIR="ldap://example.com"', id="dir"),
        pytest.param('MEMBER="mailto:g@example.com"', id="member"),
        pytest.param("PARTSTAT=ACCEPTED", id="partstat"),
        pytest.param("ROLE=REQ-PARTICIPANT", id="role"),
        pytest.param("RSVP=FALSE", id="rsvp"),
        pytest.param('SENT-BY="mailto:a@example.com"', id="sent-by"),
    ],
)
def test_freebusy_attendee_rejects_group_scheduling_params(param: str) -> None:
    """RFC 5545 §3.8.4.1 forbids group-scheduling parameters on VFREEBUSY ATTENDEE."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-att-param\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        f"ATTENDEE;{param}:mailto:bob@example.com\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="not permitted in VFREEBUSY"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_freebusy_attendee_allows_language_param() -> None:
    """LANGUAGE remains allowed on VFREEBUSY ATTENDEE per RFC 5545 §3.8.4.1."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-att-lang\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ATTENDEE;LANGUAGE=en:mailto:bob@example.com\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.freebusy[0].attendees[0].language == "en"


def test_freebusy_attendee_compat_mode_allows_group_scheduling_params() -> None:
    """Compat mode allows group-scheduling parameters on VFREEBUSY ATTENDEE."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-att-compat\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        'ATTENDEE;ROLE=REQ-PARTICIPANT;CN="Bob":mailto:bob@example.com\r\n'
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    with with_compat_options(CompatOptions(allow_nonstandard_attendees=True)):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.freebusy[0].attendees[0].common_name == "Bob"
    assert cal.freebusy[0].attendees[0].role == "REQ-PARTICIPANT"
