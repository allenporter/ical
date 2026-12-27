"""A grouping of component properties that defines a time zone.

An iCal timezone is a complete description of a timezone, separate
from the built-in timezones used by python datetime objects. You can
think of this like fully persisting all timezone information referenced
in the calendar for dates to reference. Timezones are captured to
unambiguously describe time information to aid in interoperability between
different calendaring systems.
"""

from __future__ import annotations

import bisect
import copy
import datetime
import enum
import logging
import operator
import threading
import weakref
from dataclasses import dataclass
from typing import Annotated, Any, Self
from collections.abc import Iterable, Mapping

from pydantic import (
    AliasChoices,
    BeforeValidator,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)


from .recurrence import build_rrule, rule_is_expandable
from .component import ComponentModel
from .iter import (
    MergedIterable,
    RecurIterable,
    RulesetIterable,
    SeekableIterable,
)
from .parse_context import get_parse_context
from .types import ExtraProperty, Recur, Uri, UtcOffset
from .tzif import timezoneinfo, tz_rule
from .util import parse_date_and_datetime_list

__all__ = [
    "Timezone",
    "Observance",
]

_LOGGER = logging.getLogger(__name__)


# Assume that all tzif timezone rules start at an arbitrary old date. This library
# typically only works with "go forward" dates, so we don't need to be completely
# accurate and use the historical database of times.
_TZ_START = datetime.datetime(2010, 1, 1, 0, 0, 0)

_ZERO = datetime.timedelta(0)
_DAY = datetime.timedelta(days=1)


def _add_clamped(dt: datetime.datetime, delta: datetime.timedelta) -> datetime.datetime:
    """Return `dt + delta`, clamped to `[datetime.min, datetime.max]`."""
    try:
        return dt + delta
    except OverflowError:
        return datetime.datetime.max if delta > _ZERO else datetime.datetime.min


class Observance(ComponentModel):
    """A sub-component with properties for a set of timezone observances."""

    dtstart: datetime.datetime = Field(
        validation_alias=AliasChoices("dtstart", "start")
    )
    """The first onset datetime (local time) for the observance."""

    tz_offset_to: UtcOffset = Field(alias="tzoffsetto")
    """Gives the UTC offset for the time zone when this observance is in use."""

    tz_offset_from: UtcOffset = Field(alias="tzoffsetfrom")
    """The timezone offset used when the onset of this time zone observance begins.

    The tz_offset_from and dtstart define the effective onset for the time zone sub-component.
    """

    rrule: Recur | None = None
    """The recurrence rule for the onset of observances defined in this sub-component."""

    rdate: Annotated[
        list[datetime.date | datetime.datetime],
        BeforeValidator(parse_date_and_datetime_list),
    ] = Field(default_factory=list)
    """A rule to determine the onset of the observances defined in this sub-component."""

    tz_name: list[str] = Field(alias="tzname", default_factory=list)
    """A name for the observance."""

    comment: list[str] = Field(default_factory=list)
    """Descriptive explanatory text."""

    extras: list[ExtraProperty] = Field(default_factory=list)

    def __init__(self, **data: Any) -> None:
        """Initialize Observance."""
        # Keep **data so type checkers do not synthesize __init__ without the 'start' AliasChoice keyword.
        super().__init__(**data)

    @property
    def start_datetime(self) -> datetime.datetime:
        """Return the start of the observance."""
        return self.dtstart

    def as_ruleset(self) -> Iterable[datetime.datetime | datetime.date]:
        """Represent the occurrence as a rule of repeated dates or datetimes.

        Raises `ValueError` if the observance has an RSCALE rule that no
        calendar system can expand.
        """
        rrule = self.rrule
        if rrule is None:
            return RulesetIterable(self.start_datetime, [], self.rdate, [])
        if (
            isinstance(rrule.until, datetime.datetime)
            and rrule.until.tzinfo is not None
        ):
            local_until = _add_clamped(
                rrule.until.astimezone(datetime.UTC).replace(tzinfo=None),
                self.tz_offset_from.offset,
            )
            rrule = rrule.model_copy(update={"until": local_until})
        if not rule_is_expandable(rrule):
            # Yielding only the first onset would freeze the zone's offset.
            # A ValueError becomes a `CalendarParseError` when the zone is
            # resolved while parsing a calendar.
            raise ValueError(
                f"Cannot expand the RSCALE={rrule.rscale} rule of a VTIMEZONE "
                "observance"
            )
        rule = build_rrule(rrule, self.start_datetime)
        return RulesetIterable(self.start_datetime, [rule], self.rdate, [])

    @field_validator("dtstart")
    @classmethod
    def verify_dtstart_local_time(cls, value: datetime.datetime) -> datetime.datetime:
        """Validate that dtstart is specified in a local time."""
        if value.utcoffset() is not None:
            raise ValueError(f"Start time must be in local time format: {value}")
        return value

    @field_validator("rdate")
    @classmethod
    def verify_rdate_local_time(
        cls, values: list[datetime.date | datetime.datetime]
    ) -> list[datetime.date | datetime.datetime]:
        """Validate that rdate values are specified in local time."""
        for value in values:
            if isinstance(value, datetime.datetime) and value.tzinfo is not None:
                raise ValueError(f"RDATE must be in local time format: {value}")
        return values


