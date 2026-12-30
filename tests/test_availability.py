"""Tests for RFC 7953 VAVAILABILITY, AVAILABLE, and BUSYTYPE components."""

from __future__ import annotations

import datetime
import zoneinfo

import pytest

from ical.availability import Availability, Available, BusyType, evaluate_freebusy
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event, EventStatus
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.parse_context import CompatOptions, allow_partial_parse, with_compat_options
from ical.store import EventStore
from ical.timezone import Timezone
from ical.types import Frequency, Period, Recur, RecurrenceId
from ical.types.period import FreeBusyType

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


def test_evaluate_freebusy_empty_calendar() -> None:
    """Test evaluating an empty calendar returns empty FreeBusy with requested window."""
    fb = Calendar().evaluate_freebusy(UTC_START, UTC_END)
    assert fb.uid
    assert fb.dtstamp is not None
    assert fb.dtstart == UTC_START
    assert fb.dtend == UTC_END
    assert fb.freebusy == []


@pytest.mark.parametrize(
    ("start", "end", "match"),
    [
        pytest.param(NAIVE_DT, UTC_END, "floating time", id="naive-start"),
        pytest.param(UTC_START, NAIVE_DT, "floating time", id="naive-end"),
        pytest.param(
            UTC_END,
            UTC_START,
            "end must be later than start",
            id="end-before-start",
        ),
        pytest.param(
            UTC_START,
            UTC_START,
            "end must be later than start",
            id="end-equals-start",
        ),
    ],
)
def test_evaluate_freebusy_rejects_invalid_window(
    start: datetime.datetime,
    end: datetime.datetime,
    match: str,
) -> None:
    """Test evaluate_freebusy rejects naive datetimes and end <= start."""
    with pytest.raises(ValueError, match=match):
        Calendar().evaluate_freebusy(start, end)


def test_evaluate_freebusy_recurring_available_carves_out_working_hours() -> None:
    """Test recurring AVAILABLE carves out free windows from unbounded VAVAILABILITY."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-work",
                available=[
                    Available(
                        uid="av-work",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 8, 0, tzinfo=datetime.UTC
                        ),
                        dtend=datetime.datetime(2025, 5, 1, 18, 0, tzinfo=datetime.UTC),
                        rrule=Recur(freq=Frequency.DAILY),
                    )
                ],
            )
        ]
    )
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 4, 0, 0, tzinfo=datetime.UTC),
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 3, 8, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 3, 18, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 4, 0, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
    ]


def test_evaluate_freebusy_bounded_duration_and_out_of_window_availability() -> None:
    """Test bounded VAVAILABILITY with DURATION and skipping non-overlapping entries."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-outside",
                dtstart=datetime.datetime(2025, 4, 1, 0, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 4, 2, 0, 0, tzinfo=datetime.UTC),
            ),
            Availability(
                uid="va-bounded",
                busytype=BusyType.BUSY,
                dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                duration=datetime.timedelta(hours=4),
            ),
        ]
    )
    fb = evaluate_freebusy(UTC_START, UTC_END, availability=cal.availability)
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        )
    ]


def test_evaluate_freebusy_priority_override_and_free_carveout() -> None:
    """Test higher-priority VAVAILABILITY overrides lower priority, including FREE carveouts."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-low",
                priority=5,
                busytype=BusyType.BUSY_UNAVAILABLE,
            ),
            Availability(
                uid="va-high",
                priority=1,
                busytype=BusyType.BUSY,
                dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
                available=[
                    Available(
                        uid="av-open",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 11, 0, tzinfo=datetime.UTC
                        ),
                        duration=datetime.timedelta(hours=2),
                    )
                ],
            ),
        ]
    )
    fb = cal.evaluate_freebusy(UTC_START, UTC_END)
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
    ]


def test_evaluate_freebusy_equal_priority_tie_breaking() -> None:
    """Test equal-priority VAVAILABILITY follows BUSY > BUSY-UNAVAILABLE > BUSY-TENTATIVE > X > FREE."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-custom",
                priority=2,
                busytype=BusyType("X-FOCUS"),
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
            ),
            Availability(
                uid="va-tentative",
                priority=2,
                busytype=BusyType.BUSY_TENTATIVE,
                dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC),
            ),
            Availability(
                uid="va-unavail",
                priority=2,
                busytype=BusyType.BUSY_UNAVAILABLE,
                dtstart=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
            ),
            Availability(
                uid="va-busy-with-free",
                priority=2,
                busytype=BusyType.BUSY,
                dtstart=datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC),
                available=[
                    Available(
                        uid="av-free",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 13, 0, tzinfo=datetime.UTC
                        ),
                        dtend=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
                    )
                ],
            ),
        ]
    )
    fb = cal.evaluate_freebusy(UTC_START, UTC_END)
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType("X-FOCUS"),
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_TENTATIVE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        ),
    ]


