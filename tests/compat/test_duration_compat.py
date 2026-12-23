"""Tests for non-conforming duration string compatibility layer."""

import datetime
import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.compat import duration_compat, enable_compat_mode
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty
from ical.types.duration import DurationEncoder

INVALID_DURATION_ICS = """BEGIN:VCALENDAR
PRODID:-//Example//EN
VERSION:2.0
BEGIN:VEVENT
UID:test-duration-p1h
DTSTART:20260805T100000Z
DURATION:P1H
SUMMARY:Event with non-standard duration
END:VEVENT
END:VCALENDAR"""


def test_duration_missing_t_parsing_fail() -> None:
    """Test that parsing fails in strict mode for DURATION missing T separator."""
    with pytest.raises(
        CalendarParseError,
        match=r"Expected value to match DURATION pattern: P1H",
    ):
        IcsCalendarStream.calendar_from_ics(INVALID_DURATION_ICS)


def test_duration_missing_t_parsing_compat_mode() -> None:
    """Test that parsing succeeds in compat mode for DURATION missing T separator."""
    with enable_compat_mode(INVALID_DURATION_ICS) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert len(calendar.events) == 1
    event = calendar.events[0]
    assert event.duration == datetime.timedelta(hours=1)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("P1H", datetime.timedelta(hours=1)),
        ("P30M", datetime.timedelta(minutes=30)),
        ("P45S", datetime.timedelta(seconds=45)),
        ("P1H30M", datetime.timedelta(hours=1, minutes=30)),
        ("P1D2H30M", datetime.timedelta(days=1, hours=2, minutes=30)),
        ("-P15M", datetime.timedelta(minutes=-15)),
        ("-P1DT", datetime.timedelta(days=-1)),
        ("P1DT", datetime.timedelta(days=1)),
        ("-P2WT", datetime.timedelta(weeks=-2)),
        ("-P0DT-8H-30M", datetime.timedelta(hours=-8, minutes=-30)),
        ("-PT-15M", datetime.timedelta(minutes=-15)),
        ("-P-1DT-2H", datetime.timedelta(days=-1, hours=-2)),
    ],
)
def test_duration_direct_compat(value: str, expected: datetime.timedelta) -> None:
    """Test that parsing non-conforming durations directly succeeds when duration_compat is enabled."""
    # Fails in strict mode
    with pytest.raises(ValueError, match="Expected value to match DURATION pattern"):
        DurationEncoder.__parse_property_value__(
            ParsedProperty(name="DURATION", value=value)
        )

    # Succeeds with compat manager
    with duration_compat.enable_duration_compat():
        result = DurationEncoder.__parse_property_value__(
            ParsedProperty(name="DURATION", value=value)
        )
        assert result == expected


@pytest.mark.parametrize(
    "invalid_value",
    [
        "-P",
        "+P",
        "PT",
        "-PT",
        "+PT",
        "P0DT-8H",
        "+P0DT-8H",
        "P1DT-2H",
    ],
)
def test_duration_invalid_even_in_compat_mode(invalid_value: str) -> None:
    """Test that signed bare P, bare PT, and negative components in positive durations still fail."""
    with (
        duration_compat.enable_duration_compat(),
        pytest.raises(ValueError, match="Expected value to match DURATION pattern"),
    ):
        DurationEncoder.__parse_property_value__(
            ParsedProperty(name="DURATION", value=invalid_value)
        )


@pytest.mark.parametrize(
    ("prodid", "trigger_value", "expected_trigger", "encoded_trigger"),
    [
        pytest.param(
            "-//E-DIARY//E-DIARY 1.0//EN",
            "-P1DT",
            datetime.timedelta(days=-1),
            "TRIGGER:-P1D",
            id="ecal-trailing-t",
        ),
        pytest.param(
            "-//portal.awido.de//iCal",
            "-P0DT-8H-30M",
            datetime.timedelta(hours=-8, minutes=-30),
            "TRIGGER:-PT8H30M",
            id="awido-repeated-minus",
        ),
    ],
)
def test_alarm_trigger_duration_compat(
    prodid: str,
    trigger_value: str,
    expected_trigger: datetime.timedelta,
    encoded_trigger: str,
) -> None:
    """Test non-conforming VALARM TRIGGER durations fail strictly and round-trip in compat mode."""
    ics = (
        "BEGIN:VCALENDAR\n"
        f"PRODID:{prodid}\n"
        "VERSION:2.0\n"
        "BEGIN:VEVENT\n"
        "UID:test-alarm-trigger\n"
        "DTSTAMP:20260104T000000Z\n"
        "DTSTART:20260831T173000Z\n"
        "DTEND:20260831T183000Z\n"
        "SUMMARY:Event with non-standard alarm trigger\n"
        "BEGIN:VALARM\n"
        f"TRIGGER:{trigger_value}\n"
        "ACTION:DISPLAY\n"
        "DESCRIPTION:Reminder\n"
        "END:VALARM\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    with pytest.raises(
        CalendarParseError,
        match=r"Expected value to match DURATION pattern",
    ):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert len(calendar.events) == 1
    assert len(calendar.events[0].alarm) == 1
    assert calendar.events[0].alarm[0].trigger == expected_trigger

    roundtripped_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert encoded_trigger in roundtripped_ics
    # Re-serialized ICS is valid RFC 5545 and parses in strict mode.
    strict_calendar = IcsCalendarStream.calendar_from_ics(roundtripped_ics)
    assert strict_calendar.events[0].alarm[0].trigger == expected_trigger
