"""Live RFC 8607 compliance tests for `I-W-026`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VEVENT`, `VTODO`, `VJOURNAL`, and `VALARM` for RFC 8607 §4.1 `SIZE`,
§4.2 `FILENAME`, and §4.3 `MANAGED-ID` property parameters on `ATTACH`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.alarm import Action, Alarm
from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.journal import Journal
from ical.todo import Todo
from ical.types.attachment import Attachment
from ical.types.cal_address import CalAddress
from ical.types.uri import Uri

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_ATTACH_PARAMS = _INV_BY_ID["I-W-026"]

_CRLF = EncodeOptions(crlf=True)


def _component_ics(component_kind: str, attach_line: str) -> str:
    """Build a minimal valid VCALENDAR wrapping a single component with ATTACH."""
    if component_kind == "VEVENT":
        body = (
            "BEGIN:VEVENT\r\n"
            "UID:evt-8607-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\n"
            "DTEND:20250501T100000Z\r\n"
            f"{attach_line}\r\n"
            "END:VEVENT\r\n"
        )
    elif component_kind == "VTODO":
        body = (
            "BEGIN:VTODO\r\n"
            "UID:todo-8607-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            f"{attach_line}\r\n"
            "END:VTODO\r\n"
        )
    elif component_kind == "VJOURNAL":
        body = (
            "BEGIN:VJOURNAL\r\n"
            "UID:jour-8607-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            f"{attach_line}\r\n"
            "END:VJOURNAL\r\n"
        )
    else:
        body = (
            "BEGIN:VEVENT\r\n"
            "UID:evt-8607-alarm-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\n"
            "DTEND:20250501T100000Z\r\n"
            "BEGIN:VALARM\r\n"
            "ACTION:EMAIL\r\n"
            "TRIGGER:-PT15M\r\n"
            "SUMMARY:Reminder\r\n"
            "DESCRIPTION:See attached\r\n"
            "ATTENDEE:mailto:user@example.com\r\n"
            f"{attach_line}\r\n"
            "END:VALARM\r\n"
            "END:VEVENT\r\n"
        )
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        f"{body}"
        "END:VCALENDAR\r\n"
    )


def _component_attach(cal: Calendar, component_kind: str) -> list[Attachment]:
    """Return the parsed `attach` list for the target component in `cal`."""
    if component_kind == "VEVENT":
        return cal.events[0].attach
    if component_kind == "VTODO":
        return cal.todos[0].attach
    if component_kind == "VJOURNAL":
        return cal.journal[0].attach
    return cal.events[0].alarm[0].attach


def _roundtrip(ics: str) -> tuple[Calendar, str]:
    cal = IcsCalendarStream.calendar_from_ics(ics)
    return cal, IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    "attach_line",
    [
        pytest.param(
            "ATTACH;FMTTYPE=application/pdf:https://attachments.example.com/spec.pdf",
            id="uri-fmttype",
        ),
        pytest.param(
            "ATTACH;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=text/plain:SGVsbG8=",
            id="inline-binary",
        ),
    ],
)
def test_rfc8607_unmanaged_attach_roundtrip_control(
    component_kind: str, attach_line: str
) -> None:
    """Passing control: unmanaged URI and inline binary ATTACH round-trip cleanly under I-W-026."""
    ics_before = _component_ics(component_kind, attach_line)
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
def test_rfc8607_python_constructed_attach_control() -> None:
    """Passing control: Python-constructed managed Attachments serialize valid wire under I-W-026."""
    managed_attach = Attachment(
        uri=Uri("https://attachments.example.com/agenda.html"),
        fmttype="text/html",
        filename="agenda.html",
        size=5368709120,
        managed_id="aUNhbGVuZGFy",
    )
    cal = Calendar(
        events=[
            Event(
                uid="evt-py-8607-1",
                summary="Review",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                attach=[managed_attach],
                alarm=[
                    Alarm(
                        action=Action.EMAIL,
                        trigger=datetime.timedelta(minutes=-15),
                        summary="Reminder",
                        description="See attached",
                        attendees=[CalAddress(uri="mailto:user@example.com")],
                        attach=[managed_attach],
                    )
                ],
            )
        ],
        todos=[Todo(uid="todo-py-8607-1", summary="Read", attach=[managed_attach])],
        journal=[Journal(uid="jour-py-8607-1", summary="Log", attach=[managed_attach])],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_ATTACH_PARAMS, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    ("attach_line", "expected_filename"),
    [
        pytest.param(
            "ATTACH;FILENAME=agenda.html:https://attachments.example.com/rt452S",
            "agenda.html",
            id="ascii-filename",
        ),
        pytest.param(
            'ATTACH;FILENAME="meeting notes, Q1.pdf":https://attachments.example.com/q1.pdf',
            "meeting notes, Q1.pdf",
            id="quoted-filename",
        ),
        pytest.param(
            'ATTACH;FILENAME="Fødselsdag_40.pdf":https://attachments.example.com/bday.pdf',
            "Fødselsdag_40.pdf",
            id="unicode-filename",
        ),
    ],
)
def test_rfc8607_filename_roundtrip(
    component_kind: str, attach_line: str, expected_filename: str
) -> None:
    """RFC 8607 §4.2: FILENAME parameter on ATTACH MUST survive round-trip."""
    ics_before = _component_ics(component_kind, attach_line)
    cal, ics_after = _roundtrip(ics_before)
    attachments = _component_attach(cal, component_kind)
    assert len(attachments) == 1
    assert attachments[0].filename == expected_filename

    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    ("attach_line", "expected_size"),
    [
        pytest.param(
            "ATTACH;SIZE=1234:https://attachments.example.com/abcd.txt",
            1234,
            id="small-size",
        ),
        pytest.param(
            "ATTACH;SIZE=5368709120:https://attachments.example.com/large.bin",
            5368709120,
            id="extended-64bit-size",
        ),
    ],
)
def test_rfc8607_size_roundtrip(
    component_kind: str, attach_line: str, expected_size: int
) -> None:
    """RFC 8607 §4.1: SIZE parameter on ATTACH (including > 2^31-1) MUST survive round-trip."""
    ics_before = _component_ics(component_kind, attach_line)
    cal, ics_after = _roundtrip(ics_before)
    attachments = _component_attach(cal, component_kind)
    assert len(attachments) == 1
    assert attachments[0].size == expected_size

    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    ("attach_line", "expected_managed_id"),
    [
        pytest.param(
            "ATTACH;MANAGED-ID=aUNhbGVuZGFy:https://attachments.example.com/abcd.txt",
            "aUNhbGVuZGFy",
            id="managed-id-only",
        ),
        pytest.param(
            "ATTACH;MANAGED-ID=97S;FMTTYPE=text/html;SIZE=59;FILENAME=agenda.html:"
            "https://cal.example.com/attach/64/34X22R",
            "97S",
            id="full-managed-attach",
        ),
    ],
)
def test_rfc8607_managed_id_roundtrip(
    component_kind: str, attach_line: str, expected_managed_id: str
) -> None:
    """RFC 8607 §4.3: MANAGED-ID (and combined RFC 8607 parameters) on ATTACH MUST survive round-trip."""
    ics_before = _component_ics(component_kind, attach_line)
    cal, ics_after = _roundtrip(ics_before)
    attachments = _component_attach(cal, component_kind)
    assert len(attachments) == 1
    assert attachments[0].managed_id == expected_managed_id

    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.parametrize(
    "attach_line",
    [
        pytest.param(
            "ATTACH;SIZE=0:https://attachments.example.com/empty.txt",
            id="size-zero",
        ),
        pytest.param(
            "ATTACH;SIZE=-5:https://attachments.example.com/neg.txt",
            id="size-negative",
        ),
        pytest.param(
            "ATTACH;SIZE=12kb:https://attachments.example.com/non-numeric.txt",
            id="size-non-numeric",
        ),
        pytest.param(
            "ATTACH;SIZE=0123:https://attachments.example.com/leading-zero.txt",
            id="size-leading-zero",
        ),
        pytest.param(
            'ATTACH;FILENAME="":https://attachments.example.com/empty-name.pdf',
            id="empty-filename",
        ),
        pytest.param(
            'ATTACH;MANAGED-ID="":https://attachments.example.com/empty-id.pdf',
            id="empty-managed-id",
        ),
        pytest.param(
            "ATTACH;FILENAME=a.pdf;FILENAME=b.pdf:https://attachments.example.com/dup.pdf",
            id="duplicate-filename",
        ),
        pytest.param(
            "ATTACH;SIZE=10;SIZE=20:https://attachments.example.com/dup.pdf",
            id="duplicate-size",
        ),
        pytest.param(
            "ATTACH;MANAGED-ID=id1;MANAGED-ID=id2:https://attachments.example.com/dup.pdf",
            id="duplicate-managed-id",
        ),
        pytest.param(
            "ATTACH;VALUE=BINARY;ENCODING=BASE64;MANAGED-ID=abc:SGVsbG8=",
            id="managed-id-inline-binary",
        ),
    ],
)
def test_rfc8607_invalid_attach_params_rejected(attach_line: str) -> None:
    """RFC 8607 §§4.1-4.3: Invalid SIZE, FILENAME, or MANAGED-ID parameters violate I-W-026 and are rejected."""
    ics = _component_ics("VEVENT", attach_line)
    assert run_wire_check(_INV_ATTACH_PARAMS, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)
