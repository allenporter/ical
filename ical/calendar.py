"""The Calendar component."""

from __future__ import annotations

from collections.abc import Generator
import datetime
from functools import cache
import itertools
import logging
from typing import Annotated, Any, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from .availability import Availability, evaluate_freebusy
from .component import ComponentModel, validate_component_list
from .event import Event
from .exceptions import CalendarParseError
from .freebusy import FreeBusy
from .journal import Journal
from .parse_context import get_parse_context, with_timezones
from .types import ExtraComponent, ExtraProperty, Image, Link, LinkValueType, Uri
from .types.data_types import PropertySpec
from .types.uri import StrictUri
from .types.extra import is_valid_rfc_name, is_valid_x_name, parse_extra_component
from .parsing.component import ParsedComponent
from .parsing.property import ParsedProperty
from .timeline import Timeline, calendar_timeline
from .timezone import Timezone, TimezoneModel, build_tzinfos
from .todo import Todo
from .util import local_timezone, prodid_factory
from .recurrence import (
    filter_unsupported_rscale_overrides,
    find_unexpandable_rscale_uids,
    normalize_recurrence_ids,
)
from .tzif import timezoneinfo


_LOGGER = logging.getLogger(__name__)

_VERSION = "2.0"


def _validate_strict_version(properties: list[ParsedProperty]) -> None:
    """Require a single VERSION:2.0 property per RFC 5545 §3.7.4."""
    version_props = [prop for prop in properties if prop.name == "version"]
    if not version_props:
        raise CalendarParseError(
            "The calendar is not valid: VERSION property is required"
        )
    if len(version_props) != 1:
        raise CalendarParseError(
            "The calendar is not valid: VERSION property must occur exactly once"
        )
    if version_props[0].value != _VERSION:
        raise CalendarParseError(
            f"The calendar is not valid: Unsupported VERSION {version_props[0].value!r}, expected {_VERSION!r}"
        )


def _validate_strict_x_component(
    component: ParsedComponent, reserved_names: frozenset[str]
) -> None:
    """Reject nested modeled or invalidly named components inside a strict x-comp."""
    for child in component.components:
        if child.name in reserved_names or not is_valid_rfc_name(child.name):
            raise CalendarParseError(
                f"Unsupported component {child.name.upper()} inside {component.name.upper()}"
            )
        _validate_strict_x_component(child, reserved_names)


