"""Tests for property values."""

from pydantic import Field
import pytest

from ical.compat import CompatOptions, with_compat_options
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


@pytest.mark.parametrize(
    "value",
    [r"\"", r"\t", r"\x", "trailing\\", r"\\\x"],
    ids=["quote", "tab", "unknown", "trailing", "odd-backslashes"],
)
def test_strict_text_rejects_invalid_escapes(value: str) -> None:
    """Only defined TEXT escapes are valid in strict mode."""
    prop = ParsedProperty(name="text_value", value=value)
    with (
        with_compat_options(CompatOptions.strict()),
        pytest.raises(CalendarParseError, match="Invalid TEXT escape"),
    ):
        Model.model_validate({"text_value": [prop]})


def test_strict_text_escaped_backslashes() -> None:
    """An escaped backslash leaves the following character literal."""
    prop = ParsedProperty(name="text_value", value=r'quote\\" and \\x and end\\')
    with with_compat_options(CompatOptions.strict()):
        model = Model.model_validate({"text_value": [prop]})
    assert model.text_value == 'quote\\" and \\x and end\\'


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
