"""Tests for ATTACH data types."""

import base64
from pydantic import Field, ValidationError
import pytest

from ical.component import ComponentModel
from ical.exceptions import CalendarParseError
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import Attachment, Uri


class FakeModel(ComponentModel):
    """Model under test."""

    attach: list[Attachment] = Field(default_factory=list)


def test_uri_attachment() -> None:
    """Test parsing a simple URI attachment."""
    model = FakeModel.model_validate(
        {
            "attach": [
                ParsedProperty(
                    name="attach",
                    value="http://example.com/public/spec.pdf",
                )
            ]
        }
    )
    assert len(model.attach) == 1
    attachment = model.attach[0]
    assert attachment.uri == "http://example.com/public/spec.pdf"
    assert attachment.content is None
    assert attachment.fmttype is None


def test_uri_attachment_with_fmttype() -> None:
    """Test parsing a URI attachment with format type parameter."""
    model = FakeModel.model_validate(
        {
            "attach": [
                ParsedProperty(
                    name="attach",
                    value="http://example.com/public/spec.postscript",
                    params=[
                        ParsedPropertyParameter(
                            name="FMTTYPE", values=["application/postscript"]
                        )
                    ],
                )
            ]
        }
    )
    assert len(model.attach) == 1
    attachment = model.attach[0]
    assert attachment.uri == "http://example.com/public/spec.postscript"
    assert attachment.content is None
    assert attachment.fmttype == "application/postscript"


def test_binary_attachment() -> None:
    """Test parsing an inline binary attachment."""
    raw_data = b"hello binary world"
    base64_data = base64.b64encode(raw_data).decode("ascii")

    model = FakeModel.model_validate(
        {
            "attach": [
                ParsedProperty(
                    name="attach",
                    value=base64_data,
                    params=[
                        ParsedPropertyParameter(name="VALUE", values=["BINARY"]),
                        ParsedPropertyParameter(name="ENCODING", values=["BASE64"]),
                        ParsedPropertyParameter(name="FMTTYPE", values=["image/png"]),
                    ],
                )
            ]
        }
    )
    assert len(model.attach) == 1
    attachment = model.attach[0]
    assert attachment.uri is None
    assert attachment.content == raw_data
    assert attachment.fmttype == "image/png"
    assert attachment.value_attr == "BINARY"
    assert attachment.encoding == "BASE64"


def test_binary_attachment_case_insensitive_params() -> None:
    """Test parsing an inline binary attachment with lowercase VALUE/ENCODING."""
    raw_data = b"hello binary world"
    base64_data = base64.b64encode(raw_data).decode("ascii")

    model = FakeModel.model_validate(
        {
            "attach": [
                ParsedProperty(
                    name="attach",
                    value=base64_data,
                    params=[
                        ParsedPropertyParameter(name="VALUE", values=["binary"]),
                        ParsedPropertyParameter(name="ENCODING", values=["base64"]),
                    ],
                )
            ]
        }
    )
    assert len(model.attach) == 1
    assert model.attach[0].content == raw_data


def test_binary_attachment_with_newlines() -> None:
    """Test parsing an inline binary attachment with newlines/whitespace inside base64."""
    raw_data = b"hello binary world with multi-line base64 content"
    base64_data = base64.b64encode(raw_data).decode("ascii")
    # Insert newlines to simulate folding/whitespace in ICS
    spaced_base64 = "\n ".join(
        base64_data[i : i + 10] for i in range(0, len(base64_data), 10)
    )

    model = FakeModel.model_validate(
        {
            "attach": [
                ParsedProperty(
                    name="attach",
                    value=spaced_base64,
                    params=[
                        ParsedPropertyParameter(name="VALUE", values=["BINARY"]),
                        ParsedPropertyParameter(name="ENCODING", values=["BASE64"]),
                    ],
                )
            ]
        }
    )
    assert len(model.attach) == 1
    attachment = model.attach[0]
    assert attachment.uri is None
    assert attachment.content == raw_data


def test_invalid_binary_base64() -> None:
    """Test that invalid base64 content raises a validation error."""
    with pytest.raises(
        CalendarParseError, match="Failed to decode base64 binary attachment"
    ):
        FakeModel.model_validate(
            {
                "attach": [
                    ParsedProperty(
                        name="attach",
                        # Non-base64 characters that cause decode failure (standard base64 uses ASCII, e.g. control chars/invalid symbols)
                        value="!!!$$$###@@@invalid base64",
                        params=[
                            ParsedPropertyParameter(name="VALUE", values=["BINARY"]),
                            ParsedPropertyParameter(name="ENCODING", values=["BASE64"]),
                        ],
                    )
                ]
            }
        )


def test_encode_uri_attachment() -> None:
    """Test encoding a URI attachment."""
    model = FakeModel(
        attach=[
            Attachment(
                uri=Uri("http://example.com/public/spec.pdf"),
                FMTTYPE="application/pdf",
            )
        ]
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="attach",
                value="http://example.com/public/spec.pdf",
                params=[
                    ParsedPropertyParameter(name="FMTTYPE", values=["application/pdf"])
                ],
            )
        ],
    )