class _ObservanceType(enum.StrEnum):
    """Type of a timezone observance."""

    STANDARD = "STANDARD"
    DAYLIGHT = "DAYLIGHT"


@dataclass
class _ObservanceInfo:
    """Object holding observance information."""

    observance_type: _ObservanceType
    observance: Observance

    @property
    def offset_delta(self) -> datetime.timedelta:
        """Return the wall-clock shift (tz_offset_to - tz_offset_from) at onset."""
        return (
            self.observance.tz_offset_to.offset - self.observance.tz_offset_from.offset
        )

    def __lt__(self, other: Any) -> bool:
        """Provide deterministic tie-breaking when two observances share an onset."""
        if not isinstance(other, _ObservanceInfo):
            return NotImplemented
        return (
            self.observance.tz_offset_to.offset,
            self.observance.tz_offset_from.offset,
            self.observance_type.value,
        ) < (
            other.observance.tz_offset_to.offset,
            other.observance.tz_offset_from.offset,
            other.observance_type.value,
        )

    def get(
        self,
        value: datetime.datetime | datetime.date,
    ) -> tuple[datetime.datetime, _Transition]:
        """Adapt for an iterator over UTC-ordered observances."""
        local_dt = (
            value
            if isinstance(value, datetime.datetime)
            else datetime.datetime.combine(value, datetime.time.min)
        )
        utc_dt = _add_clamped(local_dt, -self.observance.tz_offset_from.offset)
        return (utc_dt, _Transition(local_dt, self))


@dataclass(frozen=True, order=True)
class _Transition:
    """A single observance transition carrying its local onset and observance info."""

    local_onset: datetime.datetime
    info: _ObservanceInfo


