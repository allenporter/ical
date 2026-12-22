"""Utility methods used by multiple components."""

from __future__ import annotations

from collections.abc import Sequence
import datetime
from importlib import metadata
from typing import Any, overload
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


def to_utc(value: datetime.datetime) -> datetime.datetime:
    """Convert a timezone-aware datetime to UTC."""
    if value.tzinfo is datetime.UTC:
        return value
    if value.tzinfo is None or (
        not isinstance(value.tzinfo, zoneinfo.ZoneInfo | datetime.timezone)
        and value.utcoffset() is None
    ):
        raise ValueError(f"Datetime did not have a timezone: {value}")
    return value.astimezone(datetime.UTC)


def elapsed_duration(
    start: datetime.date | datetime.datetime,
    end: datetime.date | datetime.datetime,
) -> datetime.timedelta:
    """Return elapsed duration between start and end, honoring DST transitions.

    Python's ``end - start`` uses wall-clock arithmetic when both datetimes
    share the same ``tzinfo``, which drifts by the DST offset across spring-
    forward and fall-back transitions. Converting aware datetimes to UTC
    computes the exact elapsed duration.
    """
    if (
        isinstance(start, datetime.datetime)
        and isinstance(end, datetime.datetime)
        and start.tzinfo is not None
        and end.tzinfo is not None
    ):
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

    Python's ``start + duration`` uses wall-clock arithmetic on aware
    datetimes, which can land inside a spring-forward gap or drift by the DST
    offset across transitions. Adding in UTC and converting back preserves the
    exact elapsed duration and target timezone.
    """
    if isinstance(start, datetime.datetime) and start.tzinfo is not None:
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
    (``fold=0``) or the second pass (``fold=1``), so parsed times default to
    the first pass. For an event that starts during the first pass and ends
    during the second (e.g., 01:45 -> 01:15), parsing both as the first pass
    makes ``end`` look earlier than ``start``.

    If ``end`` is earlier than ``start`` in UTC, falls in a repeated fall-back
    hour, and moving it to the second pass (``fold=1``) puts it at or after
    ``start``, return ``end.replace(fold=1)``. Otherwise return ``end``
    unchanged.
    """
    if (
        not isinstance(start, datetime.datetime)
        or not isinstance(end, datetime.datetime)
        or start.tzinfo is None
        or end.tzinfo is None
        or end.fold != 0
    ):
        return end
    if to_utc(end) >= to_utc(start):
        return end
    end_fold1 = end.replace(fold=1)
    if end_fold1.utcoffset() != end.utcoffset() and to_utc(end_fold1) >= to_utc(start):
        return end_fold1
    return end


@overload
def parse_date_and_datetime(value: None) -> None: ...


@overload
def parse_date_and_datetime(value: str | datetime.date) -> datetime.date: ...


def parse_date_and_datetime(value: str | datetime.date | None) -> datetime.date | None:
    """Coerce str into date and datetime value."""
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
