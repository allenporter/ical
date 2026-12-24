"""Library for parsing and encoding IMAGE values."""

from __future__ import annotations

import dataclasses

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator

from ical.parsing.property import ParsedProperty

from ._binary_uri import encode_base64, encode_binary_or_uri, parse_binary_or_uri
from .const import ExtensibleEnum
from .data_types import DATA_TYPE
from .uri import Uri


class Display(ExtensibleEnum):
    """The display parameter for an image."""

    BADGE = "BADGE"
    THUMBNAIL = "THUMBNAIL"
    FULLSIZE = "FULLSIZE"


@DATA_TYPE.register("IMAGE", disable_value_param=True)
class Image(BaseModel):
    """A value type for a property that contains an image."""

    uri: Uri | None = None
    """The image as a URI."""

    content: bytes | None = None
    """The image as raw binary data (base64-encoded on the wire)."""

    encoding: str | None = Field(alias="ENCODING", default=None)
    """The encoding parameter."""

    format_type: str | None = Field(alias="FMTTYPE", default=None)
    """The format type parameter."""

    altrep: Uri | None = Field(alias="ALTREP", default=None)
    """The alternate representation parameter."""

    display: Display | None = Field(alias="DISPLAY", default=None)
    """The display parameter (e.g. BADGE, THUMBNAIL, FULLSIZE)."""

    value_attr: str | None = Field(alias="VALUE", default=None)
    """The value parameter."""

    _parse_image = model_validator(mode="before")(parse_binary_or_uri)

    @field_serializer("content", when_used="json")
    def serialize_content(self, content: bytes | None) -> str | None:
        """Serialize content to base64 string."""
        if content is None:
            return None
        return encode_base64(content)

    __parse_property_value__ = dataclasses.asdict

    @classmethod
    def __encode_property__(cls, value: Image) -> ParsedProperty:
        """Encode the property."""
        return encode_binary_or_uri(value, content=value.content, uri=value.uri)

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
