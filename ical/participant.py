"""Participant component for calendar entities (`PARTICIPANT`, RFC 9073 §7.1).

A `Participant` (`BEGIN:PARTICIPANT ... END:PARTICIPANT`) describes a person,
group, or organization involved in an event, to-do, journal, or free/busy entry
— such as a speaker, performer, sponsor, or contact — without necessarily
treating them as a schedulable `ATTENDEE`.

When a participant *is* also a schedulable attendee (RFC 9073 §7.1.1),
`calendar_address` (`CALENDAR-ADDRESS`) links the `Participant` to the
corresponding `ATTENDEE` property on the parent component. Each `Participant`
carries a required non-empty `uid` and required `participant_type`
(`PARTICIPANT-TYPE`, RFC 9073 §6.2), optional metadata properties, and optional
nested `locations` (`VLOCATION`) and `structured_resources` (`VRESOURCE`).
"""

from __future__ import annotations

from functools import cache
import datetime
from typing import Annotated, Any, ClassVar, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from .component import ComponentModel, DateOrDateTime
from .location import Location
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .resource import Resource
from .types import (
    Attachment,
    ExtensibleEnum,
    ExtraProperty,
    Geo,
    Link,
    Priority,
    RelatedTo,
    RequestStatus,
    StructuredData,
)
from .types.data_types import DATA_TYPE, PropertySpec
from .types.extra import is_valid_rfc_name
from .types.parsing import ATTR_ORDER, OrderParam, order_sort_key, parse_order_param
from .types.styled_description import StyledDescriptionList
from .types.uri import StrictUri

__all__ = ["Participant", "ParticipantType"]

_PARTICIPANT_TYPE = "participant-type"


@DATA_TYPE.register("PARTICIPANT-TYPE")
class ParticipantType(ExtensibleEnum):
    """Role of a `PARTICIPANT` component (RFC 9073 Section 6.2).

    Accepts the ten IANA values registered by RFC 9073 as well as any future
    valid `iana-token` value.
    """

    ACTIVE = "ACTIVE"
    """A participant taking an active role — for example, a team member."""

    INACTIVE = "INACTIVE"
    """A participant taking an inactive part — for example, an audience."""

    SPONSOR = "SPONSOR"
    """A sponsor of the event."""

    CONTACT = "CONTACT"
    """Contact information for the event."""

    BOOKING_CONTACT = "BOOKING-CONTACT"
    """Contact information for reservations or payment."""

    EMERGENCY_CONTACT = "EMERGENCY-CONTACT"
    """Contact in case of emergency."""

    PUBLICITY_CONTACT = "PUBLICITY-CONTACT"
    """Contact for publicity."""

    PLANNER_CONTACT = "PLANNER-CONTACT"
    """Contact for the event planner or organizer."""

    PERFORMER = "PERFORMER"
    """A performer — for example, the soloist or the accompanist."""

    SPEAKER = "SPEAKER"
    """Speaker at an event."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow iana-token extension values while rejecting invalid tokens."""
        if not isinstance(value, str) or not is_valid_rfc_name(value):
            return None
        return super()._missing_(value)

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Self:
        """Parse a PARTICIPANT-TYPE property value."""
        return cls(prop.value)


