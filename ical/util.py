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
    if not values:
        return []
    return [
        (
            datetime.datetime.fromisoformat(val)
            if "T" in val or " " in val
            else datetime.date.fromisoformat(val)
        )
        if isinstance(val, str)
        else val
        for val in values
    ]


def parse_rdate_list(
    values: Sequence[Any],
) -> list[Any]:
    """Coerce list[str] into list[date | datetime | Period] values."""
    if not values:
        return []
    results: list[Any] = []
    for val in values:
        if not isinstance(val, str):
            results.append(val)
        elif "/" in val:
            # A solidus character '/' indicates a PERIOD value type (e.g. start/end or start/duration).
            # We wrap it in a dict so that Pydantic validates it as a Period model.
            results.append({"value": val})
        elif "T" in val or " " in val:
            results.append(datetime.datetime.fromisoformat(val))
        else:
            results.append(datetime.date.fromisoformat(val))
    return results
