"""Tests for Image data type."""

from __future__ import annotations

import pytest
from pydantic import Field, ValidationError

from ical.component import ComponentModel
from ical.types import Image, Display, Uri


class FakeImageModel(ComponentModel):
    """Model under test for Image."""

    image: list[Image] = Field(default_factory=list)


def test_image_parse_non_dict_error() -> None:
    """Test that passing a non-dict to Image parsing raises a ValidationError."""
    with pytest.raises(ValidationError):
        Image.model_validate("not-a-dict")


def test_image_parse_binary_padding() -> None:
    """Test parsing binary image base64 value requiring padding."""
    # "aGVsbG8" is "hello" without padding (7 chars). Remainder 3.
    img_padded = Image.model_validate(
        {"value": "aGVsbG8", "VALUE": "BINARY", "ENCODING": "BASE64"}
    )
    assert img_padded.content == b"hello"

    img_lower = Image.model_validate(
        {"value": "aGVsbG8=", "VALUE": "binary", "ENCODING": "base64"}
    )
    assert img_lower.content == b"hello"


def test_image_parse_invalid_base64_error() -> None:
    """Test that parsing invalid base64 content raises a ValidationError."""
    with pytest.raises(ValidationError, match="Failed to decode base64 binary image"):
        Image.model_validate(
            {"value": "invalid-base64-!!!", "VALUE": "BINARY", "ENCODING": "BASE64"}
        )


def test_image_encode_empty() -> None:
    """Test that encoding an empty image yields an empty value."""
    encoded = Image.__encode_property__(Image())
    assert encoded.value == ""
    assert encoded.params is None


def test_image_encode_raw_bytes() -> None:
    """Test that encoding raw bytes dynamically base64-encodes the content."""
    img = Image(content=b"hello", VALUE="URI", ENCODING="8BIT")
    encoded_bytes = Image.__encode_property__(img)
    assert encoded_bytes.value == "aGVsbG8="
    assert encoded_bytes.params is not None
    assert [(p.name, p.values) for p in encoded_bytes.params] == [
        ("ENCODING", ["BASE64"]),
        ("VALUE", ["BINARY"]),
    ]
    assert img.content == b"hello"
    assert img.encoding == "8BIT"
    assert img.value_attr == "URI"


def test_image_encode_uri_with_params() -> None:
    """Test that encoding a URI image preserves declared parameter order."""
    img = Image(
        uri=Uri("http://example.com/logo.png"),
        ENCODING="8BIT",
        FMTTYPE="image/png",
        ALTREP=Uri("http://example.com/logo.svg"),
        DISPLAY=Display.THUMBNAIL,
        VALUE="URI",
    )
    encoded = Image.__encode_property__(img)
    assert encoded.value == "http://example.com/logo.png"
    assert encoded.params is not None
    assert [(p.name, p.values) for p in encoded.params] == [
        ("ENCODING", ["8BIT"]),
        ("FMTTYPE", ["image/png"]),
        ("ALTREP", ["http://example.com/logo.svg"]),
        ("DISPLAY", ["THUMBNAIL"]),
        ("VALUE", ["URI"]),
    ]


def test_image_serialize_content_none() -> None:
    """Test that serializing None content returns None."""
    assert Image().serialize_content(None) is None


def test_image_serialize_content_json_binary() -> None:
    """Test that JSON-mode serialization encodes binary image content to base64."""
    assert Image(content=b"hello").model_dump(mode="json")["content"] == "aGVsbG8="


def test_image_altrep_parameter() -> None:
    """Test parsing of the ALTREP parameter on the Image property."""
    img_altrep = Image.model_validate(
        {
            "value": "http://example.com/logo.png",
            "ALTREP": "http://example.com/logo.svg",
        }
    )
    assert img_altrep.uri == Uri("http://example.com/logo.png")
    assert img_altrep.altrep == Uri("http://example.com/logo.svg")


def test_display_enum() -> None:
    """Test Display enum validation and fallback handling."""
    assert Display("BADGE") == Display.BADGE
    assert Display("badge") == Display.BADGE  # case insensitive fallback lookup
    assert Display("graphic") == Display.GRAPHIC
    assert Display("x-custom") == "x-custom"  # custom token fallback
    assert Display._missing_(None) is None


