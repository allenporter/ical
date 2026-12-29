"""A grouping of component properties that describe a journal entry."""

from __future__ import annotations

import datetime
import logging
from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import Field, StringConstraints, field_validator, model_validator


from .component import (
    ComponentModel,
    DateOrDateTime,
    ExDateList,
    RDateList,
    add_rdate_period_value_param,
    validate_uid_non_empty,
    validate_uid_present,
    validate_until_dtstart,
    validate_recurrence_dates,
)
from .location import Location
from .parsing.component import ParsedComponent
from .participant import Participant
from .resource import Resource
from .types import (
    Attachment,
    CalAddress,
    CaseInsensitiveEnum,
    Classification,
    ExtraProperty,
    Image,
    Link,
    Recur,
    RecurrenceId,
    RequestStatus,
    StructuredData,
    Uri,
    RelatedTo,
)
from .types.data_types import PropertySpec
from .types.duration import add_duration
from .types.styled_description import StyledDescriptionList
from .types.uri import StrictUri
from .util import (
    dtstamp_factory,
    normalize_datetime,
    uid_factory,
    local_timezone,
)
from .recurrence import as_rrule
from .timespan import Timespan


_LOGGER = logging.getLogger(__name__)

__all__ = ["Journal", "JournalStatus"]

_ONE_HOUR = datetime.timedelta(hours=1)
_ONE_DAY = datetime.timedelta(days=1)


class JournalStatus(CaseInsensitiveEnum):
    """Status or confirmation of the journal entry."""

    DRAFT = "DRAFT"
    FINAL = "FINAL"
    CANCELLED = "CANCELLED"


class Journal(ComponentModel):
    """A single journal entry on a calendar.

    A journal entry consists of one or more text notes associated with a
    specific calendar date.

    Can either be for a specific day, or with a start time and duration/end time.

    The dtstamp and uid functions have factory methods invoked with a lambda to facilitate
    mocking in unit tests.
    """

    dtstamp: DateOrDateTime = Field(default_factory=lambda: dtstamp_factory())
    uid: str = Field(default_factory=lambda: uid_factory())
    attendees: list[CalAddress] = Field(alias="attendee", default_factory=list)
    categories: list[str] = Field(default_factory=list)
    classification: Classification | None = Field(alias="class", default=None)
    comment: list[str] = Field(default_factory=list)
    contacts: list[str] = Field(alias="contact", default_factory=list)
    created: datetime.datetime | None = None
    description: list[str] = Field(default_factory=list)
    styled_description: StyledDescriptionList = Field(
        alias="styled-description", default_factory=list
    )
    """Rich-text descriptions replacing or supplementing `description` (RFC 9073 Section 6.5)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the journal entry (RFC 9073 Section 6.6)."""
    # Has an alias of 'start'
    dtstart: DateOrDateTime | None = Field(default=None)
    exdate: ExDateList = Field(default_factory=list)
    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)

    color: str | None = None
    """Specifies a color associated with the journal entry.

    The value MUST be a case-insensitive color name defined in CSS3-Color (e.g., "blue" or "turquoise")
    or a CSS3 RGB/RGBA color value in hex or functional notation (e.g., "#0000FF").
    """

    image: list[Image] = Field(default_factory=list)
    """Specifies one or more images associated with the journal entry."""
    organizer: CalAddress | None = None
    recurrence_id: RecurrenceId | None = Field(default=None, alias="recurrence-id")

    related_to: list[RelatedTo] = Field(alias="related-to", default_factory=list)
    """Used to represent a relationship or reference between events."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the journal entry (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the journal entry (RFC 9253 Section 8.2)."""

    related: list[str] = Field(default_factory=list)
    rrule: Recur | None = None
    rdate: RDateList = Field(default_factory=list)
    request_status: list[RequestStatus] = Field(
        alias="request-status",
        default_factory=list,
    )
    sequence: int | None = None
    status: JournalStatus | None = None
    summary: str | None = None
    url: Uri | None = None

    attach: list[Attachment] = Field(default_factory=list)
    """Associate a document object with the journal."""

    # Unknown or unsupported properties
    extras: list[ExtraProperty] = Field(default_factory=list)

    locations: list[Location] = Field(alias="vlocation", default_factory=list)
    """Structured locations associated with the journal entry (RFC 9073 §7.2)."""

    structured_resources: list[Resource] = Field(
        alias="vresource", default_factory=list
    )
    """Structured `VRESOURCE` subcomponents associated with the journal entry (RFC 9073 §7.3)."""

    participants: list[Participant] = Field(alias="participant", default_factory=list)
    """Structured `PARTICIPANT` subcomponents associated with the journal entry (RFC 9073 §7.1)."""

    def __init__(self, **data: Any) -> None:
        """Initialize Journal."""
        if "start" in data:
            data["dtstart"] = data.pop("start")
        super().__init__(**data)

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode journal component with VALUE=PERIOD on Period RDATE entries."""
        return add_rdate_period_value_param(
            super().__encode_component__(name), self.rdate
        )

    @property
    def start(self) -> datetime.datetime | datetime.date:
        """Return the start time for the journal."""
        if self.dtstart is None:
            raise AttributeError("Journal.start accessed when dtstart is not set")
        return self.dtstart

    @property
    def start_datetime(self) -> datetime.datetime:
        """Return the journal's start as a datetime."""
        return normalize_datetime(self.start).astimezone(tz=datetime.UTC)

    @property
    def computed_duration(self) -> datetime.timedelta:
        """Return the journal duration."""
        if isinstance(self.dtstart, datetime.datetime):
            return _ONE_HOUR
        return _ONE_DAY

    @property
    def timespan(self) -> Timespan:
        """Return a timespan representing the journal entry."""
        return self.timespan_of(local_timezone())

    def timespan_of(self, tzinfo: datetime.tzinfo) -> Timespan:
        """Return a timespan representing the journal entry."""
        dtstart = (
            self.dtstart
            if self.dtstart is not None
            else datetime.datetime.now(tz=tzinfo)
        )
        return Timespan.of(
            dtstart, add_duration(dtstart, self.computed_duration, tzinfo), tzinfo
        )

    @property
    def recurring(self) -> bool:
        """Return true if this Journal is recurring.

        A recurring journal is typically evaluated specially on the timeline. The
        data model has a single journal, but the timeline evaluates the recurrence
        to expand and copy the journal to multiple places on the timeline
        using `as_rrule`.
        """
        return bool(self.rrule or self.rdate)

    def as_rrule(self) -> Iterable[datetime.datetime | datetime.date] | None:
        """Return an iterable containing the occurrences of a recurring journal.

        A recurring journal is typically evaluated specially on the timeline. The
        data model has a single journal entry, but the timeline evaluates the recurrence
        to expand and copy the entry to multiple places on the timeline.

        This is only valid for journals where `recurring` is True.
        """
        return as_rrule(self.rrule, self.rdate, self.exdate, self.dtstart)

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )
    _validate_until_dtstart = model_validator(mode="after")(validate_until_dtstart)
    _validate_recurrence_dates = model_validator(mode="after")(
        validate_recurrence_dates
    )
