"""Library for parsing and encoding CONFERENCE values."""

from __future__ import annotations

import dataclasses
from typing import Any


from pydantic import BaseModel, ConfigDict, Field, model_validator

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter

from .const import ExtensibleEnum
from .data_types import DATA_TYPE, encode_model_property_params
from .parsing import parse_parameter_values
from .uri import Uri


class Feature(ExtensibleEnum):
    """The feature parameter for a conference."""

    AUDIO = "AUDIO"
    VIDEO = "VIDEO"
    CHAT = "CHAT"
    SCREEN = "SCREEN"
    MORE = "MORE"


@DATA_TYPE.register("CONFERENCE", disable_value_param=True)
class Conference(BaseModel):
    """A value type for a property that contains conference information."""

    uri: Uri = Field(alias="value")
    """The conference URI."""

    feature: list[Feature] | None = Field(alias="FEATURE", default=None)
    """The features of the conference."""

    label: str | None = Field(alias="LABEL", default=None)
    """The user-friendly label for the conference."""

    language: str | None = Field(alias="LANGUAGE", default=None)
    """The language parameter."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    __parse_property_value__ = dataclasses.asdict

    @classmethod
    def __encode_property__(cls, model_data: dict[str, Any]) -> ParsedProperty:
        """Encode the property."""
        # RFC 7986 §5.11: CONFERENCE has no default value type; VALUE=URI is required.
        params = [ParsedPropertyParameter(name="VALUE", values=["URI"])]
        if extra_params := encode_model_property_params(cls.model_fields, model_data):
            params.extend(extra_params)
        return ParsedProperty(
            name="",
            value=str(model_data.pop("value")),
            params=params,
        )

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
