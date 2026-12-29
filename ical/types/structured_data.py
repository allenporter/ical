"""Machine-readable structured data (`STRUCTURED-DATA`, RFC 9073 Section 6.6).

A `StructuredData` property attaches ancillary machine-readable data (such as
JSON-LD, XML, or a vCard) to an event, to-do, journal, free/busy entry,
location, resource, or participant. Each `StructuredData` carries an explicit
`StructuredDataValueType` (`VALUE` parameter on the wire):

- `TEXT`: inline text payload (e.g. JSON-LD), encoded with iCalendar TEXT
  escaping; requires both `fmttype` (`FMTTYPE`) and `schema_uri` (`SCHEMA`).
- `BINARY`: inline raw bytes encoded as base64 on the wire with
  `ENCODING=BASE64`; requires both `fmttype` and `schema_uri`.
- `URI`: external URI referencing structured data; `fmttype` and `schema_uri`
  are optional, and `ENCODING` is forbidden.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import re
from typing import Any, Self

from pydantic import (
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter

from ._binary_uri import encode_base64
from .const import CaseInsensitiveEnum
from .data_types import DATA_TYPE, PropertyModel, encode_model_property_params
from .parsing import (
    OrderParam,
    parse_parameter_values,
    validate_standard_params,
)
from .text import TextEncoder
from .uri import StrictUri, Uri, has_valid_uri_scheme

# RFC 4288 media-type syntax (type/subtype).
_FMTTYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)


class StructuredDataValueType(CaseInsensitiveEnum):
    """Value data type for a STRUCTURED-DATA property (RFC 9073 Section 6.6)."""

    TEXT = "TEXT"
    """Inline text structured data (e.g. JSON-LD or XML)."""

    BINARY = "BINARY"
    """Inline base64-encoded binary structured data."""

    URI = "URI"
    """External URI pointing to structured data."""


@DATA_TYPE.register("STRUCTURED-DATA", disable_value_param=True)
class StructuredData(PropertyModel):
    """An RFC 9073 STRUCTURED-DATA property carrying inline or linked structured data."""

    value: str | bytes
    """Inline text (`TEXT`), raw bytes (`BINARY`), or external URI (`URI`)."""

    value_type: StructuredDataValueType = Field(
        alias="VALUE", default=StructuredDataValueType.TEXT
    )
    """Required wire VALUE type: `TEXT`, `BINARY`, or `URI`."""

    fmttype: str | None = Field(alias="FMTTYPE", default=None)
    """RFC 4288 media type (required for `TEXT` and `BINARY`, optional for `URI`)."""

    schema_uri: StrictUri | None = Field(alias="SCHEMA", default=None)
    """Schema URI identifying the data structure (required for `TEXT` and `BINARY`)."""

    order: OrderParam | None = Field(alias="ORDER", default=None)
    """Optional relative display order (`>= 1`, RFC 9073 Section 5.1)."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    @field_validator("fmttype", mode="after")
    @classmethod
    def _validate_fmttype(cls, value: str | None) -> str | None:
        """Require FMTTYPE to be a valid RFC 4288 type/subtype media type."""
        if value is not None and not _FMTTYPE_RE.fullmatch(value):
            raise ValueError(
                f"STRUCTURED-DATA FMTTYPE must be a valid media type, got {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _validate_for_value_type(self) -> Self:
        """Enforce RFC 9073 Section 6.6 payload, FMTTYPE, and SCHEMA rules."""
        if self.value_type == StructuredDataValueType.URI:
            if not isinstance(self.value, str):
                raise ValueError(
                    "STRUCTURED-DATA with VALUE=URI requires a string URI value"
                )
            Uri.__parse_property_value__(self.value)
            if not has_valid_uri_scheme(self.value):
                raise ValueError(
                    "STRUCTURED-DATA with VALUE=URI requires a valid URI, "
                    f"got {self.value!r}"
                )
            return self

        if self.fmttype is None:
            raise ValueError(
                f"STRUCTURED-DATA with VALUE={self.value_type.value} requires FMTTYPE"
            )
        if self.schema_uri is None:
            raise ValueError(
                f"STRUCTURED-DATA with VALUE={self.value_type.value} requires SCHEMA"
            )

        if self.value_type == StructuredDataValueType.TEXT:
            if not isinstance(self.value, str):
                raise ValueError(
                    "STRUCTURED-DATA with VALUE=TEXT requires a string value"
                )
        elif isinstance(self.value, str):
            try:
                self.value = base64.b64decode(self.value, validate=True)
            except (binascii.Error, ValueError) as err:
                raise ValueError(
                    "STRUCTURED-DATA with VALUE=BINARY requires valid base64 data"
                ) from err
        return self

    @field_serializer("value", when_used="json")
    def serialize_value(self, value: str | bytes) -> str:
        """Serialize binary structured data to base64 in JSON output."""
        if isinstance(value, bytes):
            return encode_base64(value)
        return value

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> dict[str, Any]:
        """Validate wire-required VALUE and ENCODING rules before model parsing."""
        validate_standard_params(prop)
        raw_value_type = prop.get_parameter_value("VALUE")
        if raw_value_type is None:
            raise ValueError(
                "STRUCTURED-DATA requires a VALUE parameter (TEXT, BINARY, or URI)"
            )
        try:
            value_type = StructuredDataValueType(raw_value_type)
        except ValueError as err:
            raise ValueError(
                "STRUCTURED-DATA VALUE must be TEXT, BINARY, or URI, "
                f"got {raw_value_type!r}"
            ) from err

        raw_encoding = prop.get_parameter_value("ENCODING")
        if value_type == StructuredDataValueType.BINARY:
            if raw_encoding is None or raw_encoding.upper() != "BASE64":
                raise ValueError(
                    "STRUCTURED-DATA with VALUE=BINARY requires ENCODING=BASE64"
                )
        elif raw_encoding is not None:
            raise ValueError(
                f"ENCODING is not allowed on STRUCTURED-DATA with VALUE={value_type.value}"
            )

        data = dataclasses.asdict(prop)
        if value_type == StructuredDataValueType.TEXT:
            data["value"] = TextEncoder.__parse_property_value__(prop)
        return data

    @classmethod
    def __encode_property__(cls, value: StructuredData) -> ParsedProperty:
        """Encode a StructuredData into an RFC 9073 STRUCTURED-DATA ParsedProperty."""
        params = encode_model_property_params(value) or []
        if value.value_type == StructuredDataValueType.BINARY:
            assert isinstance(value.value, bytes)
            prop = ParsedProperty(name="", value=encode_base64(value.value))
            params.append(ParsedPropertyParameter(name="ENCODING", values=["BASE64"]))
        elif value.value_type == StructuredDataValueType.TEXT:
            assert isinstance(value.value, str)
            prop = TextEncoder.__encode_property__(value.value)
        else:
            assert isinstance(value.value, str)
            prop = ParsedProperty(name="", value=value.value)
        prop.params = params
        return prop

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
