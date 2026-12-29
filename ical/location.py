"""Structured location component for calendar entities (RFC 9073 §7.2)."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field, StringConstraints
from pydantic.fields import FieldInfo

from .component import ATTR_ORDER, ComponentModel
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty
from .types import ExtraProperty, Geo, Link, StructuredData
from .types.data_types import PropertySpec, _split_unescaped
from .types.uri import StrictUri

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
    """One or more RFC 4589 location types (e.g., `auditorium`, `parking`).

    RFC 9073 §6.1 encodes multiple types as comma-separated TEXT values within a
    single `LOCATION-TYPE` property, and §7.2 forbids repeating the property.
    """

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the location (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the location (RFC 9253 Section 8.2)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the location (RFC 9073 Section 6.6)."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional properties such as `X-*` or IANA extensions."""

    @classmethod
    def _parse_property(
        cls, field_type: FieldInfo, name: str, props: list[ParsedProperty]
    ) -> Any:
        """Parse LOCATION-TYPE as a single comma-delimited TEXT property."""
        if field_type.alias == _LOCATION_TYPE:
            if len(props) > 1:
                raise ValueError(f"Expected one value for field: {name}")
            # RFC 9073 §5.1 / §7.2: LOCATION-TYPE is single-instance on the wire
            # even though its comma-separated values are stored as list[str].
            if props[0].get_parameter_value(ATTR_ORDER) is not None:
                raise ValueError(
                    "Parameter 'ORDER' must not be applied to single-instance property 'LOCATION-TYPE'"
                )
            sub_props = [
                ParsedProperty(name=name, value=part, params=props[0].params)
                for part in _split_unescaped(props[0].value, ",")
            ]
            return super()._parse_property(field_type, name, sub_props)
        return super()._parse_property(field_type, name, props)

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode VLOCATION with LOCATION-TYPE joined into a single property line."""
        component = super().__encode_component__(name)
        loc_types = [p for p in component.properties if p.name == _LOCATION_TYPE]
        if len(loc_types) > 1:
            loc_types[0].value = ",".join(p.value for p in loc_types)
            component.properties = [
                p
                for p in component.properties
                if p.name != _LOCATION_TYPE or p is loc_types[0]
            ]
        return component
