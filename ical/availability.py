"""Calendar availability components (RFC 7953).

Unlike events (which mark individual occupied appointments), an `Availability`
component (`VAVAILABILITY`) describes when a user is generally available or
unavailable for scheduling—for example, regular working hours, office hours, or
a vacation block.

An `Availability` covers an optional time range (or all time when `dtstart`
and `dtend`/`duration` are omitted). Within that range, time is treated as
busy by default according to `busytype` (`BUSY-UNAVAILABLE` unless set
otherwise). Nested `Available` (`AVAILABLE`) subcomponents carve out the
free time slots within that range, and can repeat using standard recurrence
rules (such as Monday-Friday, 9am-5pm).

Multiple `Availability` components can exist on a calendar with different
`priority` values so a higher-priority schedule (such as a holiday or travel
week) overrides a lower-priority baseline schedule.
"""

from __future__ import annotations

import datetime
from typing import Self

from pydantic import Field, field_validator, model_validator

from .component import (
    ComponentModel,
    add_rdate_period_value_param,
    validate_uid_non_empty,
    validate_uid_present,
    validate_until_dtstart,
)
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty
from .types import (
    CalAddress,
    Classification,
    ExtensibleEnum,
    ExtraProperty,
    Period,
    Priority,
    Recur,
    RecurrenceId,
    Uri,
)
from .types.data_types import DATA_TYPE
from .types.extra import is_valid_rfc_name
from .util import dtstamp_factory, uid_factory

__all__ = ["Availability", "Available", "BusyType"]


@DATA_TYPE.register("BUSYTYPE")
class BusyType(ExtensibleEnum):
    """Default busy time type for a VAVAILABILITY component (RFC 7953 §3.2)."""

    BUSY = "BUSY"
    """Time is busy due to scheduled activity."""

    BUSY_UNAVAILABLE = "BUSY-UNAVAILABLE"
    """Time is unavailable for scheduling (default)."""

    BUSY_TENTATIVE = "BUSY-TENTATIVE"
    """Time is tentatively busy."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow iana-token/x-name values while rejecting FREE and invalid tokens."""
        if (
            not isinstance(value, str)
            or not is_valid_rfc_name(value)
            or value.upper() == "FREE"
        ):
            return None
        return super()._missing_(value)

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Self:
        """Parse a BUSYTYPE property value."""
        return cls(prop.value)


def _validate_aware_datetime(
    value: datetime.datetime | None, field_name: str
) -> datetime.datetime | None:
    """Require UTC or TZID-qualified DATE-TIME per RFC 7953 §3.1 (no floating time)."""
    if value is not None and value.tzinfo is None:
        raise ValueError(
            f"{field_name} must be a UTC or TZID-qualified DATE-TIME (floating time is not allowed)"
        )
    return value


def _validate_non_negative_duration(
    value: datetime.timedelta | None,
) -> datetime.timedelta | None:
    """Reject negative DURATION values on VAVAILABILITY/AVAILABLE."""
    if value is not None and value < datetime.timedelta(0):
        raise ValueError("DURATION must be non-negative")
    return value


