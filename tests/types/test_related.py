"""Tests for RELATED-TO data types."""

import pytest
from ical.exceptions import CalendarParseError

from ical.calendar_stream import IcsCalendarStream
from ical.component import ComponentModel
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import RelatedTo, RelationshipType


class FakeModel(ComponentModel):
    """Model under test."""

    example: RelatedTo


def test_default_reltype() -> None:
    """Test for no explicit reltype specified."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example",
                    value="example-uid@example.com",
                    params=[ParsedPropertyParameter(name="RELTYPE", values=["PARENT"])],
                )
            ]
        },
    )
    assert model.example
    assert model.example.uid == "example-uid@example.com"
    assert model.example.reltype == "PARENT"


@pytest.mark.parametrize(
    ("reltype", "expected"),
    [
        ("PARENT", RelationshipType.PARENT),
        ("parent", RelationshipType.PARENT),
        ("CHILD", RelationshipType.CHILD),
        ("Child", RelationshipType.CHILD),
        ("SIBLING", RelationshipType.SIBLING),
        ("sibling", RelationshipType.SIBLING),
        ("SIBBLING", RelationshipType.SIBBLING),
        ("FIRST", RelationshipType.FIRST),
        ("first", RelationshipType.FIRST),
        ("NEXT", RelationshipType.NEXT),
        ("next", RelationshipType.NEXT),
    ],
)
def test_reltype(reltype: str, expected: RelationshipType) -> None:
    """Test explicit reltype specified with both lowercase and uppercase parameter name."""

    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example",
                    value="example-uid@example.com",
                    params=[ParsedPropertyParameter(name="RELTYPE", values=[reltype])],
                )
            ]
        },
    )
    assert model.example
    assert model.example.uid == "example-uid@example.com"
    assert model.example.reltype == expected


@pytest.mark.parametrize(
    "reltype",
    [
        "SNOOZE",
        "DEPENDS-ON",
        "FINISHTOSTART",
        "CONCEPT",
        "REFID",
        "X-CUSTOM",
        "x-custom",
    ],
)
def test_extensible_reltype(reltype: str) -> None:
    """RFC 5545/9074/9253 and X-* RELTYPE values parse as RelationshipType preserving case."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example",
                    value="example-uid@example.com",
                    params=[ParsedPropertyParameter(name="reltype", values=[reltype])],
                )
            ]
        },
    )
    assert model.example.uid == "example-uid@example.com"
    assert isinstance(model.example.reltype, RelationshipType)
    assert model.example.reltype == reltype
    assert model.example.reltype.value == reltype


@pytest.mark.parametrize("param", ["RELTYPE=", 'RELTYPE=""'])
def test_empty_reltype_rejected(param: str) -> None:
    """Empty RELTYPE values are rejected rather than round-tripping as PARENT."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20250101T100000Z\r\n"
        f"RELATED-TO;{param}:parent-uid\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    ("component", "attr", "reltype"),
    [
        ("VEVENT", "events", "SNOOZE"),
        ("VTODO", "todos", "DEPENDS-ON"),
        ("VJOURNAL", "journal", "x-custom"),
    ],
)
def test_extensible_reltype_roundtrip(component: str, attr: str, reltype: str) -> None:
    """Extensible RELTYPE values parse and serialize cleanly across components."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        f"BEGIN:{component}\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20250101T100000Z\r\n"
        f"RELATED-TO;RELTYPE={reltype}:parent-uid\r\n"
        f"END:{component}\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    items = getattr(calendar, attr)
    assert len(items) == 1
    assert items[0].related_to == [
        RelatedTo(uid="parent-uid", reltype=RelationshipType(reltype))
    ]
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    assert f"RELATED-TO;RELTYPE={reltype}:parent-uid" in serialized


def test_too_many_reltype_values() -> None:
    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {
                "example": [
                    ParsedProperty(
                        name="example",
                        value="example-uid@example.com",
                        params=[
                            ParsedPropertyParameter(
                                name="reltype", values=["PARENT", "SIBBLING"]
                            )
                        ],
                    )
                ]
            },
        )


def test_encode_default_reltype() -> None:
    """Test encoded period."""

    model = FakeModel(example=RelatedTo(uid="example-uid@example.com"))
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="example-uid@example.com",
                params=[ParsedPropertyParameter(name="RELTYPE", values=["PARENT"])],
            ),
        ],
    )


def test_encode_reltype() -> None:
    """Test encoded period."""

    model = FakeModel(
        example=RelatedTo(uid="example-uid@example.com", reltype=RelationshipType.CHILD)
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="example-uid@example.com",
                params=[ParsedPropertyParameter(name="RELTYPE", values=["CHILD"])],
            ),
        ],
    )

    data = {"uid": "example-uid@example.com", "reltype": RelationshipType.SIBLING}
    prop = RelatedTo.__encode_property__(data)
    assert data == {
        "uid": "example-uid@example.com",
        "reltype": RelationshipType.SIBLING,
    }
    assert prop == ParsedProperty(
        name="",
        value="example-uid@example.com",
        params=[ParsedPropertyParameter(name="RELTYPE", values=["SIBLING"])],
    )


def test_related_to_text_escaping_roundtrip() -> None:
    """RELATED-TO uses TEXT escaping for newlines and special characters."""
    model = FakeModel(example=RelatedTo(uid="uid-1\nuid-2;a,b\\c"))
    encoded = model.__encode_component_root__()
    assert encoded.properties[0].value == r"uid-1\nuid-2\;a\,b\\c"
    decoded = FakeModel.model_validate({"example": encoded.properties})
    assert decoded.example.uid == "uid-1\nuid-2;a,b\\c"


def test_unknown_params_parameter_ignored() -> None:
    """An unknown PARAMS parameter on RELATED-TO is ignored like other unknown parameters."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20250101T100000Z\r\n"
        "RELATED-TO;PARAMS=value:parent-uid\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert len(calendar.events) == 1
    assert calendar.events[0].related_to == [
        RelatedTo(uid="parent-uid", reltype=RelationshipType.PARENT)
    ]
