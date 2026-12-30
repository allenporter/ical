"""Library for parsing and encoding CAL-ADDRESS values."""

from __future__ import annotations

import dataclasses
import logging

from pydantic import ConfigDict, Field, model_validator

from ical.parsing.property import ParsedProperty

from .const import CaseInsensitiveEnum
from .data_types import DATA_TYPE, PropertyModel, encode_model_property_params
from .parsing import OrderParam, parse_parameter_values
from .uri import Uri

_LOGGER = logging.getLogger(__name__)

__all__ = ["CalAddress", "CalendarUserType", "ParticipationStatus", "Role"]


class CalendarUserType(CaseInsensitiveEnum):
    """The type of calendar user."""

    INDIVIDUAL = "INDIVIDUAL"
    GROUP = "GROUP"
    RESOURCE = "RESOURCE"
    ROOM = "ROOM"
    UNKNOWN = "UNKNOWN"


class ParticipationStatus(CaseInsensitiveEnum):
    """Participation status for a calendar user."""

    NEEDS_ACTION = "NEEDS-ACTION"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    # Additional statuses for Events and Todos
    TENTATIVE = "TENTATIVE"
    DELEGATED = "DELEGATED"
    # Additional status for TODOs
    COMPLETED = "COMPLETED"


class Role(CaseInsensitiveEnum):
    """Role for the calendar user."""

    CHAIR = "CHAIR"
    REQUIRED = "REQ-PARTICIPANT"
    OPTIONAL = "OPT-PARTICIPANT"
    NON_PARTICIPANT = "NON-PARTICIPANT"


@DATA_TYPE.register("CAL-ADDRESS")
class CalAddress(PropertyModel):
    """A value type for a property that contains a calendar user address."""

    uri: Uri = Field(alias="value")
    """The calendar user address as a uri."""

    common_name: str | None = Field(alias="CN", default=None)
    """The common name associated with the calendar user."""

    user_type: str | None = Field(alias="CUTYPE", default=None)
    """The type of calendar user specified by the property.
    Common values are defined in CalendarUserType, though also supports other
    values not known by this library so it uses a string.
    """

    delegator: list[Uri] | None = Field(alias="DELEGATED-FROM", default=None)
    """The users that have delegated their participation to this user."""

    delegate: list[Uri] | None = Field(alias="DELEGATED-TO", default=None)
    """The users to whom the user has delegated participation."""

    directory_entry: Uri | None = Field(alias="DIR", default=None)
    """Reference to a directory entry associated with the calendar user."""

    member: list[Uri] | None = Field(alias="MEMBER", default=None)
    """The group or list membership of the calendar user."""

    status: str | None = Field(alias="PARTSTAT", default=None)
    """The participation status for the calendar user."""

    role: str | None = Field(alias="ROLE", default=None)
    """The participation role for the calendar user."""

    rsvp: bool | None = Field(alias="RSVP", default=None)
    """Whether there is an expectation of a favor of a reply from the calendar user."""

    sent_by: Uri | None = Field(alias="SENT-BY", default=None)
    """Specifies the calendar user is acting on behalf of another user."""

    language: str | None = Field(alias="LANGUAGE", default=None)

    email: str | None = Field(alias="EMAIL", default=None)
    """An email address to identify or contact the calendar user, which may differ from `uri` (RFC 7986 Section 6.2)."""

    schedule_agent: str | None = Field(alias="SCHEDULE-AGENT", default=None)
    """Who delivers scheduling messages to the calendar user: `SERVER` (the default when absent), `CLIENT`, or `NONE` (RFC 6638 Section 7.1)."""

    schedule_force_send: str | None = Field(alias="SCHEDULE-FORCE-SEND", default=None)
    """Asks the server to send a `REQUEST` or `REPLY` it would otherwise skip (RFC 6638 Section 7.2)."""

    schedule_status: str | None = Field(alias="SCHEDULE-STATUS", default=None)
    """Comma-separated status codes of the last scheduling message (RFC 6638 Section 7.3)."""

    order: OrderParam | None = Field(alias="ORDER", default=None)
    """Optional relative display order (`>= 1`, RFC 9073 Section 5.1)."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    __parse_property_value__ = dataclasses.asdict

    @classmethod
    def __encode_property__(cls, value: CalAddress) -> ParsedProperty:
        """Encode the property."""
        return ParsedProperty(
            name="",
            value=str(value.uri),
            params=encode_model_property_params(value),
        )

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


def validate_no_group_scheduling_params(
    attendees: list[CalAddress], component: str
) -> list[CalAddress]:
    """Reject group-scheduling parameters on ATTENDEE in VFREEBUSY or VALARM."""
    for attendee in attendees:
        # RFC 5545 §3.8.4.1 forbids these 10 parameters on VFREEBUSY/VALARM ATTENDEE;
        # LANGUAGE remains permitted.
        params = (
            ("CN", attendee.common_name),
            ("CUTYPE", attendee.user_type),
            ("DELEGATED-FROM", attendee.delegator),
            ("DELEGATED-TO", attendee.delegate),
            ("DIR", attendee.directory_entry),
            ("MEMBER", attendee.member),
            ("PARTSTAT", attendee.status),
            ("ROLE", attendee.role),
            ("RSVP", attendee.rsvp),
            ("SENT-BY", attendee.sent_by),
        )
        for param_name, value in params:
            if value is not None:
                raise ValueError(
                    f"ATTENDEE parameter {param_name} is not permitted in {component}"
                )
    return attendees
