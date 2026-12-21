"""Alarm information for calendar components."""

import datetime
from typing import Any, Self

from pydantic import Field, field_serializer, model_validator

from .component import ComponentModel
from .parsing.component import ParsedComponent
from .parsing.property import ParsedPropertyParameter
from .types import Attachment, CalAddress, CaseInsensitiveEnum, ExtraProperty
from .types.data_types import serialize_field


__all__ = ["Alarm", "Action"]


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
        """Encode alarm component, adding VALUE=DATE-TIME for absolute triggers."""
        component = super().__encode_component__(name, model_data)
        for prop in component.properties:
            if (
                prop.name == "trigger"
                and not prop.value.lstrip("+-").startswith("P")
                and not any(p.name == "VALUE" for p in prop.params or ())
            ):
                # RFC 5545 §3.8.6.3: TRIGGER defaults to DURATION, so absolute
                # DATE-TIME triggers must specify VALUE=DATE-TIME.
                prop.params = [
                    ParsedPropertyParameter(name="VALUE", values=["DATE-TIME"]),
                    *(prop.params or ()),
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

    serialize_fields = field_serializer("*")(serialize_field)  # type: ignore[pydantic-field]
