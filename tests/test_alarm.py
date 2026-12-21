"""Tests for Alarm component."""

from __future__ import annotations

import datetime

import pytest

from ical.alarm import Alarm, TriggerRelated
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError


def test_todo() -> None:
    """Test a valid Alarm."""
    alarm = Alarm(action="AUDIO", trigger=datetime.timedelta(minutes=-5))
    assert alarm.action == "AUDIO"
    assert alarm.trigger == datetime.timedelta(minutes=-5)
    assert not alarm.duration
    assert not alarm.repeat


def test_duration_and_repeat() -> None:
    """Test relationship between the duration and repeat fields."""

    alarm = Alarm(
        action="AUDIO",
        trigger=datetime.timedelta(minutes=-5),
        duration=datetime.timedelta(seconds=30),
        repeat=2,
    )
    assert alarm.action
    assert alarm.trigger
    assert alarm.duration
    assert alarm.repeat == 2

    # Duration but no repeat
    with pytest.raises(CalendarParseError):
        Alarm(
            action="AUDIO",
            trigger=datetime.timedelta(minutes=-5),
            duration=datetime.timedelta(seconds=30),
        )

    # Repeat but no duration
    with pytest.raises(CalendarParseError):
        Alarm(action="AUDIO", trigger=datetime.timedelta(minutes=-5), repeat=2)


def test_display_required_fields() -> None:
    """Test required fields for action DISPLAY."""
    with pytest.raises(
        CalendarParseError, match="Description value is required for action DISPLAY"
    ):
        Alarm(action="DISPLAY", trigger=datetime.timedelta(minutes=-5))

    with pytest.raises(
        CalendarParseError, match="Description value is required for action Display"
    ):
        Alarm(action="Display", trigger=datetime.timedelta(minutes=-5))

    alarm = Alarm(
        action="DISPLAY",
        trigger=datetime.timedelta(minutes=-5),
        description="Notification description",
    )
    assert alarm.action == "DISPLAY"
    assert alarm.description == "Notification description"


def test_empty_display_field() -> None:
    """Test required fields for action DISPLAY."""
    alarm = Alarm(
        action="DISPLAY",
        trigger=datetime.timedelta(minutes=-5),
        description="",
    )
    assert alarm.action == "DISPLAY"
    assert alarm.description == ""


def test_email_required_fields() -> None:
    """Test required fields for action EMAIL."""
    # Missing multiple fields
    with pytest.raises(
        CalendarParseError, match="Description value is required for action EMAIL"
    ):
        Alarm(action="EMAIL", trigger=datetime.timedelta(minutes=-5))

    with pytest.raises(
        CalendarParseError, match="Description value is required for action email"
    ):
        Alarm(action="email", trigger=datetime.timedelta(minutes=-5))

    # Missing summary
    with pytest.raises(CalendarParseError):
        Alarm(
            action="EMAIL",
            trigger=datetime.timedelta(minutes=-5),
            description="Email description",
        )

    # Missing description
    with pytest.raises(CalendarParseError):
        Alarm(
            action="EMAIL",
            trigger=datetime.timedelta(minutes=-5),
            summary="Email summary",
        )

    alarm = Alarm(
        action="DISPLAY",
        trigger=datetime.timedelta(minutes=-5),
        description="Email description",
        summary="Email summary",
    )
    assert alarm.action == "DISPLAY"
    assert alarm.summary == "Email summary"
    assert alarm.description == "Email description"


def test_absolute_trigger_emits_value_datetime() -> None:
    """Absolute DATE-TIME triggers emit VALUE=DATE-TIME (RFC 5545 §3.8.6.3)."""
    cal = Calendar(
        events=[
            Event(
                uid="alarm-abs",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Absolute reminder",
                        trigger=datetime.datetime(
                            2025, 5, 1, 8, 45, tzinfo=datetime.UTC
                        ),
                    ),
                    Alarm(
                        action="DISPLAY",
                        description="Relative reminder",
                        trigger=datetime.timedelta(minutes=-15),
                    ),
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "TRIGGER;VALUE=DATE-TIME:20250501T084500Z" in ics
    assert "TRIGGER:-PT15M" in ics
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert roundtripped.events[0].alarm[0].trigger == datetime.datetime(
        2025, 5, 1, 8, 45, tzinfo=datetime.UTC
    )
    assert roundtripped.events[0].alarm[1].trigger == datetime.timedelta(minutes=-15)


@pytest.mark.parametrize(
    ("related_param", "expected"),
    [
        pytest.param("END", TriggerRelated.END, id="related-end"),
        pytest.param("START", TriggerRelated.START, id="related-start"),
        pytest.param("end", TriggerRelated.END, id="related-lowercase"),
    ],
)
def test_trigger_related_roundtrip(
    related_param: str, expected: TriggerRelated
) -> None:
    """TRIGGER;RELATED=START|END survives ICS parse and serialization."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:alarm-rel\r\n"
        "DTSTAMP:20250501T090000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "SUMMARY:Meeting\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Wrap up\r\n"
        f"TRIGGER;RELATED={related_param}:PT15M\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    alarm = cal.events[0].alarm[0]
    assert alarm.trigger == datetime.timedelta(minutes=15)
    assert alarm.trigger_related == expected

    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    assert f"TRIGGER;RELATED={expected.value}:PT15M" in ics_out
    assert "TRIGGER-RELATED" not in ics_out


def test_trigger_related_rejected_for_absolute_trigger() -> None:
    """RFC 5545 §3.8.6.3: RELATED is only valid for relative duration triggers."""
    with pytest.raises(
        CalendarParseError,
        match="trigger_related is only valid for relative duration triggers",
    ):
        Alarm(
            action="DISPLAY",
            description="Invalid",
            trigger=datetime.datetime(2025, 5, 1, 8, 45, tzinfo=datetime.UTC),
            trigger_related=TriggerRelated.END,
        )
