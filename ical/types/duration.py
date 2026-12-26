"""Library for parsing and encoding DURATION values."""

from __future__ import annotations

import datetime
import re
from typing import Any, Self, overload

from ical.parse_context import get_parse_context
from ical.parsing.property import ParsedProperty
from ical.util import is_aware, resolve_dst_gap, shift_wall_clock

from .data_types import DATA_TYPE

DATE_PART = r"(\d+)D"
TIME_PART = r"T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?"
DATETIME_PART = f"(?:{DATE_PART})?(?:{TIME_PART})?"
WEEKS_PART = r"(?:(\d+)W)?"
DURATION_REGEX = re.compile(f"([-+]?)P(?:{WEEKS_PART}{DATETIME_PART})$")

COMPAT_DATE_PART = r"(?:-?(\d+))D"
COMPAT_TIME_PART = r"(?:T)?(?:-?(\d+)H)?(?:-?(\d+)M)?(?:-?(\d+)S)?"
COMPAT_DATETIME_PART = f"(?:{COMPAT_DATE_PART})?(?:{COMPAT_TIME_PART})?"
COMPAT_WEEKS_PART = r"(?:-?(\d+)W)?"
COMPAT_DURATION_REGEX = re.compile(
    f"([-+]?)P(?:{COMPAT_WEEKS_PART}{COMPAT_DATETIME_PART})$"
)


class Duration(datetime.timedelta):
    """An RFC 5545 `DURATION` that preserves nominal calendar days and exact elapsed seconds.

    Python's `datetime.timedelta` collapses days and hours into the same value
    (`timedelta(days=1) == timedelta(hours=24)`), which loses the RFC 5545 §3.3.6
    distinction between nominal durations and exact elapsed durations across
    daylight-saving transitions:

    - **Nominal days** (`P1D`, `P1W`) follow the local calendar. Adding `P1D`
      across a spring-forward transition spans 23 elapsed hours, and across a
      fall-back transition spans 25 elapsed hours, landing on the same local
      wall-clock time the next day.
    - **Exact elapsed seconds** (`PT24H`, `PT2H`, `PT30M`) measure physical
      elapsed time in UTC. Adding `PT24H` always spans 24 elapsed hours, even
      when the local clock shifts forward or backward.
    - **Combined durations** (`P1DT2H`) add `nominal_days` in local wall-clock
      time first, then `elapsed_seconds` in UTC.

    `Duration` subclasses `datetime.timedelta`, so callers expecting a
    `timedelta` (`isinstance(..., timedelta)`, comparisons, hashing, and
    arithmetic) continue to work. Plain `datetime.timedelta` values passed to
    `add_duration` are treated as pure exact elapsed time.
    """

    __slots__ = ("elapsed_seconds", "has_time_part", "nominal_days")

    nominal_days: int
    """Signed count of nominal calendar days (weeks * 7 + days).

    Added first in local wall-clock time when evaluating a duration with
    `add_duration`, so each day follows the calendar across DST transitions
    (23 hours on spring-forward, 25 hours on fall-back).
    """

    elapsed_seconds: int
    """Signed count of exact elapsed seconds (hours * 3600 + minutes * 60 + seconds).

    Added second in UTC after `nominal_days`, always measuring exact physical
    elapsed time regardless of DST transitions.
    """

    has_time_part: bool
    """Whether the duration carried an RFC 5545 time part (`T...`).

    Used to distinguish `dur-day`/`dur-week` values (`P1D`, `P0D`) from
    `dur-time` or mixed values (`PT24H`, `P1DT0H`, `PT0S`) for `VALUE=DATE`
    validation (RFC 5545 §3.8.2.5) and lossless `.ics` serialization.
    """

    def __new__(
        cls,
        nominal_days: int = 0,
        elapsed_seconds: int = 0,
        has_time_part: bool | None = None,
    ) -> Self:
        """Create a `Duration` from nominal calendar days and exact elapsed seconds.

        Args:
            nominal_days: Signed calendar days (weeks * 7 + days) to add in
                local wall-clock time.
            elapsed_seconds: Signed exact seconds to add in UTC after
                `nominal_days`. Must not have the opposite sign of
                `nominal_days`.
            has_time_part: Whether the duration includes a `T...` time part.
                Defaults to `elapsed_seconds != 0`; cannot be `False` when
                `elapsed_seconds` is non-zero.

        Raises:
            TypeError: If `nominal_days` or `elapsed_seconds` is not an `int`
                (booleans are rejected).
            ValueError: If `nominal_days` and `elapsed_seconds` have opposite
                signs, or `has_time_part` is `False` with non-zero
                `elapsed_seconds`.
        """
        if (
            isinstance(nominal_days, bool)
            or not isinstance(nominal_days, int)
            or isinstance(elapsed_seconds, bool)
            or not isinstance(elapsed_seconds, int)
        ):
            raise TypeError("nominal_days and elapsed_seconds must be int values")
        if (nominal_days > 0 and elapsed_seconds < 0) or (
            nominal_days < 0 and elapsed_seconds > 0
        ):
            raise ValueError(
                "nominal_days and elapsed_seconds must not have opposite signs"
            )
        if has_time_part is None:
            has_time_part = elapsed_seconds != 0
        elif elapsed_seconds != 0 and not has_time_part:
            raise ValueError("has_time_part cannot be False when elapsed_seconds != 0")
        obj = super().__new__(cls, days=nominal_days, seconds=elapsed_seconds)
        obj.nominal_days = nominal_days
        obj.elapsed_seconds = elapsed_seconds
        obj.has_time_part = has_time_part
        return obj

    def __neg__(self) -> Duration:
        return Duration(-self.nominal_days, -self.elapsed_seconds, self.has_time_part)

    def __pos__(self) -> Duration:
        return self

    def __abs__(self) -> Duration:
        if self.nominal_days < 0 or self.elapsed_seconds < 0:
            return -self
        return self

    def __mul__(self, other: Any) -> Any:
        if isinstance(other, int) and not isinstance(other, bool):
            return Duration(
                self.nominal_days * other,
                self.elapsed_seconds * other,
                self.has_time_part,
            )
        return super().__mul__(other)

    def __rmul__(self, other: Any) -> Any:
        if isinstance(other, int) and not isinstance(other, bool):
            return Duration(
                self.nominal_days * other,
                self.elapsed_seconds * other,
                self.has_time_part,
            )
        return super().__rmul__(other)

    def __reduce_ex__(self, protocol: Any) -> tuple[Any, ...]:
        return (
            type(self),
            (self.nominal_days, self.elapsed_seconds, self.has_time_part),
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}("
            f"nominal_days={self.nominal_days}, "
            f"elapsed_seconds={self.elapsed_seconds}, "
            f"has_time_part={self.has_time_part})"
        )