class Participant(ComponentModel):
    """A structured participant (`PARTICIPANT`) for a calendar component (RFC 9073 §7.1)."""

    # RFC 9073 §6.2 explicitly permits ORDER on single-instance PARTICIPANT-TYPE.
    _single_instance_order_allowed: ClassVar[frozenset[str]] = frozenset(
        {_PARTICIPANT_TYPE}
    )

    uid: str
    """A globally unique, non-empty identifier for the participant."""

    participant_type: ParticipantType = Field(alias=_PARTICIPANT_TYPE)
    """Role of the participant (e.g. `SPEAKER`, `PERFORMER`, `SPONSOR`)."""

    order: OrderParam | None = None
    """Relative display order (`>= 1`) read from and written to `PARTICIPANT-TYPE`'s `ORDER` parameter."""

    calendar_address: StrictUri | None = Field(alias="calendar-address", default=None)
    """Calendar user address URI linking this participant to a parent `ATTENDEE`."""

    created: datetime.datetime | None = None
    """Date and time the participant information was created."""

    description: str | None = None
    """Plain-text description of the participant."""

    dtstamp: DateOrDateTime | None = None
    """Date and time the participant information was last updated."""

    geo: Geo | None = None
    """Latitude and longitude global position for the participant."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Date and time the participant information was last revised."""

    priority: Priority | None = None
    """Relative priority for the participant."""

    sequence: int | None = None
    """Revision sequence number of the participant component."""

    status: str | None = None
    """Overall status or confirmation for the participant."""

    summary: str | None = None
    """Short summary or name for the participant."""

    url: StrictUri | None = None
    """URL associated with the participant."""

    attach: list[Attachment] = Field(default_factory=list)
    """Document attachments associated with the participant."""

    categories: list[str] = Field(default_factory=list)
    """Categories associated with the participant."""

    comment: list[str] = Field(default_factory=list)
    """Comments associated with the participant."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contact information associated with the participant."""

    location: list[str] = Field(default_factory=list)
    """Plain-text locations associated with the participant."""

    request_status: list[RequestStatus] = Field(
        alias="request-status", default_factory=list
    )
    """Scheduling request status codes associated with the participant."""

    related_to: list[RelatedTo] = Field(alias="related-to", default_factory=list)
    """Relationships to other calendar components."""

    resources: list[str] = Field(default_factory=list)
    """Plain-text equipment or resources associated with the participant."""

    styled_description: StyledDescriptionList = Field(
        alias="styled-description", default_factory=list
    )
    """Rich-text descriptions for the participant (RFC 9073 Section 6.5)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the participant (RFC 9073 Section 6.6)."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the participant (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the participant (RFC 9253 Section 8.2)."""

    locations: list[Location] = Field(alias="vlocation", default_factory=list)
    """Structured `VLOCATION` subcomponents associated with the participant."""

    structured_resources: list[Resource] = Field(
        alias="vresource", default_factory=list
    )
    """Structured `VRESOURCE` subcomponents associated with the participant."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional properties such as `X-*` or IANA extensions."""

    @field_validator("uid", mode="after")
    @classmethod
    def _validate_uid_non_empty(cls, value: str) -> str:
        """Require a non-empty UID per RFC 9073 Section 7.1."""
        if not value.strip():
            raise ValueError("PARTICIPANT UID must not be empty")
        return value

    @classmethod
    def _sort_parsed_components(cls, items: list[Any]) -> None:
        """Stable-sort sibling PARTICIPANT dicts by their PARTICIPANT-TYPE ORDER param."""

        def _key(part_dict: Any) -> tuple[int, int]:
            ptypes = (
                part_dict.get(_PARTICIPANT_TYPE)
                if isinstance(part_dict, dict)
                else None
            )
            return (
                order_sort_key(ptypes[0])
                if isinstance(ptypes, list) and len(ptypes) == 1
                else (1, 0)
            )

        if any(_key(item)[0] == 0 for item in items):
            items.sort(key=_key)

    @classmethod
    @cache
    def _cross_param_capturable(cls) -> dict[str, frozenset[str]]:
        """Exclude ORDER on participant-type and synthetic `order` from param capture."""
        capturable = dict(super()._cross_param_capturable())
        capturable.pop("order", None)
        if allowed := capturable.get(_PARTICIPANT_TYPE):
            capturable[_PARTICIPANT_TYPE] = allowed - {ATTR_ORDER}
        return capturable

    @model_validator(mode="before")
    @classmethod
    def _parse_participant_type_order(cls, values: Any) -> Any:
        """Lift a valid ORDER parameter off PARTICIPANT-TYPE into `order`."""
        updated: dict[str, Any] | None = None
        if isinstance(values, dict):
            # Do not let a non-standard wire property named ORDER hijack Participant.order.
            raw_order_props = values.get("order")
            if (
                isinstance(raw_order_props, list)
                and raw_order_props
                and isinstance(raw_order_props[0], ParsedProperty)
            ):
                updated = {k: v for k, v in values.items() if k != "order"}
                existing_extras = updated.get("extras", [])
                updated["extras"] = [
                    *(existing_extras if isinstance(existing_extras, list) else ()),
                    *raw_order_props,
                ]
            ptypes = values.get(_PARTICIPANT_TYPE)
            if (
                isinstance(ptypes, list)
                and len(ptypes) == 1
                and isinstance(ptypes[0], ParsedProperty)
                and (param := ptypes[0].get_parameter(ATTR_ORDER)) is not None
                and len(param.values) == 1
                and (order := parse_order_param(param.values[0])) is not None
            ):
                updated = dict(values) if updated is None else updated
                updated["order"] = order
        return updated if updated is not None else values

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode PARTICIPANT, emitting `order` as an ORDER parameter on PARTICIPANT-TYPE."""
        component = super().__encode_component__(name)
        if self.order is not None:
            # Drop only the synthetic property emitted for the `order` field,
            # leaving any ExtraProperty(name="order") in `extras` intact.
            extra_cutoff = len(component.properties) - len(self.extras)
            for idx in range(extra_cutoff):
                if component.properties[idx].name == "order":
                    component.properties.pop(idx)
                    break
            for prop in component.properties:
                if prop.name == _PARTICIPANT_TYPE:
                    prop.params = [
                        *(prop.params or ()),
                        ParsedPropertyParameter(
                            name=ATTR_ORDER, values=[str(self.order)]
                        ),
                    ]
                    break
        return component
