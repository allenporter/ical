"""Structured location component for calendar entities (RFC 9073 §7.2)."""

from __future__ import annotations

from typing import Any

from pydantic import Field, field_validator
from pydantic.fields import FieldInfo

from .component import ComponentModel, _PROPERTY_PARAMS_KEY
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .types import ExtraProperty, Geo
from .types.data_types import _split_unescaped
from .types.text import TextEncoder

__all__ = ["Location"]

_LOCATION_TYPE = "location-type"


class Location(ComponentModel):
    """A structured location for a calendar component (RFC 9073 §7.2)."""

    uid: str
    """A globally unique identifier for the location."""

    name: str | None = None
    """A short human-readable name for the location."""

    description: str | None = None
    """A longer description of the location."""

    geo: Geo | None = None
    """Latitude and longitude global position for the location."""

    location_type: list[str] = Field(alias=_LOCATION_TYPE, default_factory=list)
    """One or more RFC 4589 location types (e.g., ``auditorium``, ``parking``).

    RFC 9073 §6.1 encodes multiple types as comma-separated TEXT values within a
    single ``LOCATION-TYPE`` property, and §7.2 forbids repeating the property.
    """

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional properties such as ``STRUCTURED-DATA``, ``X-*``, or IANA extensions."""

    @field_validator("uid")
    @classmethod
    def _validate_uid_not_blank(cls, value: str) -> str:
        """Reject empty or whitespace-only UIDs per RFC 9073 §7.2."""
        if not value.strip():
            raise ValueError("UID must not be empty or whitespace-only")
        return value

    @classmethod
    def _parse_property(
        cls, field_type: FieldInfo, name: str, props: list[ParsedProperty]
    ) -> Any:
        """Parse LOCATION-TYPE as a single comma-delimited TEXT property."""
        if field_type.alias == _LOCATION_TYPE:
            if len(props) > 1:
                raise ValueError(f"Expected one value for field: {name}")
            value_type = props[0].get_parameter_value("VALUE")
            if value_type is not None and value_type.upper() != "TEXT":
                raise ValueError(
                    f"Expected TEXT value type for {name}, got {value_type!r}"
                )
            return [
                TextEncoder.__parse_property_value__(
                    ParsedProperty(name=name, value=part)
                )
                for part in _split_unescaped(props[0].value, ",")
            ]
        return super()._parse_property(field_type, name, props)

    @classmethod
    def __encode_component__(
        cls, name: str, model_data: dict[str, Any]
    ) -> ParsedComponent:
        """Encode VLOCATION with LOCATION-TYPE joined into a single property line."""
        location_types: list[str] = model_data.get(_LOCATION_TYPE) or []
        filtered_data = {k: v for k, v in model_data.items() if k != _LOCATION_TYPE}
        component = super().__encode_component__(name, filtered_data)
        if location_types:
            encoded = ",".join(
                TextEncoder.__encode_property__(item).value for item in location_types
            )
            params: list[ParsedPropertyParameter] | None = None
            key_params = (model_data.get(_PROPERTY_PARAMS_KEY) or {}).get(
                _LOCATION_TYPE
            )
            if key_params and (item_params := key_params[0]):
                params = [
                    ParsedPropertyParameter(name=p["name"], values=p["values"])
                    for p in item_params
                ]
            insert_at = len(component.properties) - len(model_data.get("extras") or ())
            component.properties.insert(
                insert_at,
                ParsedProperty(name=_LOCATION_TYPE, value=encoded, params=params),
            )
        return component
