"""Library for parsing and encoding CONFERENCE values."""

from __future__ import annotations

import dataclasses

from pydantic import ConfigDict, Field, field_validator, model_validator

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter

from .const import ExtensibleEnum
from .data_types import DATA_TYPE, PropertyModel, encode_model_property_params
from .extra import is_valid_rfc_name
from .parsing import OrderParam, parse_parameter_values
from .uri import Uri, has_valid_uri_scheme


class Feature(ExtensibleEnum):
    """The feature parameter for a conference."""

    AUDIO = "AUDIO"
    VIDEO = "VIDEO"
    CHAT = "CHAT"
    SCREEN = "SCREEN"
    MORE = "MORE"


@DATA_TYPE.register("CONFERENCE", disable_value_param=True)
class Conference(PropertyModel):
    """A value type for a property that contains conference information."""

    uri: Uri = Field(alias="value")
    """The conference URI."""

    feature: list[Feature] | None = Field(alias="FEATURE", default=None)
    """The features of the conference."""

    label: str | None = Field(alias="LABEL", default=None)
    """The user-friendly label for the conference."""

    language: str | None = Field(alias="LANGUAGE", default=None)
    """The language parameter."""

    order: OrderParam | None = Field(alias="ORDER", default=None)
    """Optional relative display order (`>= 1`, RFC 9073 Section 5.1)."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    @field_validator("uri", mode="after")
    @classmethod
    def _validate_uri_scheme(cls, value: Uri) -> Uri:
        """Require CONFERENCE to carry a valid URI with scheme per RFC 7986 §5.11."""
        if not has_valid_uri_scheme(value):
            raise ValueError(f"CONFERENCE requires a valid URI, got {value!r}")
        return value

    @field_validator("feature", mode="after")
    @classmethod
    def _validate_feature_tokens(
        cls, values: list[Feature] | None
    ) -> list[Feature] | None:
        """Validate FEATURE tokens against RFC 7986 §6.3 iana-token/x-name syntax."""
        if values is None:
            return None
        for token in values:
            if not is_valid_rfc_name(str(token)):
                raise ValueError(f"Invalid FEATURE token: {token!r}")
        return values

    __parse_property_value__ = dataclasses.asdict

    @classmethod
    def __encode_property__(cls, value: Conference) -> ParsedProperty:
        """Encode the property."""
        # RFC 7986 §5.11: CONFERENCE has no default value type; VALUE=URI is required.
        params = [ParsedPropertyParameter(name="VALUE", values=["URI"])]
        if extra_params := encode_model_property_params(value):
            params.extend(extra_params)
        return ParsedProperty(
            name="",
            value=str(value.uri),
            params=params,
        )

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
