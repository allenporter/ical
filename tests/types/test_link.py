"""Tests for RFC 9253 LINK data type."""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parse_context import allow_partial_parse
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.todo import Todo
from ical.types import Link, LinkValueType


def _vevent_ics(link_line: str) -> str:
    """Wrap a single LINK line inside a minimal VCALENDAR/VEVENT."""
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        f"{link_line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def test_link_value_uri_roundtrip() -> None:
    """LINK with VALUE=URI, FMTTYPE, LABEL, and LANGUAGE round-trips without TEXT escaping."""
    uri = "https://example.com/events;v=1,2"
    ics = _vevent_ics(
        f"LINK;LINKREL=SOURCE;LABEL=Venue;FMTTYPE=text/html;LANGUAGE=en;VALUE=URI:{uri}"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    expected = [
        Link(
            value=uri,
            linkrel="SOURCE",
            value_type=LinkValueType.URI,
            fmttype="text/html",
            label="Venue",
            language="en",
        )
    ]
    assert cal.events[0].link == expected
    assert cal.events[0].attach == []

    serialized = IcsCalendarStream.calendar_to_ics(cal)
    unfolded = serialized.replace("\r\n ", "").replace("\n ", "")
    assert (
        f"LINK;VALUE=URI;LINKREL=SOURCE;FMTTYPE=text/html;LABEL=Venue;LANGUAGE=en:{uri}"
        in unfolded
    )
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].link == expected


