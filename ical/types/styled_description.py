"""Rich-text descriptions (`STYLED-DESCRIPTION`, RFC 9073 Section 6.5).

A `StyledDescription` provides a rich-text description (such as HTML) to
replace or supplement plain-text `DESCRIPTION` on an event, to-do, journal,
free/busy entry, or alarm. Each `StyledDescription` carries an explicit
`StyledDescriptionValueType` (`VALUE` parameter on the wire):

- `TEXT`: inline rich text (e.g., `<p>Hello</p>`), encoded with iCalendar
  TEXT escaping.
- `URI`: a link to external rich-text content (e.g.,
  `https://example.org/desc001.html`).

Optional metadata includes `fmttype` (an RFC 4288 MIME type such as
`text/html`), `altrep` (alternate representation URI), `language` (RFC 5646
language tag), and `derived` (`DERIVED=TRUE` for machine-generated variants).
When a component has multiple `STYLED-DESCRIPTION` properties, exactly one
must be primary (`derived` omitted or `False`) and all others must have
`derived=True`. Unknown future `VALUE` types are ignored on parse per
RFC 9073 Section 6.5.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from ical.parsing.property import ParsedProperty

from .const import CaseInsensitiveEnum
from .data_types import DATA_TYPE, IGNORED_PROPERTY, encode_model_property_params
from .parsing import parse_parameter_values, validate_standard_params
from .text import TextEncoder
from .uri import StrictUri, Uri, has_valid_uri_scheme

_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")
# RFC 4288 media-type syntax (type/subtype).
_FMTTYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)


class StyledDescriptionValueType(CaseInsensitiveEnum):
    """Value data type for a STYLED-DESCRIPTION property (RFC 9073 Section 6.5)."""

    URI = "URI"
    """External URI pointing to rich-text content."""

    TEXT = "TEXT"
    """Inline rich-text content."""


@DATA_TYPE.register("STYLED-DESCRIPTION", disable_value_param=True)
class StyledDescription(BaseModel):
    """An RFC 9073 STYLED-DESCRIPTION property carrying rich-text content or a URI."""

    value: str
    """Inline rich-text value (for `TEXT`) or external URI (for `URI`)."""

    value_type: StyledDescriptionValueType = Field(
        alias="VALUE", default=StyledDescriptionValueType.TEXT
    )
    """Required wire VALUE type: `TEXT` or `URI`."""

    fmttype: str | None = Field(alias="FMTTYPE", default=None)
    """Optional RFC 4288 media type (e.g., `text/html`)."""

    altrep: StrictUri | None = Field(alias="ALTREP", default=None)
    """Optional alternate representation URI."""

    language: str | None = Field(alias="LANGUAGE", default=None)
    """Optional RFC 5646 language tag."""

    derived: bool | None = Field(alias="DERIVED", default=None)
    """Whether this description was derived from another property (`DERIVED=TRUE`)."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    @field_validator("fmttype", mode="after")
    @classmethod
    def _validate_fmttype(cls, value: str | None) -> str | None:
        """Require FMTTYPE to be a valid RFC 4288 type/subtype media type."""
        if value is not None and not _FMTTYPE_RE.fullmatch(value):
            raise ValueError(
                f"STYLED-DESCRIPTION FMTTYPE must be a valid media type, got {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _validate_value_for_type(self) -> Self:
        """Validate URI syntax when `value_type` is `URI`."""
        if self.value_type == StyledDescriptionValueType.URI:
            Uri.__parse_property_value__(self.value)
            if not has_valid_uri_scheme(self.value):
                raise ValueError(
                    "STYLED-DESCRIPTION with VALUE=URI requires a valid URI, "
                    f"got {self.value!r}"
                )
        return self

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Any:
        """Validate wire-required VALUE parameter, ignoring unknown future value types."""
        validate_standard_params(prop)
        raw_value_type = prop.get_parameter_value("VALUE")
        if raw_value_type is None:
            raise ValueError(
                "STYLED-DESCRIPTION requires a VALUE parameter (URI or TEXT)"
            )
        if not _IANA_TOKEN_RE.fullmatch(raw_value_type):
            raise ValueError(
                f"STYLED-DESCRIPTION VALUE must be a valid token, got {raw_value_type!r}"
            )
        upper_value_type = raw_value_type.upper()
        if upper_value_type not in (
            StyledDescriptionValueType.URI,
            StyledDescriptionValueType.TEXT,
        ):
            # RFC 9073 §6.5: clients MUST ignore properties with unknown value types.
            return IGNORED_PROPERTY
        data = dataclasses.asdict(prop)
        # Normalize parameter names to uppercase so parse_parameter_values matches
        # uppercase RFC aliases (e.g. VALUE) rather than lowercase field names (value).
        for param in data.get("params") or ():
            param["name"] = param["name"].upper()
        if upper_value_type == StyledDescriptionValueType.TEXT:
            data["value"] = TextEncoder.__parse_property_value__(prop)
        return data

    @classmethod
    def __encode_property__(cls, value: StyledDescription) -> ParsedProperty:
        """Encode a StyledDescription into an RFC 9073 STYLED-DESCRIPTION ParsedProperty."""
        if value.value_type == StyledDescriptionValueType.TEXT:
            prop = TextEncoder.__encode_property__(value.value)
        else:
            prop = ParsedProperty(name="", value=value.value)
        prop.params = encode_model_property_params(value)
        return prop

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


def validate_styled_descriptions(
    values: list[StyledDescription],
) -> list[StyledDescription]:
    """Enforce RFC 9073 Section 6.5 repeated STYLED-DESCRIPTION DERIVED cardinality."""
    if len(values) > 1:
        non_derived = sum(1 for item in values if not item.derived)
        if non_derived != 1:
            raise ValueError(
                "Repeated STYLED-DESCRIPTION properties must have exactly one "
                f"non-derived instance, got {non_derived}"
            )
    return values


StyledDescriptionList = Annotated[
    list[StyledDescription],
    AfterValidator(validate_styled_descriptions),
]
