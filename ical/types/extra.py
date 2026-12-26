"""Library for parsing and encoding ExtraProperty and ExtraComponent."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ical.parsing.component import ParsedComponent
from ical.parsing.property import (
    ParsedProperty,
    ParsedPropertyParameter,
    RE_CONTROL_CHARS,
)
from ical.types.data_types import DATA_TYPE

_VALID_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
# Lowercased RFC 5545 §3.1 x-name: "X-" [vendorid "-"] 1*(ALPHA / DIGIT / "-").
_X_NAME_RE = re.compile(r"^x-[a-z0-9-]+$")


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


@dataclass
class ExtraComponent:
    """A sub-component that is not defined in the model."""

    name: str
    properties: list[ExtraProperty] = field(default_factory=list)
    components: list[ExtraComponent] = field(default_factory=list)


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


def parse_extra_component(component: ParsedComponent) -> ExtraComponent:
    """Convert a ParsedComponent into an ExtraComponent."""
    return ExtraComponent(
        name=component.name,
        properties=[
            ExtraPropertyEncoder.__parse_property_value__(prop)
            for prop in component.properties
        ],
        components=[parse_extra_component(child) for child in component.components],
    )


def is_valid_rfc_name(name: str) -> bool:
    """Return whether `name` matches the RFC 5545 name token character set."""
    return _VALID_NAME_RE.fullmatch(name) is not None


def is_valid_x_name(name: str) -> bool:
    """Return whether a lowercased component name matches RFC 5545 `x-name`."""
    return _X_NAME_RE.fullmatch(name) is not None


def encode_extra_component(component: ExtraComponent) -> ParsedComponent:
    """Encode an ExtraComponent into a ParsedComponent."""
    if not is_valid_rfc_name(component.name):
        raise ValueError(f"Invalid RFC 5545 component name: {component.name!r}")
    return ParsedComponent(
        name=component.name,
        properties=[
            ExtraPropertyEncoder.__encode_property__(prop)
            for prop in component.properties
        ],
        components=[encode_extra_component(child) for child in component.components],
    )
