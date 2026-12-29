"""Structured resource component for calendar entities (`VRESOURCE`, RFC 9073 §7.3).

A `Resource` (`BEGIN:VRESOURCE ... END:VRESOURCE`) represents a physical or
virtual resource associated with an event, to-do, journal, free/busy entry, or
participant — such as a meeting room, projector, or remote conference bridge.

Unlike the plain-text RFC 5545 `RESOURCES` property (`Event.resources: list[str]`),
each `Resource` subcomponent carries a required `uid`, optional single-valued
`name`, `description`, `geo`, and `resource_type` (`RESOURCE-TYPE`, RFC 9073 §6.3),
plus multi-valued `structured_data`, `concept`, `refid`, `link`, and `extras`.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, StringConstraints, field_validator

from .component import ComponentModel
from .parsing.property import ParsedProperty
from .types import ExtensibleEnum, ExtraProperty, Geo, Link, StructuredData
from .types.data_types import DATA_TYPE, PropertySpec
from .types.extra import is_valid_rfc_name
from .types.uri import StrictUri

__all__ = ["Resource", "ResourceType"]


@DATA_TYPE.register("RESOURCE-TYPE")
class ResourceType(ExtensibleEnum):
    """Standard resource types for a `VRESOURCE` component (RFC 9073 Section 6.3).

    Accepts the four IANA values registered by RFC 9073 as well as any future
    valid `iana-token` value.
    """

    ROOM = "ROOM"
    """A room for the event/meeting."""

    PROJECTOR = "PROJECTOR"
    """Projection equipment."""

    REMOTE_CONFERENCE_AUDIO = "REMOTE-CONFERENCE-AUDIO"
    """Audio remote conferencing facilities."""

    REMOTE_CONFERENCE_VIDEO = "REMOTE-CONFERENCE-VIDEO"
    """Video remote conferencing facilities."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow iana-token extension values while rejecting invalid tokens."""
        if not isinstance(value, str) or not is_valid_rfc_name(value):
            return None
        return super()._missing_(value)

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Self:
        """Parse a RESOURCE-TYPE property value."""
        return cls(prop.value)


class Resource(ComponentModel):
    """A structured resource (`VRESOURCE`) for a calendar component (RFC 9073 §7.3)."""

    uid: str
    """A globally unique, non-empty identifier for the resource."""

    name: str | None = None
    """A short human-readable name for the resource."""

    description: str | None = None
    """A longer description of the resource."""

    geo: Geo | None = None
    """Latitude and longitude global position for the resource."""

    resource_type: ResourceType | None = Field(alias="resource-type", default=None)
    """Type of resource (e.g. `ROOM`, `PROJECTOR`, or an IANA token)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the resource (RFC 9073 Section 6.6)."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the resource (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the resource (RFC 9253 Section 8.2)."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional properties such as `X-*` or IANA extensions."""

    @field_validator("uid", mode="after")
    @classmethod
    def _validate_uid_non_empty(cls, value: str) -> str:
        """Require a non-empty UID per RFC 9073 Section 7.3."""
        if not value.strip():
            raise ValueError("VRESOURCE UID must not be empty")
        return value
