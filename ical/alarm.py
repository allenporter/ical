"""Alarm information for calendar components."""

from collections.abc import Sequence
import dataclasses
import datetime
import logging
import re
from typing import Annotated, Any, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from .component import ComponentModel
from .location import Location
from .parse_context import get_parse_context
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .types import (
    Attachment,
    CalAddress,
    CaseInsensitiveEnum,
    ExtensibleEnum,
    ExtraComponent,
    ExtraProperty,
    Link,
    RelatedTo,
    RelationshipType,
)
from .types.cal_address import validate_no_group_scheduling_params
from .types.data_types import DATA_TYPE, PropertySpec
from .types.duration import add_duration
from .types.styled_description import StyledDescriptionList
from .types.uri import StrictUri
from .util import normalize_datetime, resolve_dst_gap, to_utc, uid_factory


__all__ = [
    "Alarm",
    "AlarmTrigger",
    "Action",
    "Proximity",
    "Related",
    "dismiss_alarm",
    "snooze_alarm",
]

_LOGGER = logging.getLogger(__name__)

_RELATED = "RELATED"
_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")


class Action(CaseInsensitiveEnum):
    """Type of actioninvoked when alarm is triggered."""

    AUDIO = "AUDIO"
    """An alarm that causes sound to be played to alert the user.

    The attachment is a sound resource, or a fallback is used.
    """

    DISPLAY = "DISPLAY"
    """An alarm that displays the description text to the user."""

    EMAIL = "EMAIL"
    """An email is composed and delivered to the attendees.

    The description is the body of the message, summary is the subject,
    and attachments are email attachments.
    """


class Related(CaseInsensitiveEnum):
    """Whether a relative trigger is measured from the start or the end."""

    START = "START"
    """The trigger offset is relative to DTSTART. This is the default."""

    END = "END"
    """The trigger offset is relative to DTEND."""


@DATA_TYPE.register("PROXIMITY")
class Proximity(ExtensibleEnum):
    """Location-based trigger action for a proximity alarm (RFC 9074 Section 8.1)."""

    ARRIVE = "ARRIVE"
    """Trigger when arriving in the vicinity of one or more locations."""

    DEPART = "DEPART"
    """Trigger when departing from the vicinity of one or more locations."""

    CONNECT = "CONNECT"
    """Trigger when connecting to a paired automobile via Bluetooth."""

    DISCONNECT = "DISCONNECT"
    """Trigger when disconnecting from a paired automobile via Bluetooth."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow iana-token/x-name extension values while rejecting invalid tokens."""
        if not isinstance(value, str) or not _IANA_TOKEN_RE.match(value):
            return None
        return super()._missing_(value)

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Self:
        """Parse a PROXIMITY property value."""
        return cls(prop.value)