def test_link_xml_reference_and_uri_linkrel_roundtrip() -> None:
    """LINK with VALUE=XML-REFERENCE and quoted URI LINKREL round-trips cleanly."""
    ics = _vevent_ics(
        'LINK;LINKREL="https://example.com/linkrel/cost";VALUE=XML-REFERENCE:'
        "https://example.com/doc.xml#xpointer(//Cost)"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    expected = [
        Link(
            value="https://example.com/doc.xml#xpointer(//Cost)",
            linkrel="https://example.com/linkrel/cost",
            value_type=LinkValueType.XML_REFERENCE,
        )
    ]
    assert cal.events[0].link == expected

    serialized = IcsCalendarStream.calendar_to_ics(cal)
    unfolded = serialized.replace("\r\n ", "").replace("\n ", "")
    assert (
        'LINK;VALUE=XML-REFERENCE;LINKREL="https://example.com/linkrel/cost":'
        "https://example.com/doc.xml#xpointer(//Cost)" in unfolded
    )
    assert IcsCalendarStream.calendar_from_ics(serialized).events[0].link == expected


def test_link_value_uid_cross_component_and_escaped_text_roundtrip() -> None:
    """LINK with VALUE=UID resolves another component in the same calendar and escapes TEXT."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        r"UID:evt\;target\,1"
        "\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        r"LINK;LINKREL=related;VALUE=UID:evt\;target\,1"
        "\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    expected = [
        Link(
            value="evt;target,1",
            linkrel="related",
            value_type=LinkValueType.UID,
        )
    ]
    assert cal.todos[0].link == expected
    serialized = IcsCalendarStream.calendar_to_ics(cal)
    assert r"LINK;VALUE=UID;LINKREL=related:evt\;target\,1" in serialized
    assert IcsCalendarStream.calendar_from_ics(serialized).todos[0].link == expected


def test_link_coexists_with_attach_without_mixing() -> None:
    """RFC 9253 Section 1.4: LINK and ATTACH remain separate properties."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "ATTACH:https://example.com/agenda.pdf\r\n"
        "LINK;LINKREL=describedby;VALUE=URI:https://example.com/notes\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert len(cal.events[0].attach) == 1
    assert len(cal.events[0].link) == 1
    assert cal.events[0].link[0].value == "https://example.com/notes"


@pytest.mark.parametrize(
    "bad_link",
    [
        pytest.param("LINK;LINKREL=SOURCE:https://example.com/events", id="no-value"),
        pytest.param("LINK;VALUE=URI:https://example.com/events", id="no-linkrel"),
        pytest.param(
            "LINK;LINKREL=SOURCE;VALUE=TEXT:plain-text", id="unsupported-value"
        ),
        pytest.param(
            'LINK;LINKREL="bad linkrel!";VALUE=URI:https://example.com/events',
            id="invalid-linkrel",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE;FMTTYPE=not-a-mime;VALUE=URI:https://example.com/events",
            id="invalid-fmttype",
        ),
        pytest.param("LINK;LINKREL=SOURCE;VALUE=URI:not-a-uri", id="invalid-uri"),
        pytest.param(
            "LINK;LINKREL=describedby;VALUE=XML-REFERENCE:https://example.com/doc.xml",
            id="xml-ref-no-fragment",
        ),
        pytest.param("LINK;LINKREL=related;VALUE=UID:", id="empty-uid"),
        pytest.param("LINK;LINKREL=related;VALUE=UID:missing-uid", id="dangling-uid"),
        pytest.param("LINK;LINKREL=related;VALUE=UID:evt-1", id="self-uid"),
        pytest.param(
            "LINK;LINKREL=SOURCE;FMTTYPE=text/html;FMTTYPE=text/plain;VALUE=URI:https://example.com",
            id="duplicate-fmttype",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE;LINKREL=alternate;VALUE=URI:https://example.com",
            id="duplicate-linkrel",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE;LABEL=A;LABEL=B;VALUE=URI:https://example.com",
            id="duplicate-label",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE;LANGUAGE=en;LANGUAGE=fr;VALUE=URI:https://example.com",
            id="duplicate-language",
        ),
    ],
)
def test_invalid_link_rejected(bad_link: str) -> None:
    """Invalid LINK properties raise CalendarParseError."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(_vevent_ics(bad_link))


def test_link_uid_cross_vcalendar_collection_rejected() -> None:
    """RFC 9253 Section 2: VALUE=UID referencing another VCALENDAR is rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "LINK;LINKREL=related;VALUE=UID:evt-other-cal\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-other-cal\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="unknown UID"):
        IcsCalendarStream.from_ics(ics)


def test_python_constructed_link_defaults_to_value_uri() -> None:
    """Direct Python construction defaults to VALUE=URI and encodes required params."""
    lnk = Link(value="https://example.com/cal.html", linkrel="alternate")
    assert lnk.value_type == LinkValueType.URI
    prop = Link.__encode_property__(lnk)
    assert prop == ParsedProperty(
        name="",
        value="https://example.com/cal.html",
        params=[
            ParsedPropertyParameter(name="VALUE", values=["URI"]),
            ParsedPropertyParameter(name="LINKREL", values=["alternate"]),
        ],
    )


def test_python_constructed_calendar_accepts_cross_component_uid_link() -> None:
    """Calendar construction accepts a VALUE=UID link to another component in the calendar."""
    evt = Event(
        uid="evt-1",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
    )
    todo = Todo(
        uid="todo-1",
        link=[
            Link(value="evt-1", linkrel="related", value_type=LinkValueType.UID),
        ],
    )
    cal = Calendar(events=[evt], todos=[todo])
    assert cal.todos[0].link[0].value == "evt-1"


def test_python_constructed_calendar_rejects_self_uid_link() -> None:
    """Calendar construction rejects a VALUE=UID link referencing its own component UID."""
    with pytest.raises(CalendarParseError, match="own component UID"):
        Calendar(
            todos=[
                Todo(
                    uid="todo-self",
                    link=[
                        Link(
                            value="todo-self",
                            linkrel="related",
                            value_type=LinkValueType.UID,
                        )
                    ],
                )
            ]
        )


def test_link_multi_valued_extension_param_tolerated() -> None:
    """Multi-valued X-* extension parameters on LINK are tolerated."""
    ics = _vevent_ics(
        "LINK;VALUE=URI;LINKREL=alternate;X-TAGS=a,b:https://example.com/events"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.events[0].link == [
        Link(
            value="https://example.com/events",
            linkrel="alternate",
            value_type=LinkValueType.URI,
        )
    ]


def test_link_lowercase_value_type_parsed() -> None:
    """Lowercase VALUE and LINKREL parameters parse cleanly on LINK."""
    ics = _vevent_ics("LINK;value=uri;linkrel=alternate:https://example.com/events")
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.events[0].link == [
        Link(
            value="https://example.com/events",
            linkrel="alternate",
            value_type=LinkValueType.URI,
        )
    ]


def test_link_uid_partial_parse_tolerates_skipped_target() -> None:
    """allow_partial_parse() does not abort the calendar when a LINK VALUE=UID target is missing."""
    ics = _vevent_ics("LINK;LINKREL=related;VALUE=UID:skipped-target-uid")
    with allow_partial_parse():
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert len(cal.events) == 1
    assert cal.events[0].link[0].value == "skipped-target-uid"


def test_link_uid_from_timezone_to_event_succeeds() -> None:
    """A component without a UID (VTIMEZONE) may LINK with VALUE=UID to a VEVENT in the same calendar."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:Etc/UTC\r\n"
        "LINK;LINKREL=related;VALUE=UID:evt-1\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19700101T000000\r\n"
        "TZOFFSETFROM:+0000\r\n"
        "TZOFFSETTO:+0000\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.timezones[0].link[0].value == "evt-1"


def test_direct_parsed_property_accepts_lowercase_params() -> None:
    """Direct ParsedProperty parsing handles lowercase value and linkrel parameters."""
    prop = ParsedProperty(
        name="LINK",
        value="https://example.com/events",
        params=[
            ParsedPropertyParameter(name="value", values=["uri"]),
            ParsedPropertyParameter(name="linkrel", values=["alternate"]),
        ],
    )
    lnk = Link.model_validate(Link.__parse_property_value__(prop))
    assert lnk == Link(
        value="https://example.com/events",
        value_type=LinkValueType.URI,
        linkrel="alternate",
    )


def test_direct_parsed_property_rejects_mixed_case_invalid_value_type() -> None:
    """Direct ParsedProperty parsing rejects unsupported Value=TEXT regardless of casing."""
    bad_prop = ParsedProperty(
        name="LINK",
        value="https://example.com/events",
        params=[
            ParsedPropertyParameter(name="Value", values=["TEXT"]),
            ParsedPropertyParameter(name="LinkRel", values=["alternate"]),
        ],
    )
    with pytest.raises(ValueError):
        Link.model_validate(Link.__parse_property_value__(bad_prop))
