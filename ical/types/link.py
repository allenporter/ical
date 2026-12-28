"""Typed relationship links (`LINK`, RFC 9253 Sections 6.1, 7, and 8.2).

A `Link` associates a calendar or component (such as an event, to-do, or
journal entry) with a related resource and labels *how* the two are related
using an RFC 8288 link relation (`linkrel`, e.g., `alternate`, `SOURCE`,
`describedby`, `related`, or a custom URI).

Unlike `Attachment` (`ATTACH`), which attaches a file or document directly to a
component, `Link` represents a typed reference to external or sibling data and
is never treated as an attachment. Each `Link` carries an explicit
`LinkValueType` (`VALUE` parameter on the wire):

- `URI`: an external web or URN resource (e.g., an event landing page).
- `UID`: the `UID` of another component in the same `Calendar`.
- `XML_REFERENCE`: a URI with an XPointer fragment pointing into an XML
  document (e.g., `https://example.com/doc.xml#xpointer(//Cost)`).

Optional metadata includes `fmttype` (an RFC 4288 MIME type such as
`text/html`), `label` (a human-readable title), and `language` (an RFC 5646
language tag for the label).
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ical.parsing.property import RE_CONTROL_CHARS, ParsedProperty

from .const import CaseInsensitiveEnum
from .data_types import DATA_TYPE, encode_model_property_params
from .parsing import parse_parameter_values, validate_standard_params
from .text import TextEncoder
from .uri import Uri, has_valid_uri_scheme

_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")
# RFC 9253 Section 7: URI with an XPointer fragment anchor.
_XML_REF_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s#]+#\S+$")
# RFC 4288 media-type syntax (type/subtype).
_FMTTYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)


class LinkValueType(CaseInsensitiveEnum):
    """Value data type for a LINK property (RFC 9253 Sections 7 and 8.2)."""

    URI = "URI"
    """Uniform Resource Identifier referencing an external resource."""

    UID = "UID"
    """Component UID referencing another component within the same calendar."""

    XML_REFERENCE = "XML-REFERENCE"
    """URI with an XPointer fragment referencing an XML artifact."""


@DATA_TYPE.register("LINK", disable_value_param=True)
class Link(BaseModel):
    """An RFC 9253 LINK property associating a calendar component with a typed reference.

    Unlike `Attachment` (`ATTACH`), `Link` represents a typed relationship
    (RFC 8288 link relation via `linkrel`) rather than an attached document.
    """

    value: str
    """The target URI, component UID, or XML-REFERENCE URI with fragment."""

    value_type: LinkValueType = Field(alias="VALUE", default=LinkValueType.URI)
    """Required wire VALUE type: `URI`, `UID`, or `XML-REFERENCE`."""

    linkrel: str = Field(alias="LINKREL")
    """Required link relation type: an IANA token (e.g. `alternate`, `SOURCE`) or URI."""

    fmttype: str | None = Field(alias="FMTTYPE", default=None)
    """Optional RFC 4288 media type of the referenced resource (e.g. `text/html`)."""

    label: str | None = Field(alias="LABEL", default=None)
    """Optional human-readable label for the link (RFC 7986 Section 6.2)."""

    language: str | None = Field(alias="LANGUAGE", default=None)
    """Optional RFC 5646 language tag for the link label."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    @field_validator("linkrel", mode="after")
    @classmethod
    def _validate_linkrel(cls, value: str) -> str:
        """Require LINKREL to be an iana-token or valid URI per RFC 9253 Section 6.1."""
        if RE_CONTROL_CHARS.search(value) or not (
            _IANA_TOKEN_RE.fullmatch(value) or has_valid_uri_scheme(value)
        ):
            raise ValueError(
                f"LINKREL must be a valid iana-token or URI, got {value!r}"
            )
        return value

    @field_validator("fmttype", mode="after")
    @classmethod
    def _validate_fmttype(cls, value: str | None) -> str | None:
        """Require FMTTYPE to be a valid RFC 4288 type/subtype media type."""
        if value is not None and not _FMTTYPE_RE.fullmatch(value):
            raise ValueError(f"LINK FMTTYPE must be a valid media type, got {value!r}")
        return value

    @model_validator(mode="after")
    def _validate_value_for_type(self) -> Self:
        """Validate target value syntax against `value_type`."""
        if self.value_type == LinkValueType.URI:
            Uri.__parse_property_value__(self.value)
            if not has_valid_uri_scheme(self.value):
                raise ValueError(
                    f"LINK with VALUE=URI requires a valid URI, got {self.value!r}"
                )
        elif self.value_type == LinkValueType.XML_REFERENCE:
            if RE_CONTROL_CHARS.search(self.value) or not _XML_REF_RE.fullmatch(
                self.value
            ):
                raise ValueError(
                    "LINK with VALUE=XML-REFERENCE requires a URI with fragment, "
                    f"got {self.value!r}"
                )
        elif not self.value:
            raise ValueError("LINK with VALUE=UID must not be empty")
        return self

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> dict[str, Any]:
        """Validate wire-required VALUE parameter and decode TEXT UID values."""
        validate_standard_params(prop)
        raw_value_type = prop.get_parameter_value("VALUE")
        if raw_value_type is None:
            raise ValueError(
                "LINK requires a VALUE parameter (URI, UID, or XML-REFERENCE)"
            )
        data = dataclasses.asdict(prop)
        # Normalize parameter names to uppercase so parse_parameter_values matches
        # uppercase RFC aliases (e.g. VALUE) rather than lowercase field names (value).
        for param in data.get("params") or ():
            param["name"] = param["name"].upper()
        if raw_value_type.upper() == LinkValueType.UID:
            data["value"] = TextEncoder.__parse_property_value__(prop)
        return data

    @classmethod
    def __encode_property__(cls, value: Link) -> ParsedProperty:
        """Encode a Link into an RFC 9253 LINK ParsedProperty."""
        if value.value_type == LinkValueType.UID:
            prop = TextEncoder.__encode_property__(value.value)
        else:
            prop = ParsedProperty(name="", value=value.value)
        prop.params = encode_model_property_params(value)
        return prop

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
