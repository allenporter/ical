"""Core RFC 5545 and RFC 7529 recurrence value types.

Kept free of Pydantic, `dateutil`, and `ical.types` imports so `ical.rrule`
remains a standalone lower layer that `ical.types.recur` and `ical.rscale`
can import without circular dependencies.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
import datetime
import enum
from typing import Protocol, Self, TypeVar

from ..exceptions import CalendarError

_T = TypeVar("_T")


class SeekableIterable(Iterable[_T]):
    """An iterable that supports fast-forwarding past a lower bound.

    `iter_after` is a conservative optimization hint: implementations may
    skip historical items known to end on or before `cutoff`, while still
    yielding some earlier items when exact bounds cannot be determined ahead
    of time. `cutoff` may carry any `tzinfo` (including `datetime.UTC`)
    or be naive for floating streams. Callers must still apply their own range
    predicates.
    """

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[_T]:
        """Return an iterator guaranteed to include all items ending after `cutoff`."""
        raise NotImplementedError


class _CaseInsensitiveStrEnum(enum.StrEnum):
    """StrEnum matching values case-insensitively per RFC 5545."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        if not isinstance(value, str):
            return None
        upper_val = value.upper()
        for member in cls:
            if member.value == upper_val:
                return member
        return None


class Weekday(_CaseInsensitiveStrEnum):
    """Corresponds to a day of the week."""

    weekday_num: int
    """Python `datetime.date.weekday()` integer (0 = Monday .. 6 = Sunday)."""

    def __new__(cls, value: str, weekday_num: int) -> Self:
        """Create a Weekday enum member carrying both its RFC 5545 code and int."""
        obj = str.__new__(cls, value)
        obj._value_ = value
        obj.weekday_num = weekday_num
        return obj

    SUNDAY = ("SU", 6)
    MONDAY = ("MO", 0)
    TUESDAY = ("TU", 1)
    WEDNESDAY = ("WE", 2)
    THURSDAY = ("TH", 3)
    FRIDAY = ("FR", 4)
    SATURDAY = ("SA", 5)

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


@dataclass
class WeekdayValue:
    """Holds a weekday value and optional occurrence value."""

    weekday: Weekday
    """Day of the week value."""

    occurrence: int | None = None
    """The occurrence value indicates the nth occurrence."""

    def __post_init__(self) -> None:
        """Validate properties."""
        if self.occurrence is not None and (
            self.occurrence < -53 or self.occurrence > 53 or self.occurrence == 0
        ):
            raise ValueError(
                f"Weekday occurrence must be between -53 and 53 (excluding 0): {self.occurrence}"
            )

    def __str__(self) -> str:
        """Return the WeekdayValue as an encoded string."""
        return f"{self.occurrence or ''}{self.weekday}"


@dataclass(frozen=True)
class MonthValue:
    """Holds a BYMONTH value that may name a leap month (RFC 7529 `monthnum`)."""

    month: int
    """Month number, starting at 1. Its upper bound depends on the calendar."""

    leap: bool = False
    """True when the month is a leap month, written with an `L` suffix."""

    def __post_init__(self) -> None:
        """Validate properties."""
        if self.month < 1:
            raise ValueError(f"Month must be at least 1: {self.month}")

    def __str__(self) -> str:
        """Return the MonthValue as an encoded string."""
        return f"{self.month}{'L' if self.leap else ''}"


class Skip(_CaseInsensitiveStrEnum):
    """How to handle recurrence instances that do not exist in the calendar."""

    OMIT = "OMIT"
    BACKWARD = "BACKWARD"
    FORWARD = "FORWARD"

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


class Frequency(_CaseInsensitiveStrEnum):
    """Type of recurrence rule."""

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    YEARLY = "YEARLY"
    HOURLY = "HOURLY"
    MINUTELY = "MINUTELY"
    SECONDLY = "SECONDLY"

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


class CalendarRangeError(CalendarError):
    """Exception raised when a date is outside a calendar system's range."""


@dataclass(frozen=True)
class CalendarDate:
    """A date in a non-Gregorian calendar system."""

    year: int
    month: MonthValue
    day: int


class CalendarSystem(Protocol):
    """Converts dates between the Gregorian calendar and a calendar system."""

    def to_calendar(self, day: datetime.date) -> CalendarDate:
        """Return the date in this calendar system for a Gregorian date."""

    def from_calendar(self, value: CalendarDate) -> datetime.date | None:
        """Return the Gregorian date, or None if the date does not exist."""

    def months(self, year: int) -> Sequence[MonthValue]:
        """Return the months of a year in order, including leap months."""

    def days_in_month(self, year: int, month: MonthValue) -> int:
        """Return the number of days in a month of a year."""
