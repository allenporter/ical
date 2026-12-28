"""Library for parsing and encoding IMAGE values."""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from ical.parsing.property import ParsedProperty

from ._binary_uri import encode_base64, encode_binary_or_uri, parse_binary_or_uri
from .const import ExtensibleEnum
from .data_types import DATA_TYPE
from .extra import is_valid_rfc_name
from .parsing import parse_parameter_values
from .uri import Uri

# RFC 4288 / RFC 5545 §3.2.8 media-type syntax restricted to image/*.
_IMAGE_MEDIA_TYPE_RE = re.compile(r"^image/[A-Za-z0-9!#$&^_.+-]+$", re.IGNORECASE)
_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$")


def _validate_wire_image_params(values: dict[str, Any]) -> None:
    """Enforce RFC 7986 §5.10 VALUE and ENCODING rules on wire-parsed IMAGE."""
    raw_value_type = values.get("VALUE")
    value_type = raw_value_type.upper() if isinstance(raw_value_type, str) else None
    raw_encoding = values.get("ENCODING")
    encoding = raw_encoding.upper() if isinstance(raw_encoding, str) else None
    if value_type == "URI":
        if encoding is not None:
            raise ValueError("ENCODING is not allowed on IMAGE with VALUE=URI")
    elif value_type == "BINARY":
        if encoding != "BASE64":
            raise ValueError("IMAGE with VALUE=BINARY requires ENCODING=BASE64")
    else:
        raise ValueError(
            f"IMAGE must specify VALUE=URI or VALUE=BINARY, got {raw_value_type!r}"
        )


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

    # Put list[Display] first because ExtensibleEnum._missing_ coerces non-strings via str().
    display: list[Display] | Display = Field(alias="DISPLAY", default=Display.BADGE)
    """The display parameter (e.g. BADGE, THUMBNAIL, FULLSIZE); defaults to BADGE.

    Returns a list when multiple comma-separated values are present.
    """

    value_attr: str | None = Field(alias="VALUE", default=None)
    """The value parameter."""

    @model_validator(mode="before")
    @classmethod
    def _parse_image(cls, values: Any) -> Any:
        """Parse IMAGE parameters and enforce RFC 7986 §5.10 wire rules."""
        if not isinstance(values, dict):
            return values
        if "name" in values:
            # Parsed from a ParsedProperty via dataclasses.asdict; validate wire
            # VALUE/ENCODING pairing before base64 decoding.
            parsed = parse_parameter_values(cls, dict(values))
            _validate_wire_image_params(parsed)
            parsed.pop("params", None)
            return parse_binary_or_uri(cls, parsed)
        return parse_binary_or_uri(cls, values)

    @field_validator("uri", mode="after")
    @classmethod
    def _validate_uri_scheme(cls, value: Uri | None) -> Uri | None:
        """Require IMAGE URI values to include a valid URI scheme per RFC 7986 §5.10."""
        if value is not None and not _URI_RE.fullmatch(value):
            raise ValueError(f"IMAGE requires a valid URI, got {value!r}")
        return value

    @field_validator("display", mode="after")
    @classmethod
    def _validate_display_tokens(
        cls, value: list[Display] | Display
    ) -> list[Display] | Display:
        """Validate DISPLAY tokens against RFC 7986 §6.1 iana-token/x-name syntax."""
        tokens = value if isinstance(value, list) else [value]
        for token in tokens:
            if not is_valid_rfc_name(str(token)):
                raise ValueError(f"Invalid DISPLAY token: {token!r}")
        return value

    @field_validator("format_type")
    @classmethod
    def _validate_format_type(cls, value: str | None) -> str | None:
        """Require FMTTYPE on IMAGE to be an image/* media type."""
        if value is not None and not _IMAGE_MEDIA_TYPE_RE.fullmatch(value):
            raise ValueError(
                f"IMAGE FMTTYPE must be an image/* media type, got {value!r}"
            )
        return value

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
        # RFC 7986 §5.10: IMAGE has no default value type; VALUE=URI is required for URIs.
        prop = encode_binary_or_uri(
            value, content=value.content, uri=value.uri, emit_value_uri=True
        )
        # Omit the implicit BADGE default unless the caller or input explicitly set DISPLAY.
        if "display" not in value.model_fields_set and prop.params:
            prop.params = [p for p in prop.params if p.name != "DISPLAY"] or None
        return prop

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
