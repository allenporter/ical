"""Tests for property values."""

import pytest
from pydantic import Field

from ical.component import ComponentModel
from ical.exceptions import CalendarParseError
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter


class Model(ComponentModel):
    """Model with a Text value."""

    text_value: str


def test_text() -> None:
    """Test for a text property value."""

    component = ParsedComponent(name="text-model")
    component.properties.append(
        ParsedProperty(
            name="text_value",
            value="Project XYZ Final Review\\nConference Room - 3B\\nCome Prepared.",
        )
    )
    model = Model.model_validate(component.as_dict())
    assert model == Model(
        text_value="\n".join(
            ["Project XYZ Final Review", "Conference Room - 3B", "Come Prepared."]
        )
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="Model",
        properties=[
            ParsedProperty(
                name="text_value",
                value="Project XYZ Final Review\\nConference Room - 3B\\nCome Prepared.",
            )
        ],
    )


def test_text_from_obj() -> None:
    """Test text when creating from an object."""
    model = Model.model_validate({"text_value": "some-value"})
    assert model == Model(text_value="some-value")


def test_text_control_characters() -> None:
    """Test that control characters are stripped from text values."""
    model = Model.model_validate({"text_value": "some\x01value"})
    assert model.__encode_component_root__() == ParsedComponent(
        name="Model",
        properties=[
            ParsedProperty(
                name="text_value",
                value="somevalue",
            )
        ],
    )


def test_text_escaping_combinations() -> None:
    """Test parsing and encoding of various escaped characters."""
    # Test rfc5545 escaped characters: \\n, \\N, \\;, \\,, \\\\
    component = ParsedComponent(name="text-model")
    component.properties.append(
        ParsedProperty(
            name="text_value",
            value=r"old\\new and a\;b and c\,d and e\\f and g\nh and i\Nj",
        )
    )
    model = Model.model_validate(component.as_dict())
    assert model.text_value == "old\\new and a;b and c,d and e\\f and g\nh and i\nj"

    # Test round trip encoding
    encoded = model.__encode_component_root__()
    assert encoded == ParsedComponent(
        name="Model",
        properties=[
            ParsedProperty(
                name="text_value",
                value=r"old\\new and a\;b and c\,d and e\\f and g\nh and i\nj",
            )
        ],
    )


def test_text_literal_escaped_characters() -> None:
    """Test that literal backslashes followed by delimiter characters are parsed correctly."""
    # Input has escaped backslash followed by ;, ,, n
    component = ParsedComponent(name="text-model")
    component.properties.append(
        ParsedProperty(
            name="text_value",
            value=r"path\\name and delim\\; and comma\\, and double\\\\slash",
        )
    )
    model = Model.model_validate(component.as_dict())
    assert model.text_value == r"path\name and delim\; and comma\, and double\\slash"

    # When encoded, the literal backslashes and delimiters are properly escaped
    encoded = model.__encode_component_root__()
    assert encoded == ParsedComponent(
        name="Model",
        properties=[
            ParsedProperty(
                name="text_value",
                value=r"path\\name and delim\\\; and comma\\\, and double\\\\slash",
            )
        ],
    )

    # When decoded again, we get the exact same text_value back
    reparsed = Model.model_validate(encoded.as_dict())
    assert reparsed.text_value == model.text_value


class MultiTextModel(ComponentModel):
    """Model with single and repeated TEXT values."""

    summary: str | None = None
    contacts: list[str] = Field(alias="contact", default_factory=list)
    resources: list[str] = Field(default_factory=list)


