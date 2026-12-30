"""Live RFC 6638 compliance tests for `I-W-052`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`, `VALARM`, and `VAVAILABILITY`
for RFC 6638 §7.1 `SCHEDULE-AGENT`, §7.2 `SCHEDULE-FORCE-SEND`, and §7.3
`SCHEDULE-STATUS` property parameters on `ATTENDEE` and `ORGANIZER`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.todo import Todo
from ical.types.cal_address import CalAddress
from ical.types.uri import Uri

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair
from .builders import wrap_vevent

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_SCHEDULE_PARAMS = _INV_BY_ID["I-W-052"]

_CRLF = EncodeOptions(crlf=True)


def _roundtrip(ics: str) -> tuple[Calendar, str]:
    cal = IcsCalendarStream.calendar_from_ics(ics)
    return cal, IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)


@pytest.mark.spec_invariant("I-W-052")
@pytest.mark.parametrize(
    ("prop_line", "field", "expected"),
    [
        pytest.param(
            "ATTENDEE;SCHEDULE-AGENT=SERVER:mailto:a@example.com",
            "schedule_agent",
            "SERVER",
            id="attendee-agent-server",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-AGENT=CLIENT:mailto:a@example.com",
            "schedule_agent",
            "CLIENT",
            id="attendee-agent-client",
        ),
        pytest.param(
            "ATTENDEE;schedule-agent=client:mailto:a@example.com",
            "schedule_agent",
            "client",
            id="attendee-agent-lowercase",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-AGENT=NONE:mailto:a@example.com",
            "schedule_agent",
            "NONE",
            id="attendee-agent-none",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-AGENT=X-CUSTOM:mailto:a@example.com",
            "schedule_agent",
            "X-CUSTOM",
            id="attendee-agent-x-name",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-FORCE-SEND=REQUEST:mailto:a@example.com",
            "schedule_force_send",
            "REQUEST",
            id="attendee-force-send-request",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-STATUS=2.0:mailto:a@example.com",
            "schedule_status",
            "2.0",
            id="attendee-status-single",
        ),
        pytest.param(
            'ATTENDEE;SCHEDULE-STATUS="2.0,2.4":mailto:a@example.com',
            "schedule_status",
            "2.0,2.4",
            id="attendee-status-multi",
        ),
        pytest.param(
            "ATTENDEE;CN=Long Attendee Name;SCHEDULE-AGENT=CLIENT;\r\n"
            ' SCHEDULE-STATUS="2.0,2.4":mailto:folded-user@example.com',
            "schedule_status",
            "2.0,2.4",
            id="attendee-folded-75-octets",
        ),
    ],
)
def test_rfc6638_attendee_schedule_params_roundtrip(
    prop_line: str, field: str, expected: str
) -> None:
    """RFC 6638 §7.1-§7.3: SCHEDULE-* parameters on ATTENDEE survive round-trip."""
    ics_before = wrap_vevent(
        [prop_line],
        uid="evt-6638-1",
        dtstamp="20250501T080000Z",
    )
    cal, ics_after = _roundtrip(ics_before)
    assert getattr(cal.events[0].attendees[0], field) == expected
    errors = run_wire_check(
        _INV_SCHEDULE_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-052")
def test_rfc6638_organizer_and_multi_component_roundtrip() -> None:
    """RFC 6638 §7.1-§7.3: SCHEDULE-* parameters round-trip across VEVENT, VTODO, VJOURNAL, VFREEBUSY, VALARM, and VAVAILABILITY."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-6638-org\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "ORGANIZER;SCHEDULE-AGENT=SERVER;SCHEDULE-FORCE-SEND=REPLY;"
        'SCHEDULE-STATUS="2.0,2.4":mailto:org@example.com\r\n'
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT15M\r\n"
        "SUMMARY:Reminder\r\n"
        "DESCRIPTION:Soon\r\n"
        "ATTENDEE;SCHEDULE-AGENT=CLIENT:mailto:alarm@example.com\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-6638-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;SCHEDULE-AGENT=CLIENT;SCHEDULE-STATUS=2.0:mailto:org@example.com\r\n"
        'ATTENDEE;SCHEDULE-AGENT=CLIENT;SCHEDULE-STATUS="2.0,3.7":mailto:dev@example.com\r\n'
        "END:VTODO\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:jour-6638-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;SCHEDULE-AGENT=NONE:mailto:writer@example.com\r\n"
        "ATTENDEE;SCHEDULE-STATUS=2.0:mailto:reader@example.com\r\n"
        "END:VJOURNAL\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-6638-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;SCHEDULE-AGENT=SERVER:mailto:sched@example.com\r\n"
        "ATTENDEE;SCHEDULE-STATUS=2.0:mailto:guest@example.com\r\n"
        "END:VFREEBUSY\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:avail-6638-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;SCHEDULE-AGENT=CLIENT:mailto:avail@example.com\r\n"
        "END:VAVAILABILITY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = _roundtrip(ics_before)
    assert cal.events[0].organizer is not None
    assert cal.events[0].organizer.schedule_agent == "SERVER"
    assert cal.events[0].organizer.schedule_force_send == "REPLY"
    assert cal.events[0].organizer.schedule_status == "2.0,2.4"
    assert cal.events[0].alarm[0].attendees[0].schedule_agent == "CLIENT"
    assert cal.journal[0].organizer is not None
    assert cal.journal[0].organizer.schedule_agent == "NONE"
    assert cal.freebusy[0].attendees[0].schedule_status == "2.0"
    assert cal.availability[0].organizer is not None
    assert cal.availability[0].organizer.schedule_agent == "CLIENT"
    errors = run_wire_check(
        _INV_SCHEDULE_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-052")
def test_rfc6638_python_constructed_cal_address_control() -> None:
    """Passing control: Python-constructed CalAddress with SCHEDULE-* parameters serializes valid wire."""
    cal = Calendar(
        events=[
            Event(
                uid="evt-py-6638-1",
                summary="Sync",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                organizer=CalAddress(
                    uri=Uri("mailto:org@example.com"),
                    schedule_agent="SERVER",
                    schedule_force_send="REPLY",
                    schedule_status="2.0",
                ),
                attendees=[
                    CalAddress(
                        uri=Uri("mailto:att@example.com"),
                        schedule_agent="NONE",
                        schedule_status="2.0,2.4",
                    )
                ],
            )
        ],
        todos=[
            Todo(
                uid="todo-py-6638-1",
                summary="Review",
                attendees=[
                    CalAddress(
                        uri=Uri("mailto:att@example.com"),
                        schedule_force_send="REQUEST",
                    )
                ],
            )
        ],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_SCHEDULE_PARAMS, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-052")
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param(
            "ATTENDEE;SCHEDULE-AGENT=CLIENT;SCHEDULE-AGENT=SERVER:mailto:a@example.com",
            id="duplicate-schedule-agent",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-AGENT=CLIENT,SERVER:mailto:a@example.com",
            id="multi-value-schedule-agent",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-FORCE-SEND=REQUEST;SCHEDULE-FORCE-SEND=REPLY:mailto:a@example.com",
            id="duplicate-schedule-force-send",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-STATUS=2.0,2.4:mailto:a@example.com",
            id="unquoted-multi-value-schedule-status",
        ),
        pytest.param(
            "ORGANIZER;SCHEDULE-STATUS=2.0;SCHEDULE-STATUS=2.4:mailto:org@example.com",
            id="duplicate-schedule-status",
        ),
    ],
)
def test_rfc6638_invalid_cardinality_rejected(prop_line: str) -> None:
    """RFC 6638 §7.1-§7.3: Duplicate or unquoted multi-valued SCHEDULE-* parameters are rejected."""
    ics = wrap_vevent(
        [prop_line],
        uid="evt-6638-bad",
        dtstamp="20250501T080000Z",
    )
    assert run_wire_check(_INV_SCHEDULE_PARAMS, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-052")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 6638 §7.1-§7.3 value syntax (iana-token/x-name and statcode) is not yet validated on CalAddress",
)
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param(
            'ATTENDEE;SCHEDULE-AGENT="bad value":mailto:a@example.com',
            id="invalid-schedule-agent-token",
        ),
        pytest.param(
            'ATTENDEE;SCHEDULE-FORCE-SEND="bad value":mailto:a@example.com',
            id="invalid-schedule-force-send-token",
        ),
        pytest.param(
            "ATTENDEE;SCHEDULE-STATUS=not-a-code:mailto:a@example.com",
            id="invalid-schedule-status-statcode",
        ),
    ],
)
def test_rfc6638_invalid_value_syntax_rejected(prop_line: str) -> None:
    """RFC 6638 §7.1-§7.3: Invalid SCHEDULE-* token or statcode syntax violates I-W-052."""
    ics = wrap_vevent(
        [prop_line],
        uid="evt-6638-bad-syntax",
        dtstamp="20250501T080000Z",
    )
    assert run_wire_check(_INV_SCHEDULE_PARAMS, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)
