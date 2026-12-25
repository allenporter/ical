"""Library for parsing and encoding ATTACH values."""

from __future__ import annotations

import dataclasses

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from ical.parsing.property import ParsedProperty

from ._binary_uri import encode_base64, encode_binary_or_uri, parse_binary_or_uri
from .data_types import DATA_TYPE
from .uri import Uri


@DATA_TYPE.register("ATTACH", disable_value_param=True)
class Attachment(BaseModel):
    """A value type for a property that contains an attachment."""

    uri: Uri | None = None
    """The attachment as a uri."""

    content: bytes | None = None
    """The attachment as raw binary data (base64-encoded on the wire)."""

    fmttype: str | None = Field(alias="FMTTYPE", default=None)
    """The format type of the attachment."""

    value_attr: str | None = Field(alias="VALUE", default=None)
    """The value parameter."""

    encoding: str | None = Field(alias="ENCODING", default=None)
    """The encoding parameter."""

    _parse_attachment = model_validator(mode="before")(parse_binary_or_uri)

    @field_serializer("content", when_used="json")
    def serialize_content(self, content: bytes | None) -> str | None:
        """Serialize content to base64 string."""
        if content is None:
            return None
        return encode_base64(content)

    __parse_property_value__ = dataclasses.asdict

    @classmethod
    def __encode_property__(cls, value: Attachment) -> ParsedProperty:
        """Encode the property."""
        # RFC 5545 §3.8.1.1: ATTACH defaults to VALUE=URI.
        return encode_binary_or_uri(
            value, content=value.content, uri=value.uri, emit_value_uri=False
        )

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