def test_image_model_validate_ignores_extra_name_key() -> None:
    """Programmatic dict validation with an ignored 'name' key does not trigger wire checks."""
    img = Image.model_validate({"uri": "https://example.com/logo.png", "name": "logo"})
    assert img.uri == Uri("https://example.com/logo.png")


def test_copy_and_validate_binary_image() -> None:
    """Test that copy_and_validate does not double-encode binary image content."""
    raw_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    model = FakeImageModel(
        image=[Image(content=raw_bytes, FMTTYPE="image/png")],
    )
    assert model.image[0].model_dump()["content"] == raw_bytes

    updated = model.copy_and_validate({})
    assert isinstance(updated, FakeImageModel)
    assert updated.image[0].content == raw_bytes

    updated_twice = updated.copy_and_validate({})
    assert isinstance(updated_twice, FakeImageModel)
    assert updated_twice.image[0].content == raw_bytes


def test_image_encode_uri_without_value_attr_emits_value_uri() -> None:
    """Test that encoding a URI image without VALUE emits VALUE=URI and omits default DISPLAY."""
    img = Image(uri=Uri("https://example.com/logo.png"))
    assert img.display == Display.BADGE
    encoded = Image.__encode_property__(img)
    assert encoded.value == "https://example.com/logo.png"
    assert encoded.params is not None
    assert [(p.name, p.values) for p in encoded.params] == [("VALUE", ["URI"])]


@pytest.mark.parametrize("fmttype", ["image/svg+xml", "IMAGE/WEBP"])
def test_image_accepts_valid_fmttype(fmttype: str) -> None:
    """Test that Image accepts image/* media types case-insensitively."""
    assert (
        Image(uri=Uri("https://example.com/logo.png"), format_type=fmttype).format_type
        == fmttype
    )


@pytest.mark.parametrize("fmttype", ["text/plain", "image/"])
def test_image_rejects_non_image_fmttype(fmttype: str) -> None:
    """Test that Image rejects non-image/* FMTTYPE values."""
    with pytest.raises(ValidationError, match="image/\\*"):
        Image(uri=Uri("https://example.com/logo.png"), format_type=fmttype)


def test_image_display_multi_value_encoding() -> None:
    """Test validating and encoding a multi-value DISPLAY list."""
    img = Image.model_validate(
        {"uri": "https://example.com/logo.png", "display": ["BADGE", "THUMBNAIL"]}
    )
    assert img.display == [Display.BADGE, Display.THUMBNAIL]
    encoded = Image.__encode_property__(img)
    assert encoded.params is not None
    assert [(p.name, p.values) for p in encoded.params] == [
        ("DISPLAY", ["BADGE", "THUMBNAIL"]),
        ("VALUE", ["URI"]),
    ]


def test_image_rejects_repeated_single_value_param() -> None:
    """Test that non-list parameters like FMTTYPE reject comma-separated multi-values."""
    with pytest.raises(ValidationError, match="Unexpected repeated property parameter"):
        Image.model_validate(
            {
                "value": "https://example.com/logo.png",
                "params": [{"name": "FMTTYPE", "values": ["image/png", "image/jpeg"]}],
            }
        )


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"uri": "not-a-uri"}, id="missing-scheme"),
        pytest.param({"uri": "https://example.com/has space"}, id="uri-whitespace"),
        pytest.param(
            {"uri": "https://example.com/logo.png", "display": "BAD TOKEN"},
            id="invalid-single-display-token",
        ),
        pytest.param(
            {"uri": "https://example.com/logo.png", "display": ["BADGE", "BAD TOKEN"]},
            id="invalid-list-display-token",
        ),
    ],
)
def test_image_rejects_invalid_uri_and_display(payload: dict[str, object]) -> None:
    """RFC 7986 §5.10/§6.1: Image rejects invalid URI schemes and DISPLAY tokens."""
    with pytest.raises(ValidationError):
        Image.model_validate(payload)