class Timezone(ComponentModel):
    """A timezone component (VTIMEZONE) on a calendar.

    A Timezone must have at least one definition of a standard or daylight
    sub-component.
    """

    tz_id: str = Field(alias="tzid")
    """An identifier for this Timezone, unique within a calendar."""

    standard: list[Observance] = Field(default_factory=list)
    """Describes the base offset from UTC for the time zone."""

    daylight: list[Observance] = Field(default_factory=list)
    """Describes adjustments made to account for changes in daylight hours."""

    tz_url: Uri | None = Field(alias="tzurl", default=None)
    """Url that points to a published timezone definition."""

    last_modified: datetime.datetime | None = Field(alias="last-modified", default=None)
    """Specifies the date and time that this time zone was last updated."""

    # Unknown or unsupported properties
    extras: list[ExtraProperty] = Field(default_factory=list)

    # Per-year cached UTC-ordered transitions `(utc_onset, transition)` covering
    # `[year - 1d, year + 1y + 1d)` so hot-path `utcoffset()`/`fromutc()` lookups
    # run in O(1) without materializing centuries of history from 1601.
    _year_transitions: dict[
        int, list[tuple[datetime.datetime | datetime.date, _Transition]]
    ] = PrivateAttr(default_factory=dict)

    @classmethod
    def from_tzif(cls, key: str, start: datetime.datetime = _TZ_START) -> Timezone:
        """Create a new Timezone from a tzif data source."""
        rule = timezoneinfo.read_rule(
            key, extended=bool(get_parse_context().compat.extended_timezones)
        )
        if not rule:
            raise ValueError("Unsupported timezoneinfo had no rule")

        if (
            rule.dst
            and isinstance(rule.dst_start, tz_rule.RuleDate)
            and isinstance(rule.dst_end, tz_rule.RuleDate)
        ):
            standard = [
                Observance(
                    tz_name=[rule.std.name],
                    tz_offset_to=UtcOffset(offset=rule.std.offset),
                    tz_offset_from=UtcOffset(offset=rule.dst.offset),
                    rrule=Recur.from_rrule(rrule_str),
                    dtstart=obs_start,
                )
                for obs_start, rrule_str in rule.dst_end.rrule_observances(start)
            ]
            daylight = [
                Observance(
                    tz_name=[rule.dst.name],
                    tz_offset_to=UtcOffset(offset=rule.dst.offset),
                    tz_offset_from=UtcOffset(offset=rule.std.offset),
                    rrule=Recur.from_rrule(rrule_str),
                    dtstart=obs_start,
                )
                for obs_start, rrule_str in rule.dst_start.rrule_observances(start)
            ]
        else:
            standard = [
                Observance(
                    tz_name=[rule.std.name],
                    tz_offset_to=UtcOffset(offset=rule.std.offset),
                    tz_offset_from=UtcOffset(offset=rule.std.offset),
                    dtstart=start,
                )
            ]
            daylight = []
        return Timezone(tzid=key, standard=standard, daylight=daylight)

    @classmethod
    def from_tzinfo(cls, tzinfo: datetime.tzinfo) -> Timezone:
        """Create a Timezone component from a datetime.tzinfo.

        Returns an independent copy when given an `IcsTimezoneInfo`, or builds
        a `Timezone` from TZif data for IANA timezones. Raises
        `TimezoneInfoError` for fixed-offset `datetime.timezone` values,
        invalid `TZID` strings, or unknown timezones.
        """
        if isinstance(tzinfo, datetime.timezone):
            raise timezoneinfo.TimezoneInfoError(
                f"Fixed-offset datetime.timezone ({tzinfo}) is not supported; "
                "convert to datetime.UTC or an IANA zoneinfo.ZoneInfo."
            )
        key = tzinfo_tz_id(tzinfo)
        if not key.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
            raise timezoneinfo.TimezoneInfoError(
                "TZID cannot be empty or contain control characters"
            )
        if isinstance(tzinfo, IcsTimezoneInfo):
            return copy.deepcopy(tzinfo.timezone)
        return cls.from_tzif(key)

    def _observances(
        self,
    ) -> SeekableIterable[tuple[datetime.datetime | datetime.date, _Transition]]:
        return MergedIterable(
            [
                RecurIterable(
                    _ObservanceInfo(obs_type, observance).get,
                    observance.as_ruleset(),
                )
                for obs_type, group in (
                    (_ObservanceType.STANDARD, self.standard),
                    (_ObservanceType.DAYLIGHT, self.daylight),
                )
                for observance in group
            ]
        )

    def _get_first_transition(self) -> _Transition | None:
        first_pair = next(iter(self._observances()), None)
        return first_pair[1] if first_pair is not None else None

    def _transitions_for_year(
        self, year: int
    ) -> list[tuple[datetime.datetime | datetime.date, _Transition]]:
        """Return sorted `(utc_onset, transition)` entries covering `year` ± 1 day.

        Includes the transition active entering `year - 1d` (if any) plus every
        transition with `utc_onset < (year + 1)-01-03`. Uses O(1) seeking to
        `year - 1` so centuries-old VTIMEZONE rules (e.g. 1601) never expand
        historical transitions.
        """
        if (cached := self._year_transitions.get(year)) is not None:
            return cached

        year_start = datetime.datetime(year, 1, 1)
        lo_needed = _add_clamped(year_start, -_DAY)
        hi_bound = (
            datetime.datetime(year + 1, 1, 3)
            if year < datetime.MAXYEAR
            else datetime.datetime.max
        )
        seek_start = datetime.datetime(max(1, year - 1), 1, 1)

        window: list[tuple[datetime.datetime | datetime.date, _Transition]] = []
        for onset, transition in self._observances().iter_after(seek_start):
            if onset >= hi_bound:
                break
            window.append((onset, transition))

        # If the seek window doesn't already cover `lo_needed` (e.g. a fixed-offset
        # zone from 1970 or an observance rule that stopped years earlier), find
        # the latest transition <= lo_needed from the beginning.
        if not window or window[0][0] > lo_needed:
            prior: tuple[datetime.datetime | datetime.date, _Transition] | None = None
            for onset, transition in self._observances():
                if onset > lo_needed:
                    break
                prior = (onset, transition)
            if prior is not None and (not window or prior[0] < window[0][0]):
                window.insert(0, prior)

        self._year_transitions[year] = window
        return window

    def _prior_observance(self, cur_info: _ObservanceInfo) -> _ObservanceInfo | None:
        """Infer the observance active before the first cached transition (index 0).

        A `VTIMEZONE` only records transitions starting at each observance's
        `DTSTART` (for example, `Timezone.from_tzif` begins in 2010), so
        lookups preceding the earliest transition or falling in its spring-forward
        gap have no prior entry in `_observance_timeline`. RFC 5545 records the
        preceding offset in `TZOFFSETFROM`; this looks up a matching observance
        (preferring the opposite `DAYLIGHT`/`STANDARD` type) so pre-onset
        queries still resolve offset, `tzname`, and `dst()`.
        """
        target = cur_info.observance.tz_offset_from.offset
        if cur_info.observance_type == _ObservanceType.STANDARD:
            groups = (
                (_ObservanceType.DAYLIGHT, self.daylight),
                (_ObservanceType.STANDARD, self.standard),
            )
        else:
            groups = (
                (_ObservanceType.STANDARD, self.standard),
                (_ObservanceType.DAYLIGHT, self.daylight),
            )
        for obs_type, observances in groups:
            for obs in observances:
                if obs.tz_offset_to.offset == target:
                    return _ObservanceInfo(obs_type, obs)
        return None

    def get_observance(self, value: datetime.datetime) -> _ObservanceInfo | None:
        """Return the observance active at local wall-clock `value`.

        Queries `timeline.overlapping(value - 1d, value + 1d)` (guaranteed to
        include any relevant transition since every UTC offset is < 1 day), then
        selects the latest transition in chronological UTC order whose PEP 495
        cutoff has been reached: `max(0, delta)` for `fold=0` (pre-transition
        offset across folds and gaps) and `min(0, delta)` for `fold=1`
        (post-transition offset).
        """
        if value.tzinfo is not None:
            raise ValueError("Start time must be in local time format")

        lo = _add_clamped(value, -_DAY)
        hi = _add_clamped(value, _DAY)
        items = self._transitions_for_year(value.year)
        hi_idx = bisect.bisect_left(items, hi, key=operator.itemgetter(0))
        if hi_idx == 0:
            first = self._get_first_transition()
            return self._prior_observance(first.info) if first is not None else None
        lo_after = bisect.bisect_right(items, lo, hi=hi_idx, key=operator.itemgetter(0))
        first_idx = max(0, lo_after - 1)
        candidates = [items[idx][1] for idx in range(first_idx, hi_idx)]

        for transition in reversed(candidates):
            delta = transition.info.offset_delta
            cutoff = max(_ZERO, delta) if value.fold == 0 else min(_ZERO, delta)
            if value - transition.local_onset >= cutoff:
                return transition.info

        first = candidates[0]
        if (prior := self._prior_observance(first.info)) is not None:
            return prior
        return first.info if value >= first.local_onset else None

    def fromutc_offset_and_fold(
        self, utc_naive: datetime.datetime
    ) -> tuple[datetime.timedelta, int]:
        """Return `(utc_offset, fold)` for a naive UTC timestamp."""
        items = self._transitions_for_year(utc_naive.year)
        index = bisect.bisect_right(items, utc_naive, key=operator.itemgetter(0))
        if index == 0:
            first = self._get_first_transition()
            offset = (
                first.info.observance.tz_offset_from.offset
                if first is not None
                else _ZERO
            )
            return offset, 0
        transition = items[index - 1][1]
        offset = transition.info.observance.tz_offset_to.offset
        delta = transition.info.offset_delta
        fold = 1 if delta < _ZERO and utc_naive + offset < transition.local_onset else 0
        return offset, fold

    def __eq__(self, other: Any) -> bool:
        """Compare timezones ignoring the lazy transition cache and raw properties."""
        if not isinstance(other, Timezone):
            return NotImplemented
        if (
            self.__class__ is not other.__class__
            or (self.__pydantic_extra__ or {}) != (other.__pydantic_extra__ or {})
            or self.__dict__ != other.__dict__
        ):
            return False
        ignored = {"_raw_properties", "_year_transitions"}
        self_private = self.__pydantic_private__ or {}
        other_private = other.__pydantic_private__ or {}
        return {k: v for k, v in self_private.items() if k not in ignored} == {
            k: v for k, v in other_private.items() if k not in ignored
        }

    def __copy__(self) -> Self:
        """Return a shallow copy of this timezone."""
        result = super().__copy__()
        result._year_transitions = {}
        return result

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        """Return an independent deep copy of this timezone."""
        result = super().__deepcopy__(memo)
        result._year_transitions = {}
        return result

    def model_copy(
        self, *, update: Mapping[str, Any] | None = None, deep: bool = False
    ) -> Self:
        """Return a copy of this timezone with optional field updates."""
        result = super().model_copy(update=update, deep=deep)
        result._year_transitions = {}
        return result

    @model_validator(mode="after")
    def parse_required_timezoneinfo(self) -> Self:
        """Require at least one standard or daylight definition."""
        standard = self.standard
        daylight = self.daylight
        if not standard and not daylight:
            raise ValueError("At least one standard or daylight definition is required")
        return self


