"""The Calendar component."""

from __future__ import annotations

import datetime
import logging
from typing import Any, Self

from pydantic import (
    Field,
    ModelWrapValidatorHandler,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .component import ComponentModel, validate_component_list
from .event import Event
from .exceptions import CalendarParseError
from .freebusy import FreeBusy
from .journal import Journal
from .parse_context import get_parse_context, with_timezones
from .types import ExtraComponent, ExtraProperty, Uri, Image
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .parsing.component import ParsedComponent
from .timeline import Timeline, calendar_timeline
from .timezone import Timezone, TimezoneModel, build_tzinfos
from .todo import Todo
from .util import local_timezone, prodid_factory
from .recurrence import normalize_recurrence_ids
from .tzif import timezoneinfo


_LOGGER = logging.getLogger(__name__)

_VERSION = "2.0"

__all__ = ["Calendar"]

_COMPONENT_FIELD_MODELS: dict[str, tuple[type[ComponentModel], str]] = {
    "events": (Event, "VEVENT"),
    "todos": (Todo, "VTODO"),
    "journal": (Journal, "VJOURNAL"),
    "freebusy": (FreeBusy, "VFREEBUSY"),
}
_COMPONENT_KEYS = ("vtimezone", "vevent", "vtodo", "vjournal", "vfreebusy")


class Calendar(ComponentModel):
    """A sequence of calendar properties and calendar components.

    Example usage::

        from datetime import date
        from ical.calendar import Calendar
        from ical.event import Event

        calendar = Calendar()
        calendar.events.append(
            Event(summary="Meeting", start=date(2024, 1, 15), end=date(2024, 1, 16))
        )
        for event in calendar.timeline:
            print(event.summary)
    """

    calscale: str | None = None
    method: str | None = None
    prodid: str = Field(default_factory=lambda: prodid_factory())
    version: str = Field(default_factory=lambda: _VERSION)
    x_wr_timezone: str | None = Field(alias="x-wr-timezone", default=None)
    """Specifies the default timezone for the calendar."""

    # RFC 7986 Section 4 calendar properties
    name: list[str] = Field(default_factory=list)
    """Specifies the user-friendly name of the calendar. Can be specified multiple times in different languages."""

    description: list[str] = Field(default_factory=list)
    """Specifies the description of the calendar. Can be specified multiple times in different languages."""

    uid: str | None = None
    """A globally unique identifier for the calendar component."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Specifies the date and time that the calendar metadata was last updated."""

    url: Uri | None = None
    """Specifies a URL where the calendar can be retrieved or viewed."""

    categories: list[str] = Field(default_factory=list)
    """Specifies category keywords/labels associated with the calendar."""

    refresh_interval: datetime.timedelta | None = Field(
        alias="refresh-interval", default=None
    )
    """Specifies a suggested minimum time interval for a client to wait before pulling updates from the calendar source (e.g. PT1H)."""

    source: Uri | None = None
    """Specifies a URL pointing to the original source of the calendar, used for automatically pulling updates."""

    color: str | None = None
    """Specifies a default color to be associated with the calendar and all of its components.

    The value MUST be a case-insensitive color name defined in CSS3-Color (e.g., "blue" or "turquoise")
    or a CSS3 RGB/RGBA color value in hex or functional notation (e.g., "#0000FF").
    """

    image: list[Image] = Field(default_factory=list)
    """Specifies one or more images (e.g. logo or badge) to represent the calendar. Can be links or inline binary data."""

    #
    # Calendar components
    #

    events: list[Event] = Field(alias="vevent", default_factory=list)
    """Events associated with this calendar."""

    todos: list[Todo] = Field(alias="vtodo", default_factory=list)
    """Todos associated with this calendar."""

    journal: list[Journal] = Field(alias="vjournal", default_factory=list)
    """Journals associated with this calendar."""

    freebusy: list[FreeBusy] = Field(alias="vfreebusy", default_factory=list)
    """Free/busy objects associated with this calendar."""

    timezones: list[Timezone] = Field(alias="vtimezone", default_factory=list)
    """Timezones associated with this calendar."""

    # Unknown or unsupported properties and sub-components
    extras: list[ExtraProperty] = Field(default_factory=list)
    extra_components: list[ExtraComponent] = Field(default_factory=list)
    """Unrecognized sub-components preserved verbatim for inspection and round-tripping."""

    @property
    def timeline(self) -> Timeline:
        """Return a timeline view of events on the calendar.

        All day events are returned as if the attendee is viewing from the
        local system timezone. Use :meth:`timeline_tz` to specify a different
        timezone.

        Each access builds a new timeline from the calendar's events. Reuse the
        returned timeline when running multiple queries against an unchanged
        calendar.
        """
        return self.timeline_tz()

    def timeline_tz(self, tzinfo: datetime.tzinfo | None = None) -> Timeline:
        """Return a timeline view of events on the calendar.

        All events are returned as if the attendee is viewing from the
        specified timezone. For example, this affects the order that All Day
        events are returned.

        Each call builds a new timeline from the calendar's events. Reuse the
        returned timeline when running multiple queries against an unchanged
        calendar.
        """
        return calendar_timeline(self.events, tzinfo=tzinfo or local_timezone())

    @field_validator("events", "todos", "journal", "freebusy", mode="before")
    @classmethod
    def _isolate_child_components(cls, value: Any, info: ValidationInfo) -> Any:
        """Validate child components individually when partial parsing is enabled."""
        if (
            not get_parse_context().skip_invalid_components
            or not isinstance(value, list)
            or not value
            or not isinstance(value[0], dict)
            or info.field_name is None
        ):
            return value
        model_cls, component_type = _COMPONENT_FIELD_MODELS[info.field_name]
        return validate_component_list(model_cls, value, component_type)

    @model_validator(mode="after")
    def _normalize_recurrence_ids(self) -> Calendar:
        """Repair Exchange exception identifiers only in compatibility mode."""
        if get_parse_context().compat.exchange_midnight_recurrence_id:
            normalize_recurrence_ids(self.events)
        return self

    @model_validator(mode="after")
    def _validate_publish_has_no_attendees(self) -> Self:
        """Reject ATTENDEE properties when METHOD is PUBLISH per RFC 5545 §3.8.4.1."""
        if (
            get_parse_context().compat.allow_nonstandard_attendees
            or self.method is None
            or self.method.strip().upper() != "PUBLISH"
        ):
            return self
        # RFC 5546 §3.1.3 permits ATTENDEE inside ACTION:EMAIL VALARM even when
        # METHOD is PUBLISH, so only check top-level calendar components.
        has_attendee = (
            any(c.attendees for c in self.events)
            or any(c.attendees for c in self.todos)
            or any(c.attendees for c in self.journal)
            or any(c.attendees for c in self.freebusy)
        )
        if has_attendee:
            raise ValueError("ATTENDEE must not be specified when METHOD is PUBLISH")
        return self

    @model_validator(mode="before")
    @classmethod
    def _validate_localized_text_languages(cls, values: Any) -> Any:
        """Reject duplicate LANGUAGE values across multiple NAME/DESCRIPTION properties."""
        if not isinstance(values, dict):
            return values
        for prop_name in ("name", "description"):
            raw_props = values.get(prop_name)
            if not (
                isinstance(raw_props, list)
                and len(raw_props) > 1
                and isinstance(raw_props[0], ParsedProperty)
            ):
                continue
            langs = [
                lang.casefold()
                if (lang := prop.get_parameter_value("LANGUAGE")) is not None
                else None
                for prop in raw_props
            ]
            if len(langs) != len(set(langs)):
                raise ValueError(
                    f"Multiple {prop_name.upper()} properties must have distinct LANGUAGE values"
                )
        return values

    @model_validator(mode="wrap")
    @classmethod
    def _propagate_timezones(
        cls, values: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        """Resolve VTIMEZONE and X-WR-TIMEZONE once and expose them via ParseContext.

        Parses VTIMEZONE components once into Timezone objects so Pydantic does
        not re-parse them, then wraps child component validation in
        with_timezones so date-time decoders resolve TZID parameters without
        mutating the parsed property tree.
        """
        if not isinstance(values, dict):
            return handler(values)
        skip_invalid = get_parse_context().skip_invalid_components
        if skip_invalid:
            for key in _COMPONENT_KEYS:
                raw_val = values.get(key)
                if isinstance(raw_val, list) and any(
                    isinstance(item, ParsedProperty) for item in raw_val
                ):
                    raise CalendarParseError(
                        f"The calendar is not valid: {key.upper()} must be a component block"
                    )
        # Only run when raw parsed VTIMEZONE dicts or X-WR-TIMEZONE properties are present.
        # (Pydantic invokes the wrap validator again inside ComponentModel.__init__, where
        # these have already been converted to Timezone / str.)
        vtimezone_val = values.get("vtimezone")
        has_raw_vtimezone = isinstance(vtimezone_val, list) and any(
            isinstance(tz, dict) for tz in vtimezone_val
        )
        x_wr_timezone = cls._extract_x_wr_timezone(values)
        if not has_raw_vtimezone and x_wr_timezone is None:
            return handler(values)

        # Parse VTIMEZONE components once before validating child components
        if skip_invalid and has_raw_vtimezone:
            raw_timezones = validate_component_list(
                Timezone, vtimezone_val, "VTIMEZONE"
            )
        else:
            raw_timezones = list(TimezoneModel.model_validate(values).timezones)

        tzinfos, default_tzinfo, timezones = cls._resolve_calendar_timezones(
            values, raw_timezones
        )

        updated_values = dict(values)
        if timezones or (skip_invalid and has_raw_vtimezone):
            updated_values["vtimezone"] = timezones
        if x_wr_timezone is not None:
            updated_values["x-wr-timezone"] = x_wr_timezone

        if not tzinfos and default_tzinfo is None:
            result = handler(updated_values)
        else:
            _LOGGER.debug(
                "Validating calendar with %d VTIMEZONE tzinfos in ParseContext",
                len(tzinfos),
            )
            with with_timezones(tzinfos=tzinfos, default_tzinfo=default_tzinfo):
                result = handler(updated_values)
        if x_wr_timezone is not None and get_parse_context().retain_raw_properties:
            # _propagate_timezones replaces x-wr-timezone with a plain str before
            # ComponentModel's wrap validator runs, so record its raw property here.
            result._record_raw_property("x-wr-timezone", values["x-wr-timezone"])
        return result

    @classmethod
    def _extract_x_wr_timezone(cls, values: dict[str, Any]) -> str | None:
        """Return the X-WR-TIMEZONE string when exactly one raw ParsedProperty exists."""
        x_wr_props = values.get("x-wr-timezone")
        if (
            isinstance(x_wr_props, list)
            and len(x_wr_props) == 1
            and isinstance(x_wr_props[0], ParsedProperty)
        ):
            return x_wr_props[0].value
        return None

    @classmethod
    def _resolve_calendar_timezones(
        cls,
        values: dict[str, Any],
        timezones: list[Timezone],
    ) -> tuple[dict[str, datetime.tzinfo], datetime.tzinfo | None, list[Timezone]]:
        """Build tzinfo lookups and resolve X-WR-TIMEZONE without mutating inputs."""
        tzinfos = build_tzinfos(timezones)
        updated_timezones = list(timezones)
        x_wr_timezone = cls._extract_x_wr_timezone(values)
        if x_wr_timezone is None:
            return tzinfos, None, updated_timezones

        if x_wr_timezone in tzinfos:
            default_tzinfo: datetime.tzinfo | None = tzinfos[x_wr_timezone]
        else:
            default_tzinfo = timezoneinfo.resolve_tzinfo(
                x_wr_timezone,
                allow_invalid=True,
                extended=bool(get_parse_context().compat.extended_timezones),
            )

        if not default_tzinfo:
            _LOGGER.warning("Could not resolve X-WR-TIMEZONE: %s", x_wr_timezone)
            return tzinfos, None, updated_timezones

        has_vtimezone = any(t.tz_id == x_wr_timezone for t in updated_timezones)
        if not has_vtimezone:
            try:
                updated_timezones.append(Timezone.from_tzif(x_wr_timezone))
                tzinfos[x_wr_timezone] = default_tzinfo
            except (timezoneinfo.TimezoneInfoError, ValueError) as err:
                _LOGGER.warning(
                    "Could not generate VTIMEZONE component for X-WR-TIMEZONE %s: %s",
                    x_wr_timezone,
                    err,
                )

        return tzinfos, default_tzinfo, updated_timezones

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode this calendar, emitting the required VALUE=DURATION on REFRESH-INTERVAL."""
        component = super().__encode_component__(name)
        if self.refresh_interval is not None:
            for prop in component.properties:
                if prop.name == "refresh-interval":
                    # RFC 7986 §5.7: REFRESH-INTERVAL has no default value type.
                    prop.params = [
                        ParsedPropertyParameter(name="VALUE", values=["DURATION"]),
                        *(prop.params or ()),
                    ]
                    break
        return component