@overload
def add_duration(
    start: datetime.datetime,
    duration: datetime.timedelta,
    tzinfo: datetime.tzinfo | None = None,
) -> datetime.datetime: ...


@overload
def add_duration(
    start: datetime.date,
    duration: datetime.timedelta,
    tzinfo: datetime.tzinfo | None = None,
) -> datetime.date: ...


def add_duration(
    start: datetime.date | datetime.datetime,
    duration: datetime.timedelta,
    tzinfo: datetime.tzinfo | None = None,
) -> datetime.date | datetime.datetime:
    """Add a duration to start, honoring RFC 5545 §3.3.6 across DST transitions.

    For `Duration` values, nominal calendar days are added first in local
    wall-clock time (folding spring-forward gaps forward) and exact elapsed
    seconds are added second in UTC. Plain `datetime.timedelta` values are
    added as exact elapsed time.

    When `start` is a floating (naive) `datetime` and `tzinfo` is provided,
    `start` is anchored in `tzinfo` before adding the duration and the
    resulting timezone-aware `datetime` is returned.
    """
    if not isinstance(start, datetime.datetime):
        return start + duration
    if is_aware(start):
        eff_tz: datetime.tzinfo | None = start.tzinfo
        cur = start
    elif tzinfo is not None:
        eff_tz = tzinfo
        cur = resolve_dst_gap(start.replace(tzinfo=tzinfo))
    else:
        eff_tz = None
        cur = start

    if isinstance(duration, Duration):
        if duration.nominal_days:
            cur = shift_wall_clock(
                cur,
                datetime.timedelta(days=duration.nominal_days),
                None,
                eff_tz,
                fold=0,
            )
        if duration.elapsed_seconds:
            elapsed = datetime.timedelta(seconds=duration.elapsed_seconds)
            if eff_tz is not None:
                cur = (cur.astimezone(datetime.UTC) + elapsed).astimezone(eff_tz)
            else:
                cur = cur + elapsed
        return cur

    if eff_tz is not None:
        return (cur.astimezone(datetime.UTC) + duration).astimezone(eff_tz)
    return cur + duration


