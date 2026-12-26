"""Utility methods used by multiple components."""

from __future__ import annotations

from collections.abc import Sequence
import datetime
from importlib import metadata
from typing import Any, TypeGuard, overload
import uuid
import zoneinfo

__all__ = [
    "dtstamp_factory",
    "uid_factory",
    "prodid_factory",
]


MIDNIGHT = datetime.time()
PRODID = "github.com/allenporter/ical"
VERSION = metadata.version("ical")


def dtstamp_factory() -> datetime.datetime:
    """Factory method for new event timestamps to facilitate mocking."""
    return datetime.datetime.now(tz=datetime.UTC)


def uid_factory() -> str:
    """Factory method for new uids to facilitate mocking."""
    return str(uuid.uuid4())


def prodid_factory() -> str:
    """Return the ical version to facilitate mocking."""
    return f"-//{PRODID}//{VERSION}//EN"


def local_timezone() -> datetime.tzinfo:
    """Get the local timezone to use when converting date to datetime."""
    if local_tz := datetime.datetime.now().astimezone().tzinfo:
        return local_tz
    return datetime.UTC


def normalize_datetime(
    value: datetime.date | datetime.datetime, tzinfo: datetime.tzinfo | None = None
) -> datetime.datetime:
    """Convert date or datetime to a value that can be used for comparison."""
    if not isinstance(value, datetime.datetime):
        value = datetime.datetime.combine(value, MIDNIGHT)
    if value.tzinfo is None:
        if tzinfo is None:
            tzinfo = local_timezone()
        value = value.replace(tzinfo=tzinfo)
    return value


def is_aware(dt: datetime.datetime | datetime.date) -> TypeGuard[datetime.datetime]:
    """Return True if dt is a timezone-aware datetime."""
    return (
        isinstance(dt, datetime.datetime)
        and dt.tzinfo is not None
        and dt.utcoffset() is not None
    )


def to_utc(value: datetime.datetime) -> datetime.datetime:
    """Convert a timezone-aware datetime to UTC."""
    if value.tzinfo is datetime.UTC:
        return value
    if value.tzinfo is None or (
        not isinstance(value.tzinfo, zoneinfo.ZoneInfo | datetime.timezone)
        and value.utcoffset() is None
    ):
        raise ValueError(f"Datetime did not have a timezone: {value}")
    try:
        return value.astimezone(datetime.UTC)
    except OverflowError as err:
        raise ValueError(
            f"Datetime out of range when converted to UTC: {value}"
        ) from err


def try_to_utc(dt: datetime.datetime) -> datetime.datetime | None:
    """Convert an aware datetime to UTC, returning None for naive, invalid, or out-of-range values."""
    try:
        return to_utc(dt)
    except ValueError:
        return None


def comparable_in_series(
    val: datetime.date | datetime.datetime,
    tzinfo: datetime.tzinfo | None,
) -> datetime.datetime:
    """Convert a date/datetime into a comparable datetime for a series's timezone.

    Unlike `normalize_datetime`, this never consults the host's
    `local_timezone()`:
    - When `tzinfo` is provided (zoned series): dates become midnight in
      `tzinfo`, naive datetimes attach `tzinfo`, and all values convert to
      UTC.
    - When `tzinfo` is `None` (floating or all-day series): dates become
      naive midnight and datetimes strip any `tzinfo` so comparisons stay in
      local wall-clock space without DST distortion.
    """
    if not isinstance(val, datetime.datetime):
        val = datetime.datetime.combine(val, MIDNIGHT)
    if tzinfo is not None:
        if val.tzinfo is None:
            val = val.replace(tzinfo=tzinfo)
        return to_utc(val)
    return val.replace(tzinfo=None)


@overload
def resolve_dst_gap(dt: datetime.datetime) -> datetime.datetime: ...


@overload
def resolve_dst_gap(dt: datetime.date) -> datetime.date: ...


