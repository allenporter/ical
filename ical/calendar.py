"""The Calendar component."""

from __future__ import annotations

import datetime
import logging
from typing import Any, Self

from pydantic import Field, ModelWrapValidatorHandler, model_validator

from .component import ComponentModel
from .event import Event
from .freebusy import FreeBusy
from .journal import Journal
from .parse_context import get_parse_context, with_timezones
from .types import ExtraProperty, Uri, Image
from .parsing.property import ParsedProperty
from .timeline import Timeline, calendar_timeline
from .timezone import Timezone, TimezoneModel, IcsTimezoneInfo
from .todo import Todo
from .util import local_timezone, prodid_factory
from .recurrence import normalize_recurrence_ids
from .tzif import timezoneinfo


_LOGGER = logging.getLogger(__name__)

_VERSION = "2.0"

__all__ = ["Calendar"]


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

    # Unknown or unsupported properties
    extras: list[ExtraProperty] = Field(default_factory=list)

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

    @model_validator(mode="after")
    def _normalize_recurrence_ids(self) -> Calendar:
        """Repair Exchange exception identifiers only in compatibility mode."""
        if get_parse_context().compat.exchange_midnight_recurrence_id:
            normalize_recurrence_ids(self.events)
        return self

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
        # Only run when raw parsed VTIMEZONE dicts or X-WR-TIMEZONE properties are present.
        # (Pydantic invokes the wrap validator again inside ComponentModel.__init__, where
        # these have already been converted to Timezone / str.)
        vtimezone_val = values.get("vtimezone")
        has_raw_vtimezone = isinstance(vtimezone_val, list) and any(
            isinstance(tz, dict) for tz in vtimezone_val
        )
        x_wr_props = values.get("x-wr-timezone")
        has_raw_x_wr = bool(
            isinstance(x_wr_props, list)
            and len(x_wr_props) == 1
            and isinstance(x_wr_props[0], ParsedProperty)
        )
        if not has_raw_vtimezone and not has_raw_x_wr:
            return handler(values)

        # Parse VTIMEZONE components once before validating child components
        timezone_model = TimezoneModel.model_validate(values)
        timezones = list(timezone_model.timezones)
        native_tzids = timezoneinfo.native_timezones()
        system_tzids = timezoneinfo.available_timezones()
        tzinfos: dict[str, datetime.tzinfo] = {}
        for timezone in timezones:
            if timezone.tz_id in native_tzids:
                continue
            if timezone.tz_id in system_tzids:
                try:
                    tzinfos[timezone.tz_id] = timezoneinfo.read_tzinfo(
                        timezone.tz_id, resolved_key_as_name=False
                    )
                except timezoneinfo.TimezoneInfoError:
                    tzinfos[timezone.tz_id] = IcsTimezoneInfo.from_timezone(timezone)
            else:
                tzinfos[timezone.tz_id] = IcsTimezoneInfo.from_timezone(timezone)

        # Resolve X-WR-TIMEZONE if present (may append a synthesized VTIMEZONE)
        default_tzinfo, injected_vtimezone = cls._resolve_x_wr_timezone(
            values, tzinfos, timezones
        )
        if injected_vtimezone is not None:
            timezones.append(injected_vtimezone)

        updated_values = dict(values)
        if timezones:
            updated_values["vtimezone"] = timezones
        if has_raw_x_wr:
            updated_values["x-wr-timezone"] = x_wr_props[0].value

        if not tzinfos and default_tzinfo is None:
            return handler(updated_values)

        _LOGGER.debug(
            "Validating calendar with %d VTIMEZONE tzinfos in ParseContext",
            len(tzinfos),
        )
        with with_timezones(tzinfos=tzinfos, default_tzinfo=default_tzinfo):
            return handler(updated_values)

    @classmethod
    def _resolve_x_wr_timezone(
        cls,
        values: dict[str, Any],
        tzinfos: dict[str, datetime.tzinfo],
        timezones: list[Timezone],
    ) -> tuple[datetime.tzinfo | None, Timezone | None]:
        """Resolve the default timezone from X-WR-TIMEZONE if present."""
        x_wr_timezone_props = values.get("x-wr-timezone")
        if not x_wr_timezone_props or not isinstance(x_wr_timezone_props, list):
            return None, None

        prop = x_wr_timezone_props[0]
        if not isinstance(prop, ParsedProperty):
            return None, None

        x_wr_timezone = prop.value
        default_tzinfo: datetime.tzinfo | None = None

        # Check if defined in the calendar's vtimezone
        if x_wr_timezone in tzinfos:
            default_tzinfo = tzinfos[x_wr_timezone]
        else:
            default_tzinfo = timezoneinfo.resolve_tzinfo(
                x_wr_timezone, allow_invalid=True
            )

        # Fallback/Warning if not resolvable
        if not default_tzinfo:
            _LOGGER.warning("Could not resolve X-WR-TIMEZONE: %s", x_wr_timezone)
            return None, None

        # Auto-inject the corresponding VTIMEZONE component if not already present
        injected: Timezone | None = None
        has_vtimezone = any(t.tz_id == x_wr_timezone for t in timezones)
        if not has_vtimezone:
            try:
                injected = Timezone.from_tzif(x_wr_timezone)
                tzinfos[x_wr_timezone] = default_tzinfo
            except (timezoneinfo.TimezoneInfoError, ValueError) as err:
                _LOGGER.warning(
                    "Could not generate VTIMEZONE component for X-WR-TIMEZONE %s: %s",
                    x_wr_timezone,
                    err,
                )

        return default_tzinfo, injected