def test_evaluate_freebusy_available_exdate_and_rdate() -> None:
    """Test AVAILABLE EXDATE (including on Period RDATE), datetime/Period RDATE, and zero duration."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-1",
                available=[
                    # Recurring daily 09:00-11:00; May 2 excluded via EXDATE,
                    # plus an excluded Period RDATE and an active datetime/Period RDATE.
                    Available(
                        uid="av-series",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 9, 0, tzinfo=datetime.UTC
                        ),
                        duration=datetime.timedelta(hours=2),
                        rrule=Recur(freq=Frequency.DAILY, count=2),
                        exdate=[
                            datetime.datetime(2025, 5, 2, 9, 0, tzinfo=datetime.UTC),
                            datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
                        ],
                        rdate=[
                            datetime.datetime(2025, 5, 2, 14, 0, tzinfo=datetime.UTC),
                            Period(
                                start=datetime.datetime(
                                    2025, 5, 2, 11, 0, tzinfo=datetime.UTC
                                ),
                                duration=datetime.timedelta(hours=1),
                            ),
                            Period(
                                start=datetime.datetime(
                                    2025, 5, 2, 17, 0, tzinfo=datetime.UTC
                                ),
                                duration=datetime.timedelta(hours=1),
                            ),
                        ],
                    ),
                    # Non-recurring single AVAILABLE excluded by its own EXDATE
                    Available(
                        uid="av-excluded",
                        dtstart=datetime.datetime(
                            2025, 5, 2, 10, 0, tzinfo=datetime.UTC
                        ),
                        duration=datetime.timedelta(hours=1),
                        exdate=[
                            datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC)
                        ],
                    ),
                    # Zero-duration AVAILABLE (no dtend/duration) carves nothing
                    Available(
                        uid="av-zero",
                        dtstart=datetime.datetime(
                            2025, 5, 2, 12, 0, tzinfo=datetime.UTC
                        ),
                    ),
                ],
            )
        ]
    )
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 2, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 2, 0, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 2, 14, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 2, 16, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 2, 17, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 2, 18, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
    ]


def test_evaluate_freebusy_available_recurrence_id_override() -> None:
    """Test AVAILABLE RECURRENCE-ID replaces the original recurring instance."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-1",
                available=[
                    Available(
                        uid="av-series",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 9, 0, tzinfo=datetime.UTC
                        ),
                        duration=datetime.timedelta(hours=2),
                        rrule=Recur(freq=Frequency.DAILY, count=3),
                    ),
                    Available(
                        uid="av-series",
                        recurrence_id=RecurrenceId.from_value(
                            datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC)
                        ),
                        dtstart=datetime.datetime(
                            2025, 5, 3, 11, 0, tzinfo=datetime.UTC
                        ),
                        dtend=datetime.datetime(2025, 5, 3, 13, 0, tzinfo=datetime.UTC),
                    ),
                ],
            )
        ]
    )
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 4, 0, 0, tzinfo=datetime.UTC),
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 3, 11, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 3, 13, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 4, 0, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
    ]


