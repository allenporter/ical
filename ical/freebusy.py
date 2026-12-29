"""Free/busy time components (`VFREEBUSY`, RFC 5545 §3.6.4).

A `FreeBusy` component represents a flat, UTC-only snapshot of busy or
unavailable intervals over a specific time window (`dtstart` to `dtend`). It is
commonly used to publish a user's busy times or respond to scheduling queries
without exposing private event details such as summaries or descriptions.

Each interval in `freebusy` is a UTC `Period` tagged with a `FreeBusyType`
(`BUSY`, `BUSY-UNAVAILABLE`, `BUSY-TENTATIVE`, or `FREE`). Unlike
`Availability` (`VAVAILABILITY`), `FreeBusy` does not carry recurrence rules or
timezones—call `Calendar.evaluate_freebusy` to compute a `FreeBusy` snapshot
from a calendar's availability rules, events, and existing free/busy entries.
"""

from __future__ import annotations

import datetime
from typing import Annotated, Any, Self

from pydantic import Field, StringConstraints, field_validator, model_validator


from .component import (
    ComponentModel,
    DateOrDateTime,
    validate_uid_non_empty,
    validate_uid_present,
)
from .location import Location
from .parse_context import get_parse_context
from .participant import Participant
from .resource import Resource
from .types import (
    CalAddress,
    ExtraProperty,
    Link,
    Period,
    RequestStatus,
    StructuredData,
    Uri,
)
from .types.cal_address import validate_no_group_scheduling_params
from .types.data_types import PropertySpec
from .types.styled_description import StyledDescriptionList
from .types.uri import StrictUri
from .util import (
    dtstamp_factory,
    elapsed_duration,
    normalize_datetime,
    uid_factory,
)

__all__ = ["FreeBusy"]


def _is_utc(value: datetime.datetime) -> bool:
    """Return True if value uses UTC tzinfo (matching DateTimeEncoder 'Z' encoding)."""
    return value.tzinfo == datetime.UTC


class FreeBusy(ComponentModel):
    """A single free/busy entry on a calendar."""

    dtstamp: DateOrDateTime = Field(default_factory=lambda: dtstamp_factory())
    """Last revision date."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """The persistent globally unique identifier."""

    attendees: list[CalAddress] = Field(alias="attendee", default_factory=list)
    """The user whose free/busy time is represented."""

    comment: list[str] = Field(default_factory=list)
    """Non-processing information intended to provide comments to the calendar user."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contact information associated with this component."""

    # Has an alias of 'start'
    dtstart: DateOrDateTime | None = Field(default=None)
    """Start of the time range covered by this component."""

    # Has an alias of 'end'
    dtend: DateOrDateTime | None = None
    """End of the time range covered by this component."""

    freebusy: list[Period] = Field(default_factory=list)
    """The free/busy intervals."""

    organizer: CalAddress | None = None
    """The calendar user who requested free/busy information."""

    request_status: list[RequestStatus] = Field(
        alias="request-status",
        default_factory=list,
    )
    """Return code for the scheduling request."""

    sequence: int | None = None
    """The revision sequence number of this calendar component."""

    url: Uri | None = None
    """The URL associated with this component."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the free/busy entry (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the free/busy entry (RFC 9253 Section 8.2)."""

    styled_description: StyledDescriptionList = Field(
        alias="styled-description", default_factory=list
    )
    """Rich-text descriptions for the free/busy entry (RFC 9073 Section 6.5)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the free/busy entry (RFC 9073 Section 6.6)."""

    # Unknown or unsupported properties
    extras: list[ExtraProperty] = Field(default_factory=list)

    locations: list[Location] = Field(alias="vlocation", default_factory=list)
    """Structured locations associated with the free/busy entry (RFC 9073 §7.2)."""

    structured_resources: list[Resource] = Field(
        alias="vresource", default_factory=list
    )
    """Structured `VRESOURCE` subcomponents associated with the free/busy entry (RFC 9073 §7.3)."""

    participants: list[Participant] = Field(alias="participant", default_factory=list)
    """Structured `PARTICIPANT` subcomponents associated with the free/busy entry (RFC 9073 §7.1)."""

    def __init__(self, **data: Any) -> None:
        """Initialize FreeBusy."""
        if "start" in data:
            data["dtstart"] = data.pop("start")
        if "end" in data:
            data["dtend"] = data.pop("end")
        super().__init__(**data)

    @property
    def start(self) -> datetime.datetime | datetime.date | None:
        """Return the start time for the free/busy entry."""
        return self.dtstart

    @property
    def end(self) -> datetime.datetime | datetime.date | None:
        """Return the end time for the free/busy entry."""
        return self.dtend

    @property
    def start_datetime(self) -> datetime.datetime | None:
        """Return the free/busy start as a datetime."""
        if not self.start:
            return None
        return normalize_datetime(self.start).astimezone(tz=datetime.UTC)

    @property
    def end_datetime(self) -> datetime.datetime | None:
        """Return the free/busy end as a datetime."""
        if not self.end:
            return None
        return normalize_datetime(self.end).astimezone(tz=datetime.UTC)

    @property
    def computed_duration(self) -> datetime.timedelta | None:
        """Return the free/busy duration."""
        if not self.end or not self.start:
            return None
        return elapsed_duration(self.start, self.end)

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )

    @model_validator(mode="after")
    def _validate_dtstart_dtend(self) -> Self:
        """Validate dtstart/dtend type parity, UTC requirement, and ordering."""
        dtstart = self.dtstart
        dtend = self.dtend
        if isinstance(dtstart, datetime.datetime) and not _is_utc(dtstart):
            raise ValueError(f"Freebusy start time must be in UTC format: {dtstart}")
        if isinstance(dtend, datetime.datetime) and not _is_utc(dtend):
            raise ValueError(f"Freebusy end time must be in UTC format: {dtend}")
        if dtstart is not None and dtend is not None:
            if isinstance(dtstart, datetime.datetime) != isinstance(
                dtend, datetime.datetime
            ):
                raise ValueError(
                    "Freebusy start and end must both be date or both be datetime"
                )
            if elapsed_duration(dtstart, dtend) <= datetime.timedelta(0):
                raise ValueError(
                    f"End time {dtend} must be later than start time {dtstart}"
                )
        return self

    @field_validator("freebusy")
    @classmethod
    def verify_freebusy_utc(cls, values: list[Period]) -> list[Period]:
        """Validate that the free/busy periods are UTC and have positive duration."""
        for value in values:
            if not _is_utc(value.start) or (
                value.end is not None and not _is_utc(value.end)
            ):
                raise ValueError(f"Freebusy time must be in UTC format: {value}")
            if value.end is not None and value.end <= value.start:
                raise ValueError(
                    f"Freebusy period end must be later than start: {value}"
                )
            if value.duration is not None and value.duration <= datetime.timedelta(0):
                raise ValueError(f"Freebusy period duration must be positive: {value}")

        return values

    @field_validator("attendees", mode="after")
    @classmethod
    def _validate_attendees(cls, values: list[CalAddress]) -> list[CalAddress]:
        """Reject forbidden group-scheduling parameters on VFREEBUSY ATTENDEE."""
        if get_parse_context().compat.allow_nonstandard_attendees:
            return values
        return validate_no_group_scheduling_params(values, "VFREEBUSY")