def resolve_dst_gap(
    dt: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Resolve a non-existent spring-forward DST gap time per RFC 5545 §3.3.5.

    In PEP 495, a local wall time inside a spring-forward gap has
    `utcoffset(fold=1) > utcoffset(fold=0)` (the skipped offset delta).
    Shifting forward by that delta yields the valid post-transition local time
    representing the same UTC instant (e.g. 02:30 -> 03:30 EDT). Valid local
    times — including ambiguous fall-back `fold=0`/`fold=1` times where
    `off1 < off0` — are returned unchanged.
    """
    if not isinstance(dt, datetime.datetime):
        return dt
    tz = dt.tzinfo
    if tz is None or isinstance(tz, datetime.timezone):
        return dt
    off0 = dt.replace(fold=0).utcoffset()
    off1 = dt.replace(fold=1).utcoffset()
    if off0 is not None and off1 is not None and off1 > off0:
        return dt.replace(fold=0) + (off1 - off0)
    return dt


@overload
def shift_wall_clock(
    val: datetime.datetime,
    delta: datetime.timedelta,
    source_tz: datetime.tzinfo | None,
    target_tz: datetime.tzinfo | None,
    *,
    fold: int | None = None,
) -> datetime.datetime: ...


@overload
def shift_wall_clock(
    val: datetime.date,
    delta: datetime.timedelta,
    source_tz: datetime.tzinfo | None,
    target_tz: datetime.tzinfo | None,
    *,
    fold: int | None = None,
) -> datetime.date: ...


def shift_wall_clock(
    val: datetime.date | datetime.datetime,
    delta: datetime.timedelta,
    source_tz: datetime.tzinfo | None,
    target_tz: datetime.tzinfo | None,
    *,
    fold: int | None = None,
) -> datetime.date | datetime.datetime:
    """Shift a date or datetime by `delta` in local wall-clock coordinates.

    When `val` is timezone-aware and `source_tz` is provided, `val` is
    projected into `source_tz` before extracting its local wall clock. If
    `target_tz` is provided, it is attached to the shifted wall time and any
    spring-forward DST gap is resolved forward. Pass `fold` explicitly to pin
    PEP 495 `fold` (0 or 1); pass `None` to preserve the projected
    datetime's `fold`.
    """
    if not isinstance(val, datetime.datetime):
        return val + delta
    base = val.astimezone(source_tz) if is_aware(val) and source_tz is not None else val
    eff_fold = base.fold if fold is None else fold
    shifted_naive = base.replace(tzinfo=None) + delta
    if target_tz is not None:
        return resolve_dst_gap(shifted_naive.replace(tzinfo=target_tz, fold=eff_fold))
    return shifted_naive


def elapsed_duration(
    start: datetime.date | datetime.datetime,
    end: datetime.date | datetime.datetime,
) -> datetime.timedelta:
    """Return elapsed duration between start and end, honoring DST transitions.

    Python's `end - start` uses wall-clock arithmetic when both datetimes
    share the same `tzinfo`, which drifts by the DST offset across spring-
    forward and fall-back transitions. Converting aware datetimes to UTC
    computes the exact elapsed duration.
    """
    if is_aware(start) and is_aware(end):
        return end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC)
    return end - start


@overload
def add_elapsed_duration(
    start: datetime.datetime,
    duration: datetime.timedelta,
) -> datetime.datetime: ...


@overload
def add_elapsed_duration(
    start: datetime.date,
    duration: datetime.timedelta,
) -> datetime.date: ...


def add_elapsed_duration(
    start: datetime.date | datetime.datetime,
    duration: datetime.timedelta,
) -> datetime.date | datetime.datetime:
    """Add an elapsed duration to start, honoring DST transitions.

    Python's `start + duration` uses wall-clock arithmetic on aware
    datetimes, which can land inside a spring-forward gap or drift by the DST
    offset across transitions. Adding in UTC and converting back preserves the
    exact elapsed duration and target timezone.
    """
    if is_aware(start):
        return (start.astimezone(datetime.UTC) + duration).astimezone(start.tzinfo)
    return start + duration


@overload
def disambiguate_fall_back_end(
    start: datetime.datetime,
    end: datetime.datetime,
) -> datetime.datetime: ...


@overload
def disambiguate_fall_back_end(
    start: datetime.date | datetime.datetime,
    end: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime: ...


def disambiguate_fall_back_end(
    start: datetime.date | datetime.datetime,
    end: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Resolve an ambiguous end time across a daylight-saving fall-back.

    When clocks fall back (for example, 01:00-01:59 happens twice), iCalendar
    local timestamps have no way to say whether a time refers to the first pass
    (`fold=0`) or the second pass (`fold=1`), so parsed times default to
    the first pass. For an event that starts during the first pass and ends
    during the second (e.g., 01:45 -> 01:15), parsing both as the first pass
    makes `end` look earlier than `start`.

    If `end` is earlier than `start` in UTC, falls in a repeated fall-back
    hour, and moving it to the second pass (`fold=1`) puts it at or after
    `start`, return `end.replace(fold=1)`. Otherwise return `end`
    unchanged.
    """
    if not is_aware(start) or not is_aware(end) or end.fold != 0:
        return end
    if to_utc(end) >= to_utc(start):
        return end
    end_fold1 = end.replace(fold=1)
    if end_fold1.utcoffset() != end.utcoffset() and to_utc(end_fold1) >= to_utc(start):
        return end_fold1
    return end


def is_ambiguous_fold1(value: datetime.datetime) -> bool:
    """Return True if value has fold=1 with a different UTC offset than fold=0."""
    return (
        value.fold == 1
        and (offset := value.utcoffset()) is not None
        and value.replace(fold=0).utcoffset() != offset
    )


@overload
def parse_date_and_datetime(value: None) -> None: ...


@overload
def parse_date_and_datetime(
    value: str | datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime: ...


def parse_date_and_datetime(
    value: str | datetime.date | datetime.datetime | None,
) -> datetime.date | datetime.datetime | None:
    """Coerce str into date or datetime value."""
    if not isinstance(value, str):
        return value
    if "T" in value or " " in value:
        return datetime.datetime.fromisoformat(value)
    return datetime.date.fromisoformat(value)


def parse_date_and_datetime_list(
    values: Sequence[str | datetime.date | datetime.datetime],
) -> list[datetime.date | datetime.datetime]:
    """Coerce list[str] into list[date | datetime] values."""
    return [parse_date_and_datetime(val) for val in values]


def parse_rdate_list(
    values: Sequence[Any],
) -> list[Any]:
    """Coerce list[str] into list[date | datetime | Period] values."""
    results: list[Any] = []
    for val in values:
        if isinstance(val, str) and "/" in val:
            # A solidus character '/' indicates a PERIOD value type (e.g. start/end or start/duration).
            # We wrap it in a dict so that Pydantic validates it as a Period model.
            results.append({"value": val})
        else:
            results.append(parse_date_and_datetime(val))
    return results
