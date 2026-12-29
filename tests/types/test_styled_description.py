"""Tests for RFC 9073 STYLED-DESCRIPTION property type."""

from __future__ import annotations

import datetime
import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import StyledDescription, StyledDescriptionValueType


def _event_ics(lines: list[str]) -> str:
    """Build a minimal VCALENDAR containing one VEVENT with the given lines."""
    body = "\r\n".join(lines)
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:styled-desc-1\r\n"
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


def test_styled_description_text_roundtrip() -> None:
    """VALUE=TEXT with FMTTYPE, ALTREP, LANGUAGE, and escaped TEXT round-trips cleanly."""
    ics = _event_ics(
        [
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html;"
            'ALTREP="https://example.org/desc.html";LANGUAGE=en-US:'
            r"<p>Hello\, world\; next</p>\n<p>Line 2</p>",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    descs = cal.events[0].styled_description
    assert len(descs) == 1
    assert descs[0].value_type == StyledDescriptionValueType.TEXT
    assert descs[0].value == "<p>Hello, world; next</p>\n<p>Line 2</p>"
    assert descs[0].fmttype == "text/html"
    assert descs[0].altrep == "https://example.org/desc.html"
    assert descs[0].language == "en-US"
    assert descs[0].derived is None

    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert "STYLED-DESCRIPTION;" in serialized
    assert "VALUE=TEXT" in serialized
    assert "FMTTYPE=text/html" in serialized
    assert 'ALTREP="https://example.org/desc.html"' in serialized
    assert "LANGUAGE=en-US" in serialized
    assert r"<p>Hello\, world\; next</p>\n<p>Line 2</p>" in serialized

    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal)
    )
    assert reparsed.events[0].styled_description == descs