def test_encode_binary_attachment() -> None:
    """Test encoding a binary attachment."""
    raw_data = b"encoded binary world"
    base64_data = base64.b64encode(raw_data).decode("ascii")

    model = FakeModel(
        attach=[
            Attachment(
                content=raw_data,
                FMTTYPE="image/png",
            )
        ]
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="attach",
                value=base64_data,
                params=[
                    ParsedPropertyParameter(name="FMTTYPE", values=["image/png"]),
                    ParsedPropertyParameter(name="VALUE", values=["BINARY"]),
                    ParsedPropertyParameter(name="ENCODING", values=["BASE64"]),
                ],
            )
        ],
    )


def test_non_dict_validation() -> None:
    """Test validating a non-dictionary value raises validation error."""
    with pytest.raises(ValidationError):
        Attachment.model_validate("not a dict")


def test_serialize_content_none() -> None:
    """Test serializing content when it is None."""
    attachment = Attachment(uri=Uri("http://example.com"))
    data = attachment.model_dump()
    assert data["content"] is None
    assert attachment.model_dump(mode="json")["content"] is None


def test_serialize_content_json_binary() -> None:
    """Test JSON-mode serialization encodes binary attachment content to base64."""
    binary = Attachment(content=b"raw bytes")
    assert binary.model_dump(mode="json")["content"] == base64.b64encode(
        b"raw bytes"
    ).decode("ascii")


def test_encode_property_bytes() -> None:
    """Test encoding property when content is passed as raw bytes."""
    attachment = Attachment(content=b"raw bytes", VALUE="URI", ENCODING="8BIT")
    prop = Attachment.__encode_property__(attachment)
    assert prop.value == base64.b64encode(b"raw bytes").decode("ascii")
    assert prop.params == [
        ParsedPropertyParameter(name="VALUE", values=["BINARY"]),
        ParsedPropertyParameter(name="ENCODING", values=["BASE64"]),
    ]
    assert attachment.value_attr == "URI"
    assert attachment.encoding == "8BIT"


def test_encode_property_empty() -> None:
    """Test encoding property when both content and uri are None."""
    prop = Attachment.__encode_property__(Attachment())
    assert prop.value == ""
    assert prop.params is None


def test_copy_and_validate_binary_attachment() -> None:
    """Test that copy_and_validate does not double-encode binary attachment content."""
    raw_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    model = FakeModel(
        attach=[Attachment(content=raw_bytes, FMTTYPE="image/png")],
    )
    assert model.attach[0].model_dump()["content"] == raw_bytes

    updated = model.copy_and_validate({})
    assert isinstance(updated, FakeModel)
    assert updated.attach[0].content == raw_bytes

    updated_twice = updated.copy_and_validate({})
    assert isinstance(updated_twice, FakeModel)
    assert updated_twice.attach[0].content == raw_bytes


def test_uri_attachment_with_rfc8607_params() -> None:
    """Test parsing and encoding RFC 8607 FILENAME, SIZE, and MANAGED-ID parameters."""
    model = FakeModel.model_validate(
        {
            "attach": [
                ParsedProperty(
                    name="attach",
                    value="https://cal.example.com/attach/64/34X22R",
                    params=[
                        ParsedPropertyParameter(name="MANAGED-ID", values=["97S"]),
                        ParsedPropertyParameter(name="FMTTYPE", values=["text/html"]),
                        ParsedPropertyParameter(name="SIZE", values=["5368709120"]),
                        ParsedPropertyParameter(
                            name="FILENAME", values=["agenda.html"]
                        ),
                    ],
                )
            ]
        }
    )
    assert len(model.attach) == 1
    attachment = model.attach[0]
    assert attachment.uri == "https://cal.example.com/attach/64/34X22R"
    assert attachment.fmttype == "text/html"
    assert attachment.filename == "agenda.html"
    assert attachment.size == 5368709120
    assert attachment.managed_id == "97S"

    encoded = model.__encode_component_root__()
    assert encoded == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="attach",
                value="https://cal.example.com/attach/64/34X22R",
                params=[
                    ParsedPropertyParameter(name="FMTTYPE", values=["text/html"]),
                    ParsedPropertyParameter(name="FILENAME", values=["agenda.html"]),
                    ParsedPropertyParameter(name="SIZE", values=["5368709120"]),
                    ParsedPropertyParameter(name="MANAGED-ID", values=["97S"]),
                ],
            )
        ],
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"size": 0}, id="size-zero"),
        pytest.param({"size": -1}, id="size-negative"),
        pytest.param({"size": True}, id="size-bool"),
        pytest.param({"size": 1.5}, id="size-float"),
        pytest.param({"size": "0123"}, id="size-leading-zero"),
        pytest.param({"size": "12kb"}, id="size-non-numeric"),
        pytest.param({"filename": ""}, id="empty-filename"),
        pytest.param({"managed_id": ""}, id="empty-managed-id"),
        pytest.param(
            {"content": b"raw bytes", "managed_id": "id-1"},
            id="managed-id-with-inline-content",
        ),
    ],
)
def test_rfc8607_invalid_attachment_fields(kwargs: dict[str, object]) -> None:
    """Test invalid RFC 8607 Attachment fields raise ValidationError."""
    with pytest.raises(ValidationError):
        Attachment.model_validate(kwargs)
