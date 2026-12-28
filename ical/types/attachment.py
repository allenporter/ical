"""Library for parsing and encoding ATTACH values."""

from __future__ import annotations

import dataclasses
import re
from typing import Any, Self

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
from .data_types import DATA_TYPE
from .uri import Uri

_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")
_SINGLE_RFC8607_PARAMS = frozenset({"SIZE", "FILENAME", "MANAGED-ID"})


@DATA_TYPE.register("ATTACH", disable_value_param=True)
class Attachment(BaseModel):
    """A value type for a property that contains an attachment."""

    uri: Uri | None = None
    """The attachment as a uri."""

    content: bytes | None = None
    """The attachment as raw binary data (base64-encoded on the wire)."""

    fmttype: str | None = Field(alias="FMTTYPE", default=None)
    """The format type of the attachment."""

    filename: str | None = Field(alias="FILENAME", default=None)
    """The suggested filename of a managed attachment (RFC 8607)."""

    size: int | None = Field(alias="SIZE", default=None)
    """The size in octets of the attachment data (RFC 8607)."""

    managed_id: str | None = Field(alias="MANAGED-ID", default=None)
    """The server-assigned identifier of a managed attachment (RFC 8607)."""

    value_attr: str | None = Field(alias="VALUE", default=None)
    """The value parameter."""

    encoding: str | None = Field(alias="ENCODING", default=None)
    """The encoding parameter."""

    @model_validator(mode="before")
    @classmethod
    def _parse_attachment(cls, values: Any) -> Any:
        """Validate single-occurrence RFC 8607 parameters and decode value."""
        if isinstance(values, dict) and (params := values.get("params")):
            seen: set[str] = set()
            for param in params:
                name = param["name"].upper()
                if name in _SINGLE_RFC8607_PARAMS:
                    if name in seen:
                        raise ValueError(f"Duplicate {name} parameter on ATTACH")
                    seen.add(name)
        return parse_binary_or_uri(cls, values)

    @field_validator("size", mode="before")
    @classmethod
    def _validate_size(cls, value: Any) -> int | None:
        """Validate RFC 8607 SIZE is a positive integer."""
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("SIZE parameter must be a positive integer")
        if isinstance(value, str):
            if not _POSITIVE_INT_RE.match(value):
                raise ValueError(
                    f"SIZE parameter must be a positive integer, got {value!r}"
                )
            return int(value)
        if isinstance(value, int):
            if value < 1:
                raise ValueError(
                    f"SIZE parameter must be a positive integer, got {value!r}"
                )
            return value
        raise ValueError(f"SIZE parameter must be a positive integer, got {value!r}")

    @field_validator("filename", "managed_id")
    @classmethod
    def _validate_non_empty_param(cls, value: str | None) -> str | None:
        """Reject empty RFC 8607 FILENAME or MANAGED-ID parameter values."""
        if value == "":
            raise ValueError("RFC 8607 ATTACH parameter must be non-empty")
        return value

    @model_validator(mode="after")
    def _validate_managed_id(self) -> Self:
        """Reject MANAGED-ID on inline binary attachments (RFC 8607 §4.3)."""
        if self.managed_id is not None and self.content is not None:
            raise ValueError(
                "MANAGED-ID parameter MUST NOT be present on inline binary ATTACH"
            )
        return self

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