class Available(ComponentModel):
    """An AVAILABLE subcomponent marking free time inside a VAVAILABILITY (RFC 7953 §3.1)."""

    dtstamp: datetime.datetime = Field(default_factory=lambda: dtstamp_factory())
    """Date and time when the AVAILABLE subcomponent was created or last revised."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """Persistent globally unique identifier for this AVAILABLE subcomponent."""

    dtstart: datetime.datetime
    """Start of the available time window (UTC or TZID-qualified DATE-TIME)."""

    dtend: datetime.datetime | None = None
    """End of the available time window (mutually exclusive with duration)."""

    duration: datetime.timedelta | None = None
    """Duration of the available time window (mutually exclusive with dtend)."""

    created: datetime.datetime | None = None
    """Date and time when the available subcomponent was created."""

    description: str | None = None
    """Description of this available time window."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Date and time when the available subcomponent was last modified."""

    location: str | None = None
    """Location associated with this available time window."""

    recurrence_id: RecurrenceId | None = Field(alias="recurrence-id", default=None)
    """Specific recurrence instance overridden by this AVAILABLE subcomponent."""

    rrule: Recur | None = None
    """Recurrence rule for repeating available time windows."""

    summary: str | None = None
    """Short summary of this available time window."""

    categories: list[str] = Field(default_factory=list)
    """Categories associated with this available time window."""

    comment: list[str] = Field(default_factory=list)
    """Comments associated with this available time window."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contacts associated with this available time window."""

    exdate: list[datetime.datetime] = Field(default_factory=list)
    """Exception date-times excluded from the recurrence set."""

    rdate: list[datetime.datetime | Period] = Field(default_factory=list)
    """Additional recurrence date-times or periods."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional x-prop or iana-prop properties."""

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode component properties, adding VALUE=PERIOD for Period RDATEs."""
        return add_rdate_period_value_param(
            super().__encode_component__(name), self.rdate
        )

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )
    _validate_until_dtstart = model_validator(mode="after")(validate_until_dtstart)

    @field_validator("dtstart", "dtend", mode="after")
    @classmethod
    def _validate_datetimes(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        return _validate_aware_datetime(value, "AVAILABLE DATE-TIME")

    @field_validator("recurrence_id", mode="after")
    @classmethod
    def _validate_recurrence_id(cls, value: RecurrenceId | None) -> RecurrenceId | None:
        if value is not None:
            dt_val = RecurrenceId.to_value(value)
            if not isinstance(dt_val, datetime.datetime) or dt_val.tzinfo is None:
                raise ValueError(
                    "AVAILABLE RECURRENCE-ID must be a UTC or TZID-qualified DATE-TIME"
                )
        return value

    @field_validator("exdate", mode="after")
    @classmethod
    def _validate_exdate(
        cls, values: list[datetime.datetime]
    ) -> list[datetime.datetime]:
        for value in values:
            _validate_aware_datetime(value, "AVAILABLE EXDATE")
        return values

    @field_validator("rdate", mode="after")
    @classmethod
    def _validate_rdate(
        cls, values: list[datetime.datetime | Period]
    ) -> list[datetime.datetime | Period]:
        for value in values:
            if isinstance(value, Period):
                _validate_aware_datetime(value.start, "AVAILABLE RDATE")
                _validate_aware_datetime(value.end, "AVAILABLE RDATE")
            else:
                _validate_aware_datetime(value, "AVAILABLE RDATE")
        return values

    @field_validator("duration", mode="after")
    @classmethod
    def _validate_duration(
        cls, value: datetime.timedelta | None
    ) -> datetime.timedelta | None:
        return _validate_non_negative_duration(value)

    @model_validator(mode="after")
    def _validate_time_range(self) -> Self:
        """Enforce mutually exclusive DTEND/DURATION and DTEND >= DTSTART."""
        if self.dtend is not None and self.duration is not None:
            raise ValueError("AVAILABLE must not specify both DTEND and DURATION")
        if self.dtend is not None and self.dtend < self.dtstart:
            raise ValueError("AVAILABLE DTEND must be equal to or after DTSTART")
        return self


class Availability(ComponentModel):
    """A VAVAILABILITY component describing user availability (RFC 7953 §3.1)."""

    dtstamp: datetime.datetime = Field(default_factory=lambda: dtstamp_factory())
    """Date and time when the VAVAILABILITY component was created or last revised."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """Persistent globally unique identifier for this VAVAILABILITY component."""

    busytype: BusyType = BusyType.BUSY_UNAVAILABLE
    """Default busy time type outside AVAILABLE windows (default BUSY-UNAVAILABLE)."""

    classification: Classification | None = Field(alias="class", default=None)
    """Access classification for the availability component."""

    created: datetime.datetime | None = None
    """Date and time when the availability component was created."""

    description: str | None = None
    """Description of the availability component."""

    dtstart: datetime.datetime | None = None
    """Optional start of the availability range (unbounded if omitted)."""

    dtend: datetime.datetime | None = None
    """Optional end of the availability range (mutually exclusive with duration)."""

    duration: datetime.timedelta | None = None
    """Optional duration of the availability range (requires dtstart, excludes dtend)."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Date and time when the availability component was last modified."""

    location: str | None = None
    """Location associated with the availability component."""

    organizer: CalAddress | None = None
    """Calendar user associated with the published availability."""

    priority: Priority | None = None
    """Priority (0/omitted lowest, 9..1 ascending) used when combining components."""

    sequence: int | None = None
    """Revision sequence number of the availability component."""

    summary: str | None = None
    """Short summary of the availability component."""

    url: Uri | None = None
    """URL associated with the availability component."""

    categories: list[str] = Field(default_factory=list)
    """Categories associated with the availability component."""

    comment: list[str] = Field(default_factory=list)
    """Comments associated with the availability component."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contacts associated with the availability component."""

    available: list[Available] = Field(default_factory=list)
    """Nested AVAILABLE subcomponents marking free periods within this range."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    """Additional x-prop or iana-prop properties."""

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )

    @field_validator("dtstart", "dtend", mode="after")
    @classmethod
    def _validate_datetimes(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        return _validate_aware_datetime(value, "VAVAILABILITY DATE-TIME")

    @field_validator("duration", mode="after")
    @classmethod
    def _validate_duration(
        cls, value: datetime.timedelta | None
    ) -> datetime.timedelta | None:
        return _validate_non_negative_duration(value)

    @model_validator(mode="after")
    def _validate_time_range(self) -> Self:
        """Enforce RFC 7953 §3.1 DTSTART/DTEND/DURATION rules on VAVAILABILITY."""
        if self.dtend is not None and self.duration is not None:
            raise ValueError("VAVAILABILITY must not specify both DTEND and DURATION")
        if self.duration is not None and self.dtstart is None:
            raise ValueError("VAVAILABILITY DURATION requires DTSTART")
        if (
            self.dtstart is not None
            and self.dtend is not None
            and self.dtend < self.dtstart
        ):
            raise ValueError("VAVAILABILITY DTEND must be equal to or after DTSTART")
        return self
