"""Core RFC 5545 and RFC 7529 recurrence value types.

Kept free of Pydantic, `dateutil`, and `ical.types` imports so `ical.rrule`
remains a standalone lower layer that `ical.types.recur` can import without
circular dependencies.
"""

from __future__ import annotations

from collections.abc import Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import datetime
import enum
from typing import Protocol, Self, TypeVar

from ..exceptions import CalendarError, RecurrenceLimitExceededError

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
    """The occurrence value indicates the nth occurrence.
    Indicates the nth occurrence of a specific day within the MONTHLY or
    YEARLY "RRULE". For example +1 represents the first Monday of the
    month, or -1 represents the last Monday of the month.
    """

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
    """How to handle recurrence instances that do not exist in the calendar.

    See RFC 7529 §4.1. Only valid when the rule has an RSCALE part.
    """

    OMIT = "OMIT"
    """Drop instances that do not exist."""

    BACKWARD = "BACKWARD"
    """Move the instance to the previous valid date."""

    FORWARD = "FORWARD"
    """Move the instance to the next valid date."""

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


class Frequency(_CaseInsensitiveStrEnum):
    """Type of recurrence rule."""

    DAILY = "DAILY"
    """Repeating events based on an interval of a day or more."""

    WEEKLY = "WEEKLY"
    """Repeating events based on an interval of a week or more."""

    MONTHLY = "MONTHLY"
    """Repeating events based on an interval of a month or more."""

    YEARLY = "YEARLY"
    """Repeating events based on an interval of a year or more."""

    HOURLY = "HOURLY"
    """Repeating events based on an interval of an hour or more."""

    MINUTELY = "MINUTELY"
    """Repeating events based on an interval of a minute or more."""

    SECONDLY = "SECONDLY"
    """Repeating events based on an interval of a second or more."""

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


class CalendarRangeError(CalendarError):
    """Exception raised when a date is outside a calendar system's range.

    A recurring series that reaches the end of a calendar system's range ends
    there.
    """


@dataclass(frozen=True)
class CalendarDate:
    """A date in a calendar system."""

    year: int
    """Year number in the calendar system."""

    month: MonthValue
    """Month of the year, which may be a leap month."""

    day: int
    """Day of the month, starting at 1."""


class CalendarSystem(Protocol):
    """Converts dates between the Gregorian calendar and a calendar system.

    The engine relies on these guarantees: `months` raises `CalendarRangeError`
    for a year past the supported range, `from_calendar` returns a date for
    day 1 of every month that `months` lists, the month of `to_calendar` is
    one of `months(year)` for its year, and `from_calendar` inverts
    `to_calendar`. Methods may raise `CalendarRangeError` for other dates
    outside the range, which ends the series.
    """

    def to_calendar(self, day: datetime.date) -> CalendarDate:
        """Return the date in this calendar system for a Gregorian date."""

    def from_calendar(self, value: CalendarDate) -> datetime.date | None:
        """Return the Gregorian date, or None if the date does not exist."""

    def months(self, year: int) -> Sequence[MonthValue]:
        """Return the months of a year in order, including leap months."""

    def days_in_month(self, year: int, month: MonthValue) -> int:
        """Return the number of days in a month of a year."""


class RecurrenceBudget:
    """Mutable step budget shared across recurrence expansion in a context."""

    __slots__ = ("max_steps", "remaining")

    def __init__(self, max_steps: int) -> None:
        self.max_steps = max_steps
        self.remaining = max_steps

    def consume(self) -> None:
        """Consume one recurrence step or raise RecurrenceLimitExceededError."""
        if self.remaining <= 0:
            raise RecurrenceLimitExceededError(
                f"Recurrence expansion exceeded max_steps={self.max_steps}",
                max_steps=self.max_steps,
            )
        self.remaining -= 1


_RECURRENCE_BUDGET: ContextVar[RecurrenceBudget | None] = ContextVar(
    "ical_recurrence_budget", default=None
)


def current_recurrence_budget() -> RecurrenceBudget | None:
    """Return the active recurrence step budget, if any."""
    return _RECURRENCE_BUDGET.get()


@contextmanager
def max_recurrence_steps(max_steps: int) -> Generator[None]:
    """Bound the total number of recurrence steps evaluated within this block.

    Raises `RecurrenceLimitExceededError` once more than `max_steps`
    recurrence steps are evaluated inside the `with` block. Nested blocks
    enforce the tighter limit and charge consumed steps to the outer budget.
    """
    if max_steps < 0:
        raise ValueError(f"max_steps must be non-negative (got {max_steps})")
    parent = _RECURRENCE_BUDGET.get()
    effective = min(max_steps, parent.remaining) if parent is not None else max_steps
    budget = RecurrenceBudget(effective)
    token = _RECURRENCE_BUDGET.set(budget)
    try:
        yield
    finally:
        _RECURRENCE_BUDGET.reset(token)
        if parent is not None:
            parent.remaining -= effective - budget.remaining


@contextmanager
def suspend_recurrence_budget() -> Generator[None]:
    """Temporarily suspend the active recurrence budget (e.g. for VTIMEZONE rules)."""
    token = _RECURRENCE_BUDGET.set(None)
    try:
        yield
    finally:
        _RECURRENCE_BUDGET.reset(token)
