"""Tests for RFC 9073 STRUCTURED-DATA property type."""

from __future__ import annotations

import datetime
import pytest
from pydantic import ValidationError

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import StructuredData, StructuredDataValueType


def _event_ics(lines: list[str]) -> str:
    """Build a minimal VCALENDAR containing one VEVENT with the given lines."""
    body = "\r\n".join(lines)
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:sdata-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        f"{body}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def _unfold(ics: str) -> str:
    """Unfold RFC 5545 folded content lines for substring assertions."""
    return ics.replace("\r\n ", "").replace("\n ", "")


def test_structured_data_text_roundtrip() -> None:
    """VALUE=TEXT with FMTTYPE, SCHEMA, and escaped TEXT round-trips cleanly."""
    ics = _event_ics(
        [
            "STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/ld+json;"
            'SCHEMA="https://schema.org/Event":'
            r'{"@type":"Event"\,"name":"A\; B"}\n',
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    items = cal.events[0].structured_data
    assert len(items) == 1
    assert items[0].value_type == StructuredDataValueType.TEXT
    assert items[0].value == '{"@type":"Event","name":"A; B"}\n'
    assert items[0].fmttype == "application/ld+json"
    assert items[0].schema_uri == "https://schema.org/Event"

    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert "STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/ld+json;" in serialized
    assert 'SCHEMA="https://schema.org/Event"' in serialized
    assert r'{"@type":"Event"\,"name":"A\; B"}\n' in serialized
    assert "ENCODING=" not in serialized

    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal)
    )
    assert reparsed.events[0].structured_data == items


def test_structured_data_binary_roundtrip() -> None:
    """VALUE=BINARY with ENCODING=BASE64 decodes to bytes and re-encodes as base64."""
    ics = _event_ics(
        [
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;"
            'FMTTYPE=application/ld+json;SCHEMA="https://schema.org/Event":e30=',
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    items = cal.events[0].structured_data
    assert len(items) == 1
    assert items[0].value_type == StructuredDataValueType.BINARY
    assert items[0].value == b"{}"
    assert items[0].fmttype == "application/ld+json"
    assert items[0].schema_uri == "https://schema.org/Event"

    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert "VALUE=BINARY" in serialized
    assert "ENCODING=BASE64" in serialized
    assert ":e30=" in serialized

    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal)
    )
    assert reparsed.events[0].structured_data == items


