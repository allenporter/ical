"""Library for returning details about a timezone.

This package reads TZif timezone data from the same sources as zoneinfo,
checking the tzdata python package first and then falling back to the
system TZPATH.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar
import contextlib
import datetime
import logging
import os
import zoneinfo
from functools import cache
from importlib import resources

from . import extended_timezones
from .model import TimezoneInfo
from .tz_rule import Rule, RuleDate, RuleOccurrence, _add_clamped
from .tzif import read_tzif, read_tzif_rule

__all__ = [
    "TimezoneInfoError",
    "read",
    "read_rule",
    "native_timezones",
]

_T = TypeVar("_T")

_LOGGER = logging.getLogger(__name__)


class TimezoneInfoError(Exception):
    """Raised on error working with timezone information."""


@cache
def _read_system_timezones() -> set[str]:
    """Read and cache the set of system and tzdata timezones."""
    return zoneinfo.available_timezones()


@cache
def _find_tzfile(key: str) -> str | None:
    """Retrieve the path to a TZif file from a key."""
    for search_path in zoneinfo.TZPATH:
        filepath = os.path.join(search_path, key)
        if os.path.isfile(filepath):
            return filepath

    return None


@cache
def _read_tzdata_timezones() -> set[str]:
    """Returns the set of valid timezones from tzdata only."""
    try:
        with (
            resources.files("tzdata")
            .joinpath("zones")
            .open("r", encoding="utf-8") as zones_file
        ):
            return {line.strip() for line in zones_file.readlines()}
    except ModuleNotFoundError:
        return set()


def _iana_key_to_resource(key: str) -> tuple[str, str]:
    """Returns the package and resource file for the specified timezone."""
    if "/" not in key:
        return "tzdata.zoneinfo", key
    package_loc, resource = key.rsplit("/", 1)
    package = "tzdata.zoneinfo." + package_loc.replace("/", ".")
    return package, resource


def _resolve_extended_timezone(key: str, *, extended: bool) -> str:
    if extended and (target_timezone := extended_timezones.EXTENDED_TIMEZONES.get(key)):
        _LOGGER.debug("Using extended timezone: %s", target_timezone)
        return target_timezone
    return key


def _load_tzif(key: str, parser: Callable[[bytes], _T]) -> _T:
    """Load raw TZif bytes for a resolved key and parse them with parser."""
    if key not in _read_system_timezones() and key not in _read_tzdata_timezones():
        raise TimezoneInfoError(f"Unable to find timezone in system timezones: {key}")

    # Prefer tzdata package; fall back to local TZPATH if the zone or package is absent.
    (package, resource) = _iana_key_to_resource(key)
    try:
        with resources.files(package).joinpath(resource).open("rb") as tzdata_file:
            data = tzdata_file.read()
    except (ImportError, FileNotFoundError):
        pass
    else:
        try:
            return parser(data)
        except ValueError as err:
            raise TimezoneInfoError(f"Unable to load tzdata module: {key}") from err

    # Fallback to zoneinfo file on local disk
    tzfile = _find_tzfile(key)
    if tzfile is not None:
        with open(tzfile, "rb") as tzfile_file:
            try:
                return parser(tzfile_file.read())
            except ValueError as err:
                raise TimezoneInfoError(f"Unable to load tzdata file: {key}") from err

    raise TimezoneInfoError(f"Unable to find timezone data for {key}")


def read(key: str, *, extended: bool = False) -> TimezoneInfo:
    """Read the full TZif file (transitions, leap seconds, and rule) on demand.

    When `extended` is True, Windows/extended timezone aliases (such as
    `"Eastern Standard Time"`) are mapped to their canonical IANA name before
    loading TZif data. Unlike `read_rule` and `read_tzinfo`, full
    `TimezoneInfo` records are not preloaded at import time so the first call
    for a key may perform disk I/O.
    """
    _LOGGER.debug("Reading timezone: %s", key)
    return _read_cache(_resolve_extended_timezone(key, extended=extended))


@cache
def _read_cache(key: str) -> TimezoneInfo:
    return _load_tzif(key, read_tzif)


def read_rule(key: str, *, extended: bool = False) -> Rule | None:
    """Read the POSIX TZ footer rule for a timezone (preloaded on import).

    When `extended` is True, Windows/extended timezone aliases (such as
    `"Eastern Standard Time"`) are mapped to their canonical IANA name before
    looking up the rule.
    """
    _LOGGER.debug("Reading timezone rule: %s", key)
    return _read_rule_cache(_resolve_extended_timezone(key, extended=extended))


@cache
def _read_rule_cache(key: str) -> Rule | None:
    return _load_tzif(key, read_tzif_rule)


_ZERO = datetime.timedelta(0)


@cache
def _get_rule_date_transition(
    month: int,
    day_of_week: int,
    week_of_month: int,
    time: datetime.timedelta,
    year: int,
) -> datetime.datetime:
    """Compute and cache the transition date for a RuleDate in a given year."""
    dt_year = datetime.datetime(year, 1, 1)
    rule_date = RuleDate(
        month=month,
        day_of_week=day_of_week,
        week_of_month=week_of_month,
        time=time,
    )
    return next(iter(rule_date.as_rrule(dt_year)))


class TzInfo(datetime.tzinfo):
    """An implementation of tzinfo based on a TimezoneInfo for current TZ rules.

    This class is not as complete of an implementation of pythons zoneinfo rules as
    it currently ignores historical timezone information. Instead, it uses only the
    posix TZ rules that apply going forward only, but applies them for all time.

    Honors PEP 495 ``fold`` across DST fall-back folds and spring-forward gaps,
    and implements ``fromutc`` to set ``fold=1`` on repeated local times.
    """

    def __init__(self, rule: Rule, key: str | None = None) -> None:
        """Initialize TzInfo."""
        self._rule: Rule = rule
        self._key: str | None = key

    def __deepcopy__(self, memo: Any) -> TzInfo:
        """Return a deep copy of the timezone object."""
        return TzInfo(self._rule, key=self._key)

    @classmethod
    def from_timezoneinfo(
        cls, timezoneinfo: TimezoneInfo, key: str | None = None
    ) -> TzInfo:
        """Create a new instance of a TzInfo."""
        if not timezoneinfo.rule:
            raise ValueError("Unable to make TzInfo from TimezoneInfo, missing rule")
        return cls(timezoneinfo.rule, key=key)

    def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta:
        """Return offset of local time from UTC, as a timedelta object."""
        if not dt:
            return _ZERO
        result = self._rule.std.offset
        if dst_offset := self.dst(dt):
            result += dst_offset
        return result

    def tzname(self, dt: datetime.datetime | None) -> str | None:
        """Return the time zone name for the datetime as a sorting."""
        if dt is None:
            return None
        if self.dst(dt) and self._rule.dst:
            return self._rule.dst.name
        return self._rule.std.name

    def _dst_rule_parts(self) -> tuple[RuleOccurrence, RuleDate, RuleDate] | None:
        """Return (dst, dst_start, dst_end) when the rule defines RuleDate DST transitions."""
        if (
            self._rule.dst
            and isinstance(self._rule.dst_start, RuleDate)
            and isinstance(self._rule.dst_end, RuleDate)
        ):
            return self._rule.dst, self._rule.dst_start, self._rule.dst_end
        return None

    def dst(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
        """Return the daylight saving time (DST) adjustment, if applicable."""
        if dt is None:
            return None
        if (dst_parts := self._dst_rule_parts()) is None:
            return _ZERO
        dst_rule, dst_start_rule, dst_end_rule = dst_parts

        dst_start = _get_rule_date_transition(
            dst_start_rule.month,
            dst_start_rule.day_of_week,
            dst_start_rule.week_of_month,
            dst_start_rule.time,
            dt.year,
        )
        dst_end = _get_rule_date_transition(
            dst_end_rule.month,
            dst_end_rule.day_of_week,
            dst_end_rule.week_of_month,
            dst_end_rule.time,
            dt.year,
        )
        dt_naive = dt.replace(tzinfo=None)
        dst_offset = dst_rule.offset - self._rule.std.offset

        # Apply PEP 495 fold disambiguation across gaps and folds:
        # fold=0 uses the pre-transition offset; fold=1 uses the post-transition offset.
        if dt.fold == 0:
            eff_start = max(dst_start, _add_clamped(dst_start, dst_offset))
            eff_end = max(dst_end, _add_clamped(dst_end, -dst_offset))
        else:
            eff_start = min(dst_start, _add_clamped(dst_start, dst_offset))
            eff_end = min(dst_end, _add_clamped(dst_end, -dst_offset))

        if dst_start < dst_end:
            # Northern Hemisphere: DST is between start and end
            if eff_start <= dt_naive < eff_end:
                return dst_offset
        else:
            # Southern Hemisphere: DST wraps around year boundary
            # DST is active when NOT between end and start
            if not (eff_end <= dt_naive < eff_start):
                return dst_offset

        return _ZERO

    def fromutc(self, dt: datetime.datetime) -> datetime.datetime:
        """Convert a datetime with UTC wall fields and ``tzinfo=self`` to local time."""
        if not isinstance(dt, datetime.datetime):
            raise TypeError("fromutc() requires a datetime argument")
        if dt.tzinfo is not self:
            raise ValueError("dt.tzinfo is not self")
        if (dst_parts := self._dst_rule_parts()) is None:
            return (dt + self._rule.std.offset).replace(fold=0)
        dst_rule = dst_parts[0]

        off_first = max(self._rule.std.offset, dst_rule.offset)
        off_second = min(self._rule.std.offset, dst_rule.offset)
        local_first = (dt + off_first).replace(fold=0)
        if self.utcoffset(local_first) == off_first:
            return local_first

        local_second = dt + off_second
        fold = 1 if self.utcoffset(local_second.replace(fold=0)) != off_second else 0
        return local_second.replace(fold=fold)

    def __str__(self) -> str:
        """Return the string representation of the timezone."""
        if self._key:
            return self._key
        return self._rule.std.name

    def __repr__(self) -> str:
        """Return the string representation of the timezone."""
        if self._rule.dst is not None:
            return f"TzInfo({self._rule.std.name}, {self._rule.dst.name})"
        return f"TzInfo({self._rule.std.name})"


def read_tzinfo(
    key: str,
    resolved_key_as_name: bool = True,
    *,
    extended: bool = False,
) -> TzInfo:
    """Create a `TzInfo` from preloaded TZif footer rules for the given timezone key.

    When `extended` is True, Windows/extended timezone aliases are mapped to
    their canonical IANA name before loading TZif data. When
    `resolved_key_as_name` is True, the returned `TzInfo` uses that resolved
    IANA name for `str(tz)`; when False, it preserves the original `key`.
    """
    resolved_key = _resolve_extended_timezone(key, extended=extended)
    if (rule := _read_rule_cache(resolved_key)) is None:
        raise TimezoneInfoError(f"Unable create TzInfo: {key}")
    return TzInfo(rule, key=resolved_key if resolved_key_as_name else key)


def resolve_tzinfo(
    key: str,
    allow_invalid: bool = False,
    *,
    extended: bool = False,
) -> datetime.tzinfo | None:
    """Resolve a timezone string into a tzinfo object (using system ZoneInfo or local tzif).

    When `extended` is True, Windows/extended timezone aliases are mapped to
    their canonical IANA key before trying `zoneinfo.ZoneInfo` so callers
    receive a historically accurate `ZoneInfo` whenever available.

    If the timezone key is invalid or unresolvable, returns `None` when
    `allow_invalid` is True, and raises `TimezoneInfoError` otherwise.
    """
    resolved_key = _resolve_extended_timezone(key, extended=extended)
    try:
        return zoneinfo.ZoneInfo(resolved_key)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        try:
            return read_tzinfo(resolved_key)
        except TimezoneInfoError as err:
            if allow_invalid:
                return None
            raise TimezoneInfoError(f"Unable to resolve timezone: {key}") from err


@cache
def _extended_timezones() -> set[str]:
    """Return the set of extended timezones."""
    return set(extended_timezones.EXTENDED_TIMEZONES.keys())


def native_timezones() -> set[str]:
    """Return the set of native system and tzdata timezones (excluding extended timezones)."""
    result = set(_read_system_timezones())
    result |= _read_tzdata_timezones()
    return result


def available_timezones(*, include_extended: bool = False) -> set[str]:
    """Return a set of all available timezones.

    This includes system timezones, tzdata timezones, and extended timezones
    when `include_extended` is True.
    """
    result = native_timezones()
    if include_extended:
        result |= _extended_timezones()
    return result


# Preload all timezone POSIX rules on import so async callers running calendar
# operations on an event loop never hit blocking disk I/O at runtime. Only the
# footer Rule is cached here rather than full TimezoneInfo records to avoid
# retaining ~28k unused historical Transition objects in memory.
for key in native_timezones():
    with contextlib.suppress(TimezoneInfoError):
        read_rule(key)
