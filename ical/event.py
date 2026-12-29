"""A grouping of component properties that describe a calendar event.

An event can be an activity (e.g. a meeting from 8am to 9am tomorrow)
grouping of properties such as a summary or a description. An event will
take up time on a calendar as an opaque time interval, but can alternatively
have transparency set to transparent to prevent blocking of time as busy.

An event start and end time may either be a date and time or just a day
alone. Events may also span more than one day. Alternatively, an event
can have a start and a duration.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Iterable
from typing import Annotated, Any, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from ical.parse_context import get_parse_context
from ical.parsing.component import ParsedComponent

from .alarm import Alarm, AlarmTrigger
from .component import (
    ComponentModel,
    DateOrDateTime,
    ExDateList,
    RDateList,
    add_rdate_period_value_param,
    validate_component_list,
    validate_duration_unit,
    validate_uid_non_empty,
    validate_uid_present,
    validate_until_dtstart,
    validate_recurrence_dates,
)
from .location import Location
from .participant import Participant
from .recurrence import as_rrule
from .resource import Resource
from .timespan import Timespan
from .types import (
    Attachment,
    CalAddress,
    CaseInsensitiveEnum,
    Classification,
    Conference,
    ExtraProperty,
    Geo,
    Image,
    Link,
    Priority,
    Recur,
    RecurrenceId,
    RequestStatus,
    StructuredData,
    Uri,
    RelatedTo,
)
from . import util
from .types.data_types import PropertySpec
from .types.duration import add_duration
from .types.styled_description import StyledDescriptionList
from .types.uri import StrictUri
from .util import (
    disambiguate_fall_back_end,
    dtstamp_factory,
    elapsed_duration,
    normalize_datetime,
    to_utc,
    uid_factory,
)

_LOGGER = logging.getLogger(__name__)

__all__ = ["AlarmTrigger", "Event", "EventStatus"]


class EventStatus(CaseInsensitiveEnum):
    """Status or confirmation of the event set by the organizer."""

    CONFIRMED = "CONFIRMED"
    """Indicates event is definite."""

    TENTATIVE = "TENTATIVE"
    """Indicates event is tentative."""

    CANCELLED = "CANCELLED"
    """Indicates event was cancelled."""


class Event(ComponentModel):
    """A single event on a calendar.

    Can either be for a specific day, or with a start time and duration/end time.

    The dtstamp and uid functions have factory methods invoked with a lambda to facilitate
    mocking in unit tests.


    Example:
    ```python
    import datetime
    from ical.event import Event

    event = Event(
        dtstart=datetime.datetime(2022, 8, 31, 7, 00, 00),
        dtend=datetime.datetime(2022, 8, 31, 7, 30, 00),
        summary="Morning exercise",
    )
    print("The event duration is: ", event.computed_duration)
    ```

    An Event is a pydantic model, so all properties of a pydantic model apply here to such as
    the constructor arguments, properties to return the model as a dictionary or json, as well
    as other parsing methods.
    """

    dtstamp: DateOrDateTime = Field(default_factory=lambda: dtstamp_factory())
    """Specifies the date and time the event was created."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """A globally unique identifier for the event."""

    # Has an alias of 'start'
    dtstart: DateOrDateTime | None = Field(default=None)
    """The start time or start day of the event."""

    # Has an alias of 'end'
    dtend: DateOrDateTime | None = None
    """The end time or end day of the event.

    This may be specified as an explicit date. Alternatively, a duration
    can be used instead.
    """

    duration: datetime.timedelta | None = None
    """The duration of the event as an alternative to an explicit end date/time."""

    summary: str | None = None
    """Defines a short summary or subject for the event."""

    attendees: list[CalAddress] = Field(alias="attendee", default_factory=list)
    """Specifies participants in a group-scheduled calendar."""

    categories: list[str] = Field(default_factory=list)
    """Defines the categories for an event.

    Specifies a category or subtype. Can be useful for searching for a particular
    type of event.
    """

    classification: Classification | None = Field(alias="class", default=None)
    """An access classification for a calendar event.

    This provides a method of capturing the scope of access of a calendar, in
    conjunction with an access control system.
    """

    comment: list[str] = Field(default_factory=list)
    """Specifies a comment to the calendar user."""

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contact information associated with the event."""

    created: datetime.datetime | None = None
    """The date and time the event information was created."""

    description: str | None = None
    """A more complete description of the event than provided by the summary."""

    styled_description: StyledDescriptionList = Field(
        alias="styled-description", default_factory=list
    )
    """Rich-text descriptions for the event (RFC 9073 Section 6.5)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the event (RFC 9073 Section 6.6)."""

    geo: Geo | None = None
    """Specifies a latitude and longitude global position for the event activity."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)

    color: str | None = None
    """Specifies a color associated with the event.

    The value MUST be a case-insensitive color name defined in CSS3-Color (e.g., "blue" or "turquoise")
    or a CSS3 RGB/RGBA color value in hex or functional notation (e.g., "#0000FF").
    """

    image: list[Image] = Field(default_factory=list)
    """Specifies one or more images associated with the event."""

    conference: Annotated[list[Conference], PropertySpec(explicit_value_type="URI")] = (
        Field(default_factory=list)
    )
    """Specifies one or more conferences associated with the event."""

    location: str | None = None
    """Defines the intended venue for the activity defined by this event."""

    organizer: CalAddress | None = None
    """The organizer of a group-scheduled calendar entity."""

    priority: Priority | None = None
    """Defines the relative priority of the calendar event."""

    recurrence_id: RecurrenceId | None = Field(alias="recurrence-id", default=None)
    """Defines a specific instance of a recurring event.

    The full range of calendar events specified by a recurrence set is referenced
    by referring to just the uid. The `recurrence_id` allows reference of an individual
    instance within the recurrence set.
    """

    related_to: list[RelatedTo] = Field(alias="related-to", default_factory=list)
    """Used to represent a relationship or reference between events."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the event (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the event (RFC 9253 Section 8.2)."""

    related: list[str] = Field(default_factory=list)
    """Unused and will be deleted in a future release"""

    resources: list[str] = Field(default_factory=list)
    """Defines the equipment or resources anticipated for the calendar event."""

    rrule: Recur | None = None
    """A recurrence rule specification.

    Defines a rule for specifying a repeated event. The recurrence set is the complete
    set of recurrence instances for a calendar component (based on rrule, rdate, exdate).
    The recurrence set is generated by gathering the rrule and rdate properties then
    excluding any times specified by exdate. The recurrence is generated with the dtstart
    property defining the first instance of the recurrence set.

    Typically a dtstart should be specified with a date local time and timezone to make
    sure all instances have the same start time regardless of time zone changing.
    """

    rdate: RDateList = Field(default_factory=list)
    """Defines the list of date/time values for recurring events.

    Can appear along with the rrule property to define a set of repeating occurrences of the
    event. The recurrence set is the complete set of recurrence instances for a calendar component
    (based on rrule, rdate, exdate). The recurrence set is generated by gathering the rrule
    and rdate properties then excluding any times specified by exdate.
    """

    exdate: ExDateList = Field(default_factory=list)
    """Defines the list of exceptions for recurring events.

    The exception dates are used in computing the recurrence set. The recurrence set is
    the complete set of recurrence instances for a calendar component (based on rrule, rdate,
    exdate). The recurrence set is generated by gathering the rrule and rdate properties
    then excluding any times specified by exdate.
    """

    request_status: list[RequestStatus] = Field(
        alias="request-status",
        default_factory=list,
    )

    sequence: int | None = None
    """The revision sequence number in the calendar component.

    When an event is created, its sequence number is 0. It is monotonically incremented
    by the organizer's calendar user agent every time a significant revision is made to
    the calendar event.
    """

    status: EventStatus | None = None
    """Defines the overall status or confirmation of the event.

    In a group-scheduled calendar, used by the organizer to provide a confirmation
    of the event to attendees.
    """

    transparency: str | None = Field(alias="transp", default=None)
    """Defines whether or not an event is transparent to busy time searches."""

    url: Uri | None = None
    """Defines a url associated with the event.

    May convey a location where a more dynamic rendition of the calendar event
    information associated with the event can be found.
    """

    attach: list[Attachment] = Field(default_factory=list)
    """Associate a document object with the event."""

    # Unknown or unsupported properties
    extras: list[ExtraProperty] = Field(default_factory=list)

    alarm: list[Alarm] = Field(alias="valarm", default_factory=list)
    """A grouping of reminder alarms for the event."""

    @field_validator("alarm", mode="before")
    @classmethod
    def _isolate_alarms(cls, value: Any) -> Any:
        """Skip invalid VALARM subcomponents when partial parsing is enabled."""
        if (
            not get_parse_context().skip_invalid_components
            or not isinstance(value, list)
            or not value
            or not isinstance(value[0], dict)
        ):
            return value
        return validate_component_list(Alarm, value, "VALARM")

    locations: list[Location] = Field(alias="vlocation", default_factory=list)
    """Structured locations associated with the event (RFC 9073 §7.2)."""

    structured_resources: list[Resource] = Field(
        alias="vresource", default_factory=list
    )
    """Structured `VRESOURCE` subcomponents associated with the event (RFC 9073 §7.3).

    Distinct from the plain-text RFC 5545 `RESOURCES` property (`Event.resources`).
    """

    participants: list[Participant] = Field(alias="participant", default_factory=list)
    """Structured `PARTICIPANT` subcomponents associated with the event (RFC 9073 §7.1)."""

    def __init__(self, **data: Any) -> None:
        """Initialize a Calendar Event.

        This method accepts keyword args with field names on the Calendar such as `summary`,
        `start`, `end`, `description`, etc.
        """
        if "start" in data:
            data["dtstart"] = data.pop("start")
        if "end" in data:
            data["dtend"] = data.pop("end")
        super().__init__(**data)

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode event component with VALUE=PERIOD on Period RDATE entries."""
        return add_rdate_period_value_param(
            super().__encode_component__(name), self.rdate
        )

    @property
    def start(self) -> datetime.datetime | datetime.date:
        """Return the start time for the event."""
        if self.dtstart is None:
            raise AttributeError(
                "Event.start accessed before dtstart was set; "
                "ensure the event was fully validated before use."
            )
        return self.dtstart

    @property
    def end(self) -> datetime.datetime | datetime.date:
        """Return the end time for the event."""
        if self.duration is not None:
            return add_duration(self.start, self.duration)
        if self.dtend:
            return self.dtend

        if isinstance(self.start, datetime.datetime):
            return self.start
        return self.start + datetime.timedelta(days=1)

    @property
    def start_datetime(self) -> datetime.datetime:
        """Return the events start as a datetime in UTC"""
        return normalize_datetime(self.start).astimezone(datetime.UTC)

    @property
    def end_datetime(self) -> datetime.datetime:
        """Return the events end as a datetime in UTC."""
        return self.timespan.end_utc

    @property
    def computed_duration(self) -> datetime.timedelta:
        """Return the event duration."""
        if self.duration is not None:
            return self.duration
        return elapsed_duration(self.start, self.end)

    def alarm_trigger_times(
        self, tzinfo: datetime.tzinfo | None = None
    ) -> list[AlarmTrigger]:
        """Resolve every alarm on this event into absolute times.

        Sorted by time. Alarms using `REPEAT` and `DURATION` contribute one
        entry per repetition, each pointing back at the same alarm.

        Resolved against this event's own `start` and `end`, so a recurring
        event answers for that instance alone. Alarm times across a recurrence
        come from iterating `Calendar.timeline` and calling this on each
        occurrence, which carries its own adjusted start and end.

        Floating datetimes and all-day dates anchor in `tzinfo` when provided,
        or the host's local timezone otherwise.

        `Event.end` always resolves to a value, so a trigger relative to the
        end cannot fail here the way `Alarm.trigger_times` allows for.
        """
        tz = tzinfo if tzinfo is not None else util.local_timezone()
        triggers: list[AlarmTrigger] = []
        end = self.timespan_of(tz).end
        for alarm in self.alarm:
            times = alarm.trigger_times(self.start, end, tzinfo=tz)
            triggers.extend(AlarmTrigger(time=time, alarm=alarm) for time in times)
        triggers.sort(key=lambda trigger: to_utc(trigger.time))
        return triggers

    @property
    def timespan(self) -> Timespan:
        """Return a timespan representing the event start and end."""
        return self.timespan_of(util.local_timezone())

    def timespan_of(self, tzinfo: datetime.tzinfo) -> Timespan:
        """Return a timespan representing the event start and end."""
        end = (
            add_duration(self.start, self.duration, tzinfo)
            if self.duration is not None
            else self.end
        )
        return Timespan.of(self.start, end, tzinfo)

    def starts_within(self, other: Event) -> bool:
        """Return True if this event starts while the other event is active."""
        return self.timespan.starts_within(other.timespan)

    def ends_within(self, other: Event) -> bool:
        """Return True if this event ends while the other event is active."""
        return self.timespan.ends_within(other.timespan)

    def intersects(self, other: Event) -> bool:
        """Return True if this event overlaps with the other event."""
        return self.timespan.intersects(other.timespan)

    def includes(self, other: Event) -> bool:
        """Return True if the other event starts and ends within this event."""
        return self.timespan.includes(other.timespan)

    def is_included_in(self, other: Event) -> bool:
        """Return True if this event starts and ends within the other event."""
        return self.timespan.is_included_in(other.timespan)

    def __lt__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan < other.timespan

    def __gt__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan > other.timespan

    def __le__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan <= other.timespan

    def __ge__(self, other: Any) -> bool:
        if not isinstance(other, Event):
            return NotImplemented
        return self.timespan >= other.timespan

    @property
    def recurring(self) -> bool:
        """Return true if this event is recurring.

        A recurring event is typically evaluated specially on the timeline. The
        data model has a single event, but the timeline evaluates the recurrence
        to expand and copy the event to multiple places on the timeline
        using `as_rrule`.
        """
        return bool(self.rrule or self.rdate)

    def as_rrule(self) -> Iterable[datetime.datetime | datetime.date] | None:
        """Return an iterable containing the occurrences of a recurring event.

        A recurring event is typically evaluated specially on the timeline. The
        data model has a single event, but the timeline evaluates the recurrence
        to expand and copy the event to multiple places on the timeline.

        This is only valid for events where `recurring` is True.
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

    @model_validator(mode="after")
    def _validate_date_types(self) -> Self:
        """Validate that start and end values are the same date or datetime type."""
        dtstart = self.dtstart
        dtend = self.dtend

        if not dtstart or not dtend:
            return self
        if isinstance(dtstart, datetime.datetime):
            if not isinstance(dtend, datetime.datetime):
                if get_parse_context().compat.dtstart_dtend:
                    if dtend == dtstart.date():
                        self._set_field_unvalidated(
                            "dtend",
                            datetime.datetime.combine(
                                dtend + datetime.timedelta(days=1),
                                datetime.time.min,
                                tzinfo=dtstart.tzinfo,
                            ),
                        )
                    else:
                        self._set_field_unvalidated(
                            "dtend",
                            datetime.datetime.combine(
                                dtend,
                                datetime.time.min,
                                tzinfo=dtstart.tzinfo,
                            ),
                        )
                else:
                    _LOGGER.debug("Unexpected data types for values: %s", self)
                    raise ValueError(
                        f"Unexpected dtstart value '{dtstart}' was datetime but "
                        f"dtend value '{dtend}' was not datetime"
                    )
        elif isinstance(dtstart, datetime.date) and isinstance(
            dtend, datetime.datetime
        ):
            if get_parse_context().compat.dtstart_dtend:
                if dtend.time() == datetime.time.min:
                    self._set_field_unvalidated("dtend", dtend.date())
                else:
                    self._set_field_unvalidated(
                        "dtend", dtend.date() + datetime.timedelta(days=1)
                    )
            else:
                raise ValueError(
                    f"Unexpected dtstart value '{dtstart}' was date but "
                    f"dtend value '{dtend}' was datetime"
                )
        return self

    @model_validator(mode="after")
    def _validate_datetime_timezone(self) -> Self:
        """Validate that start and end values have the same timezone information."""
        if (
            not (dtstart := self.dtstart)
            or not (dtend := self.dtend)
            or not isinstance(dtstart, datetime.datetime)
            or not isinstance(dtend, datetime.datetime)
        ):
            return self
        if dtstart.tzinfo is None and dtend.tzinfo is not None:
            raise ValueError(
                f"Expected end datetime value in localtime but was {dtend}"
            )
        if dtstart.tzinfo is not None and dtend.tzinfo is None:
            raise ValueError(f"Expected end datetime with timezone but was {dtend}")
        if (fixed_end := disambiguate_fall_back_end(dtstart, dtend)) is not dtend:
            self._set_field_unvalidated("dtend", fixed_end)
        return self

    @model_validator(mode="after")
    def _validate_dtend_not_before_dtstart(self) -> Self:
        """Validate that dtend is not earlier than dtstart."""
        if not (dtstart := self.dtstart) or not (dtend := self.dtend):
            return self
        if elapsed_duration(dtstart, dtend) < datetime.timedelta(0):
            if get_parse_context().compat.inverted_dtend:
                # RFC 5545 3.8.2.2 requires DTEND > DTSTART, but a single broken
                # VEVENT in a remote feed should not fail the whole calendar in
                # compat mode. Drop dtend so the event falls back to RFC 5545
                # 3.6.1's no-DTEND default (1 day for DATE, instant for DATE-TIME).
                _LOGGER.warning(
                    "Event has dtend (%s) earlier than dtstart (%s); "
                    "dropping dtend per compat mode",
                    dtend,
                    dtstart,
                )
                self._set_field_unvalidated("dtend", None)
            else:
                raise ValueError(
                    f"End time {dtend} must not be earlier than start time {dtstart}"
                )
        return self

    @model_validator(mode="after")
    def _validate_one_end_or_duration(self) -> Self:
        """Validate that only one of duration or end date may be set."""
        if self.dtend is not None and self.duration is not None:
            if get_parse_context().compat.duration_dtend:
                # RFC 5545 3.6.1 forbids specifying both DTEND and DURATION,
                # but some real-world generators emit both anyway (often
                # redundantly). Prefer the more explicit DTEND value and
                # drop DURATION rather than failing to parse.
                _LOGGER.warning(
                    "Event has both DTEND (%s) and DURATION (%s) set; "
                    "dropping DURATION per compat mode",
                    self.dtend,
                    self.duration,
                )
                self._set_field_unvalidated("duration", None)
            else:
                raise ValueError("Only one of dtend or duration may be set.")
        return self

    @model_validator(mode="after")
    def _validate_same_day_dtend(self) -> Self:
        """Fix same-day DTEND for all-day events when compat mode is enabled."""
        if (
            get_parse_context().compat.same_day_dtend
            and isinstance(self.dtstart, datetime.date)
            and not isinstance(self.dtstart, datetime.datetime)
            and self.dtend
            and self.dtend == self.dtstart
        ):
            self._set_field_unvalidated(
                "dtend", self.dtstart + datetime.timedelta(days=1)
            )
        return self

    _validate_duration_unit = model_validator(mode="after")(validate_duration_unit)
