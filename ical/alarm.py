"""Alarm information for calendar components."""

import datetime
from typing import Any, Self

from pydantic import Field, model_validator

from .component import ComponentModel
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .types import Attachment, CalAddress, CaseInsensitiveEnum, ExtraProperty


__all__ = ["Alarm", "Action", "TriggerRelated"]


class TriggerRelated(CaseInsensitiveEnum):
    """Relationship of a relative alarm trigger to component start or end (RFC 5545 §3.8.6.3)."""

    START = "START"
    """Trigger duration is relative to the start of the associated component."""

    END = "END"
    """Trigger duration is relative to the end of the associated component."""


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


class Alarm(ComponentModel):
    """An alarm component for a calendar.

    The action (e.g. AUDIO, DISPLAY, EMAIL) determine which properties
    are also specified.
    """

    action: str
    """Action to be taken when the alarm is triggered."""

    trigger: datetime.timedelta | datetime.datetime
    """May be either a relative time or absolute time."""

    trigger_related: TriggerRelated | None = None
    """Whether a relative duration trigger is related to START or END (RFC 5545 §3.8.6.3)."""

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

    @model_validator(mode="before")
    @classmethod
    def _extract_trigger_related(cls, values: Any) -> Any:
        """Extract TRIGGER;RELATED parameter from ParsedProperty before field parsing."""
        if not isinstance(values, dict) or "trigger_related" in values:
            return values
        trigger_props = values.get("trigger")
        if (
            isinstance(trigger_props, list)
            and len(trigger_props) == 1
            and isinstance(trigger_props[0], ParsedProperty)
            and (related := trigger_props[0].get_parameter("RELATED"))
            and related.values
        ):
            return {**values, "trigger_related": related.values[0]}
        return values

    @model_validator(mode="after")
    def _validate_trigger_related(self) -> Self:
        """Validate that trigger_related is only set for relative duration triggers."""
        if self.trigger_related is not None and not isinstance(
            self.trigger, datetime.timedelta
        ):
            raise ValueError(
                "trigger_related is only valid for relative duration triggers"
            )
        return self

    @model_validator(mode="after")
    def parse_display_required_fields(self) -> Self:
        """Validate required fields for display actions."""
        action = self.action
        if action.upper() != Action.DISPLAY:
            return self
        if self.description is None:
            raise ValueError(f"Description value is required for action {action}")
        return self

    # TODO: Simplify once ComponentModel encodes directly from Python field values
    # instead of a 2-pass JSON round-trip (which erases datetime vs timedelta types
    # and prevents encoders from seeing the property name).
    @classmethod
    def __encode_component__(
        cls, name: str, model_data: dict[str, Any]
    ) -> ParsedComponent:
        """Encode alarm component, adding VALUE=DATE-TIME and RELATED on TRIGGER."""
        trigger_related = model_data.get("trigger_related")
        filtered_data = (
            {k: v for k, v in model_data.items() if k != "trigger_related"}
            if "trigger_related" in model_data
            else model_data
        )
        component = super().__encode_component__(name, filtered_data)
        for prop in component.properties:
            if prop.name != "trigger":
                continue
            if not prop.value.lstrip("+-").startswith("P") and not any(
                p.name == "VALUE" for p in prop.params or ()
            ):
                # RFC 5545 §3.8.6.3: TRIGGER defaults to DURATION, so absolute
                # DATE-TIME triggers must specify VALUE=DATE-TIME.
                prop.params = [
                    ParsedPropertyParameter(name="VALUE", values=["DATE-TIME"]),
                    *(prop.params or ()),
                ]
            if trigger_related is not None and not any(
                p.name == "RELATED" for p in prop.params or ()
            ):
                prop.params = [
                    *(prop.params or ()),
                    ParsedPropertyParameter(
                        name="RELATED", values=[str(trigger_related)]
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
        return self

    @model_validator(mode="after")
    def parse_repeat_duration(self) -> Self:
        """Assert the relationship between repeat and duration."""
        if (self.duration is None) != (self.repeat is None):
            raise ValueError(
                "Duration and Repeat must both be specified or both omitted"
            )
        return self
