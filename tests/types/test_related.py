"""Tests for RELATED-TO data types."""

import pytest
from ical.exceptions import CalendarParseError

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


def test_invalid_reltype() -> None:
    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {
                "example": [
                    ParsedProperty(
                        name="example",
                        value="example-uid@example.com",
                        params=[
                            ParsedPropertyParameter(
                                name="reltype", values=["invalid-reltype"]
                            )
                        ],
                    )
                ]
            },
        )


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
