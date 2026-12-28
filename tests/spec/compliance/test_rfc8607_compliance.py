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
    """Passing control: Python-constructed Attachments across VEVENT, VTODO, VJOURNAL, VALARM pass I-W-026."""
    uri_attach = Attachment(
        uri=Uri("https://attachments.example.com/agenda.html"),
        FMTTYPE="text/html",
    )
    cal = Calendar(
        events=[
            Event(
                uid="evt-py-8607-1",
                summary="Review",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                attach=[uri_attach],
                alarms=[
                    Alarm(
                        action=Action.EMAIL,
                        trigger=datetime.timedelta(minutes=-15),
                        summary="Reminder",
                        description="See attached",
                        attendees=[CalAddress(uri="mailto:user@example.com")],
                        attach=[uri_attach],
                    )
                ],
            )
        ],
        todos=[Todo(uid="todo-py-8607-1", summary="Read", attach=[uri_attach])],
        journal=[Journal(uid="jour-py-8607-1", summary="Log", attach=[uri_attach])],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_ATTACH_PARAMS, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 8607 §4.2: Attachment does not model FILENAME yet, so FILENAME is dropped on round-trip",
)
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    "attach_line",
    [
        pytest.param(
            "ATTACH;FILENAME=agenda.html:https://attachments.example.com/rt452S",
            id="ascii-filename",
        ),
        pytest.param(
            'ATTACH;FILENAME="meeting notes, Q1.pdf":https://attachments.example.com/q1.pdf',
            id="quoted-filename",
        ),
        pytest.param(
            'ATTACH;FILENAME="Fødselsdag_40.pdf":https://attachments.example.com/bday.pdf',
            id="unicode-filename",
        ),
    ],
)
def test_rfc8607_filename_roundtrip(component_kind: str, attach_line: str) -> None:
    """RFC 8607 §4.2: FILENAME parameter on ATTACH MUST survive round-trip."""
    ics_before = _component_ics(component_kind, attach_line)
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 8607 §4.1: Attachment does not model SIZE yet, so SIZE is dropped on round-trip",
)
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    "attach_line",
    [
        pytest.param(
            "ATTACH;SIZE=1234:https://attachments.example.com/abcd.txt",
            id="small-size",
        ),
        pytest.param(
            "ATTACH;SIZE=5368709120:https://attachments.example.com/large.bin",
            id="extended-64bit-size",
        ),
    ],
)
def test_rfc8607_size_roundtrip(component_kind: str, attach_line: str) -> None:
    """RFC 8607 §4.1: SIZE parameter on ATTACH (including > 2^31-1) MUST survive round-trip."""
    ics_before = _component_ics(component_kind, attach_line)
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-026")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 8607 §4.3: Attachment does not model MANAGED-ID yet, so MANAGED-ID is dropped on round-trip",
)
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VALARM"])
@pytest.mark.parametrize(
    "attach_line",
    [
        pytest.param(
            "ATTACH;MANAGED-ID=aUNhbGVuZGFy:https://attachments.example.com/abcd.txt",
            id="managed-id-only",
        ),
        pytest.param(
            "ATTACH;MANAGED-ID=97S;FMTTYPE=text/html;SIZE=59;FILENAME=agenda.html:"
            "https://cal.example.com/attach/64/34X22R",
            id="full-managed-attach",
        ),
    ],
)
def test_rfc8607_managed_id_roundtrip(component_kind: str, attach_line: str) -> None:
    """RFC 8607 §4.3: MANAGED-ID (and combined RFC 8607 parameters) on ATTACH MUST survive round-trip."""
    ics_before = _component_ics(component_kind, attach_line)
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_ATTACH_PARAMS, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors
