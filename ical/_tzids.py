"""Internal helpers for collecting referenced non-UTC TZID values from a Calendar."""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
import datetime
from itertools import chain
from typing import TYPE_CHECKING

from .alarm import Alarm
from .availability import Availability
from .component import ComponentModel
from .event import Event
from .exceptions import CalendarParseError
from .freebusy import FreeBusy
from .journal import Journal
from .location import Location
from .participant import Participant
from .resource import Resource
from .timezone import build_tzinfos, tzinfo_tz_id
from .todo import Todo
from .types import ExtraComponent, ExtraProperty, Period, RecurrenceId
from .types.recur import _parse_inline_recurrence_id
from .util import is_ambiguous_fold1

if TYPE_CHECKING:
    from .calendar import Calendar


def _tzids_from_property_params(component: ComponentModel) -> set[str]:
    """Collect non-empty TZID parameter values preserved on modeled properties."""
    if not component._property_params:
        return set()
    tzids: set[str] = set()
    for slots in component._property_params.values():
        for item_params in slots:
            if not item_params:
                continue
            for param in item_params:
                if param.name.upper() == "TZID":
                    tzids.update(val for val in param.values if val)
    return tzids


def _tzids_from_extras(
    properties: Sequence[ExtraProperty],
    components: Sequence[ExtraComponent] = (),
) -> set[str]:
    """Collect non-empty TZID parameter values from extra properties and components."""
    tzids: set[str] = set()
    for prop in properties:
        for param in prop.params or ():
            if param.name.upper() == "TZID":
                tzids.update(val for val in param.values if val)
    for comp in components:
        tzids.update(_tzids_from_extras(comp.properties, comp.components))
    return tzids


def _tzid_from_datetime(value: datetime.date | datetime.datetime | None) -> str | None:
    """Return the wire TZID emitted for a date/datetime value, or None if none."""
    if (
        not isinstance(value, datetime.datetime)
        or value.tzinfo is None
        or isinstance(value.tzinfo, datetime.timezone)
        or is_ambiguous_fold1(value)
    ):
        return None
    return tzinfo_tz_id(value.tzinfo) or None


def _tzids_from_datetimes(
    values: Sequence[datetime.date | datetime.datetime | None],
) -> set[str]:
    """Return all non-UTC TZID strings referenced by date/datetime values."""
    tzids: set[str] = set()
    for value in values:
        if tzid := _tzid_from_datetime(value):
            tzids.add(tzid)
    return tzids


def _tzids_from_period(period: Period) -> set[str]:
    """Return TZIDs emitted for a Period, matching Period.__encode_property__."""
    if period.end is not None:
        if is_ambiguous_fold1(period.start) or is_ambiguous_fold1(period.end):
            return set()
        return _tzids_from_datetimes((period.start, period.end))
    return _tzids_from_datetimes((period.start,))


def _tzids_from_rdates(
    rdates: Sequence[datetime.date | datetime.datetime | Period],
) -> set[str]:
    """Return TZIDs referenced by RDATE datetime and Period entries."""
    tzids: set[str] = set()
    for rd in rdates:
        if isinstance(rd, Period):
            tzids.update(_tzids_from_period(rd))
        elif tzid := _tzid_from_datetime(rd):
            tzids.add(tzid)
    return tzids


def _recurrence_id_tzid(
    recurrence_id: str,
    tzinfos: Mapping[str, datetime.tzinfo] | None,
) -> str | None:
    """Return the non-UTC TZID for a RECURRENCE-ID without failing on custom zones."""
    if isinstance(recurrence_id, RecurrenceId) and recurrence_id.tzinfo is not None:
        raw = str(recurrence_id)
        # Match RecurrenceId.__encode_property_json__: only non-UTC DATE-TIME emits TZID.
        if (
            "T" not in raw
            or raw.endswith("Z")
            or isinstance(recurrence_id.tzinfo, datetime.timezone)
        ):
            return None
        return tzinfo_tz_id(recurrence_id.tzinfo) or None

    # Handle raw inline-parameter strings (e.g. "TZID=Custom/Zone:20250511T020000")
    # directly so unpopulated calendar.timezones never raises ParameterValueError.
    try:
        prop = _parse_inline_recurrence_id(recurrence_id)
    except CalendarParseError:
        return None
    if prop is None or "T" not in prop.value or prop.value.endswith("Z"):
        return None
    param = prop.get_parameter("TZID")
    if param is None or not param.values or not (raw_tzid := param.values[0]):
        return None
    if tzinfos and (resolved := tzinfos.get(raw_tzid)) is not None:
        if isinstance(resolved, datetime.timezone):
            return None
        return tzinfo_tz_id(resolved) or None
    return raw_tzid


def _location_tzids(location: Location) -> set[str]:
    """Return TZIDs referenced by a VLOCATION component."""
    return _tzids_from_extras(location.extras) | _tzids_from_property_params(location)


def _resource_tzids(resource: Resource) -> set[str]:
    """Return TZIDs referenced by a VRESOURCE component."""
    return _tzids_from_extras(resource.extras) | _tzids_from_property_params(resource)


def _participant_tzids(participant: Participant) -> set[str]:
    """Return TZIDs referenced by a PARTICIPANT and its nested components."""
    tzids = _tzids_from_datetimes(
        (participant.dtstamp, participant.created, participant.last_modified)
    )
    tzids.update(_tzids_from_extras(participant.extras))
    tzids.update(_tzids_from_property_params(participant))
    for loc in participant.locations:
        tzids.update(_location_tzids(loc))
    for res in participant.structured_resources:
        tzids.update(_resource_tzids(res))
    return tzids


def _alarm_tzids(alarm: Alarm) -> set[str]:
    """Return TZIDs referenced by a VALARM and its nested components."""
    trigger_dt = alarm.trigger if isinstance(alarm.trigger, datetime.datetime) else None
    tzids = _tzids_from_datetimes((trigger_dt, alarm.acknowledged))
    tzids.update(_tzids_from_extras(alarm.extras, alarm.extra_components))
    tzids.update(_tzids_from_property_params(alarm))
    for loc in alarm.locations:
        tzids.update(_location_tzids(loc))
    return tzids


def item_tzids(
    item: Event | Todo | Journal,
    *,
    tzinfos: Mapping[str, datetime.tzinfo] | None = None,
) -> set[str]:
    """Return all TZID strings referenced by an item's fields and subcomponents."""
    tzids = _tzids_from_extras(item.extras)
    tzids.update(_tzids_from_property_params(item))
    candidates: list[datetime.date | datetime.datetime | None] = [
        item.dtstart,
        item.dtstamp,
        item.created,
        item.last_modified,
    ]
    if isinstance(item, Event):
        candidates.append(item.dtend)
    elif isinstance(item, Todo):
        candidates.extend((item.due, item.completed))
    candidates.extend(item.exdate)
    tzids.update(_tzids_from_datetimes(candidates))
    tzids.update(_tzids_from_rdates(item.rdate))
    if item.recurrence_id is not None and (
        rid_tzid := _recurrence_id_tzid(item.recurrence_id, tzinfos)
    ):
        tzids.add(rid_tzid)
    for loc in item.locations:
        tzids.update(_location_tzids(loc))
    for res in item.structured_resources:
        tzids.update(_resource_tzids(res))
    for part in item.participants:
        tzids.update(_participant_tzids(part))
    if isinstance(item, Event):
        for alarm in item.alarm:
            tzids.update(_alarm_tzids(alarm))
    elif isinstance(item, Todo):
        for alarm in item.alarms:
            tzids.update(_alarm_tzids(alarm))
    return tzids