def test_text_parameters_preserved_on_roundtrip() -> None:
    """LANGUAGE, ALTREP, and X-* parameters on TEXT fields survive round-trip."""
    component = ParsedComponent(
        name="multi-text",
        properties=[
            ParsedProperty(
                name="summary",
                value="Réunion",
                params=[
                    ParsedPropertyParameter(name="LANGUAGE", values=["fr-FR"]),
                    ParsedPropertyParameter(
                        name="ALTREP", values=["http://example.com/s"]
                    ),
                    ParsedPropertyParameter(name="X-TAG", values=["urgent"]),
                    ParsedPropertyParameter(name="VALUE", values=["TEXT"]),
                ],
            ),
            ParsedProperty(name="resources", value="EASEL,PROJECTOR"),
            ParsedProperty(
                name="resources",
                value="Projecteur",
                params=[ParsedPropertyParameter(name="LANGUAGE", values=["fr"])],
            ),
        ],
    )
    model = MultiTextModel.model_validate(component.as_dict())
    assert model.summary == "Réunion"
    assert model.resources == ["EASEL", "PROJECTOR", "Projecteur"]
    assert model.model_dump() == {
        "summary": "Réunion",
        "contacts": [],
        "resources": ["EASEL", "PROJECTOR", "Projecteur"],
    }

    encoded = model.__encode_component_root__()
    assert encoded.properties == [
        ParsedProperty(
            name="summary",
            value="Réunion",
            params=[
                ParsedPropertyParameter(name="LANGUAGE", values=["fr-FR"]),
                ParsedPropertyParameter(name="ALTREP", values=["http://example.com/s"]),
                ParsedPropertyParameter(name="X-TAG", values=["urgent"]),
            ],
        ),
        ParsedProperty(name="resources", value="EASEL"),
        ParsedProperty(name="resources", value="PROJECTOR"),
        ParsedProperty(
            name="resources",
            value="Projecteur",
            params=[ParsedPropertyParameter(name="LANGUAGE", values=["fr"])],
        ),
    ]


def test_text_parameters_copy_and_validate() -> None:
    """copy_and_validate preserves params on untouched fields and drops them on updated fields."""
    component = ParsedComponent(
        name="multi-text",
        properties=[
            ParsedProperty(
                name="summary",
                value="Réunion",
                params=[ParsedPropertyParameter(name="LANGUAGE", values=["fr-FR"])],
            ),
            ParsedProperty(
                name="contact",
                value="Jane Doe",
                params=[
                    ParsedPropertyParameter(
                        name="ALTREP", values=["http://example.com/c"]
                    )
                ],
            ),
        ],
    )
    model = MultiTextModel.model_validate(component.as_dict())
    copied = model.copy_and_validate({"contacts": ["John Smith"]})
    assert copied.__encode_component_root__().properties == [
        ParsedProperty(
            name="summary",
            value="Réunion",
            params=[ParsedPropertyParameter(name="LANGUAGE", values=["fr-FR"])],
        ),
        ParsedProperty(name="contact", value="John Smith"),
    ]


@pytest.mark.parametrize(
    "raw_value",
    [
        pytest.param(r"Bad \"escaping\" here.", id="escaped-quote"),
        pytest.param(r"Tab\there", id="escaped-tab"),
        pytest.param(r"Unknown\xescape", id="escaped-x"),
        pytest.param(r"Three\\\"quote", id="three-backslashes-quote"),
        pytest.param("Trailing\\", id="trailing-backslash"),
        pytest.param("Trailing\\\\\\", id="trailing-three-backslashes"),
    ],
)
def test_text_invalid_escapes_rejected(raw_value: str) -> None:
    """Unrecognized and dangling backslash escapes in TEXT values are rejected."""
    component = ParsedComponent(
        name="text-model",
        properties=[ParsedProperty(name="text_value", value=raw_value)],
    )
    with pytest.raises(CalendarParseError):
        Model.model_validate(component.as_dict())


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        pytest.param("Plain text", "Plain text", id="plain"),
        pytest.param(
            r'Escaped \\"quote\\"', r"Escaped \"quote\"", id="backslash-quote"
        ),
        pytest.param(r"All \\ \; \, \n \N", "All \\ ; , \n \n", id="all-valid-escapes"),
        pytest.param("Double\\\\", "Double\\", id="trailing-escaped-backslash"),
        pytest.param("Quad\\\\\\\\", "Quad\\\\", id="two-escaped-backslashes"),
    ],
)
def test_text_valid_escapes_accepted(raw_value: str, expected: str) -> None:
    """Valid RFC 5545 TEXT escape sequences are decoded properly."""
    component = ParsedComponent(
        name="text-model",
        properties=[ParsedProperty(name="text_value", value=raw_value)],
    )
    model = Model.model_validate(component.as_dict())
    assert model.text_value == expected