def _extra_property_key(
    prop: ExtraProperty,
) -> tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...] | None]:
    """Return a hashable canonical key for an ExtraProperty."""
    params = (
        tuple((param.name, tuple(param.values)) for param in prop.params)
        if prop.params is not None
        else None
    )
    return (prop.name, prop.value, params)


def _observance_key(obs: Observance) -> tuple[Any, ...]:
    """Return a hashable canonical key for an Observance."""
    return (
        obs.dtstart,
        obs.tz_offset_to.offset,
        obs.tz_offset_from.offset,
        obs.rrule.as_rrule_str() if obs.rrule is not None else None,
        tuple((type(value), value) for value in obs.rdate),
        tuple(obs.tz_name),
        tuple(obs.comment),
        tuple(_extra_property_key(prop) for prop in obs.extras),
    )


def _timezone_cache_key(timezone: Timezone) -> tuple[Any, ...]:
    """Return a hashable canonical key for a Timezone definition."""
    return (
        timezone.tz_id,
        tuple(_observance_key(obs) for obs in timezone.standard),
        tuple(_observance_key(obs) for obs in timezone.daylight),
        timezone.tz_url,
        timezone.last_modified,
        tuple(_extra_property_key(prop) for prop in timezone.extras),
    )


_ICS_TIMEZONE_CACHE_LOCK = threading.Lock()
_ICS_TIMEZONE_CACHE: weakref.WeakValueDictionary[
    tuple[type[IcsTimezoneInfo], tuple[Any, ...]], IcsTimezoneInfo
] = weakref.WeakValueDictionary()


class IcsTimezoneInfo(datetime.tzinfo):
    """An implementation of tzinfo based on an ICS Timezone.

    This class is used to provide a tzinfo object for any datetime object
    used within a calendar. An rfc5545 calendar is an unambiguous definition of
    a calendar, and as a result, must encode all timezone information used in
    the calendar, hence this class.
    """

    def __init__(self, timezone: Timezone) -> None:
        """Initialize IcsTimezoneInfo."""
        self._timezone = timezone

    @property
    def timezone(self) -> Timezone:
        """Return the backing Timezone model."""
        return self._timezone

    def __deepcopy__(self, memo: Any) -> IcsTimezoneInfo:
        """Return a deep copy of the timezone object."""
        return IcsTimezoneInfo(
            timezone=copy.deepcopy(self._timezone, memo),
        )

    @classmethod
    def from_timezone(cls, timezone: Timezone) -> IcsTimezoneInfo:
        """Return an interned IcsTimezoneInfo for the given Timezone definition.

        Identical VTIMEZONE definitions share a single instance so CPython's
        PEP 495 intra-zone datetime equality (`dt1.tzinfo is dt2.tzinfo`)
        holds across separate parses. Construct `IcsTimezoneInfo(timezone)`
        directly when a distinct, uncached instance is needed.
        """
        key = (cls, _timezone_cache_key(timezone))
        with _ICS_TIMEZONE_CACHE_LOCK:
            cached = _ICS_TIMEZONE_CACHE.get(key)
            if cached is not None:
                return cached
            instance = cls(copy.deepcopy(timezone))
            _ICS_TIMEZONE_CACHE[key] = instance
            return instance

    def __eq__(self, other: Any) -> bool:
        """Return True when two IcsTimezoneInfo objects have equal Timezone definitions."""
        if self is other:
            return True
        if not isinstance(other, IcsTimezoneInfo):
            return NotImplemented
        return self._timezone == other._timezone

    def __hash__(self) -> int:
        """Return a hash consistent with value equality."""
        return hash(_timezone_cache_key(self._timezone))

    def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
        """Return offset of local time from UTC, as a timedelta object."""
        if dt is None:
            return None
        if not (obs := self._get_observance(dt)):
            return _ZERO
        return obs.observance.tz_offset_to.offset

    def tzname(self, dt: datetime.datetime | None) -> str | None:
        """Return the time zone name for the datetime as a string."""
        if (
            not dt
            or not (obs := self._get_observance(dt))
            or not obs.observance.tz_name
        ):
            return None
        return obs.observance.tz_name[0]

    def dst(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
        """Return the daylight saving time (DST) adjustment, if applicable."""
        if dt is None:
            return None
        if (
            not (obs := self._get_observance(dt))
            or obs.observance_type != _ObservanceType.DAYLIGHT
        ):
            return _ZERO
        return obs.offset_delta

    def fromutc(self, dt: datetime.datetime) -> datetime.datetime:
        """Convert a datetime with UTC wall fields and `tzinfo=self` to local time."""
        if not isinstance(dt, datetime.datetime):
            raise TypeError("fromutc() requires a datetime argument")
        if dt.tzinfo is not self:
            raise ValueError("dt.tzinfo is not self")
        offset, fold = self._timezone.fromutc_offset_and_fold(
            dt.replace(tzinfo=None, fold=0)
        )
        return (dt + offset).replace(fold=fold)

    def _get_observance(self, value: datetime.datetime) -> _ObservanceInfo | None:
        return self._timezone.get_observance(value.replace(tzinfo=None))

    def __str__(self) -> str:
        """A string representation of the timezone object."""
        return self._timezone.tz_id

    def __repr__(self) -> str:
        """A string representation of the timezone object."""
        return f"{self.__class__.__name__}({self._timezone.tz_id})"


class TimezoneModel(ComponentModel):
    """A parser of a calendar that just parses timezone data.

    This exists so that we can parse timezone information in a first pass then propagate
    that information down to child objects when parsing the rest of the calendar. This is
    so we can do one pass on parsing events and timezone information at once, rather than
    deferring to later.
    """

    timezones: list[Timezone] = Field(alias="vtimezone", default_factory=list)
    """Timezones associated with this calendar."""


def tzinfo_tz_id(tzinfo: datetime.tzinfo) -> str:
    """Return the RFC 5545 TZID string for a tzinfo."""
    return tzinfo.timezone.tz_id if isinstance(tzinfo, IcsTimezoneInfo) else str(tzinfo)


def build_tzinfos(timezones: list[Timezone]) -> dict[str, datetime.tzinfo]:
    """Build a TZID-to-tzinfo lookup map from parsed VTIMEZONE components."""
    extended = bool(get_parse_context().compat.extended_timezones)
    native_tzids = timezoneinfo.native_timezones()
    system_tzids = timezoneinfo.available_timezones(include_extended=extended)
    tzinfos: dict[str, datetime.tzinfo] = {}
    for timezone in timezones:
        if timezone.tz_id in native_tzids:
            continue
        if timezone.tz_id in system_tzids:
            try:
                tzinfos[timezone.tz_id] = timezoneinfo.read_tzinfo(
                    timezone.tz_id,
                    resolved_key_as_name=False,
                    extended=extended,
                )
            except timezoneinfo.TimezoneInfoError:
                tzinfos[timezone.tz_id] = IcsTimezoneInfo.from_timezone(timezone)
        else:
            tzinfos[timezone.tz_id] = IcsTimezoneInfo.from_timezone(timezone)
    return tzinfos