def _availability_tzids(
    availability: Availability,
    *,
    tzinfos: Mapping[str, datetime.tzinfo] | None = None,
) -> set[str]:
    """Return all TZID strings referenced by a VAVAILABILITY and its AVAILABLE children."""
    tzids = _tzids_from_extras(availability.extras)
    tzids.update(_tzids_from_property_params(availability))
    candidates: list[datetime.date | datetime.datetime | None] = [
        availability.dtstart,
        availability.dtend,
        availability.dtstamp,
        availability.created,
        availability.last_modified,
    ]
    for avail in availability.available:
        tzids.update(_tzids_from_extras(avail.extras))
        tzids.update(_tzids_from_property_params(avail))
        candidates.extend(
            (
                avail.dtstart,
                avail.dtend,
                avail.dtstamp,
                avail.created,
                avail.last_modified,
            )
        )
        candidates.extend(avail.exdate)
        tzids.update(_tzids_from_rdates(avail.rdate))
        if avail.recurrence_id is not None and (
            rid_tzid := _recurrence_id_tzid(avail.recurrence_id, tzinfos)
        ):
            tzids.add(rid_tzid)
    tzids.update(_tzids_from_datetimes(candidates))
    return tzids


def _freebusy_tzids(freebusy: FreeBusy) -> set[str]:
    """Return all TZID strings referenced by a VFREEBUSY and its subcomponents."""
    tzids = _tzids_from_extras(freebusy.extras)
    tzids.update(_tzids_from_property_params(freebusy))
    tzids.update(
        _tzids_from_datetimes((freebusy.dtstart, freebusy.dtend, freebusy.dtstamp))
    )
    for period in freebusy.freebusy:
        tzids.update(_tzids_from_period(period))
    for loc in freebusy.locations:
        tzids.update(_location_tzids(loc))
    for res in freebusy.structured_resources:
        tzids.update(_resource_tzids(res))
    for part in freebusy.participants:
        tzids.update(_participant_tzids(part))
    return tzids


def iter_calendar_tzid_sets(calendar: Calendar) -> Generator[set[str], None, None]:
    """Lazily yield TZID sets referenced across calendar for early-exit scans."""
    if calendar.x_wr_timezone:
        yield {calendar.x_wr_timezone}
    if tzid := _tzid_from_datetime(calendar.last_modified):
        yield {tzid}
    if cal_extra := (
        _tzids_from_extras(calendar.extras, calendar.extra_components)
        | _tzids_from_property_params(calendar)
    ):
        yield cal_extra

    cached_tzinfos: dict[str, datetime.tzinfo] | None = None

    def _needs_tzinfos(recurrence_id: str | None) -> bool:
        return (
            recurrence_id is not None
            and bool(calendar.timezones)
            and not (
                isinstance(recurrence_id, RecurrenceId)
                and recurrence_id.tzinfo is not None
            )
        )

    def _get_tzinfos() -> Mapping[str, datetime.tzinfo]:
        nonlocal cached_tzinfos
        if cached_tzinfos is None:
            cached_tzinfos = build_tzinfos(calendar.timezones)
        return cached_tzinfos

    for item in chain(calendar.events, calendar.todos, calendar.journal):
        tzinfos = _get_tzinfos() if _needs_tzinfos(item.recurrence_id) else None
        if tzids := item_tzids(item, tzinfos=tzinfos):
            yield tzids
    for avail in calendar.availability:
        tzinfos = (
            _get_tzinfos()
            if any(_needs_tzinfos(sub.recurrence_id) for sub in avail.available)
            else None
        )
        if tzids := _availability_tzids(avail, tzinfos=tzinfos):
            yield tzids
    for fb in calendar.freebusy:
        if tzids := _freebusy_tzids(fb):
            yield tzids


def calendar_referenced_tzids(calendar: Calendar) -> frozenset[str]:
    """Return all non-UTC TZID strings referenced by a calendar."""
    tzids: set[str] = set()
    for used in iter_calendar_tzid_sets(calendar):
        tzids.update(used)
    return frozenset(tzids)
