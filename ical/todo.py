"""A grouping of component properties that describe a to-do.

A todo component can represent an item of work assigned to an individual
such as "turn in a travel expense today".

A todo component without a start date or due date (or duration) specifies
a to-do that will be associated with each successive calendar date until it
is completed.
"""

from __future__ import annotations

from collections.abc import Iterable
import datetime
from typing import Annotated, Any, Self
import logging

from pydantic import Field, StringConstraints, field_validator, model_validator
from pydantic.fields import FieldInfo

from ical.parse_context import get_parse_context
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty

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
from .exceptions import ParameterValueError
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
from .types.data_types import PropertySpec
from .types.duration import add_duration
from .types.styled_description import StyledDescriptionList
from .types.uri import StrictUri
from .util import (
    disambiguate_fall_back_end,
    dtstamp_factory,
    elapsed_duration,
    normalize_datetime,
    resolve_dst_gap,
    to_utc,
    uid_factory,
    local_timezone,
)


_LOGGER = logging.getLogger(__name__)

__all__ = ["Todo", "TodoStatus"]


class TodoStatus(CaseInsensitiveEnum):
    """Status or confirmation of the to-do."""

    NEEDS_ACTION = "NEEDS-ACTION"
    COMPLETED = "COMPLETED"
    IN_PROCESS = "IN-PROCESS"
    CANCELLED = "CANCELLED"


