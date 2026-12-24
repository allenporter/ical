"""Library for parsing and encoding ExtraProperty."""

import re
from dataclasses import dataclass

from ical.parsing.property import (
    ParsedProperty,
    ParsedPropertyParameter,
    RE_CONTROL_CHARS,
)
from ical.types.data_types import DATA_TYPE

_VALID_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")


@dataclass
class ExtraPropertyParameter:
    """An extra rfc5545 property parameter."""

    name: str
    values: list[str]


@dataclass
class ExtraProperty:
    """A property that is not defined in the model."""

    name: str
    value: str
    params: list[ExtraPropertyParameter] | None = None


@DATA_TYPE.register(name="ExtraProperty", disable_value_param=True)
class ExtraPropertyEncoder:
    """Encoder for ExtraProperty."""

    @classmethod
    def __property_type__(cls) -> type:
        return ExtraProperty

    @classmethod
    def __encode_property__(cls, value: ExtraProperty) -> ParsedProperty:
        """Encode an ExtraProperty into a ParsedProperty."""
        if not _VALID_NAME_RE.fullmatch(value.name):
            raise ValueError(f"Invalid RFC 5545 property name: {value.name!r}")
        raw_value = value.value
        if "\n" in raw_value:
            raw_value = raw_value.replace("\r\n", "\\n").replace("\n", "\\n")
        raw_value = RE_CONTROL_CHARS.sub("", raw_value)
        params: list[ParsedPropertyParameter] | None = None
        if value.params:
            params = []
            for param in value.params:
                if not _VALID_NAME_RE.fullmatch(param.name):
                    raise ValueError(f"Invalid RFC 5545 parameter name: {param.name!r}")
                params.append(
                    ParsedPropertyParameter(name=param.name, values=list(param.values))
                )
        return ParsedProperty(
            name=value.name,
            value=raw_value,
            params=params,
        )

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> ExtraProperty:
        """Convert a ParsedProperty to an ExtraProperty."""
        return ExtraProperty(
            name=prop.name,
            value=prop.value,
            params=[
                ExtraPropertyParameter(
                    name=param.name,
                    values=list(param.values),
                )
                for param in prop.params
            ]
            if prop.params
            else None,
        )
