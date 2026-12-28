"""Tests for Alarm component."""

from __future__ import annotations

import datetime
from typing import Any
import zoneinfo

import pytest

from ical.alarm import Alarm, Proximity, Related, dismiss_alarm, snooze_alarm
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import enable_compat_mode
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.location import Location
from ical.types import (
    Attachment,
    CalAddress,
    ExtraComponent,
    ExtraProperty,
    RelatedTo,
    RelationshipType,
)


def test_todo() -> None:
    """Test a valid Alarm."""
    alarm = Alarm(action="AUDIO", trigger=datetime.timedelta(minutes=-5))
    assert alarm.action == "AUDIO"
    assert alarm.trigger == datetime.timedelta(minutes=-5)
    assert alarm.uid is None
    assert not alarm.duration
    assert not alarm.repeat


def test_alarm_uid_roundtrip() -> None:
    """Test optional VALARM UID serialization and parsing (RFC 9074 §4)."""
    cal = Calendar(
        events=[
            Event(
                uid="evt-alarm-uid",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        uid="8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
                        action="DISPLAY",
                        description="Reminder",
                        trigger=datetime.timedelta(minutes=-15),
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "UID:8297C37D-BA2D-4476-91AE-C1EAA364F8E1" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    alarm = parsed.events[0].alarm[0]
    assert alarm.uid == "8297C37D-BA2D-4476-91AE-C1EAA364F8E1"
    assert not alarm.extras


def test_alarm_duplicate_uid_rejected() -> None:
    """Test that a VALARM with more than one UID is rejected (RFC 9074 §4)."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//example//example//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-dup-alarm-uid\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "UID:8297C37D-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "UID:DE7B5C34-83FF-47FE-BE9E-FF41AE6DD097\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Reminder\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_alarm_related_to_roundtrip() -> None:
    """Test multi-valued VALARM RELATED-TO serialization and parsing (RFC 9074 §5)."""
    cal = Calendar(
        events=[
            Event(
                uid="evt-alarm-related",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        uid="DE7B5C34-83FF-47FE-BE9E-FF41AE6DD097",
                        action="DISPLAY",
                        description="Snoozed reminder",
                        trigger=datetime.datetime(
                            2025, 5, 1, 8, 50, tzinfo=datetime.UTC
                        ),
                        related_to=[
                            RelatedTo(
                                uid="8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
                                reltype=RelationshipType("SNOOZE"),
                            ),
                            RelatedTo(
                                uid="11111111-2222-4333-8444-555555555555",
                                reltype=RelationshipType.PARENT,
                            ),
                        ],
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "RELATED-TO;RELTYPE=SNOOZE:8297C37D-BA2D-4476-91AE-C1EAA364F8E1" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    alarm = parsed.events[0].alarm[0]
    assert len(alarm.related_to) == 2
    assert alarm.related_to[0] == RelatedTo(
        uid="8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
        reltype=RelationshipType("SNOOZE"),
    )
    assert alarm.related_to[1] == RelatedTo(
        uid="11111111-2222-4333-8444-555555555555",
        reltype=RelationshipType.PARENT,
    )
    assert not alarm.extras


def test_alarm_related_to_duplicate_reltype_rejected() -> None:
    """Test that duplicate RELTYPE parameters on VALARM RELATED-TO are rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//example//example//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-dup-reltype\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Reminder\r\n"
        "RELATED-TO;RELTYPE=SNOOZE;RELTYPE=PARENT:8297C37D-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_alarm_acknowledged_roundtrip() -> None:
    """Test UTC ACKNOWLEDGED serialization and parsing on VALARM (RFC 9074 §6.1)."""
    ack = datetime.datetime(2021, 3, 2, 15, 15, 14, tzinfo=datetime.UTC)
    cal = Calendar(
        events=[
            Event(
                uid="evt-alarm-ack",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Reminder",
                        trigger=datetime.timedelta(minutes=-15),
                        acknowledged=ack,
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "ACKNOWLEDGED:20210302T151514Z" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    alarm = parsed.events[0].alarm[0]
    assert alarm.acknowledged == ack
    assert not alarm.extras


@pytest.mark.parametrize(
    "bad_dt",
    [
        pytest.param(datetime.datetime(2021, 3, 2, 15, 15, 14), id="naive"),
        pytest.param(
            datetime.datetime(
                2021, 3, 2, 10, 15, 14, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            id="non-utc-zoneinfo",
        ),
    ],
)
def test_alarm_acknowledged_requires_utc(bad_dt: datetime.datetime) -> None:
    """Test that non-UTC acknowledged datetimes are rejected (RFC 9074 §6.1)."""
    with pytest.raises(CalendarParseError, match="ACKNOWLEDGED must be a UTC"):
        Alarm(
            action="DISPLAY",
            description="Reminder",
            trigger=datetime.timedelta(minutes=-15),
            acknowledged=bad_dt,
        )


def test_alarm_proximity_with_vlocation_roundtrip() -> None:
    """Test PROXIMITY and nested VLOCATION serialization and parsing (RFC 9074 §8)."""
    cal = Calendar(
        events=[
            Event(
                uid="evt-alarm-prox",
                summary="Errand",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Buy milk",
                        trigger=datetime.datetime(
                            1976, 4, 1, 0, 55, 45, tzinfo=datetime.UTC
                        ),
                        proximity=Proximity.DEPART,
                        locations=[Location(uid="loc-office", name="Office")],
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "PROXIMITY:DEPART" in ics
    assert "BEGIN:VLOCATION" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    alarm = parsed.events[0].alarm[0]
    assert alarm.proximity == Proximity.DEPART
    assert len(alarm.locations) == 1
    assert alarm.locations[0].uid == "loc-office"
    assert alarm.locations[0].name == "Office"


@pytest.mark.parametrize(
    "prox",
    [
        pytest.param(Proximity.CONNECT, id="connect"),
        pytest.param(Proximity.DISCONNECT, id="disconnect"),
        pytest.param(Proximity("X-BEACON"), id="x-name"),
    ],
)
def test_alarm_proximity_without_vlocation(prox: Proximity) -> None:
    """Test CONNECT, DISCONNECT, and x-name PROXIMITY without VLOCATION."""
    alarm = Alarm(
        action="DISPLAY",
        description="Car reminder",
        trigger=datetime.datetime(1976, 4, 1, 0, 55, 45, tzinfo=datetime.UTC),
        proximity=prox,
    )
    assert alarm.proximity == prox
    assert alarm.locations == []


def test_alarm_proximity_invalid_token_rejected() -> None:
    """Test that invalid PROXIMITY tokens are rejected (RFC 9074 §8.1)."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//example//example//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-bad-prox\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Reminder\r\n"
        "PROXIMITY:ARRIVE HOME\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_alarm_proximity_vlocation_pairing_errors() -> None:
    """Test VLOCATION without PROXIMITY and ARRIVE/DEPART without VLOCATION."""
    with pytest.raises(CalendarParseError, match="only allowed when PROXIMITY"):
        Alarm(
            action="DISPLAY",
            description="Reminder",
            trigger=datetime.timedelta(minutes=-15),
            locations=[Location(uid="loc-1", name="Office")],
        )

    with pytest.raises(CalendarParseError, match="requires at least one VLOCATION"):
        Alarm(
            action="DISPLAY",
            description="Reminder",
            trigger=datetime.timedelta(minutes=-15),
            proximity=Proximity.ARRIVE,
        )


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

    # Missing attendees
    with pytest.raises(
        CalendarParseError, match="Attendee value is required for action EMAIL"
    ):
        Alarm(
            action="EMAIL",
            trigger=datetime.timedelta(minutes=-5),
            description="Email description",
            summary="Email summary",
        )

    alarm = Alarm(
        action="EMAIL",
        trigger=datetime.timedelta(minutes=-5),
        description="Email description",
        summary="Email summary",
        attendees=[CalAddress(uri="mailto:user@example.com")],
    )
    assert alarm.action == "EMAIL"
    assert alarm.summary == "Email summary"
    assert alarm.description == "Email description"
    assert len(alarm.attendees) == 1


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param(
            {"action": "AUDIO", "description": "Not allowed"},
            "Description is not allowed",
            id="audio-description",
        ),
        pytest.param(
            {"action": "AUDIO", "summary": "Not allowed"},
            "Summary is not allowed",
            id="audio-summary",
        ),
        pytest.param(
            {"action": "AUDIO", "attendees": [CalAddress(uri="mailto:a@b.com")]},
            "Attendee is not allowed",
            id="audio-attendee",
        ),
        pytest.param(
            {
                "action": "AUDIO",
                "attach": [
                    Attachment(uri="https://example.com/a.wav"),
                    Attachment(uri="https://example.com/b.wav"),
                ],
            },
            "At most one attach",
            id="audio-multiple-attach",
        ),
        pytest.param(
            {"action": "DISPLAY", "description": "Hi", "summary": "Not allowed"},
            "Summary is not allowed",
            id="display-summary",
        ),
        pytest.param(
            {
                "action": "DISPLAY",
                "description": "Hi",
                "attendees": [CalAddress(uri="mailto:a@b.com")],
            },
            "Attendee is not allowed",
            id="display-attendee",
        ),
        pytest.param(
            {
                "action": "DISPLAY",
                "description": "Hi",
                "attach": [Attachment(uri="https://example.com/a.wav")],
            },
            "Attach is not allowed",
            id="display-attach",
        ),
    ],
)
def test_alarm_mismatched_action_properties_rejected(
    kwargs: dict[str, Any],
    match: str,
) -> None:
    """Test RFC 9074 §3 rejects mismatched action-specific properties."""
    with pytest.raises(CalendarParseError, match=match):
        Alarm(trigger=datetime.timedelta(minutes=-5), **kwargs)


def test_alarm_extra_components_roundtrip() -> None:
    """Test nested extension subcomponents (*alarm-subcomp) round-trip cleanly."""
    cal = Calendar(
        events=[
            Event(
                uid="evt-alarm-subcomp",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Reminder",
                        trigger=datetime.timedelta(minutes=-15),
                        extra_components=[
                            ExtraComponent(
                                name="x-alarm-meta",
                                properties=[
                                    ExtraProperty(name="x-source", value="mobile")
                                ],
                            )
                        ],
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "BEGIN:X-ALARM-META" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    alarm = parsed.events[0].alarm[0]
    assert len(alarm.extra_components) == 1
    assert alarm.extra_components[0].name == "x-alarm-meta"
    assert alarm.extra_components[0].properties == [
        ExtraProperty(name="x-source", value="mobile")
    ]


def test_snooze_and_dismiss_alarm_helpers() -> None:
    """Test pure snooze_alarm and dismiss_alarm helpers (RFC 9074 §7)."""
    orig = Alarm(
        action="DISPLAY",
        description="Meeting soon",
        trigger=datetime.timedelta(minutes=-15),
    )
    other = Alarm(
        uid="other-alarm",
        action="AUDIO",
        trigger=datetime.timedelta(minutes=-5),
    )
    t1 = datetime.datetime(2021, 3, 2, 15, 15, 14, tzinfo=datetime.UTC)
    s1 = datetime.datetime(2021, 3, 2, 15, 20, 0, tzinfo=datetime.UTC)

    # Initial snooze assigns UID if missing, does not mutate inputs
    snoozed = snooze_alarm([orig, other], orig, trigger=s1, acknowledged_at=t1)
    assert orig.uid is None
    assert orig.acknowledged is None
    assert len(snoozed) == 3
    assert snoozed[0].uid is not None
    assert snoozed[0].acknowledged == t1
    assert snoozed[1] is other
    assert snoozed[2].related_to == [
        RelatedTo(uid=snoozed[0].uid, reltype=RelationshipType.SNOOZE)
    ]

    # Re-snooze via equal copy (not identical object)
    t2 = datetime.datetime(2021, 3, 2, 15, 20, 24, tzinfo=datetime.UTC)
    s2 = datetime.datetime(2021, 3, 2, 15, 25, 0, tzinfo=datetime.UTC)
    resnoozed = snooze_alarm(
        snoozed, snoozed[2].model_copy(), trigger=s2, acknowledged_at=t2
    )
    assert len(resnoozed) == 3
    assert resnoozed[0].acknowledged == t2
    assert resnoozed[2].uid != snoozed[2].uid
    assert resnoozed[2].trigger == s2

    # Dismiss original directly
    t3 = datetime.datetime(2021, 3, 2, 15, 25, 7, tzinfo=datetime.UTC)
    dismissed_orig = dismiss_alarm([orig, other], orig, acknowledged_at=t3)
    assert dismissed_orig[0].acknowledged == t3
    assert dismissed_orig[1] is other

    # Dismiss snooze (keep acknowledged vs remove)
    dismissed_keep = dismiss_alarm(resnoozed, resnoozed[2], acknowledged_at=t3)
    assert dismissed_keep[0].acknowledged == t3
    assert dismissed_keep[2].acknowledged == t3

    dismissed_remove = dismiss_alarm(
        resnoozed, resnoozed[2], acknowledged_at=t3, remove_snooze=True
    )
    assert len(dismissed_remove) == 2
    assert dismissed_remove[0].acknowledged == t3


def test_snooze_and_dismiss_alarm_errors() -> None:
    """Test error cases for snooze_alarm and dismiss_alarm."""
    alarm = Alarm(
        action="DISPLAY",
        description="Reminder",
        trigger=datetime.timedelta(minutes=-15),
    )
    utc_dt = datetime.datetime(2021, 3, 2, 15, 15, 0, tzinfo=datetime.UTC)
    naive_dt = datetime.datetime(2021, 3, 2, 15, 15, 0)

    with pytest.raises(ValueError, match="trigger must be a UTC"):
        snooze_alarm([alarm], alarm, trigger=naive_dt, acknowledged_at=utc_dt)

    with pytest.raises(ValueError, match="acknowledged_at must be a UTC"):
        dismiss_alarm([alarm], alarm, acknowledged_at=naive_dt)

    with pytest.raises(ValueError, match="Alarm not found"):
        snooze_alarm([], alarm, trigger=utc_dt, acknowledged_at=utc_dt)

    orphan_snooze = Alarm(
        uid="snooze-1",
        action="DISPLAY",
        description="Reminder",
        trigger=utc_dt,
        related_to=[RelatedTo(uid="missing-uid", reltype=RelationshipType.SNOOZE)],
    )
    with pytest.raises(ValueError, match="Original alarm with UID 'missing-uid'"):
        snooze_alarm(
            [orphan_snooze], orphan_snooze, trigger=utc_dt, acknowledged_at=utc_dt
        )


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


_UTC = datetime.UTC
_START = datetime.datetime(2025, 7, 15, 14, 0, tzinfo=_UTC)
_END = datetime.datetime(2025, 7, 15, 15, 0, tzinfo=_UTC)

_ICS = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20250715T100000Z
UID:1
DTSTART:20250715T140000Z
DTEND:20250715T150000Z
SUMMARY:Dentist
BEGIN:VALARM
TRIGGER;RELATED=END:-PT5M
ACTION:DISPLAY
DESCRIPTION:leaving
END:VALARM
END:VEVENT
END:VCALENDAR
"""

_TODO_ICS = """BEGIN:VCALENDAR
PRODID:-//example//example//EN
VERSION:2.0
BEGIN:VTODO
DTSTAMP:20250715T100000Z
UID:2
SUMMARY:Taxes
DUE:20250716T090000Z
BEGIN:VALARM
TRIGGER;RELATED=END:-PT30M
ACTION:DISPLAY
DESCRIPTION:d
END:VALARM
END:VTODO
END:VCALENDAR
"""


def _display_alarm(**kwargs: Any) -> Alarm:
    """Build the smallest valid DISPLAY alarm."""
    return Alarm(action="DISPLAY", description="x", **kwargs)


def test_trigger_times_relative_to_start() -> None:
    """The common case: fire before the event begins."""
    alarm = _display_alarm(trigger=datetime.timedelta(minutes=-15))

    assert alarm.trigger_times(_START, _END) == [
        datetime.datetime(2025, 7, 15, 13, 45, tzinfo=_UTC)
    ]


def test_trigger_times_relative_to_end() -> None:
    """RELATED=END measures from DTEND, not DTSTART."""
    alarm = _display_alarm(
        trigger=datetime.timedelta(minutes=-5), trigger_related=Related.END
    )

    assert alarm.trigger_times(_START, _END) == [
        datetime.datetime(2025, 7, 15, 14, 55, tzinfo=_UTC)
    ]


def test_trigger_times_relative_to_end_without_an_end() -> None:
    """Silently anchoring to the start would move the alarm, not fail."""
    alarm = _display_alarm(
        trigger=datetime.timedelta(minutes=-5), trigger_related=Related.END
    )

    with pytest.raises(ValueError, match="relative to the end"):
        alarm.trigger_times(_START)


def test_absolute_trigger_is_returned_as_is() -> None:
    """An absolute trigger ignores the event entirely."""
    when = datetime.datetime(2025, 7, 15, 12, 0, tzinfo=_UTC)
    alarm = _display_alarm(trigger=when)

    assert alarm.trigger_times(_START, _END) == [when]


def test_absolute_trigger_ignores_related() -> None:
    """RELATED has no meaning for an absolute trigger."""
    when = datetime.datetime(2025, 7, 15, 12, 0, tzinfo=_UTC)
    alarm = _display_alarm(trigger=when, trigger_related=Related.END)

    assert alarm.trigger_times(_START, _END) == [when]


def test_trigger_times_repeat_and_duration() -> None:
    """REPEAT is the number of *additional* firings, per rfc5545."""
    alarm = _display_alarm(
        trigger=datetime.timedelta(minutes=-15),
        repeat=3,
        duration=datetime.timedelta(minutes=5),
    )

    assert alarm.trigger_times(_START, _END) == [
        datetime.datetime(2025, 7, 15, 13, 45, tzinfo=_UTC),
        datetime.datetime(2025, 7, 15, 13, 50, tzinfo=_UTC),
        datetime.datetime(2025, 7, 15, 13, 55, tzinfo=_UTC),
        datetime.datetime(2025, 7, 15, 14, 0, tzinfo=_UTC),
    ]


def test_trigger_times_repeat_of_zero_fires_once() -> None:
    """rfc5545 counts repeats as additional firings, so zero means just one."""
    alarm = _display_alarm(
        trigger=datetime.timedelta(minutes=-15),
        repeat=0,
        duration=datetime.timedelta(minutes=5),
    )

    assert alarm.trigger_times(_START, _END) == [
        datetime.datetime(2025, 7, 15, 13, 45, tzinfo=_UTC)
    ]


def test_trigger_times_negative_duration_still_comes_back_sorted() -> None:
    """Malformed but readable; the docstring promises chronological order."""
    alarm = _display_alarm(
        trigger=datetime.timedelta(minutes=-15),
        repeat=2,
        duration=datetime.timedelta(minutes=-5),
    )

    times = alarm.trigger_times(_START, _END)

    assert times == sorted(times)


def test_trigger_times_against_an_all_day_date() -> None:
    """A date has no time of day, so it becomes local midnight."""
    alarm = _display_alarm(trigger=datetime.timedelta(hours=-1))

    (time,) = alarm.trigger_times(datetime.date(2025, 7, 15))

    assert time.tzinfo is not None
    assert (time + datetime.timedelta(hours=1)).timetuple()[:5] == (2025, 7, 15, 0, 0)


def test_related_is_read_from_the_trigger_parameter() -> None:
    """RELATED lives on TRIGGER, not on a property of its own."""
    alarm = IcsCalendarStream.calendar_from_ics(_ICS).events[0].alarm[0]

    assert alarm.trigger_related == Related.END
    assert alarm.trigger_times(_START, _END) == [
        datetime.datetime(2025, 7, 15, 14, 55, tzinfo=_UTC)
    ]


def test_related_survives_a_round_trip() -> None:
    """Dropping the parameter silently moves the alarm to the start."""
    ics = IcsCalendarStream.calendar_to_ics(IcsCalendarStream.calendar_from_ics(_ICS))

    assert "TRIGGER;RELATED=END:-PT5M" in ics
    assert "TRIGGER_RELATED" not in ics


def test_related_default_is_not_written_out() -> None:
    """RELATED=START is the default; emitting it would churn every file."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _ICS.replace("TRIGGER;RELATED=END:-PT5M", "TRIGGER:-PT5M")
    )

    ics = IcsCalendarStream.calendar_to_ics(calendar)

    assert "TRIGGER:-PT5M" in ics
    assert "RELATED" not in ics


def test_unknown_related_value_is_ignored_not_fatal() -> None:
    """This parameter was unread before; rejecting the file would be stricter."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _ICS.replace("RELATED=END", "RELATED=MIDDLE")
    )

    alarm = calendar.events[0].alarm[0]

    assert alarm.trigger_related == Related.START
    assert "RELATED" not in IcsCalendarStream.calendar_to_ics(calendar)


def test_related_does_not_accumulate_across_round_trips() -> None:
    """The encoder appends to `params`; twice would be twice the parameter."""
    ics = IcsCalendarStream.calendar_to_ics(IcsCalendarStream.calendar_from_ics(_ICS))
    again = IcsCalendarStream.calendar_to_ics(IcsCalendarStream.calendar_from_ics(ics))

    assert ics == again
    assert again.count("RELATED=END") == 1


def test_related_is_serialised_for_an_alarm_built_in_python() -> None:
    """Nothing lifts RELATED off a property here; it comes from the field."""
    calendar = Calendar()
    calendar.events.append(
        Event(
            summary="Dentist",
            dtstart=_START,
            dtend=_END,
            alarm=[
                _display_alarm(
                    trigger=datetime.timedelta(minutes=-5),
                    trigger_related=Related.END,
                )
            ],
        )
    )

    ics = IcsCalendarStream(vcalendar=[calendar]).ics()

    assert "TRIGGER;RELATED=END:-PT5M" in ics


def test_trigger_times_for_an_alarm_on_a_todo() -> None:
    """Alarm.trigger_times resolves VTODO alarms directly against due."""
    calendar = IcsCalendarStream.calendar_from_ics(_TODO_ICS)
    todo = calendar.todos[0]
    due = todo.due
    assert due is not None

    assert todo.alarms[0].trigger_times(due, due) == [
        datetime.datetime(2025, 7, 16, 8, 30, tzinfo=_UTC)
    ]
    assert "TRIGGER;RELATED=END:-PT30M" in IcsCalendarStream.calendar_to_ics(calendar)


def test_trigger_times_across_dst_spring_forward() -> None:
    """Relative triggers use physical UTC elapsed time across DST spring-forward."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    # 03:00 EDT is immediately after the 02:00->03:00 spring-forward gap.
    # 15 minutes earlier in physical time is 01:45 EST, not non-existent 02:45.
    start = datetime.datetime(2026, 3, 8, 3, 0, tzinfo=ny)
    alarm = Alarm(action="AUDIO", trigger=datetime.timedelta(minutes=-15))
    times = alarm.trigger_times(start)
    assert len(times) == 1
    assert times[0].isoformat() == "2026-03-08T01:45:00-05:00"


def test_trigger_times_sorted_by_utc_across_dst_fallback() -> None:
    """Negative-duration repetitions across DST fall-back sort by physical UTC instant."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    # 01:15 EST (fold=1, 06:15Z); -30m lands on 01:45 EDT (fold=0, 05:45Z).
    # Wall-clock comparison would wrongly put 01:15 before 01:45.
    start = datetime.datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=1)
    alarm = Alarm(
        action="AUDIO",
        trigger=datetime.timedelta(0),
        repeat=1,
        duration=datetime.timedelta(minutes=-30),
    )
    times = alarm.trigger_times(start)
    assert [t.isoformat() for t in times] == [
        "2026-11-01T01:45:00-04:00",
        "2026-11-01T01:15:00-05:00",
    ]


def test_trigger_times_nominal_p1d_vs_exact_pt24h_across_spring_forward() -> None:
    """Nominal -P1D preserves 09:00 wall time across spring-forward; -PT24H shifts to 08:00."""
    ics_template = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:alarm-dst-diff\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:DST Alarm\r\n"
        "DTSTART;TZID=America/New_York:20260308T090000\r\n"
        "DURATION:PT1H\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Reminder\r\n"
        "TRIGGER:{trigger}\r\n"
        "DURATION:{duration}\r\n"
        "REPEAT:1\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal_nom = IcsCalendarStream.calendar_from_ics(
        ics_template.format(trigger="-P1D", duration="P1D")
    )
    cal_exact = IcsCalendarStream.calendar_from_ics(
        ics_template.format(trigger="-PT24H", duration="PT24H")
    )
    assert [t.time.isoformat() for t in cal_nom.events[0].alarm_trigger_times()] == [
        "2026-03-07T09:00:00-05:00",
        "2026-03-08T09:00:00-04:00",
    ]
    assert [t.time.isoformat() for t in cal_exact.events[0].alarm_trigger_times()] == [
        "2026-03-07T08:00:00-05:00",
        "2026-03-08T09:00:00-04:00",
    ]


def test_trigger_times_anchors_floating_and_date_in_explicit_tzinfo() -> None:
    """Explicit tzinfo anchors floating and all-day alarms without consulting host TZ."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    alarm = Alarm(action="AUDIO", trigger=datetime.timedelta(minutes=-15))
    floating_times = alarm.trigger_times(datetime.datetime(2026, 3, 8, 3, 0), tzinfo=ny)
    assert [t.isoformat() for t in floating_times] == ["2026-03-08T01:45:00-05:00"]

    date_times = alarm.trigger_times(datetime.date(2026, 3, 8), tzinfo=ny)
    assert [t.isoformat() for t in date_times] == ["2026-03-07T23:45:00-05:00"]

    gap_alarm = Alarm(action="AUDIO", trigger=datetime.timedelta(0))
    gap_times = gap_alarm.trigger_times(datetime.datetime(2026, 3, 8, 2, 30), tzinfo=ny)
    assert [t.isoformat() for t in gap_times] == ["2026-03-08T03:30:00-04:00"]


def test_trigger_times_relative_to_start_without_start_raises() -> None:
    """A START-relative trigger raises ValueError when dtstart is None."""
    alarm = Alarm(action="AUDIO", trigger=datetime.timedelta(minutes=-15))
    with pytest.raises(ValueError, match="no start was given"):
        alarm.trigger_times(None)


def test_absolute_trigger_omits_related_param_on_serialization() -> None:
    """RFC 5545 §3.8.6.3: RELATED is never emitted on absolute DATE-TIME triggers."""
    cal = Calendar(
        events=[
            Event(
                uid="abs-no-rel",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Absolute",
                        trigger=datetime.datetime(
                            2025, 5, 1, 8, 45, tzinfo=datetime.UTC
                        ),
                        trigger_related=Related.END,
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "TRIGGER;VALUE=DATE-TIME:20250501T084500Z" in ics
    assert "RELATED=END" not in ics


def test_absolute_trigger_non_utc_normalizes_to_utc() -> None:
    """RFC 5545 §3.8.6.3: non-UTC aware absolute TRIGGER converts to UTC without TZID."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    alarm = Alarm(
        action="DISPLAY",
        description="Reminder",
        trigger=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=ny),
    )
    assert alarm.trigger == datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC)
    cal = Calendar(
        events=[
            Event(
                uid="abs-ny",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
                alarm=[alarm],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "TRIGGER;VALUE=DATE-TIME:20250501T130000Z" in ics
    assert "TZID" not in ics


def test_absolute_trigger_naive_normalizes_to_utc() -> None:
    """RFC 5545 §3.8.6.3: naive absolute TRIGGER converts to UTC without TZID."""
    naive = datetime.datetime(2025, 5, 1, 9, 0)
    alarm = Alarm(
        action="DISPLAY",
        description="Reminder",
        trigger=naive,
    )
    assert isinstance(alarm.trigger, datetime.datetime)
    assert alarm.trigger.tzinfo == datetime.UTC
    cal = Calendar(
        events=[
            Event(
                uid="abs-naive",
                summary="Meeting",
                dtstart=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 15, 0, tzinfo=datetime.UTC),
                alarm=[alarm],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    expected_utc = alarm.trigger.strftime("%Y%m%dT%H%M%SZ")
    assert f"TRIGGER;VALUE=DATE-TIME:{expected_utc}" in ics
    assert "TZID" not in ics


def test_display_alarm_missing_description_strict_vs_compat() -> None:
    """DISPLAY VALARM without DESCRIPTION fails strictly and defaults to empty in compat mode."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:Landkreis Amberg-Sulzbach; https://www.amberg-sulzbach.de\n"
        "BEGIN:VEVENT\n"
        "UID:waste-1\n"
        "DTSTAMP:20250106T223418Z\n"
        "DTSTART:20250111T060000Z\n"
        "DTEND:20250111T070000Z\n"
        "SUMMARY:Waste collection\n"
        "BEGIN:VALARM\n"
        "TRIGGER:-PT18H\n"
        "ACTION:DISPLAY\n"
        "END:VALARM\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    with pytest.raises(
        CalendarParseError, match="Description value is required for action DISPLAY"
    ):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert len(calendar.events) == 1
    assert len(calendar.events[0].alarm) == 1
    assert calendar.events[0].alarm[0].action == "DISPLAY"
    assert calendar.events[0].alarm[0].trigger == datetime.timedelta(hours=-18)
    assert calendar.events[0].alarm[0].description == ""

    roundtripped_ics = IcsCalendarStream.calendar_to_ics(calendar)
    strict_calendar = IcsCalendarStream.calendar_from_ics(roundtripped_ics)
    assert strict_calendar.events[0].alarm[0].description == ""


def test_bare_p_trigger_parses_as_zero_and_serializes_pt0s() -> None:
    """VALARM TRIGGER:P loads as zero duration by default and saves as PT0S."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Test//Test//EN\n"
        "BEGIN:VEVENT\n"
        "UID:legacy-zero-trigger\n"
        "DTSTAMP:20250101T000000Z\n"
        "DTSTART:20250101T100000Z\n"
        "DTEND:20250101T110000Z\n"
        "SUMMARY:Meeting\n"
        "BEGIN:VALARM\n"
        "ACTION:DISPLAY\n"
        "DESCRIPTION:Reminder\n"
        "TRIGGER:P\n"
        "END:VALARM\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )

    calendar = IcsCalendarStream.calendar_from_ics(ics)

    alarm = calendar.events[0].alarm[0]
    assert alarm.trigger == datetime.timedelta(0)
    assert alarm.trigger_times(
        datetime.datetime(2025, 1, 1, 10, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 1, 1, 11, 0, tzinfo=datetime.UTC),
    ) == [datetime.datetime(2025, 1, 1, 10, 0, tzinfo=datetime.UTC)]

    saved = IcsCalendarStream.calendar_to_ics(calendar)
    lines = saved.splitlines()
    assert "TRIGGER:PT0S" in lines
    assert "TRIGGER:P" not in lines

    reloaded = IcsCalendarStream.calendar_from_ics(saved)
    assert reloaded.events[0].alarm[0].trigger == datetime.timedelta(0)


@pytest.mark.parametrize(
    "param",
    [
        pytest.param('CN="Bob"', id="cn"),
        pytest.param("PARTSTAT=ACCEPTED", id="partstat"),
    ],
)
def test_alarm_attendee_rejects_group_scheduling_params(param: str) -> None:
    """RFC 5545 §3.8.4.1 forbids group-scheduling parameters on VALARM ATTENDEE."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-alarm-att\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT10M\r\n"
        "SUMMARY:Alert\r\n"
        "DESCRIPTION:Body\r\n"
        f"ATTENDEE;{param}:mailto:bob@example.com\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="not permitted in VALARM"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_alarm_attendee_allows_language_param() -> None:
    """LANGUAGE remains allowed on VALARM ATTENDEE per RFC 5545 §3.8.4.1."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-alarm-lang\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT10M\r\n"
        "SUMMARY:Alert\r\n"
        "DESCRIPTION:Body\r\n"
        "ATTENDEE;LANGUAGE=en:mailto:bob@example.com\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.events[0].alarm[0].attendees[0].language == "en"


def test_alarm_attendee_compat_mode_allows_group_scheduling_params() -> None:
    """Compat mode allows group-scheduling parameters on VALARM ATTENDEE."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-alarm-compat\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT10M\r\n"
        "SUMMARY:Alert\r\n"
        "DESCRIPTION:Body\r\n"
        'ATTENDEE;PARTSTAT=ACCEPTED;CN="Bob":mailto:bob@example.com\r\n'
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with enable_compat_mode(ics) as compat_ics:
        cal = IcsCalendarStream.calendar_from_ics(compat_ics)
    assert cal.events[0].alarm[0].attendees[0].common_name == "Bob"
    assert cal.events[0].alarm[0].attendees[0].status == "ACCEPTED"


def test_alarm_nominal_duration_repeat_across_spring_forward() -> None:
    """Nominal P1D alarm trigger and repeat duration keep local wall-clock time across DST."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:alarm-dst-nominal\r\n"
        "DTSTAMP:20260301T000000Z\r\n"
        "DTSTART;TZID=America/New_York:20260308T090000\r\n"
        "DURATION:PT1H\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Daily reminder\r\n"
        "TRIGGER:-P1D\r\n"
        "REPEAT:2\r\n"
        "DURATION:P1D\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    triggers = [t.time.isoformat() for t in cal.events[0].alarm_trigger_times()]
    assert triggers == [
        "2026-03-07T09:00:00-05:00",
        "2026-03-08T09:00:00-04:00",
        "2026-03-09T09:00:00-04:00",
    ]