def test_evaluate_freebusy_dst_transition() -> None:
    """Test TZID-qualified recurring AVAILABLE across America/Montreal spring-forward DST."""
    tz = zoneinfo.ZoneInfo("America/Montreal")
    # 2025-03-09 is spring-forward in America/Montreal (EST -05:00 -> EDT -04:00 at 02:00)
    cal = Calendar(
        timezones=[Timezone.from_tzif("America/Montreal")],
        availability=[
            Availability(
                uid="va-dst",
                available=[
                    Available(
                        uid="av-dst",
                        dtstart=datetime.datetime(2025, 3, 8, 9, 0, tzinfo=tz),
                        duration=datetime.timedelta(hours=8),
                        rrule=Recur(freq=Frequency.DAILY, count=2),
                    )
                ],
            )
        ],
    )
    # On 2025-03-09, 09:00-17:00 EDT is 13:00Z-21:00Z (not 14:00Z-22:00Z as in EST)
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 3, 9, 5, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 3, 10, 4, 0, tzinfo=datetime.UTC),
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 3, 9, 5, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 3, 9, 13, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
        Period(
            start=datetime.datetime(2025, 3, 9, 21, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 3, 10, 4, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        ),
    ]


def test_evaluate_freebusy_huge_available_span_does_not_overflow() -> None:
    """Test recurring AVAILABLE with a multi-millennium span clamps search_start safely."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-huge",
                available=[
                    Available(
                        uid="av-huge",
                        dtstart=datetime.datetime(
                            2025, 1, 1, 0, 0, tzinfo=datetime.UTC
                        ),
                        dtend=datetime.datetime(5000, 1, 1, 0, 0, tzinfo=datetime.UTC),
                        rrule=Recur(freq=Frequency.YEARLY),
                    )
                ],
            )
        ]
    )
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 2, 0, 0, tzinfo=datetime.UTC),
    )
    assert fb.freebusy == []


def test_evaluate_freebusy_all_day_event_anchors_in_start_tzinfo() -> None:
    """Test all-day VEVENT defaults to start.tzinfo when tzinfo is not specified."""
    tz = zoneinfo.ZoneInfo("America/Los_Angeles")
    cal = Calendar(
        events=[
            Event(
                uid="ev-ooo",
                summary="Out of Office",
                dtstart=datetime.date(2025, 5, 3),
                dtend=datetime.date(2025, 5, 4),
            )
        ]
    )
    # 2025-05-03 in America/Los_Angeles (PDT, UTC-7) is 2025-05-03T07:00Z..2025-05-04T07:00Z
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 2, 0, 0, tzinfo=tz),
        datetime.datetime(2025, 5, 5, 0, 0, tzinfo=tz),
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 3, 7, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 4, 7, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        )
    ]


def test_evaluate_freebusy_all_day_event_explicit_tzinfo() -> None:
    """Test explicit tzinfo anchors all-day VEVENTs independently of UTC query bounds."""
    tz = zoneinfo.ZoneInfo("America/Los_Angeles")
    cal = Calendar(
        events=[
            Event(
                uid="ev-ooo",
                summary="Out of Office",
                dtstart=datetime.date(2025, 5, 3),
                dtend=datetime.date(2025, 5, 4),
            )
        ]
    )
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 2, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 5, 0, 0, tzinfo=datetime.UTC),
        tzinfo=tz,
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 3, 7, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 4, 7, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        )
    ]


def test_evaluate_freebusy_floating_datetime_event_anchors_in_tzinfo() -> None:
    """Test floating DATE-TIME VEVENT is anchored in tzinfo."""
    tz = zoneinfo.ZoneInfo("America/Los_Angeles")
    cal = Calendar(
        events=[
            Event(
                uid="ev-floating",
                summary="Local Standup",
                dtstart=datetime.datetime(2025, 5, 3, 9, 0),
                dtend=datetime.datetime(2025, 5, 3, 10, 0),
            )
        ]
    )
    # 09:00-10:00 PDT (UTC-7) is 16:00Z-17:00Z
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 4, 0, 0, tzinfo=datetime.UTC),
        tzinfo=tz,
    )
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 3, 16, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 3, 17, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        )
    ]


def test_evaluate_freebusy_huge_duration_clamps_to_query_end() -> None:
    """Test huge DURATION on Availability and Available clamps safely without OverflowError."""
    huge = datetime.timedelta(days=3_650_000)
    cal = Calendar(
        availability=[
            Availability(
                uid="va-huge-dur",
                dtstart=datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC),
                duration=huge,
                available=[
                    Available(
                        uid="av-huge-dur",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 12, 0, tzinfo=datetime.UTC
                        ),
                        duration=huge,
                    )
                ],
            )
        ]
    )
    fb = cal.evaluate_freebusy(UTC_START, UTC_END)
    assert fb.freebusy == [
        Period(
            start=UTC_START,
            end=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_UNAVAILABLE,
        )
    ]


def test_evaluate_freebusy_vevent_and_vfreebusy_overlays() -> None:
    """Test VEVENT (TRANSP/STATUS) and VFREEBUSY (FREE ignored) overlay rules."""
    cal = Calendar(
        events=[
            Event(
                uid="ev-busy",
                summary="Confirmed",
                dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
            ),
            Event(
                uid="ev-tentative",
                summary="Maybe",
                status=EventStatus.TENTATIVE,
                dtstart=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
            ),
            Event(
                uid="ev-transparent",
                summary="Reminder",
                transparency="TRANSPARENT",
                dtstart=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC),
            ),
            Event(
                uid="ev-cancelled",
                summary="Cancelled",
                status=EventStatus.CANCELLED,
                dtstart=datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
            ),
        ],
        freebusy=[
            FreeBusy(
                uid="fb-in",
                freebusy=[
                    Period(
                        start=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
                        end=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
                        free_busy_type=FreeBusyType.FREE,
                    ),
                    Period(
                        start=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
                        end=datetime.datetime(2025, 5, 1, 16, 0, tzinfo=datetime.UTC),
                        free_busy_type=FreeBusyType.BUSY,
                    ),
                ],
            )
        ],
    )
    fb = cal.evaluate_freebusy(UTC_START, UTC_END)
    assert fb.freebusy == [
        Period(
            start=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY_TENTATIVE,
        ),
        Period(
            start=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2025, 5, 1, 16, 0, tzinfo=datetime.UTC),
            free_busy_type=FreeBusyType.BUSY,
        ),
    ]


def test_evaluate_freebusy_strips_all_user_metadata() -> None:
    """Test RFC 7953 §9 privacy stripping on generated FreeBusy and serialized ICS."""
    cal = Calendar(
        availability=[
            Availability(
                uid="va-private",
                summary="Private medical leave",
                description="Confidential details",
                location="Clinic Room 4",
                comment=["Internal note"],
                contacts=["Dr. Smith"],
                categories=["MEDICAL"],
                available=[
                    Available(
                        uid="av-private",
                        dtstart=datetime.datetime(
                            2025, 5, 1, 12, 0, tzinfo=datetime.UTC
                        ),
                        duration=datetime.timedelta(hours=1),
                        summary="Quick check-in",
                        location="Home",
                    )
                ],
            )
        ]
    )
    fb = cal.evaluate_freebusy(UTC_START, UTC_END)
    ics = IcsCalendarStream.calendar_to_ics(Calendar(freebusy=[fb]))
    for secret in (
        "Private medical leave",
        "Confidential details",
        "Clinic Room 4",
        "Internal note",
        "Dr. Smith",
        "MEDICAL",
        "Quick check-in",
        "SUMMARY",
        "LOCATION",
        "DESCRIPTION",
        "COMMENT",
        "CONTACT",
        "CATEGORIES",
    ):
        assert secret not in ics


def test_availability_rejects_unsupported_rscale_available_override() -> None:
    """VAVAILABILITY rejects AVAILABLE overrides paired with an unexpandable RSCALE master."""
    master = Available(
        uid="av-unsup-1",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 17, 0, tzinfo=datetime.UTC),
        rrule=Recur(freq=Frequency.YEARLY, rscale="X-UNSUP"),
    )
    override = Available(
        uid="av-unsup-1",
        dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 16, 0, tzinfo=datetime.UTC),
        recurrence_id=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
    )
    with pytest.raises(CalendarParseError, match="Unsupported RSCALE"):
        Availability(uid="va-unsup", available=[master, override])
    standalone = Availability(uid="va-unsup", available=[master])
    assert len(standalone.available) == 1