class Todo(ComponentModel):
    """A calendar todo component."""

    dtstamp: DateOrDateTime = Field(default_factory=lambda: dtstamp_factory())
    """Specifies the date and time the item was created."""

    uid: str = Field(default_factory=lambda: uid_factory())
    """A globally unique identifier for the item."""

    attendees: list[CalAddress] = Field(alias="attendee", default_factory=list)
    """Specifies participants in a group-scheduled calendar."""

    categories: list[str] = Field(default_factory=list)
    """Defines the categories for an item.

    Specifies a category or subtype. Can be useful for searching for a particular
    type of item.
    """

    classification: Classification | None = Field(alias="class", default=None)
    """An access classification for a calendar to-do item.

    This provides a method of capturing the scope of access of a calendar, in
    conjunction with an access control system.
    """

    comment: list[str] = Field(default_factory=list)
    """Specifies a comment to the calendar user."""

    completed: datetime.datetime | None = None

    contacts: list[str] = Field(alias="contact", default_factory=list)
    """Contact information associated with the item."""

    created: datetime.datetime | None = None

    description: str | None = None
    """A more complete description of the item than provided by the summary."""

    styled_description: StyledDescriptionList = Field(
        alias="styled-description", default_factory=list
    )
    """Rich-text descriptions for the to-do (RFC 9073 Section 6.5)."""

    structured_data: list[StructuredData] = Field(
        alias="structured-data", default_factory=list
    )
    """Machine-readable structured data for the to-do (RFC 9073 Section 6.6)."""

    # Has alias of 'start'
    dtstart: DateOrDateTime | None = None
    """The start time or start day of the item."""

    due: DateOrDateTime | None = None

    duration: datetime.timedelta | None = None
    """The duration of the item as an alternative to an explicit end date/time."""

    geo: Geo | None = None
    """Specifies a latitude and longitude global position for the activity."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)

    color: str | None = None
    """Specifies a color associated with the todo.

    The value MUST be a case-insensitive color name defined in CSS3-Color (e.g., "blue" or "turquoise")
    or a CSS3 RGB/RGBA color value in hex or functional notation (e.g., "#0000FF").
    """

    image: list[Image] = Field(default_factory=list)
    """Specifies one or more images associated with the todo."""

    conference: Annotated[list[Conference], PropertySpec(explicit_value_type="URI")] = (
        Field(default_factory=list)
    )
    """Specifies one or more conferences associated with the todo."""

    location: str | None = None
    """Defines the intended venue for the activity defined by this item."""

    organizer: CalAddress | None = None
    """The organizer of a group-scheduled calendar entity."""

    percent: int | None = Field(alias="percent-complete", default=None, ge=0, le=100)
    """How much of the todo item is done, in percent (0-100)."""

    priority: Priority | None = None
    """Defines the relative priority of the todo item."""

    recurrence_id: RecurrenceId | None = Field(default=None, alias="recurrence-id")
    """Defines a specific instance of a recurring item.

    The full range of items specified by a recurrence set is referenced
    by referring to just the uid. The `recurrence_id` allows reference of an individual
    instance within the recurrence set.
    """

    related_to: list[RelatedTo] = Field(alias="related-to", default_factory=list)
    """Used to represent a relationship or reference between components."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the todo (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the todo (RFC 9253 Section 8.2)."""

    request_status: list[RequestStatus] = Field(
        alias="request-status",
        default_factory=list,
    )

    rrule: Recur | None = None
    """A recurrence rule specification.

    Defines a rule for specifying a repeated todo. The recurrence set is the complete
    set of recurrence instances for a calendar component (based on rrule, rdate, exdate).
    The recurrence set is generated by gathering the rrule and rdate properties then
    excluding any times specified by exdate. The recurrence is generated with the dtstart
    property defining the first instance of the recurrence set.

    Typically a dtstart should be specified with a date local time and timezone to make
    sure all instances have the same start time regardless of time zone changing.
    """

    rdate: RDateList = Field(default_factory=list)
    """Defines the list of date/time values for recurring todos.

    Can appear along with the rrule property to define a set of repeating occurrences of the
    todo. The recurrence set is the complete set of recurrence instances for a calendar component
    (based on rrule, rdate, exdate). The recurrence set is generated by gathering the rrule
    and rdate properties then excluding any times specified by exdate.
    """

    exdate: ExDateList = Field(default_factory=list)
    """Defines the list of exceptions for recurring todos.

    The exception dates are used in computing the recurrence set. The recurrence set is
    the complete set of recurrence instances for a calendar component (based on rrule, rdate,
    exdate). The recurrence set is generated by gathering the rrule and rdate properties
    then excluding any times specified by exdate.
    """

    sequence: int | None = None
    """The revision sequence number in the calendar component.

    When a todo is created, its sequence number is 0. It is monotonically incremented
    by the organizer's calendar user agent every time a significant revision is made to
    the todo.
    """

    status: TodoStatus | None = None
    """Defines the overall status or confirmation of the todo.

    In a group-scheduled calendar, used by the organizer to provide a confirmation
    of the todo to attendees.
    """

    summary: str | None = None
    """Defines a short summary or subject for the todo."""

    url: Uri | None = None
    """Defines a url associated with the item.

    May convey a location where a more dynamic rendition of the item can be found.
    """

    attach: list[Attachment] = Field(default_factory=list)
    """Associate a document object with the todo."""

    alarms: list[Alarm] = Field(alias="valarm", default_factory=list)

    @field_validator("alarms", mode="before")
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
    """Structured locations associated with the todo (RFC 9073 §7.2)."""

    structured_resources: list[Resource] = Field(
        alias="vresource", default_factory=list
    )
    """Structured `VRESOURCE` subcomponents associated with the todo (RFC 9073 §7.3)."""

    participants: list[Participant] = Field(alias="participant", default_factory=list)
    """Structured `PARTICIPANT` subcomponents associated with the todo (RFC 9073 §7.1)."""

    extras: list[ExtraProperty] = Field(default_factory=list)

    def __init__(self, **data: Any) -> None:
        """Initialize Todo."""
        if "start" in data:
            data["dtstart"] = data.pop("start")
        super().__init__(**data)

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode todo component with VALUE=PERIOD on Period RDATE entries."""
        return add_rdate_period_value_param(
            super().__encode_component__(name), self.rdate
        )

    @property
    def start(self) -> datetime.datetime | datetime.date | None:
        """Return the start time for the todo."""
        return self.dtstart

    @property
    def start_datetime(self) -> datetime.datetime | None:
        """Return the todos start as a datetime."""
        if not self.dtstart:
            return None
        return normalize_datetime(self.dtstart).astimezone(tz=datetime.UTC)

    @property
    def end(self) -> datetime.datetime | datetime.date | None:
        """Return due if it's defined, or dtstart + duration if they're defined.

        RFC5545 doesn't define end time for other cases but this method implements the
        same rules as the one on VEVENT:
        if dtstart is a date, the next day is returned, otherwise the dtstart is returned.
        """

        if self.due:
            return self.due
        if self.duration is not None and self.dtstart is not None:
            return add_duration(self.dtstart, self.duration)
        if type(self.dtstart) is datetime.date:
            return self.dtstart + datetime.timedelta(days=1)

        # whenever dtstart is not None, end is not None
        return self.dtstart

    @property
    def computed_duration(self) -> datetime.timedelta:
        """Return the todo duration. If duration is set, return it;
        if dtstart is set, take due (set or calculated) and return the difference. Otherwise return 1 day.

        If dtstart is a datetime and neither due nor duration is set, due is assumed to be equal to dtstart
        and the result is zero."""
        if self.duration is not None:
            return self.duration
        if self.dtstart is not None and (end := self.end) is not None:
            return elapsed_duration(self.dtstart, end)
        return datetime.timedelta(days=1)

    def _end_in(
        self, tzinfo: datetime.tzinfo
    ) -> datetime.datetime | datetime.date | None:
        """Resolve the effective end/due time in `tzinfo` for duration-based todos."""
        if self.due is None and self.duration is not None and self.dtstart is not None:
            return add_duration(self.dtstart, self.duration, tzinfo)
        return self.end

    def is_due(self, tzinfo: datetime.tzinfo | None = None) -> bool:
        """Return true if the todo is due."""
        if tzinfo is None:
            tzinfo = local_timezone()
        now = datetime.datetime.now(tz=tzinfo)
        due = self._end_in(tzinfo)
        return due is not None and normalize_datetime(due, tzinfo) < now

    def alarm_trigger_times(
        self, tzinfo: datetime.tzinfo | None = None
    ) -> list[AlarmTrigger]:
        """Resolve every alarm on this todo into absolute times.

        Sorted by time. Alarms using `REPEAT` and `DURATION` contribute one
        entry per repetition, each pointing back at the same alarm.

        Floating datetimes and all-day dates anchor in `tzinfo` when provided,
        or the host's local timezone otherwise.

        Raises:
            ValueError: if an alarm trigger is relative to start or end and
                this todo has no corresponding start or due/computed end.
        """
        tz = tzinfo if tzinfo is not None else local_timezone()
        triggers: list[AlarmTrigger] = []
        end = self._end_in(tz)
        for alarm in self.alarms:
            times = alarm.trigger_times(self.dtstart, end, tzinfo=tz)
            triggers.extend(AlarmTrigger(time=time, alarm=alarm) for time in times)
        triggers.sort(key=lambda trigger: to_utc(trigger.time))
        return triggers

    @property
    def timespan(self) -> Timespan:
        """Return a timespan representing the item start and due date."""
        return self.timespan_of(local_timezone())

    def timespan_of(self, tzinfo: datetime.tzinfo) -> Timespan:
        """Return a timespan representing the item start and due date or start and duration if it's set."""
        dtstart = self.dtstart
        dtend = self._end_in(tzinfo)
        if dtstart is None:
            if dtend is None:
                # A component without the DTSTART or DUE specifies a to-do that
                # will be associated with each successive calendar date, until
                # it is completed.
                dtstart = datetime.datetime.now(tzinfo).date()
                dtend = dtstart + datetime.timedelta(days=1)
            else:
                # Component with a DUE date but no DTSTART will be sorted next
                # to the due date.
                dtstart = dtend
        elif dtend is None:
            # Component with a DTSTART but no DUE date will be sorted next to the start date
            dtend = dtstart
        return Timespan.of(dtstart, dtend, tzinfo)

    @property
    def recurring(self) -> bool:
        """Return true if this Todo is recurring.

        A recurring todo is typically evaluated specially on the list. The
        data model has a single todo, but the timeline evaluates the recurrence
        to expand and copy the todo to multiple places on the timeline
        using `as_rrule`.
        """
        return bool(self.rrule or self.rdate)

    def as_rrule(self) -> Iterable[datetime.datetime | datetime.date] | None:
        """Return an iterable containing the occurrences of a recurring todo.

        A recurring todo is typically evaluated specially on the todo list. The
        data model has a single todo item, but the timeline evaluates the recurrence
        to expand and copy the todo to multiple places on the timeline.

        This is only valid for todos where `recurring` is True.
        """
        return as_rrule(self.rrule, self.rdate, self.exdate, self.dtstart)

    _validate_uid_present = model_validator(mode="before")(validate_uid_present)
    _validate_uid_non_empty = field_validator("uid", mode="after")(
        validate_uid_non_empty
    )
    _validate_duration_unit = model_validator(mode="after")(validate_duration_unit)

    @model_validator(mode="after")
    def _validate_one_due_or_duration(self) -> Self:
        """Validate that only one of duration or end date may be set."""
        if self.due is not None and self.duration is not None:
            raise ValueError("Only one of due or duration may be set.")
        return self

    @model_validator(mode="after")
    def _validate_duration_requires_start(self) -> Self:
        """Validate that a duration requires the dtstart."""
        if self.duration is not None and not self.dtstart:
            raise ValueError("Duration requires that dtstart is specified")
        return self

    @model_validator(mode="after")
    def _validate_date_types(self) -> Self:
        """Validate and repair due vs start values to ensure they are the same date or datetime type."""
        dtstart = self.dtstart
        due = self.due
        if not dtstart or not due:
            return self
        if isinstance(due, datetime.datetime):
            if not isinstance(dtstart, datetime.datetime):
                _LOGGER.debug(
                    "Repairing unexpected dtstart value '%s' as date with due value '%s' as datetime",
                    dtstart,
                    due,
                )
                self._set_field_unvalidated(
                    "dtstart",
                    datetime.datetime.combine(
                        dtstart, datetime.time.min, tzinfo=due.tzinfo
                    ),
                )
        elif isinstance(due, datetime.date) and isinstance(dtstart, datetime.datetime):
            _LOGGER.debug(
                "Repairing unexpected dtstart value '%s' as datetime with due value '%s' as date",
                dtstart,
                due,
            )
            self._set_field_unvalidated("dtstart", dtstart.date())
            _LOGGER.debug("values=%s", self)
        return self

    @model_validator(mode="after")
    def _validate_datetime_timezone(self) -> Self:
        """Validate that start and due values have the same timezone information."""
        if (
            not (dtstart := self.dtstart)
            or not (due := self.due)
            or not isinstance(dtstart, datetime.datetime)
            or not isinstance(due, datetime.datetime)
        ):
            return self
        if dtstart.tzinfo is None and due.tzinfo is not None:
            raise ValueError(f"Expected due datetime value in localtime but was {due}")
        if dtstart.tzinfo is not None and due.tzinfo is None:
            raise ValueError(f"Expected due datetime with timezone but was {due}")
        return self

    @model_validator(mode="after")
    def _validate_due_later(self) -> Self:
        """Validate that the due property is later than dtstart."""
        if not (due := self.due) or not (dtstart := self.dtstart):
            return self
        if (fixed_due := disambiguate_fall_back_end(dtstart, due)) is not due:
            due = fixed_due
            self._set_field_unvalidated("due", due)
        # Compare elapsed UTC duration rather than wall-clock `due < dtstart`,
        # which ignores PEP 495 fold when both datetimes share the same tzinfo.
        if elapsed_duration(dtstart, due) < datetime.timedelta(0):
            _LOGGER.debug(
                "Due date %s is earlier than start date %s, adjusting start date",
                due,
                dtstart,
            )
            self._set_field_unvalidated(
                "dtstart", resolve_dst_gap(due - datetime.timedelta(days=1))
            )
        return self

    _validate_until_dtstart = model_validator(mode="after")(validate_until_dtstart)
    _validate_recurrence_dates = model_validator(mode="after")(
        validate_recurrence_dates
    )

    @classmethod
    def _parse_property(
        cls, field_type: FieldInfo, name: str, props: list[ParsedProperty]
    ) -> Any:
        """Parse an individual field value from a ParsedProperty."""
        try:
            return super()._parse_property(field_type, name, props)
        except ParameterValueError as err:
            if name == "dtstart":
                _LOGGER.debug(
                    "Applying todo dtstart repair for invalid timezone; Removing dtstart",
                )
                return None
            raise err
