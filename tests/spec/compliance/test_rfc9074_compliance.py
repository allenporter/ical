"""Live RFC 9074 compliance tests for `I-W-027` through `I-W-032`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VEVENT` and `VTODO` `VALARM` components for RFC 9074 extensions,
pairing passing controls with narrow `xfail(strict=True)` burndowns for
documented gaps in `docs/rfcs/status/rfc9074.yaml`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.types import RelationshipType

from .builders import wrap_component, wrap_vevent
from .conftest import IcsRoundtripFn, WireCheckFn


# ---------------------------------------------------------------------------
# I-W-027: RFC 9074 §3 (Extensible VALARM Syntax & Nested Subcomponents)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-027")
def test_rfc9074_valarm_actions_and_extension_props_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: valid AUDIO/DISPLAY/EMAIL VALARMs and X-* properties round-trip."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:AUDIO\r\n"
        "TRIGGER:-PT15M\r\n"
        "DURATION:PT5M\r\n"
        "REPEAT:2\r\n"
        "ATTACH;FMTTYPE=audio/basic:ftp://example.com/pub/sounds/bell-01.aud\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT10M\r\n"
        "DESCRIPTION:Standup soon\r\n"
        "X-CUSTOM-ALARM:enabled\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT30M\r\n"
        "SUMMARY:Reminder\r\n"
        "DESCRIPTION:Meeting in 30 minutes\r\n"
        "ATTENDEE:mailto:alice@example.com\r\n"
        "ATTACH:https://example.com/agenda.pdf\r\n"
        "ATTACH:https://example.com/slides.pdf\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT5M\r\n"
        "DESCRIPTION:Task reminder\r\n"
        "X-TODO-ALARM:yes\r\n"
        "END:VALARM\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.events[0].alarm) == 3
    assert len(cal.todos[0].alarms) == 1
    errors = wire_check("I-W-027", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.parametrize(
    "alarm_lines",
    [
        pytest.param(
            ["ACTION:DISPLAY", "TRIGGER:-PT15M"],
            id="display-missing-description",
        ),
        pytest.param(
            ["ACTION:EMAIL", "TRIGGER:-PT15M", "SUMMARY:Hi", "ATTENDEE:mailto:a@b.com"],
            id="email-missing-description",
        ),
        pytest.param(
            [
                "ACTION:EMAIL",
                "TRIGGER:-PT15M",
                "DESCRIPTION:Hi",
                "ATTENDEE:mailto:a@b.com",
            ],
            id="email-missing-summary",
        ),
        pytest.param(
            ["ACTION:AUDIO", "TRIGGER:-PT15M", "DURATION:PT5M"],
            id="duration-without-repeat",
        ),
    ],
)
def test_rfc9074_valarm_invalid_core_properties_rejected(
    alarm_lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """Passing control: core RFC 9074 §3 VALARM property violations raise CalendarParseError."""
    ics = wrap_vevent(["BEGIN:VALARM", *alarm_lines, "END:VALARM"])
    assert wire_check("I-W-027", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-3-1: Alarm silently drops nested *alarm-subcomp (VLOCATION) on round-trip",
)
def test_rfc9074_valarm_preserves_nested_vlocation_subcomponent(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §3: Nested VLOCATION inside VALARM MUST survive round-trip."""
    ics_before = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
            "DESCRIPTION:Buy milk",
            "PROXIMITY:DEPART",
            "BEGIN:VLOCATION",
            "UID:123456-abcdef-98765432",
            "NAME:Office",
            "URL:geo:40.443,-79.945;u=10",
            "END:VLOCATION",
            "END:VALARM",
        ]
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-027", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-3-1: Alarm silently drops nested x-comp (*alarm-subcomp) on round-trip",
)
def test_rfc9074_valarm_preserves_nested_extension_subcomponent(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §3: Nested extension subcomponents (x-comp/iana-comp) inside VALARM MUST survive round-trip."""
    ics_before = wrap_component(
        "VTODO",
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT10M",
            "DESCRIPTION:Check sensor",
            "BEGIN:X-ALARM-META",
            "X-SOURCE:mobile",
            "END:X-ALARM-META",
            "END:VALARM",
        ],
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-027", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-3-1: Alarm does not enforce required ATTENDEE on EMAIL alarms",
)
def test_rfc9074_email_alarm_requires_attendee(wire_check: WireCheckFn) -> None:
    """RFC 9074 §3: EMAIL VALARM without ATTENDEE MUST be rejected."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:EMAIL",
            "TRIGGER:-PT15M",
            "SUMMARY:Reminder",
            "DESCRIPTION:Meeting soon",
            "END:VALARM",
        ]
    )
    assert wire_check("I-W-027", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-3-1: Alarm does not enforce max-once ATTACH on AUDIO alarms",
)
def test_rfc9074_audio_alarm_rejects_multiple_attach(wire_check: WireCheckFn) -> None:
    """RFC 9074 §3: AUDIO VALARM with more than one ATTACH MUST be rejected."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:AUDIO",
            "TRIGGER:-PT15M",
            "ATTACH:https://example.com/a.wav",
            "ATTACH:https://example.com/b.wav",
            "END:VALARM",
        ]
    )
    assert wire_check("I-W-027", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.parametrize(
    "alarm_lines",
    [
        pytest.param(
            ["ACTION:AUDIO", "TRIGGER:-PT15M", "DESCRIPTION:Not allowed"],
            id="audio-with-description",
        ),
        pytest.param(
            [
                "ACTION:DISPLAY",
                "TRIGGER:-PT15M",
                "DESCRIPTION:Heads up",
                "ATTACH:https://example.com/sound.wav",
            ],
            id="display-with-attach",
        ),
    ],
)
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-3-1: Alarm does not reject mismatched action-specific properties",
)
def test_rfc9074_valarm_rejects_mismatched_action_properties(
    alarm_lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §3: Action-specific properties MUST match the ACTION property."""
    ics = wrap_vevent(["BEGIN:VALARM", *alarm_lines, "END:VALARM"])
    assert wire_check("I-W-027", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-028: RFC 9074 §4 (VALARM UID Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-028")
def test_rfc9074_valarm_uid_wire_roundtrip_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: VALARM UID on VEVENT and VTODO round-trips on the wire."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:AC67C078-CED3-4BF5-9726-832C3749F627\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "UID:8297C37D-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Event reminder\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "BEGIN:VALARM\r\n"
        "UID:77D80D14-906B-4257-963F-85B1E734DBB6\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT10M\r\n"
        "DESCRIPTION:Todo reminder\r\n"
        "END:VALARM\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-028", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-028")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-4-1: Alarm does not model a dedicated uid field",
)
def test_rfc9074_valarm_uid_modeled_on_alarm() -> None:
    """RFC 9074 §4: Alarm exposes a dedicated uid attribute."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "UID:8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Event reminder",
            "END:VALARM",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    alarm = cal.events[0].alarm[0]
    assert hasattr(alarm, "uid")
    assert alarm.uid == "8297C37D-BA2D-4476-91AE-C1EAA364F8E1"


@pytest.mark.spec_invariant("I-W-028")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-4-1: Alarm accepts duplicate UID properties into extras",
)
def test_rfc9074_valarm_rejects_duplicate_uid(wire_check: WireCheckFn) -> None:
    """RFC 9074 §4: VALARM with more than one UID MUST be rejected."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "UID:8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
            "UID:DE7B5C34-83FF-47FE-BE9E-FF41AE6DD097",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Event reminder",
            "END:VALARM",
        ]
    )
    assert wire_check("I-W-028", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-029: RFC 9074 §5 (VALARM RELATED-TO Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-029")
def test_rfc9074_valarm_related_to_wire_roundtrip_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: VALARM RELATED-TO with RELTYPE=SNOOZE and X-* round-trips on the wire."""
    ics_before = wrap_vevent(
        [
            "BEGIN:VALARM",
            "UID:DE7B5C34-83FF-47FE-BE9E-FF41AE6DD097",
            "ACTION:DISPLAY",
            "TRIGGER;VALUE=DATE-TIME:20210302T152000Z",
            "DESCRIPTION:Event reminder",
            "RELATED-TO;RELTYPE=SNOOZE:8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
            "RELATED-TO;RELTYPE=X-FOLLOWUP:11111111-2222-4333-8444-555555555555",
            "END:VALARM",
        ]
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-029", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-029")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-5-1: Alarm does not model a dedicated related_to field",
)
def test_rfc9074_valarm_related_to_modeled_on_alarm() -> None:
    """RFC 9074 §5: Alarm exposes structured related_to entries with reltype."""
    ics = wrap_component(
        "VTODO",
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER;VALUE=DATE-TIME:20210302T152000Z",
            "DESCRIPTION:Task reminder",
            "RELATED-TO;RELTYPE=SNOOZE:8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
            "END:VALARM",
        ],
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    alarm = cal.todos[0].alarms[0]
    related_to = getattr(alarm, "related_to", None)
    assert isinstance(related_to, list)
    assert len(related_to) == 1
    assert related_to[0].uid == "8297C37D-BA2D-4476-91AE-C1EAA364F8E1"
    assert related_to[0].reltype == "SNOOZE"


@pytest.mark.spec_invariant("I-W-029")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-5-1: Alarm accepts duplicate RELTYPE parameters on RELATED-TO into extras",
)
def test_rfc9074_valarm_related_to_rejects_duplicate_reltype(
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §5: VALARM RELATED-TO with duplicate RELTYPE MUST be rejected."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Event reminder",
            "RELATED-TO;RELTYPE=SNOOZE;RELTYPE=PARENT:8297C37D-BA2D-4476-91AE-C1EAA364F8E1",
            "END:VALARM",
        ]
    )
    assert wire_check("I-W-029", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-030: RFC 9074 §6/§6.1 (VALARM ACKNOWLEDGED Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-030")
def test_rfc9074_valarm_acknowledged_wire_roundtrip_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: UTC ACKNOWLEDGED on VEVENT and VTODO VALARMs round-trips on the wire."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Meeting reminder\r\n"
        "ACKNOWLEDGED:20210302T151514Z\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT10M\r\n"
        "DESCRIPTION:Todo reminder\r\n"
        "ACKNOWLEDGED;VALUE=DATE-TIME;X-DEVICE=phone:20210302T152000Z\r\n"
        "END:VALARM\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-030", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-030")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-6-1: Alarm does not model a dedicated acknowledged datetime field",
)
def test_rfc9074_valarm_acknowledged_modeled_on_alarm() -> None:
    """RFC 9074 §6.1: Alarm parses ACKNOWLEDGED into a UTC datetime attribute."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Meeting reminder",
            "ACKNOWLEDGED:20210302T151514Z",
            "END:VALARM",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    alarm = cal.events[0].alarm[0]
    assert hasattr(alarm, "acknowledged")
    assert alarm.acknowledged == datetime.datetime(
        2021, 3, 2, 15, 15, 14, tzinfo=datetime.UTC
    )


@pytest.mark.spec_invariant("I-W-030")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-6-1: Alarm accepts duplicate ACKNOWLEDGED properties into extras",
)
def test_rfc9074_valarm_rejects_duplicate_acknowledged(
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §6: VALARM with more than one ACKNOWLEDGED MUST be rejected."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Meeting reminder",
            "ACKNOWLEDGED:20210302T151514Z",
            "ACKNOWLEDGED:20210302T152014Z",
            "END:VALARM",
        ]
    )
    assert wire_check("I-W-030", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-030")
@pytest.mark.parametrize(
    "ack_line",
    [
        pytest.param("ACKNOWLEDGED:20210302T151514", id="floating-datetime"),
        pytest.param(
            "ACKNOWLEDGED;TZID=America/New_York:20210302T151514Z",
            id="tzid-param-forbidden",
        ),
    ],
)
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-6-1: Alarm does not validate UTC DATE-TIME on ACKNOWLEDGED",
)
def test_rfc9074_valarm_rejects_non_utc_acknowledged(
    ack_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §6.1: Non-UTC or TZID-qualified ACKNOWLEDGED MUST be rejected."""
    ics = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Meeting reminder",
            ack_line,
            "END:VALARM",
        ]
    )
    assert wire_check("I-W-030", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-031: RFC 9074 §8/§8.1 (VALARM PROXIMITY & Nested VLOCATION)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-031")
@pytest.mark.parametrize(
    "proximity_val",
    [
        pytest.param("CONNECT", id="connect"),
        pytest.param("DISCONNECT", id="disconnect"),
        pytest.param("X-BEACON", id="x-name"),
    ],
)
def test_rfc9074_valarm_proximity_without_vlocation_control(
    proximity_val: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: CONNECT/DISCONNECT/x-name PROXIMITY round-trips on the wire."""
    ics_before = wrap_vevent(
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
            "DESCRIPTION:Car reminder",
            f"PROXIMITY:{proximity_val}",
            "END:VALARM",
        ]
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-031", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-031")
@pytest.mark.parametrize(
    ("component", "proximity_val"),
    [
        pytest.param("VEVENT", "DEPART", id="vevent-depart"),
        pytest.param("VTODO", "ARRIVE", id="vtodo-arrive"),
    ],
)
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-8-1: Alarm drops nested VLOCATION and does not model proximity",
)
def test_rfc9074_valarm_proximity_with_vlocation_roundtrip(
    component: str,
    proximity_val: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §8.2: PROXIMITY:ARRIVE/DEPART with nested VLOCATION MUST round-trip on VEVENT and VTODO."""
    alarm_lines = [
        "BEGIN:VALARM",
        "UID:77D80D14-906B-4257-963F-85B1E734DBB6",
        "ACTION:DISPLAY",
        "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
        "DESCRIPTION:Remember to buy milk",
        f"PROXIMITY:{proximity_val}",
        "BEGIN:VLOCATION",
        "UID:123456-abcdef-98765432",
        "NAME:Office",
        "URL:geo:40.443,-79.945;u=10",
        "END:VLOCATION",
        "END:VALARM",
    ]
    ics_before = (
        wrap_vevent(alarm_lines)
        if component == "VEVENT"
        else wrap_component("VTODO", alarm_lines)
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-031", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-031")
@pytest.mark.parametrize(
    "alarm_lines",
    [
        pytest.param(
            [
                "ACTION:DISPLAY",
                "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
                "DESCRIPTION:Buy milk",
                "PROXIMITY:ARRIVE",
            ],
            id="arrive-without-vlocation",
        ),
        pytest.param(
            [
                "ACTION:DISPLAY",
                "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
                "DESCRIPTION:Buy milk",
                "PROXIMITY:DEPART",
            ],
            id="depart-without-vlocation",
        ),
        pytest.param(
            [
                "ACTION:DISPLAY",
                "TRIGGER:-PT15M",
                "DESCRIPTION:Reminder",
                "BEGIN:VLOCATION",
                "UID:loc-1",
                "NAME:Office",
                "URL:geo:40.443,-79.945;u=10",
                "END:VLOCATION",
            ],
            id="vlocation-without-proximity",
        ),
        pytest.param(
            [
                "ACTION:DISPLAY",
                "TRIGGER;VALUE=DATE-TIME:19760401T005545Z",
                "DESCRIPTION:Car reminder",
                "PROXIMITY:CONNECT",
                "PROXIMITY:DISCONNECT",
            ],
            id="duplicate-proximity",
        ),
    ],
)
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-8-1: Alarm does not validate PROXIMITY cardinality or VLOCATION pairing",
)
def test_rfc9074_valarm_rejects_invalid_proximity_configurations(
    alarm_lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9074 §8/§8.1: Invalid PROXIMITY/VLOCATION combinations MUST be rejected."""
    ics = wrap_vevent(["BEGIN:VALARM", *alarm_lines, "END:VALARM"])
    assert wire_check("I-W-031", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-032: RFC 9074 §7/§7.1 (Snooze VALARM Sibling Linkage & RELTYPE=SNOOZE)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-032")
def test_rfc9074_snooze_valarm_sibling_pair_roundtrip_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: RFC 9074 §7.2 active (VEVENT) and dismissed (VTODO) snooze pairs round-trip."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:AC67C078-CED3-4BF5-9726-832C3749F627\r\n"
        "DTSTAMP:20210302T151516Z\r\n"
        "DTSTART:20210302T153000Z\r\n"
        "DTEND:20210302T163000Z\r\n"
        "SUMMARY:Meeting\r\n"
        "BEGIN:VALARM\r\n"
        "UID:8297C37D-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Event reminder\r\n"
        "ACTION:DISPLAY\r\n"
        "ACKNOWLEDGED:20210302T151514Z\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "UID:DE7B5C34-83FF-47FE-BE9E-FF41AE6DD097\r\n"
        "TRIGGER;VALUE=DATE-TIME:20210302T152000Z\r\n"
        "RELATED-TO;RELTYPE=SNOOZE:8297C37D-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "DESCRIPTION:Event reminder\r\n"
        "ACTION:DISPLAY\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20210302T152508Z\r\n"
        "BEGIN:VALARM\r\n"
        "UID:11111111-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Task reminder\r\n"
        "ACTION:DISPLAY\r\n"
        "ACKNOWLEDGED:20210302T152507Z\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "UID:87D690A7-B5E8-4EB4-8500-491F50AFE394\r\n"
        "TRIGGER;VALUE=DATE-TIME:20210302T152500Z\r\n"
        "RELATED-TO;RELTYPE=SNOOZE:11111111-BA2D-4476-91AE-C1EAA364F8E1\r\n"
        "DESCRIPTION:Task reminder\r\n"
        "ACTION:DISPLAY\r\n"
        "ACKNOWLEDGED:20210302T152507Z\r\n"
        "END:VALARM\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.events[0].alarm) == 2
    assert len(cal.todos[0].alarms) == 2
    errors = wire_check("I-W-032", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-032")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9074-7-1: RelationshipType does not yet define SNOOZE enum member",
)
def test_rfc9074_relationship_type_defines_snooze() -> None:
    """RFC 9074 §7.1: RelationshipType enum includes SNOOZE."""
    assert hasattr(RelationshipType, "SNOOZE")
    assert RelationshipType.SNOOZE == "SNOOZE"
