"""Tests for RFC 7953 VAVAILABILITY, AVAILABLE, and BUSYTYPE components."""

from __future__ import annotations

import datetime
import zoneinfo

import pytest

from ical.availability import Availability, Available, BusyType
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parse_context import CompatOptions, allow_partial_parse, with_compat_options
from ical.store import EventStore
from ical.timezone import Timezone
from ical.types import Frequency, Period, Recur, RecurrenceId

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
    start = datetime.datetime(2025, 5, 1, 0, 0, tzinfo=tz)
    end = datetime.datetime(2025, 5, 8, 0, 0, tzinfo=tz)
    avail_start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=tz)
    cal = Calendar(
        timezones=[Timezone.from_tzif("America/Montreal")],
        availability=[
            Availability(
                uid="va-1",
                busytype=BusyType.BUSY,
                priority=1,
                dtstart=start,
                dtend=end,
                summary="Work week",
                available=[
                    Available(
                        uid="av-1",
                        dtstart=avail_start,
                        duration=datetime.timedelta(hours=8),
                        rrule=Recur(freq=Frequency.DAILY),
                        summary="Business hours",
                    )
                ],
            )
        ],
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "BEGIN:VAVAILABILITY" in ics
    assert "BEGIN:AVAILABLE" in ics
    assert "BUSYTYPE:BUSY" in ics

    with with_compat_options(CompatOptions.strict()):
        parsed = IcsCalendarStream.calendar_from_ics(ics)
    assert len(parsed.availability) == 1
    va = parsed.availability[0]
    assert va.uid == "va-1"
    assert va.busytype == BusyType.BUSY
    assert va.priority == 1
    assert va.dtstart == start
    assert va.dtend == end
    assert va.summary == "Work week"
    assert len(va.available) == 1
    av = va.available[0]
    assert av.uid == "av-1"
    assert av.dtstart == avail_start
    assert av.duration == datetime.timedelta(hours=8)
    assert av.rrule == Recur(freq=Frequency.DAILY)
    assert av.summary == "Business hours"


def test_busytype_extension_roundtrip() -> None:
    """Test x-name BUSYTYPE extension round-trips through ICS."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-ext",
                busytype=BusyType("X-FOCUS"),
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "BUSYTYPE:X-FOCUS" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    assert parsed.availability[0].busytype == "X-FOCUS"


def test_availability_dtend_without_dtstart() -> None:
    """Test Availability allows DTEND without DTSTART (unbounded start)."""
    va = Availability(uid="va-end-only", dtend=UTC_END)
    assert va.dtstart is None
    assert va.dtend == UTC_END


def test_available_rdate_period_roundtrip() -> None:
    """Test Available RDATE with Period preserves VALUE=PERIOD on serialization."""
    period = Period(
        start=datetime.datetime(2025, 5, 2, 9, 0, tzinfo=datetime.UTC),
        duration=datetime.timedelta(hours=1),
    )
    cal = Calendar(
        availability=[
            Availability(
                uid="va-rdate",
                available=[
                    Available(
                        uid="av-rdate",
                        dtstart=UTC_START,
                        duration=datetime.timedelta(hours=1),
                        rdate=[
                            datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC),
                            period,
                        ],
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "RDATE;VALUE=PERIOD:20250502T090000Z/PT1H" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    assert parsed.availability[0].available[0].rdate == [
        datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC),
        period,
    ]


def test_availability_rejects_floating_dtstart() -> None:
    """Test Availability rejects naive/floating DTSTART."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Availability(dtstart=NAIVE_DT)


def test_availability_rejects_floating_dtend() -> None:
    """Test Availability rejects naive/floating DTEND."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Availability(dtend=NAIVE_DT)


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


def test_available_rejects_floating_dtend() -> None:
    """Test Available rejects naive/floating DTEND."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Available(dtstart=UTC_START, dtend=NAIVE_DT)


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


def test_available_rejects_floating_exdate() -> None:
    """Test Available rejects naive/floating EXDATE."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Available(dtstart=UTC_START, exdate=[NAIVE_DT])


def test_available_rejects_floating_rdate() -> None:
    """Test Available rejects naive/floating RDATE datetime."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Available(dtstart=UTC_START, rdate=[NAIVE_DT])


def test_available_rejects_floating_rdate_period() -> None:
    """Test Available rejects naive/floating RDATE Period."""
    with pytest.raises(CalendarParseError, match="floating time"):
        Available(
            dtstart=UTC_START,
            rdate=[Period(start=NAIVE_DT, duration=datetime.timedelta(hours=1))],
        )


def test_available_rejects_floating_recurrence_id() -> None:
    """Test Available rejects naive/floating RECURRENCE-ID."""
    with pytest.raises(CalendarParseError, match="RECURRENCE-ID"):
        Available(dtstart=UTC_START, recurrence_id=RecurrenceId.from_value(NAIVE_DT))


def test_available_rejects_date_recurrence_id() -> None:
    """Test Available rejects DATE-only RECURRENCE-ID."""
    with pytest.raises(CalendarParseError, match="RECURRENCE-ID"):
        Available(
            dtstart=UTC_START,
            recurrence_id=RecurrenceId.from_value(datetime.date(2025, 5, 2)),
        )


def test_available_rrule_until_normalized_to_utc() -> None:
    """Test Available aligns RRULE UNTIL to UTC against aware DTSTART."""
    avail = Available(
        dtstart=UTC_START,
        rrule=Recur(
            freq=Frequency.DAILY,
            until=datetime.datetime(2025, 5, 10, 9, 0),
        ),
    )
    assert avail.rrule is not None
    assert avail.rrule.until == datetime.datetime(
        2025, 5, 10, 9, 0, tzinfo=datetime.UTC
    )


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
def test_disallowed_nested_subcomponents_rejected_strict(bad_block: str) -> None:
    """Test strict mode rejects disallowed subcomponents inside VAVAILABILITY/AVAILABLE."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        f"{bad_block}"
        "END:VCALENDAR\r\n"
    )
    with (
        with_compat_options(CompatOptions.strict()),
        pytest.raises(CalendarParseError, match="Unsupported component"),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


def test_availability_partial_parse_isolates_invalid_component() -> None:
    """Test allow_partial_parse skips an invalid VAVAILABILITY without dropping valid events."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:va-bad\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "BUSYTYPE:FREE\r\n"
        "END:VAVAILABILITY\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-ok\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250501T100000Z\r\n"
        "DTEND:20250501T110000Z\r\n"
        "SUMMARY:Still here\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with allow_partial_parse():
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.availability == []
    assert [ev.uid for ev in cal.events] == ["ev-ok"]


def test_availability_strict_rejects_missing_uid() -> None:
    """Test strict mode rejects VAVAILABILITY without UID."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "END:VAVAILABILITY\r\n"
        "END:VCALENDAR\r\n"
    )
    with (
        with_compat_options(CompatOptions.strict()),
        pytest.raises(CalendarParseError, match="UID"),
    ):
        IcsCalendarStream.calendar_from_ics(ics)


def test_event_store_retains_vtimezone_used_by_availability() -> None:
    """Test EventStore does not prune a VTIMEZONE still referenced by Availability."""
    tz_va = zoneinfo.ZoneInfo("America/Montreal")
    tz_av = zoneinfo.ZoneInfo("Europe/Berlin")
    cal = Calendar(
        timezones=[
            Timezone.from_tzif("America/Montreal"),
            Timezone.from_tzif("Europe/Berlin"),
        ],
        events=[
            Event(
                uid="ev-1",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=tz_va),
                dtend=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=tz_va),
            ),
            Event(
                uid="ev-2",
                summary="Berlin Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=tz_av),
                dtend=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=tz_av),
            ),
        ],
        availability=[
            Availability(
                uid="va-1",
                dtstart=datetime.datetime(2025, 5, 1, 0, 0, tzinfo=tz_va),
                available=[
                    Available(
                        uid="av-1",
                        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=tz_av),
                        duration=datetime.timedelta(hours=8),
                        recurrence_id=RecurrenceId.from_value(
                            datetime.datetime(2025, 5, 2, 9, 0, tzinfo=tz_av)
                        ),
                        rdate=[
                            datetime.datetime(2025, 5, 3, 9, 0, tzinfo=tz_av),
                            Period(
                                start=datetime.datetime(2025, 5, 4, 9, 0, tzinfo=tz_av),
                                duration=datetime.timedelta(hours=1),
                            ),
                        ],
                        exdate=[datetime.datetime(2025, 5, 5, 9, 0, tzinfo=tz_av)],
                    )
                ],
            )
        ],
    )
    store = EventStore(cal)
    store.delete("ev-1")
    store.delete("ev-2")
    assert {tz.tz_id for tz in cal.timezones} == {"America/Montreal", "Europe/Berlin"}