def test_styled_description_uri_roundtrip() -> None:
    """VALUE=URI preserves the URI without TEXT escaping."""
    ics = _event_ics(
        [
            "STYLED-DESCRIPTION;VALUE=URI;FMTTYPE=text/html:"
            "https://example.org/events/desc,1;v=2.html",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    descs = cal.events[0].styled_description
    assert len(descs) == 1
    assert descs[0].value_type == StyledDescriptionValueType.URI
    assert descs[0].value == "https://example.org/events/desc,1;v=2.html"
    assert descs[0].fmttype == "text/html"

    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert (
        "STYLED-DESCRIPTION;VALUE=URI;FMTTYPE=text/html:"
        "https://example.org/events/desc,1;v=2.html" in serialized
    )


def test_styled_description_multiple_with_derived_variants() -> None:
    """One primary and one or more DERIVED=TRUE instances round-trip cleanly."""
    ics = _event_ics(
        [
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Hello</p>",
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/plain;DERIVED=TRUE:Hello",
            "STYLED-DESCRIPTION;VALUE=URI;FMTTYPE=text/markdown;DERIVED=TRUE:"
            "https://example.org/hello.md",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    descs = cal.events[0].styled_description
    assert len(descs) == 3
    assert descs[0].derived is None
    assert descs[1].derived is True
    assert descs[2].derived is True

    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert "DERIVED=TRUE" in serialized

    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal)
    )
    assert reparsed.events[0].styled_description == descs


def test_styled_description_explicit_derived_false_primary_with_derived_true() -> None:
    """Explicit DERIVED=FALSE counts as the single non-derived primary instance."""
    ics = _event_ics(
        [
            "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=FALSE:<p>Primary</p>",
            "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=TRUE:Derived",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    descs = cal.events[0].styled_description
    assert len(descs) == 2
    assert descs[0].derived is False
    assert descs[1].derived is True


def test_styled_description_unknown_value_type_ignored_alongside_valid() -> None:
    """Unknown future VALUE types are ignored without dropping valid sibling entries."""
    ics = _event_ics(
        [
            "STYLED-DESCRIPTION;VALUE=X-FUTURE;DERIVED=TRUE:opaque",
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Keep</p>",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    descs = cal.events[0].styled_description
    assert len(descs) == 1
    assert descs[0].value == "<p>Keep</p>"


@pytest.mark.parametrize(
    "ignored_line",
    [
        pytest.param(
            "STYLED-DESCRIPTION;VALUE=X-FUTURE;DERIVED=TRUE;ORDER=1:opaque",
            id="ignored-with-order",
        ),
        pytest.param(
            "STYLED-DESCRIPTION;VALUE=X-FUTURE;DERIVED=TRUE:opaque",
            id="ignored-without-order",
        ),
    ],
)
def test_styled_description_order_param_aligned_when_unknown_value_ignored(
    ignored_line: str,
) -> None:
    """Captured ORDER params stay aligned with kept entries when an earlier entry is ignored."""
    ics = _event_ics(
        [
            ignored_line,
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html;ORDER=2:<p>Keep</p>",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert "ORDER=2" in serialized
    assert "ORDER=1" not in serialized


def test_styled_description_only_unknown_value_type_produces_empty_list() -> None:
    """A lone STYLED-DESCRIPTION with an unknown future VALUE type yields an empty list."""
    ics = _event_ics(["STYLED-DESCRIPTION;VALUE=BINARY;ORDER=1:SGVsbG8="])
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.events[0].styled_description == []
    serialized = _unfold(IcsCalendarStream.calendar_to_ics(cal))
    assert "STYLED-DESCRIPTION" not in serialized


@pytest.mark.parametrize(
    "bad_lines",
    [
        pytest.param(["STYLED-DESCRIPTION:<p>Hello</p>"], id="missing-value"),
        pytest.param(
            ["STYLED-DESCRIPTION;VALUE=bad/token:<p>Hello</p>"],
            id="malformed-value-token",
        ),
        pytest.param(
            ["STYLED-DESCRIPTION;VALUE=URI:not-a-uri"],
            id="invalid-uri-value",
        ),
        pytest.param(
            ["STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=not-a-mime-type:<p>Hi</p>"],
            id="invalid-fmttype",
        ),
        pytest.param(
            ['STYLED-DESCRIPTION;VALUE=TEXT;ALTREP="not-a-uri":<p>Hi</p>'],
            id="invalid-altrep-uri",
        ),
        pytest.param(
            ["STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=YES:<p>Hi</p>"],
            id="invalid-derived-bool",
        ),
        pytest.param(
            [
                "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html;"
                "FMTTYPE=text/plain:<p>Hi</p>"
            ],
            id="duplicate-fmttype",
        ),
        pytest.param(
            [
                "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=TRUE;DERIVED=FALSE:<p>Hi</p>",
            ],
            id="duplicate-derived",
        ),
        pytest.param(
            [
                "STYLED-DESCRIPTION;VALUE=TEXT:<p>One</p>",
                "STYLED-DESCRIPTION;VALUE=TEXT:<p>Two</p>",
            ],
            id="two-non-derived",
        ),
        pytest.param(
            [
                "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=TRUE:<p>One</p>",
                "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=TRUE:<p>Two</p>",
            ],
            id="all-derived-repeated",
        ),
    ],
)
def test_styled_description_rejects_invalid_wire(bad_lines: list[str]) -> None:
    """Invalid STYLED-DESCRIPTION wire forms raise CalendarParseError."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(_event_ics(bad_lines))


def test_styled_description_parsed_property_lowercase_params() -> None:
    """Direct ParsedProperty with lowercase param names parses VALUE and DERIVED cleanly."""
    prop = ParsedProperty(
        name="styled-description",
        value="https://example.org/desc.html",
        params=[
            ParsedPropertyParameter(name="value", values=["uri"]),
            ParsedPropertyParameter(name="fmttype", values=["text/html"]),
            ParsedPropertyParameter(name="derived", values=["true"]),
        ],
    )
    data = StyledDescription.__parse_property_value__(prop)
    assert data is not None
    parsed = StyledDescription.model_validate(data)
    assert parsed.value_type == StyledDescriptionValueType.URI
    assert parsed.value == "https://example.org/desc.html"
    assert parsed.fmttype == "text/html"
    assert parsed.derived is True


def test_styled_description_direct_construction_and_serialization() -> None:
    """Direct Python construction defaults to VALUE=TEXT and serializes VALUE=TEXT."""
    event = Event(
        summary="Rich event",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        styled_description=[
            StyledDescription(value="<p>Details</p>", fmttype="text/html"),
            StyledDescription(value="Details", fmttype="text/plain", derived=True),
        ],
    )
    assert event.styled_description[0].value_type == StyledDescriptionValueType.TEXT
    ics = _unfold(IcsCalendarStream.calendar_to_ics(Calendar(events=[event])))
    assert "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Details</p>" in ics
    assert (
        "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/plain;DERIVED=TRUE:Details" in ics
    )


def test_styled_description_direct_construction_rejects_two_non_derived() -> None:
    """Direct Python construction enforces the repeated DERIVED cardinality rule."""
    with pytest.raises(CalendarParseError, match="non-derived"):
        Event(
            summary="Invalid",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            styled_description=[
                StyledDescription(value="<p>One</p>"),
                StyledDescription(value="<p>Two</p>"),
            ],
        )


def test_styled_description_direct_construction_rejects_none_entry() -> None:
    """Direct Python construction rejects None elements in styled_description."""
    with pytest.raises(CalendarParseError):
        Event.model_validate(
            {
                "summary": "Invalid",
                "dtstart": datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                "dtend": datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                "styled_description": [None],
            }
        )