def _validate_vtimezones(component: ParsedComponent) -> frozenset[str]:
    """Require a unique non-empty VTIMEZONE per referenced TZID parameter per RFC 5545 §3.2.19."""
    defined_tzids: set[str] = set()
    for subcomponent in component.components:
        if subcomponent.name != "vtimezone":
            continue
        tzid_props = [prop for prop in subcomponent.properties if prop.name == "tzid"]
        if len(tzid_props) != 1 or not tzid_props[0].value.strip():
            raise CalendarParseError(
                "The calendar is not valid: VTIMEZONE must specify exactly one non-empty TZID"
            )
        tzid = tzid_props[0].value
        if tzid in defined_tzids:
            raise CalendarParseError(
                f"The calendar is not valid: Duplicate VTIMEZONE for TZID {tzid!r}"
            )
        defined_tzids.add(tzid)

    referenced_tzids: set[str] = set()
    stack: list[ParsedComponent] = [component]
    while stack:
        current = stack.pop()
        for prop in current.properties:
            if not prop.params:
                continue
            tzid_seen = False
            for param in prop.params:
                if param.name.upper() != "TZID":
                    continue
                if tzid_seen:
                    raise CalendarParseError(
                        f"The calendar is not valid: Property {prop.name.upper()} must not specify multiple TZID parameters"
                    )
                tzid_seen = True
                if len(param.values) != 1 or not param.values[0].strip():
                    raise CalendarParseError(
                        "The calendar is not valid: TZID parameter must specify a single non-empty value"
                    )
                referenced_tzids.add(param.values[0])
        stack.extend(current.components)

    if missing := sorted(referenced_tzids - defined_tzids):
        raise CalendarParseError(
            f"The calendar is not valid: Missing VTIMEZONE for referenced TZID(s): {', '.join(missing)}"
        )
    return frozenset(referenced_tzids)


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
    name: Annotated[list[str], PropertySpec(distinct_param="LANGUAGE")] = Field(
        default_factory=list
    )
    """Specifies the user-friendly name of the calendar. Can be specified multiple times in different languages."""

    description: Annotated[list[str], PropertySpec(distinct_param="LANGUAGE")] = Field(
        default_factory=list
    )
    """Specifies the description of the calendar. Can be specified multiple times in different languages."""

    uid: str | None = None
    """A globally unique identifier for the calendar component."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Specifies the date and time that the calendar metadata was last updated."""

    url: Uri | None = None
    """Specifies a URL where the calendar can be retrieved or viewed."""

    categories: list[str] = Field(default_factory=list)
    """Specifies category keywords/labels associated with the calendar."""

    refresh_interval: Annotated[
        datetime.timedelta | None, PropertySpec(explicit_value_type="DURATION")
    ] = Field(alias="refresh-interval", default=None)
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

    concept: Annotated[list[StrictUri], PropertySpec(allowed_value_type="URI")] = Field(
        default_factory=list
    )
    """Formal URI categories for the calendar (RFC 9253 Section 8.1)."""

    refid: Annotated[
        list[Annotated[str, StringConstraints(min_length=1)]],
        PropertySpec(allowed_value_type="TEXT"),
    ] = Field(default_factory=list)
    """Grouping keys associating related calendar entities (RFC 9253 Section 8.3)."""

    link: list[Link] = Field(default_factory=list)
    """Typed relationship links associated with the calendar (RFC 9253 Section 8.2)."""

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

    availability: list[Availability] = Field(
        alias="vavailability", default_factory=list
    )
    """Availability components associated with this calendar (RFC 7953)."""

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
        calendar. Non-recurring events without `dtstart` are omitted from the
        timeline; recurring events without `dtstart` raise `CalendarParseError`.
        """
        return self.timeline_tz()

    def timeline_tz(self, tzinfo: datetime.tzinfo | None = None) -> Timeline:
        """Return a timeline view of events on the calendar.

        All events are returned as if the attendee is viewing from the
        specified timezone. For example, this affects the order that All Day
        events are returned.

        Each call builds a new timeline from the calendar's events. Reuse the
        returned timeline when running multiple queries against an unchanged
        calendar. Non-recurring events without `dtstart` are omitted from the
        timeline; recurring events without `dtstart` raise `CalendarParseError`.
        """
        return calendar_timeline(self.events, tzinfo=tzinfo or local_timezone())

    def evaluate_freebusy(
        self,
        start: datetime.datetime,
        end: datetime.datetime,
        *,
        tzinfo: datetime.tzinfo | None = None,
    ) -> FreeBusy:
        """Evaluate availability, events, and free/busy data over `[start, end)`.

        Floating and all-day (`VALUE=DATE`) events are anchored in `tzinfo`
        when provided, or `start.tzinfo` otherwise. Returns a privacy-safe
        `FreeBusy` component in UTC with all user-facing metadata stripped
        (RFC 7953 §4, §5, and §9).
        """
        return evaluate_freebusy(
            start,
            end,
            availability=self.availability,
            events=self.events,
            freebusy=self.freebusy,
            tzinfo=tzinfo,
        )

    def _iter_tzids(
        self,
        *,
        exclude_fields: frozenset[str] = frozenset({"timezones"}),
    ) -> Generator[str, None, None]:
        """Lazily yield non-UTC TZID strings referenced across this calendar."""
        if self.x_wr_timezone:
            yield self.x_wr_timezone
        yield from super()._iter_tzids(exclude_fields=exclude_fields)

    def referenced_tzids(self) -> frozenset[str]:
        """Return all non-UTC TZID strings referenced by this calendar.

        Includes TZIDs from timezone-aware datetimes (`ZoneInfo` and
        `IcsTimezoneInfo`), `x_wr_timezone`, and `TZID` parameters on `extras`,
        `extra_components`, and nested subcomponents (`VALARM`, `VLOCATION`,
        `VRESOURCE`, `PARTICIPANT`, `VAVAILABILITY`/`AVAILABLE`, and
        `VFREEBUSY`). Excludes `datetime.UTC`, fixed-offset `datetime.timezone`,
        floating/naive datetimes, `date` values, ambiguous `fold=1` datetimes
        serialized as UTC, and unreferenced `VTIMEZONE` definitions in
        `timezones`.
        """
        return frozenset(self._iter_tzids())

    @field_validator("refresh_interval", mode="after")
    @classmethod
    def _validate_refresh_interval_positive(
        cls, value: datetime.timedelta | None
    ) -> datetime.timedelta | None:
        """Require REFRESH-INTERVAL to be a positive duration per RFC 7986 §5.7."""
        if value is not None and value <= datetime.timedelta(0):
            raise ValueError("REFRESH-INTERVAL must be a positive duration")
        return value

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

    @model_validator(mode="after")
    def _validate_link_uid_targets(self) -> Self:
        """Require LINK VALUE=UID targets to reference another component in this calendar (RFC 9253 Section 2)."""
        if get_parse_context().skip_invalid_components:
            return self
        uid_targets: list[str] = []
        collection_uids: set[str] = set()
        stack: list[ComponentModel] = [self]
        while stack:
            comp = stack.pop()
            if own_uid := getattr(comp, "uid", None):
                collection_uids.add(own_uid)
            for lnk in getattr(comp, "link", ()):
                if lnk.value_type != LinkValueType.UID:
                    continue
                if lnk.value == own_uid:
                    raise ValueError(
                        f"LINK with VALUE=UID must not reference its own component UID {lnk.value!r}"
                    )
                uid_targets.append(lnk.value)
            for name in type(comp)._component_field_names():
                if children := getattr(comp, name):
                    stack.extend(children)
        for target_uid in uid_targets:
            if target_uid not in collection_uids:
                raise ValueError(
                    f"LINK with VALUE=UID references unknown UID {target_uid!r} not in this calendar"
                )
        return self

    @model_validator(mode="after")
    def _validate_unsupported_rscale_overrides(self) -> Self:
        """Reject or drop RECURRENCE-ID overrides for unexpandable RSCALE masters (RFC 7529 §6)."""
        unexpandable_uids = find_unexpandable_rscale_uids(
            itertools.chain(self.events, self.todos, self.journal)
        )
        if not unexpandable_uids:
            return self
        skip_invalid = get_parse_context().skip_invalid_components
        # Slice-assign in place so `validate_assignment=True` does not re-enter validation.
        self.events[:] = filter_unsupported_rscale_overrides(
            self.events, unexpandable_uids, skip_invalid=skip_invalid
        )
        self.todos[:] = filter_unsupported_rscale_overrides(
            self.todos, unexpandable_uids, skip_invalid=skip_invalid
        )
        self.journal[:] = filter_unsupported_rscale_overrides(
            self.journal, unexpandable_uids, skip_invalid=skip_invalid
        )
        return self

    @classmethod
    @cache
    def _known_component_names(cls) -> frozenset[str]:
        """Return all modeled component names reachable from VCALENDAR."""
        names: set[str] = {"vcalendar"}
        stack: list[type[ComponentModel]] = [cls]
        while stack:
            for name, child_cls in stack.pop()._component_fields().items():
                if name not in names:
                    names.add(name)
                    stack.append(child_cls)
        return frozenset(names)

    @classmethod
    def _from_parsed_component(cls, component: ParsedComponent) -> Self:
        """Parse a VCALENDAR ParsedComponent with two-pass timezone resolution.

        Parses VTIMEZONE components once into Timezone objects before validating
        child components inside with_timezones, so date-time decoders resolve
        TZID parameters without mutating the parsed property tree.
        """
        ctx = get_parse_context()
        skip_invalid = ctx.skip_invalid_components
        strict = not ctx.compat.allow_lenient_stream
        child_models = cls._component_fields()
        if skip_invalid:
            for prop in component.properties:
                if prop.name in child_models:
                    raise CalendarParseError(
                        f"The calendar is not valid: {prop.name.upper()} must be a component block"
                    )

        # Run before x-comp stripping and X-WR-TIMEZONE synthesis so wire TZIDs are verified verbatim.
        referenced_tzids: frozenset[str] = (
            _validate_vtimezones(component)
            if not ctx.compat.allow_missing_vtimezone
            else frozenset()
        )

        x_comps: list[ParsedComponent] = []
        parsed_component = component
        if strict:
            _validate_strict_version(component.properties)
            reserved_names = cls._known_component_names()
            other_comps: list[ParsedComponent] = []
            for subcomponent in component.components:
                if is_valid_x_name(subcomponent.name):
                    _validate_strict_x_component(subcomponent, reserved_names)
                    x_comps.append(subcomponent)
                else:
                    other_comps.append(subcomponent)
            if x_comps:
                parsed_component = ParsedComponent(
                    name=component.name,
                    properties=component.properties,
                    components=other_comps,
                )

        data = cls._component_to_dict(parsed_component)
        if x_comps:
            data["extra_components"] = [parse_extra_component(c) for c in x_comps]
        vtimezone_val = data.get("vtimezone")
        has_raw_vtimezone = isinstance(vtimezone_val, list) and any(
            isinstance(tz, dict) for tz in vtimezone_val
        )
        x_wr_timezone = cls._extract_x_wr_timezone(data)

        tzinfos: dict[str, datetime.tzinfo] = {}
        default_tzinfo: datetime.tzinfo | None = None
        if has_raw_vtimezone or x_wr_timezone is not None:
            if skip_invalid and has_raw_vtimezone:
                raw_timezones = validate_component_list(
                    Timezone, vtimezone_val, "VTIMEZONE"
                )
                # Ensure partial parsing cannot silently drop a referenced VTIMEZONE.
                if referenced_tzids:
                    surviving_tzids = {tz.tz_id for tz in raw_timezones}
                    if missing := sorted(referenced_tzids - surviving_tzids):
                        raise CalendarParseError(
                            f"The calendar is not valid: Missing VTIMEZONE for referenced TZID(s): {', '.join(missing)}"
                        )
            elif has_raw_vtimezone:
                raw_timezones = list(
                    TimezoneModel.model_validate({"vtimezone": vtimezone_val}).timezones
                )
            else:
                raw_timezones = []

            tzinfos, default_tzinfo, timezones = cls._resolve_calendar_timezones(
                x_wr_timezone, raw_timezones
            )
            if timezones or (skip_invalid and has_raw_vtimezone):
                data["vtimezone"] = timezones

        def _build() -> Self:
            if skip_invalid:
                for key, model_cls in child_models.items():
                    if key != "vtimezone" and (raw_children := data.get(key)):
                        data[key] = validate_component_list(
                            model_cls, raw_children, key.upper()
                        )
            return cls(**data)

        if not tzinfos and default_tzinfo is None:
            return _build()
        _LOGGER.debug(
            "Validating calendar with %d VTIMEZONE tzinfos in ParseContext",
            len(tzinfos),
        )
        with with_timezones(tzinfos=tzinfos, default_tzinfo=default_tzinfo):
            return _build()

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
        x_wr_timezone: str | None,
        timezones: list[Timezone],
    ) -> tuple[dict[str, datetime.tzinfo], datetime.tzinfo | None, list[Timezone]]:
        """Build tzinfo lookups and resolve X-WR-TIMEZONE without mutating inputs."""
        tzinfos = build_tzinfos(timezones)
        updated_timezones = list(timezones)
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