def test_structured_data_uri_roundtrip_without_optional_params() -> None:
    """VALUE=URI works without FMTTYPE/SCHEMA and avoids TEXT escaping."""
    ics = _event_ics(
        [
            "STRUCTURED-DATA;VALUE=URI:https://dir.example.com/events/1,2;v=3.json",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    items = cal.events[0].structured_data
    assert len(items) == 1
    assert items[0].value_type == StructuredDataValueType.URI
    assert items[0].value == "https://dir.example.com/events/1,2;v=3.json"
    assert items[0].fmttype is None
    assert items[0].schema_uri is None

    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert (
        "STRUCTURED-DATA;VALUE=URI:"
        "https://dir.example.com/events/1,2;v=3.json" in serialized
    )


def test_structured_data_uri_with_optional_fmttype_and_schema() -> None:
    """VALUE=URI preserves optional FMTTYPE and SCHEMA parameters."""
    ics = _event_ics(
        [
            "STRUCTURED-DATA;VALUE=URI;FMTTYPE=text/vcard;"
            'SCHEMA="https://schema.org/Place":https://dir.example.com/1.vcf',
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    item = cal.events[0].structured_data[0]
    assert item.value_type == StructuredDataValueType.URI
    assert item.fmttype == "text/vcard"
    assert item.schema_uri == "https://schema.org/Place"


def test_structured_data_json_roundtrip_text_and_binary() -> None:
    """Both TEXT and BINARY StructuredData round-trip through Pydantic JSON serialization."""
    event = Event(
        summary="Structured",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        structured_data=[
            StructuredData(
                value='{"ok":true}',
                value_type=StructuredDataValueType.TEXT,
                fmttype="application/json",
                schema_uri="https://schema.org/Event",
            ),
            StructuredData(
                value=b"\x01\x02\x03",
                value_type=StructuredDataValueType.BINARY,
                fmttype="application/octet-stream",
                schema_uri="https://schema.org/Thing",
            ),
        ],
    )
    json_str = event.model_dump_json()
    restored = Event.model_validate_json(json_str)
    assert restored.structured_data == event.structured_data


@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param(
            "STRUCTURED-DATA:https://dir.example.com/events/1.json",
            id="missing-value",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=INTEGER:42",
            id="unsupported-value-type",
        ),
        pytest.param(
            'STRUCTURED-DATA;VALUE=TEXT;SCHEMA="https://schema.org/Event":{}',
            id="text-missing-fmttype",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/json:{}",
            id="text-missing-schema",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=TEXT;ENCODING=BASE64;FMTTYPE=application/json;"
            'SCHEMA="https://schema.org/Event":{}',
            id="text-with-encoding",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;FMTTYPE=application/json;"
            'SCHEMA="https://schema.org/Event":e30=',
            id="binary-missing-encoding",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=8BIT;FMTTYPE=application/json;"
            'SCHEMA="https://schema.org/Event":e30=',
            id="binary-wrong-encoding",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=application/json;"
            'SCHEMA="https://schema.org/Event":not!!base64',
            id="binary-invalid-base64",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=application/json;"
            'SCHEMA="https://schema.org/Event":e30',
            id="binary-unpadded-base64",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=application/json;"
            'SCHEMA="https://schema.org/Event":e 30=',
            id="binary-whitespace-base64",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=application/json:e30=",
            id="binary-missing-schema",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;"
            'SCHEMA="https://schema.org/Event":e30=',
            id="binary-missing-fmttype",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=URI:not-a-uri",
            id="uri-invalid",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=URI;ENCODING=BASE64:https://example.com/a.json",
            id="uri-with-encoding",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=not-mime;"
            'SCHEMA="https://schema.org/Event":{}',
            id="invalid-fmttype",
        ),
        pytest.param(
            'STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/json;SCHEMA="not-a-uri":{}',
            id="invalid-schema-uri",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=URI;FMTTYPE=application/json;"
            "FMTTYPE=text/plain:https://example.com/a.json",
            id="duplicate-fmttype",
        ),
    ],
)
def test_structured_data_rejects_invalid_wire(bad_line: str) -> None:
    """Invalid STRUCTURED-DATA wire forms raise CalendarParseError."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(_event_ics([bad_line]))


def test_structured_data_parsed_property_lowercase_params() -> None:
    """Direct ParsedProperty with lowercase param names parses cleanly."""
    prop = ParsedProperty(
        name="structured-data",
        value="e30=",
        params=[
            ParsedPropertyParameter(name="value", values=["binary"]),
            ParsedPropertyParameter(name="encoding", values=["base64"]),
            ParsedPropertyParameter(name="fmttype", values=["application/json"]),
            ParsedPropertyParameter(name="schema", values=["https://schema.org/Event"]),
        ],
    )
    data = StructuredData.__parse_property_value__(prop)
    parsed = StructuredData.model_validate(data)
    assert parsed.value_type == StructuredDataValueType.BINARY
    assert parsed.value == b"{}"
    assert parsed.fmttype == "application/json"
    assert parsed.schema_uri == "https://schema.org/Event"


def test_structured_data_direct_construction_and_serialization() -> None:
    """Direct Python construction serializes TEXT, BINARY, and URI cleanly."""
    event = Event(
        summary="Event",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        structured_data=[
            StructuredData(
                value="{}",
                fmttype="application/json",
                schema_uri="https://schema.org/Event",
            ),
            StructuredData(
                value=b"{}",
                value_type=StructuredDataValueType.BINARY,
                fmttype="application/json",
                schema_uri="https://schema.org/Event",
            ),
            StructuredData(
                value="https://dir.example.com/1.json",
                value_type=StructuredDataValueType.URI,
            ),
        ],
    )
    ics = _unfold(IcsCalendarStream.calendar_to_ics(Calendar(events=[event])))
    assert (
        'STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/json;SCHEMA="https://schema.org/Event":{}'
        in ics
    )
    assert (
        'STRUCTURED-DATA;VALUE=BINARY;FMTTYPE=application/json;SCHEMA="https://schema.org/Event";ENCODING=BASE64:e30='
        in ics
    )
    assert "STRUCTURED-DATA;VALUE=URI:https://dir.example.com/1.json" in ics


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param(
            {"value": b"bytes", "value_type": StructuredDataValueType.URI},
            id="uri-bytes-value",
        ),
        pytest.param(
            {
                "value": b"bytes",
                "value_type": StructuredDataValueType.TEXT,
                "fmttype": "application/json",
                "schema_uri": "https://schema.org/Event",
            },
            id="text-bytes-value",
        ),
    ],
)
def test_structured_data_direct_construction_rejects_mismatched_value_type(
    kwargs: dict[str, object],
) -> None:
    """Passing bytes for TEXT or URI value_type raises ValidationError."""
    with pytest.raises(ValidationError):
        StructuredData.model_validate(kwargs)
