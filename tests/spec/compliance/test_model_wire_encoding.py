"""Python-model wire-encoding and invalid-input rejection compliance tests.

Verifies `I-W-001`, `I-W-008`, `I-W-011`, and `I-W-012` when serializing
Python domain models (`Event`, `Alarm`, `Location`, `Todo`, `Journal`,
`FreeBusy`) directly to `.ics` wire format.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime
from typing import Any
import zoneinfo

import pytest

from ical.alarm import Alarm
from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.location import Location
from ical.todo import Todo
from ical.types import (
    Attachment,
    CalAddress,
    Classification,
    Conference,
    ExtraProperty,
    ExtraPropertyParameter,
    Geo,
    Image,
    RelatedTo,
)

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_WIRE_ABNF = _INV_BY_ID["I-W-001"]
_INV_VALARM_VALID = _INV_BY_ID["I-W-008"]
_INV_RFC6868_CARET = _INV_BY_ID["I-W-011"]
_INV_VLOCATION_VALID = _INV_BY_ID["I-W-012"]


def _base_event(**kwargs: Any) -> Event:
    defaults: dict[str, Any] = {
        "summary": "Wire encode test",
        "dtstart": datetime.date(2025, 5, 1),
        "dtend": datetime.date(2025, 5, 2),
    }
    return Event(**(defaults | kwargs))


# Python-model wire-encoding edge cases checked against I-W-001 (RFC 5545 §3.1 ABNF).
_WIRE_ENCODE_EDGE_CASES: list[tuple[str, Callable[[], Event]]] = [
    (
        "text-control-chars-and-newlines",
        lambda: _base_event(
            summary="Title\r\nLine2\x00",
            description="A;B,C\\D\nE\x07",
        ),
    ),
    (
        "param-control-char",
        lambda: _base_event(
            organizer=CalAddress(uri="mailto:a@b.com", common_name="Alice\x00Smith")
        ),
    ),
    (
        "related-to-newline",
        lambda: _base_event(related_to=[RelatedTo(uid="uid-1\nuid-2")]),
    ),
    (
        "extra-property-newline",
        lambda: _base_event(
            extras=[ExtraProperty(name="X-NOTE", value="line1\nline2")]
        ),
    ),
]

# Malformed Python-model inputs that must be rejected rather than emitting invalid ABNF.
_WIRE_ENCODE_REJECT_CASES: list[tuple[str, Callable[[], Event]]] = [
    (
        "uri-url-newline",
        lambda: _base_event(url="https://example.com/\nfoo"),
    ),
    (
        "cal-address-uri-newline",
        lambda: _base_event(attendees=[CalAddress(uri="mailto:a@b.com\nX-BAD:1")]),
    ),
    (
        "conference-uri-newline",
        lambda: _base_event(conference=[Conference(uri="https://example.com\nfoo")]),
    ),
    (
        "attachment-uri-newline",
        lambda: _base_event(attach=[Attachment(uri="https://example.com\nfoo")]),
    ),
    (
        "image-uri-newline",
        lambda: _base_event(image=[Image(uri="https://example.com\nfoo")]),
    ),
    (
        "extra-property-invalid-name",
        lambda: _base_event(extras=[ExtraProperty(name="X_BAD", value="ok")]),
    ),
    (
        "extra-param-invalid-name",
        lambda: _base_event(
            extras=[
                ExtraProperty(
                    name="X-OK",
                    value="ok",
                    params=[ExtraPropertyParameter(name="X_BAD", values=["1"])],
                )
            ]
        ),
    ),
    (
        "classification-newline",
        lambda: _base_event(classification=Classification("X-CUSTOM\nBAD")),
    ),
]

# Python-model VALARM encoding edge cases checked against I-W-008 (RFC 5545 §3.6.6 / §3.8.6.3).
_VALARM_MODEL_EDGE_CASES: list[tuple[str, Callable[[], Event]]] = [
    (
        "alarm-utc-trigger",
        lambda: _base_event(
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Hi",
                    trigger=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                )
            ]
        ),
    ),
    (
        "alarm-non-utc-trigger",
        lambda: _base_event(
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Hi",
                    trigger=datetime.datetime(
                        2025, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
                    ),
                )
            ]
        ),
    ),
    (
        "alarm-naive-trigger",
        lambda: _base_event(
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Hi",
                    trigger=datetime.datetime(2025, 5, 1, 9, 0),
                )
            ]
        ),
    ),
]


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(
    "event_factory",
    [pytest.param(fn, id=case_id) for case_id, fn in _WIRE_ENCODE_EDGE_CASES],
)
def test_wire_invariant_model_encoding_edge_cases(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-001: Serializing Python models with EncodeOptions(crlf=True) yields valid ABNF."""
    cal = Calendar(events=[event_factory()])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_WIRE_ABNF, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(
    "event_factory",
    [pytest.param(fn, id=case_id) for case_id, fn in _WIRE_ENCODE_REJECT_CASES],
)
def test_wire_invariant_model_encoding_rejects_invalid_inputs(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-001: Malformed URIs, names, and tokens are rejected instead of emitting invalid ABNF."""
    with pytest.raises((CalendarParseError, ValueError)):
        cal = Calendar(events=[event_factory()])
        IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))


@pytest.mark.spec_invariant("I-W-008")
@pytest.mark.parametrize(
    "event_factory",
    [pytest.param(fn, id=case_id) for case_id, fn in _VALARM_MODEL_EDGE_CASES],
)
def test_wire_invariant_valarm_model_encoding_edge_cases(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-008: Serializing Alarm models produces RFC 5545 §3.6.6 / §3.8.6.3 compliant VALARM."""
    cal = Calendar(events=[event_factory()])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-011")
def test_wire_invariant_rfc6868_model_encoding() -> None:
    """I-W-011: Python model parameter values with quotes, newlines, and carets encode cleanly."""
    event = _base_event(
        attendees=[
            CalAddress(
                uri="mailto:babe@example.com",
                common_name='George "Babe"\nRuth ^x ^',
            )
        ],
        extras=[
            ExtraProperty(
                name="X-NOTE",
                value="ok",
                params=[
                    ExtraPropertyParameter(
                        name="X-ADDR",
                        values=['Line1\r\nLine2, "Quoted"; ^^raw^z'],
                    )
                ],
            )
        ],
    )
    cal = Calendar(events=[event])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    assert not run_wire_check(_INV_RFC6868_CARET, WirePair(ics_after=ics_out))

    cal2 = IcsCalendarStream.calendar_from_ics(ics_out)
    assert cal2.events[0].attendees[0].common_name == 'George "Babe"\nRuth ^x ^'
    assert cal2.events[0].extras[0].params == [
        ExtraPropertyParameter(
            name="X-ADDR",
            values=['Line1\nLine2, "Quoted"; ^^raw^z'],
        )
    ]


@pytest.mark.spec_invariant("I-W-012")
def test_wire_invariant_vlocation_model_encoding() -> None:
    """I-W-012: Serializing Location models on all four parent components satisfies RFC 9073 §7.2."""
    venue = Location(
        uid="loc-venue",
        name="Main, Hall",
        description="Level; 2",
        geo=Geo(lat=40.7651, lng=-73.9799),
        location_type=["hotel", "restaurant"],
        extras=[
            ExtraProperty(
                name="STRUCTURED-DATA",
                value="http://dir.example.com/venues/hall.vcf",
                params=[ExtraPropertyParameter(name="VALUE", values=["URI"])],
            ),
            ExtraProperty(name="X-ACCESS", value="wheelchair"),
        ],
    )
    minimal = Location(uid="loc-min")
    cal = Calendar(
        events=[_base_event(locations=[venue, minimal])],
        todos=[Todo(summary="Inspect venue", locations=[venue])],
        journal=[Journal(summary="Site notes", locations=[minimal])],
        freebusy=[FreeBusy(locations=[minimal])],
    )
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_VLOCATION_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors
