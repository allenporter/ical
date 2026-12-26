"""Tests for the built-in RSCALE calendar systems."""

from __future__ import annotations

import datetime
import warnings

import pytest
from convertdate import hebrew

from ical.rscale.calendars import (
    CalendarDate,
    CalendarRangeError,
    GregorianCalendar,
    HebrewCalendar,
    get_calendar_system,
)
from ical.types.recur import MonthValue

# convertdate's own Hebrew conversion uses a deprecated helper internally.
pytestmark = pytest.mark.filterwarnings(
    "ignore:month_days is deprecated:DeprecationWarning"
)


def _rfc_hebrew_date(day: datetime.date) -> CalendarDate:
    """Convert a Gregorian date with convertdate, using RFC 7529 month numbers.

    convertdate numbers months from Nisan (1) to Adar II (13), while RFC 7529
    numbers them from Tishrei (1) to Elul (12) with Adar I as `5L`.
    """
    year, month, dom = hebrew.from_gregorian(day.year, day.month, day.day)
    if month == 12 and hebrew.leap(year):
        value = MonthValue(5, leap=True)
    elif month >= 12:
        value = MonthValue(6)
    elif month >= 7:
        value = MonthValue(month - 6)
    else:
        value = MonthValue(month + 6)
    return CalendarDate(year, value, dom)


def _hebrew_month_starts(year: int) -> list[datetime.date]:
    """Return the Gregorian date of the first day of every month of a Hebrew year."""
    months = [
        7,
        8,
        9,
        10,
        11,
        12,
        *([13] if hebrew.leap(year) else []),
        1,
        2,
        3,
        4,
        5,
        6,
    ]
    # This runs at collection time, outside the module's warning filter.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return [datetime.date(*hebrew.to_gregorian(year, month, 1)) for month in months]


_SAMPLE_DATES = [
    datetime.date(1900, 1, 1),
    datetime.date(1912, 6, 15),
    datetime.date(1925, 9, 19),
    datetime.date(1938, 3, 3),
    datetime.date(1949, 12, 31),
    datetime.date(1960, 2, 29),
    datetime.date(1973, 10, 6),
    datetime.date(1984, 4, 17),
    datetime.date(1995, 8, 25),
    datetime.date(2000, 1, 1),
    datetime.date(2008, 11, 30),
    datetime.date(2014, 2, 5),
    datetime.date(2019, 3, 21),
    datetime.date(2024, 3, 24),
    datetime.date(2033, 7, 4),
    datetime.date(2047, 5, 12),
    datetime.date(2061, 9, 9),
    datetime.date(2075, 1, 20),
    datetime.date(2088, 12, 1),
    datetime.date(2100, 12, 31),
]


@pytest.mark.parametrize(
    "day",
    [
        *_SAMPLE_DATES,
        *_hebrew_month_starts(5784),
        *_hebrew_month_starts(5785),
    ],
    ids=str,
)
def test_hebrew_against_convertdate(day: datetime.date) -> None:
    """Hebrew dates match convertdate and convert back to the same day."""
    calendar = HebrewCalendar()
    value = calendar.to_calendar(day)
    assert value == _rfc_hebrew_date(day)
    assert calendar.from_calendar(value) == day


@pytest.mark.parametrize(
    ("year", "months"),
    [
        (5784, ["1", "2", "3", "4", "5", "5L", "6", "7", "8", "9", "10", "11", "12"]),
        (5785, ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"]),
    ],
    ids=["leap", "common"],
)
def test_hebrew_months(year: int, months: list[str]) -> None:
    """Adar I (5L) only exists in leap years."""
    assert [str(month) for month in HebrewCalendar().months(year)] == months


@pytest.mark.parametrize(
    ("year", "lengths"),
    [
        (5784, [30, 29, 29, 29, 30, 30, 29, 30, 29, 30, 29, 30, 29]),
        (5785, [30, 30, 30, 29, 30, 29, 30, 29, 30, 29, 30, 29]),
    ],
    ids=["deficient-leap", "complete-common"],
)
def test_hebrew_month_lengths(year: int, lengths: list[int]) -> None:
    """Cheshvan and Kislev lengths follow the year length."""
    calendar = HebrewCalendar()
    assert [
        calendar.days_in_month(year, month) for month in calendar.months(year)
    ] == lengths


@pytest.mark.parametrize(
    "value",
    [
        CalendarDate(5785, MonthValue(5, leap=True), 1),
        CalendarDate(5785, MonthValue(6), 30),
        CalendarDate(5785, MonthValue(13), 1),
    ],
    ids=["leap-month-in-common-year", "day-past-month-end", "month-past-year-end"],
)
def test_hebrew_missing_date(value: CalendarDate) -> None:
    """Dates that don't exist convert to None."""
    assert HebrewCalendar().from_calendar(value) is None


def test_hebrew_out_of_range() -> None:
    """Dates past the end of the Gregorian range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        HebrewCalendar().from_calendar(CalendarDate(13800, MonthValue(1), 1))


@pytest.mark.parametrize("year", [3000, 13800], ids=["before", "after"])
def test_hebrew_months_out_of_range(year: int) -> None:
    """Years outside the Gregorian date range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        HebrewCalendar().months(year)


@pytest.mark.parametrize(
    "value",
    [
        CalendarDate(2025, MonthValue(2), 29),
        CalendarDate(2025, MonthValue(5, leap=True), 1),
        CalendarDate(2025, MonthValue(13), 1),
    ],
    ids=["day-past-month-end", "leap-month", "month-past-year-end"],
)
def test_gregorian_missing_date(value: CalendarDate) -> None:
    """Dates that don't exist convert to None."""
    assert GregorianCalendar().from_calendar(value) is None


def test_gregorian_round_trip() -> None:
    """Gregorian dates map to themselves."""
    calendar = GregorianCalendar()
    value = calendar.to_calendar(datetime.date(2024, 2, 29))
    assert value == CalendarDate(2024, MonthValue(2), 29)
    assert calendar.from_calendar(value) == datetime.date(2024, 2, 29)
    assert calendar.days_in_month(2024, MonthValue(2)) == 29


@pytest.mark.parametrize("year", [0, 10000], ids=["before", "after"])
def test_gregorian_out_of_range(year: int) -> None:
    """Years outside the Gregorian date range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        GregorianCalendar().months(year)


def test_hebrew_days_in_missing_month() -> None:
    """A month that is not in the year raises ValueError, like the Gregorian calendar."""
    with pytest.raises(ValueError):
        HebrewCalendar().days_in_month(5785, MonthValue(5, leap=True))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("GREGORIAN", GregorianCalendar),
        ("gregory", GregorianCalendar),
        ("Hebrew", HebrewCalendar),
    ],
    ids=["gregorian", "gregory-alias", "hebrew-mixed-case"],
)
def test_get_calendar_system(name: str, expected: type) -> None:
    """Built-in systems are found case insensitively and by CLDR alias."""
    assert isinstance(get_calendar_system(name), expected)


def test_get_unknown_calendar_system() -> None:
    """A name with no built-in system has no calendar system."""
    assert get_calendar_system("X-UNKNOWN") is None