def _format_duration_parts(days: int, seconds: int, *, negative: bool) -> str:
    """Format non-zero duration day/second counts as an RFC 5545 DURATION string."""
    parts = ["-"] if negative else []
    parts.append("P")
    # RFC 5545 §3.3.6: dur-week cannot be combined with dur-date / dur-time.
    if days > 0 and days % 7 == 0 and seconds == 0:
        parts.append(f"{days // 7}W")
        return "".join(parts)
    if days > 0:
        parts.append(f"{days}D")
    if seconds != 0:
        parts.append("T")
        hours, rem = divmod(seconds, 3600)
        minutes, secs = divmod(rem, 60)
        if hours != 0:
            parts.append(f"{hours}H")
        if minutes != 0:
            parts.append(f"{minutes}M")
        if secs != 0:
            parts.append(f"{secs}S")
    return "".join(parts)


@DATA_TYPE.register("DURATION")
class DurationEncoder:
    """Class that can encode DURATION values."""

    @classmethod
    def __property_type__(cls) -> type:
        return datetime.timedelta

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> datetime.timedelta:
        """Parse an RFC 5545 DURATION value into a `Duration` (a `timedelta` subclass).

        Accepts bare `"P"` as `datetime.timedelta(0)` for backwards
        compatibility.
        """
        if not isinstance(prop, ParsedProperty):
            raise ValueError(f"Expected ParsedProperty but was {prop}")
        if prop.value == "P":
            # Older versions of ical (<= 14.3.1) serialized timedelta(0) as bare "P" (#702).
            # Accept it by default as plain timedelta(0) so persisted .ics files continue
            # to load (including DATE components) while re-serializing as "PT0S".
            return datetime.timedelta(0)
        compat_enabled = get_parse_context().compat.duration
        match = DURATION_REGEX.fullmatch(prop.value)
        if not match and compat_enabled:
            match = COMPAT_DURATION_REGEX.fullmatch(prop.value)
        if not match:
            raise ValueError(f"Expected value to match DURATION pattern: {prop.value}")
        sign, weeks, days, hours, minutes, seconds = match.groups()
        # In compat mode, tolerate a trailing 'T' after a date part (e.g. -P1DT)
        # and repeated '-' signs on components of a negative duration (e.g.
        # -P0DT-8H-30M), but reject -P, +P, PT, -PT, +PT, or '-' inside a
        # positive duration (exact legacy bare 'P' is handled above).
        if (
            not any((weeks, days, hours, minutes, seconds))
            or (
                not compat_enabled
                and "T" in prop.value
                and not any((hours, minutes, seconds))
            )
            or (sign != "-" and "-" in prop.value[1:])
        ):
            raise ValueError(f"Expected value to match DURATION pattern: {prop.value}")
        sign_mult = -1 if sign == "-" else 1
        nominal_days = sign_mult * (int(weeks or 0) * 7 + int(days or 0))
        elapsed_seconds = sign_mult * (
            int(hours or 0) * 3600 + int(minutes or 0) * 60 + int(seconds or 0)
        )
        has_time_part = "T" in prop.value or any((hours, minutes, seconds))
        try:
            return Duration(nominal_days, elapsed_seconds, has_time_part)
        except OverflowError as err:
            raise ValueError(f"Duration value out of range: {prop.value}") from err

    @classmethod
    def __encode_property_json__(cls, duration: datetime.timedelta) -> str:
        """Serialize a time delta or Duration as a DURATION ICS value."""
        if isinstance(duration, Duration):
            if duration.nominal_days == 0 and duration.elapsed_seconds == 0:
                return "PT0S" if duration.has_time_part else "P0D"
            return _format_duration_parts(
                abs(duration.nominal_days),
                abs(duration.elapsed_seconds),
                negative=duration.nominal_days < 0 or duration.elapsed_seconds < 0,
            )
        if duration == datetime.timedelta(0):
            return "PT0S"
        negative = duration < datetime.timedelta(0)
        if negative:
            duration = -duration
        return _format_duration_parts(
            duration.days, duration.seconds, negative=negative
        )

    @classmethod
    def __encode_property__(cls, value: Any) -> ParsedProperty | None:
        """Encode a datetime.timedelta into a ParsedProperty."""
        if not isinstance(value, datetime.timedelta):
            return None
        return ParsedProperty(name="", value=cls.__encode_property_json__(value))