class Alarm(ComponentModel):
    """An alarm component for a calendar.

    The action (e.g. AUDIO, DISPLAY, EMAIL) determine which properties
    are also specified.
    """

    action: str
    """Action to be taken when the alarm is triggered."""

    trigger: datetime.timedelta | datetime.datetime
    """May be either a relative time or absolute time."""

    uid: str | None = None
    """Optional globally unique identifier for the alarm (RFC 9074 Section 4)."""

    related_to: list[RelatedTo] = Field(alias="related-to", default_factory=list)
    """Relationships to other alarms by UID (RFC 9074 Section 5)."""

    acknowledged: datetime.datetime | None = None
    """UTC date and time when the alarm was last sent or acknowledged (RFC 9074 Section 6)."""

    proximity: Proximity | None = None
    """Location-based trigger action for the alarm (RFC 9074 Section 8.1)."""

    locations: list[Location] = Field(alias="vlocation", default_factory=list)
    """Structured locations associated with a proximity alarm (RFC 9074 Section 8)."""

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the alarm (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the alarm (RFC 9253 Section 8.2)."""

    trigger_related: Related = Related.START
    """Whether a relative `trigger` is measured from the start or the end.

    Read from the `RELATED` parameter on `TRIGGER`, and written back out as
    that parameter rather than as a property of its own. Absolute triggers
    ignore it.
    """

    duration: datetime.timedelta | None = None
    """A duration in time for the alarm.

    If duration is specified then repeat must also be specified.
    """

    repeat: int | None = None
    """The number of times an alarm should be repeated.

    If repeat is specified then duration must also be specified.
    """

    #
    # Properties for DISPLAY and EMAIL actions
    #

    description: str | None = None
    """A description of the notification or email body."""

    styled_description: StyledDescriptionList = Field(
        alias="styled-description", default_factory=list
    )
    """Rich-text descriptions for the alarm (RFC 9073 Section 6.5)."""

    #
    # Properties for EMAIL actions
    #

    summary: str | None = None
    """A summary for the email action."""

    attendees: list[CalAddress] = Field(alias="attendee", default_factory=list)
    """Email recipients for the alarm."""

    attach: list[Attachment] = Field(default_factory=list)
    """Associate a document object with the alarm."""

    extras: list[ExtraProperty] = Field(default_factory=list)

    extra_components: list[ExtraComponent] = Field(default_factory=list)
    """Unrecognized nested subcomponents preserved verbatim for round-tripping."""

    @field_validator("acknowledged", mode="after")
    @classmethod
    def _validate_acknowledged_utc(
        cls, value: datetime.datetime | None
    ) -> datetime.datetime | None:
        """Require ACKNOWLEDGED to be a UTC DATE-TIME per RFC 9074 §6.1."""
        if value is not None and value.tzinfo != datetime.UTC:
            raise ValueError("ACKNOWLEDGED must be a UTC date-time")
        return value

    @field_validator("attendees", mode="after")
    @classmethod
    def _validate_attendees(cls, values: list[CalAddress]) -> list[CalAddress]:
        """Reject forbidden group-scheduling parameters on VALARM ATTENDEE."""
        if get_parse_context().compat.allow_nonstandard_attendees:
            return values
        return validate_no_group_scheduling_params(values, "VALARM")

    @field_validator("trigger", mode="after")
    @classmethod
    def _normalize_absolute_trigger_utc(
        cls, value: datetime.timedelta | datetime.datetime
    ) -> datetime.timedelta | datetime.datetime:
        """Normalize absolute DATE-TIME triggers to UTC per RFC 5545 §3.8.6.3."""
        if isinstance(value, datetime.datetime):
            return to_utc(normalize_datetime(value))
        return value

    @model_validator(mode="after")
    def _validate_audio_fields(self) -> Self:
        """Validate action-specific properties for AUDIO alarms (RFC 9074 §3)."""
        action = self.action
        if action.upper() != Action.AUDIO:
            return self
        if len(self.attach) > 1:
            raise ValueError(f"At most one attach is allowed for action {action}")
        if self.description is not None:
            raise ValueError(f"Description is not allowed for action {action}")
        if self.summary is not None:
            raise ValueError(f"Summary is not allowed for action {action}")
        if self.attendees:
            raise ValueError(f"Attendee is not allowed for action {action}")
        return self

    @model_validator(mode="after")
    def parse_display_required_fields(self) -> Self:
        """Validate action-specific properties for DISPLAY alarms (RFC 9074 §3)."""
        action = self.action
        if action.upper() != Action.DISPLAY:
            return self
        if self.description is None:
            if get_parse_context().compat.allow_missing_alarm_description:
                # RFC 5545 §3.6.6 requires DESCRIPTION on DISPLAY alarms, but
                # some real-world feeds (e.g., municipal waste calendars) omit
                # it. Default to an empty string so re-serialized ICS is valid.
                _LOGGER.debug(
                    "VALARM with action %s is missing DESCRIPTION; "
                    "defaulting to empty string per compat mode",
                    action,
                )
                self._set_field_unvalidated("description", "")
            else:
                raise ValueError(f"Description value is required for action {action}")
        if self.summary is not None:
            raise ValueError(f"Summary is not allowed for action {action}")
        if self.attendees:
            raise ValueError(f"Attendee is not allowed for action {action}")
        if self.attach:
            raise ValueError(f"Attach is not allowed for action {action}")
        return self

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode alarm component, adding VALUE=DATE-TIME and RELATED on TRIGGER."""
        component = super().__encode_component__(name)
        component.properties = [
            prop for prop in component.properties if prop.name != "trigger_related"
        ]
        for prop in component.properties:
            if prop.name != "trigger":
                continue
            if isinstance(self.trigger, datetime.datetime):
                # RFC 5545 §3.8.6.3: TRIGGER defaults to DURATION, so absolute
                # DATE-TIME triggers must specify VALUE=DATE-TIME.
                prop.params = [
                    ParsedPropertyParameter(name="VALUE", values=["DATE-TIME"]),
                    *(prop.params or ()),
                ]
            elif self.trigger_related != Related.START:
                prop.params = [
                    *(prop.params or ()),
                    ParsedPropertyParameter(
                        name=_RELATED, values=[self.trigger_related.value]
                    ),
                ]
        return component

    @model_validator(mode="after")
    def parse_email_required_fields(self) -> Self:
        """Validate required fields for email actions."""
        action = self.action
        if action.upper() != Action.EMAIL:
            return self
        if self.description is None:
            raise ValueError(f"Description value is required for action {action}")
        if self.summary is None:
            raise ValueError(f"Summary value is required for action {action}")
        if not self.attendees:
            raise ValueError(f"Attendee value is required for action {action}")
        return self

    @model_validator(mode="after")
    def parse_repeat_duration(self) -> Self:
        """Assert the relationship between repeat and duration."""
        if (self.duration is None) != (self.repeat is None):
            raise ValueError(
                "Duration and Repeat must both be specified or both omitted"
            )
        return self

    @model_validator(mode="after")
    def _validate_proximity_locations(self) -> Self:
        """Enforce RFC 9074 §8/§8.1 pairing between PROXIMITY and VLOCATION."""
        if self.locations and self.proximity is None:
            raise ValueError(
                "Nested VLOCATION components are only allowed when PROXIMITY is present"
            )
        if (
            self.proximity in (Proximity.ARRIVE, Proximity.DEPART)
            and not self.locations
        ):
            raise ValueError(
                f"PROXIMITY:{self.proximity.value} requires at least one VLOCATION component"
            )
        return self

    @model_validator(mode="before")
    @classmethod
    def _parse_trigger_related(cls, values: Any) -> Any:
        """Lift the RELATED parameter off TRIGGER into its own field."""
        if not isinstance(values, dict):
            return values
        # Only ics parsing puts ParsedProperty here; a directly constructed
        # Alarm passes the resolved value and has nothing to lift.
        trigger = values.get("trigger")
        if not isinstance(trigger, list):
            return values
        for prop in trigger:
            if not isinstance(prop, ParsedProperty):
                continue
            if not (related := prop.get_parameter_value(_RELATED)):
                continue
            if related.upper() not in Related.__members__:
                # Before this parameter was read at all, an unrecognised value
                # was simply ignored. Rejecting the calendar over it would be
                # stricter than the parser used to be.
                _LOGGER.debug("Ignoring unknown TRIGGER RELATED value %s", related)
                continue
            return {**values, "trigger_related": related.upper()}
        return values

    def trigger_times(
        self,
        dtstart: datetime.datetime | datetime.date | None,
        dtend: datetime.datetime | datetime.date | None = None,
        tzinfo: datetime.tzinfo | None = None,
    ) -> list[datetime.datetime]:
        """Resolve this alarm's trigger into absolute datetimes.

        A list is returned because `REPEAT` and `DURATION` together produce
        more than one time. It is sorted chronologically.

        `dtstart` and `dtend` accept dates as well as datetimes. Floating
        datetimes and all-day dates anchor in `tzinfo` when provided, or the
        host's local timezone otherwise.

        Raises:
            ValueError: if the trigger is relative to start or end and that
                anchor was not given.
        """
        if isinstance(self.trigger, datetime.datetime):
            # rfc5545 requires an absolute trigger to be UTC, but this library
            # is deliberately lenient about what it will read. A naive value
            # here would be uncomparable against the aware times every other
            # branch produces, so callers sorting a mixed list would hit a
            # TypeError. Aware values pass through untouched.
            first = normalize_datetime(self.trigger, tzinfo)
        else:
            if self.trigger_related == Related.END:
                if dtend is None:
                    raise ValueError(
                        "Alarm trigger is relative to the end, but no end was given"
                    )
                anchor = dtend
            else:
                if dtstart is None:
                    raise ValueError(
                        "Alarm trigger is relative to the start, but no start was given"
                    )
                anchor = dtstart
            anchor_dt = resolve_dst_gap(normalize_datetime(anchor, tzinfo))
            first = add_duration(anchor_dt, self.trigger)

        times = [first]
        if self.repeat and self.duration:
            times.extend(
                add_duration(first, self.duration * (i + 1)) for i in range(self.repeat)
            )
        # A negative DURATION is malformed but readable, and would otherwise
        # contradict the ordering promised above. Sort by UTC instant so
        # PEP 495 fall-back fold=0/fold=1 times order chronologically.
        times.sort(key=to_utc)
        return times


@dataclasses.dataclass
class AlarmTrigger:
    """A resolved alarm trigger with its absolute time and source alarm."""

    time: datetime.datetime
    """The absolute time the alarm fires."""

    alarm: Alarm
    """The alarm the time was resolved from."""


def _snooze_source_uid(alarm: Alarm) -> str | None:
    """Return the original alarm UID referenced by RELTYPE=SNOOZE, if any."""
    for rel in alarm.related_to:
        if rel.reltype == RelationshipType.SNOOZE:
            return rel.uid
    return None


def _find_alarm_index(alarms: Sequence[Alarm], target: Alarm) -> int:
    """Locate `target` in `alarms` by identity first, then equality."""
    for idx, candidate in enumerate(alarms):
        if candidate is target:
            return idx
    for idx, candidate in enumerate(alarms):
        if candidate == target:
            return idx
    raise ValueError("Alarm not found in alarms")


def _require_utc(dt: datetime.datetime, name: str) -> None:
    """Reject naive or non-UTC datetimes for RFC 9074 UTC timestamps."""
    if dt.tzinfo != datetime.UTC:
        raise ValueError(f"{name} must be a UTC datetime")


def _build_snooze_alarm(
    source: Alarm, *, source_uid: str, trigger: datetime.datetime
) -> Alarm:
    """Build a fresh sibling snooze VALARM referencing `source_uid`."""
    return Alarm(
        uid=uid_factory(),
        action=source.action,
        trigger=trigger,
        description=source.description,
        summary=source.summary,
        attendees=list(source.attendees),
        attach=list(source.attach),
        related_to=[RelatedTo(uid=source_uid, reltype=RelationshipType.SNOOZE)],
    )


def snooze_alarm(
    alarms: Sequence[Alarm],
    alarm: Alarm,
    *,
    trigger: datetime.datetime,
    acknowledged_at: datetime.datetime,
) -> list[Alarm]:
    """Return an updated alarm list after snoozing `alarm` per RFC 9074 Section 7.

    Acknowledges the original alarm (assigning a `uid` if absent), removes the
    triggered snooze alarm when re-snoozing, and appends a new sibling snooze
    alarm linked via `RELATED-TO;RELTYPE=SNOOZE` with an absolute UTC `trigger`.
    """
    _require_utc(trigger, "trigger")
    _require_utc(acknowledged_at, "acknowledged_at")
    idx = _find_alarm_index(alarms, alarm)

    if (source_uid := _snooze_source_uid(alarm)) is not None:
        orig_idx = next(
            (
                i
                for i, candidate in enumerate(alarms)
                if i != idx and candidate.uid == source_uid
            ),
            None,
        )
        if orig_idx is None:
            raise ValueError(
                f"Original alarm with UID {source_uid!r} not found in alarms"
            )
        updated = [
            candidate.model_copy(update={"acknowledged": acknowledged_at})
            if i == orig_idx
            else candidate
            for i, candidate in enumerate(alarms)
            if i != idx
        ]
        updated.append(
            _build_snooze_alarm(
                alarms[orig_idx], source_uid=source_uid, trigger=trigger
            )
        )
        return updated

    orig_uid = alarm.uid or uid_factory()
    updated = [
        candidate.model_copy(update={"uid": orig_uid, "acknowledged": acknowledged_at})
        if i == idx
        else candidate
        for i, candidate in enumerate(alarms)
    ]
    updated.append(_build_snooze_alarm(alarm, source_uid=orig_uid, trigger=trigger))
    return updated


def dismiss_alarm(
    alarms: Sequence[Alarm],
    alarm: Alarm,
    *,
    acknowledged_at: datetime.datetime,
    remove_snooze: bool = False,
) -> list[Alarm]:
    """Return an updated alarm list after dismissing `alarm` per RFC 9074 Section 7.

    Sets `acknowledged` on `alarm`. When `alarm` is a snooze alarm, also updates
    `acknowledged` on the original related alarm and either acknowledges or
    removes the snooze alarm according to `remove_snooze`.
    """
    _require_utc(acknowledged_at, "acknowledged_at")
    idx = _find_alarm_index(alarms, alarm)
    source_uid = _snooze_source_uid(alarm)

    result: list[Alarm] = []
    for i, candidate in enumerate(alarms):
        if i == idx:
            if source_uid is not None and remove_snooze:
                continue
            result.append(
                candidate.model_copy(update={"acknowledged": acknowledged_at})
            )
        elif source_uid is not None and candidate.uid == source_uid:
            result.append(
                candidate.model_copy(update={"acknowledged": acknowledged_at})
            )
        else:
            result.append(candidate)
    return result
