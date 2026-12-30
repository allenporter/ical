"""Built-in calendar systems for RSCALE rules."""

from __future__ import annotations

import calendar
import datetime
import functools
from collections.abc import Sequence

from .types import (
    CalendarDate,
    CalendarRangeError,
    CalendarSystem,
    Frequency,
    MonthValue,
)

_GREGORIAN_MONTHS = tuple(MonthValue(month) for month in range(1, 13))


def _check_gregorian_year(year: int) -> None:
    if not datetime.MINYEAR <= year <= datetime.MAXYEAR:
        raise CalendarRangeError(f"Gregorian year {year} is out of range")


class GregorianCalendar:
    """The Gregorian calendar."""

    def to_calendar(self, day: datetime.date) -> CalendarDate:
        """Return the date in this calendar system for a Gregorian date."""
        return CalendarDate(day.year, MonthValue(day.month), day.day)

    def from_calendar(self, value: CalendarDate) -> datetime.date | None:
        """Return the Gregorian date, or None if the date does not exist."""
        _check_gregorian_year(value.year)
        month = value.month
        if month.leap or month.month > 12:
            return None
        if value.day > calendar.monthrange(value.year, month.month)[1]:
            return None
        return datetime.date(value.year, month.month, value.day)

    def months(self, year: int) -> Sequence[MonthValue]:
        """Return the twelve months of a year."""
        _check_gregorian_year(year)
        return _GREGORIAN_MONTHS

    def days_in_month(self, year: int, month: MonthValue) -> int:
        """Return the number of days in a month of a year."""
        return calendar.monthrange(year, month.month)[1]


# Hebrew calendar arithmetic from Dershowitz and Reingold, "Calendrical
# Calculations". Dates are fixed day numbers, which equal Python's proleptic
# Gregorian ordinals (`datetime.date.toordinal`).
_HEBREW_EPOCH = -1373427  # 1 Tishrei 1 AM
_ADAR_I = MonthValue(5, leap=True)
# Adar (Adar II in leap years) through Elul, which have fixed lengths.
_HEBREW_LATER_MONTHS = tuple(
    (MonthValue(month), 29 if month % 2 == 0 else 30) for month in range(6, 13)
)


def _hebrew_leap_year(year: int) -> bool:
    return (7 * year + 1) % 19 < 7


def _hebrew_calendar_elapsed_days(year: int) -> int:
    months_elapsed = (235 * year - 234) // 19
    parts_elapsed = 12084 + 13753 * months_elapsed
    day = 29 * months_elapsed + parts_elapsed // 25920
    if (3 * (day + 1)) % 7 < 3:
        return day + 1
    return day


def _hebrew_year_length_correction(year: int) -> int:
    ny0 = _hebrew_calendar_elapsed_days(year - 1)
    ny1 = _hebrew_calendar_elapsed_days(year)
    ny2 = _hebrew_calendar_elapsed_days(year + 1)
    if ny2 - ny1 == 356:
        return 2
    if ny1 - ny0 == 382:
        return 1
    return 0


@functools.lru_cache(maxsize=256)
def _hebrew_new_year(year: int) -> int:
    """Return the fixed day number of 1 Tishrei of a year."""
    return (
        _HEBREW_EPOCH
        + _hebrew_calendar_elapsed_days(year)
        + _hebrew_year_length_correction(year)
    )


@functools.lru_cache(maxsize=256)
def _hebrew_months(year: int) -> tuple[tuple[MonthValue, int], ...]:
    """Return each month of a year with its number of days, in RFC 7529 numbering.

    Tishrei is month 1 and Elul month 12. Adar I (`5L`) is only in leap years,
    where month 6 is Adar II.
    """
    year_length = _hebrew_new_year(year + 1) - _hebrew_new_year(year)
    cheshvan = 30 if year_length in (355, 385) else 29
    kislev = 29 if year_length in (353, 383) else 30
    lengths: list[tuple[MonthValue, int]] = [
        (MonthValue(1), 30),
        (MonthValue(2), cheshvan),
        (MonthValue(3), kislev),
        (MonthValue(4), 29),
        (MonthValue(5), 30),
    ]
    if _hebrew_leap_year(year):
        lengths.append((_ADAR_I, 30))
    lengths.extend(_HEBREW_LATER_MONTHS)
    return tuple(lengths)


class HebrewCalendar:
    """The arithmetic Hebrew calendar, with RFC 7529 month numbers."""

    def to_calendar(self, day: datetime.date) -> CalendarDate:
        """Return the Hebrew date for a Gregorian date."""
        fixed = day.toordinal()
        # The year is within one of this approximation, so start just below it.
        year = (fixed - _HEBREW_EPOCH) * 98496 // 35975351
        while _hebrew_new_year(year + 1) <= fixed:
            year += 1
        remaining = fixed - _hebrew_new_year(year)
        months = _hebrew_months(year)
        for month, length in months[:-1]:
            if remaining < length:
                return CalendarDate(year, month, remaining + 1)
            remaining -= length
        return CalendarDate(year, months[-1][0], remaining + 1)

    def from_calendar(self, value: CalendarDate) -> datetime.date | None:
        """Return the Gregorian date, or None if the date does not exist."""
        fixed = _hebrew_new_year(value.year)
        for month, length in _hebrew_months(value.year):
            if month == value.month:
                if not 1 <= value.day <= length:
                    return None
                fixed += value.day - 1
                if not 1 <= fixed <= datetime.date.max.toordinal():
                    raise CalendarRangeError(f"{value} is out of range")
                return datetime.date.fromordinal(fixed)
            fixed += length
        return None

    def months(self, year: int) -> Sequence[MonthValue]:
        """Return the months of a year in order, including Adar I in leap years."""
        if not 1 <= _hebrew_new_year(year) <= datetime.date.max.toordinal():
            raise CalendarRangeError(f"Hebrew year {year} is out of range")
        return tuple(month for month, _ in _hebrew_months(year))

    def days_in_month(self, year: int, month: MonthValue) -> int:
        """Return the number of days in a month of a year."""
        for candidate, length in _hebrew_months(year):
            if candidate == month:
                return length
        raise ValueError(f"Month {month} is not in year {year}")


_ISLAMIC_MONTHS = tuple(MonthValue(month) for month in range(1, 13))


class IslamicTabularCalendar:
    """An arithmetic Islamic calendar with a 30-year cycle of leap years.

    Months alternate between 30 and 29 days, and the twelfth month has 30 days
    in a leap year. The calendar systems differ only in their epoch, the
    proleptic Gregorian date of 1 Muharram of year 1.
    """

    def __init__(self, epoch: datetime.date) -> None:
        """Create a calendar whose year 1 starts on the proleptic Gregorian `epoch`."""
        self._epoch = epoch.toordinal()

    def _year_start(self, year: int) -> int:
        """Return the fixed day number of the first day of a year."""
        start = self._epoch + (year - 1) * 354 + (3 + 11 * year) // 30
        if not 1 <= start <= datetime.date.max.toordinal():
            raise CalendarRangeError(f"Islamic year {year} is out of range")
        return start

    def to_calendar(self, day: datetime.date) -> CalendarDate:
        """Return the Islamic date for a Gregorian date."""
        fixed = day.toordinal()
        year = (30 * (fixed - self._epoch) + 10646) // 10631
        remaining = fixed - self._year_start(year)
        months = self.months(year)
        for month in months[:-1]:
            length = self.days_in_month(year, month)
            if remaining < length:
                return CalendarDate(year, month, remaining + 1)
            remaining -= length
        return CalendarDate(year, months[-1], remaining + 1)

    def from_calendar(self, value: CalendarDate) -> datetime.date | None:
        """Return the Gregorian date, or None if the date does not exist."""
        month = value.month
        if month.leap or not 1 <= month.month <= 12:
            return None
        if not 1 <= value.day <= self.days_in_month(value.year, month):
            return None
        fixed = (
            self._year_start(value.year)
            + 29 * (month.month - 1)
            + month.month // 2
            + value.day
            - 1
        )
        if not 1 <= fixed <= datetime.date.max.toordinal():
            raise CalendarRangeError(f"{value} is out of range")
        return datetime.date.fromordinal(fixed)

    def months(self, year: int) -> Sequence[MonthValue]:
        """Return the twelve months of a year."""
        # Validates the year: raises CalendarRangeError outside `date`'s range.
        self._year_start(year)
        return _ISLAMIC_MONTHS

    def days_in_month(self, year: int, month: MonthValue) -> int:
        """Return the number of days in a month of a year."""
        if month.leap or not 1 <= month.month <= 12:
            raise ValueError(f"Month {month} is not in year {year}")
        if month.month == 12 and (14 + 11 * year) % 30 < 11:
            return 30
        return 30 if month.month % 2 == 1 else 29


# Ethiopic calendar arithmetic from Dershowitz and Reingold, "Calendrical
# Calculations". Year 1 begins on 29 August 8 CE (Julian), which is
# 27 August 8 CE in the proleptic Gregorian calendar.
_ETHIOPIC_EPOCH = datetime.date(8, 8, 27).toordinal()
_ETHIOPIC_MONTHS = tuple(MonthValue(month) for month in range(1, 14))


class EthiopicCalendar:
    """The arithmetic Ethiopic calendar (twelve 30-day months plus Pagume)."""

    def _year_start(self, year: int) -> int:
        """Return the fixed day number of 1 Meskerem of a year."""
        start = _ETHIOPIC_EPOCH + 365 * (year - 1) + year // 4
        if not 1 <= start <= datetime.date.max.toordinal():
            raise CalendarRangeError(f"Ethiopic year {year} is out of range")
        return start

    def to_calendar(self, day: datetime.date) -> CalendarDate:
        """Return the Ethiopic date for a Gregorian date."""
        fixed = day.toordinal()
        year = (4 * (fixed - _ETHIOPIC_EPOCH) + 1463) // 1461
        remaining = fixed - self._year_start(year)
        month, day_offset = divmod(remaining, 30)
        return CalendarDate(year, MonthValue(month + 1), day_offset + 1)

    def from_calendar(self, value: CalendarDate) -> datetime.date | None:
        """Return the Gregorian date, or None if the date does not exist."""
        month = value.month
        if month.leap or not 1 <= month.month <= 13:
            return None
        if not 1 <= value.day <= self.days_in_month(value.year, month):
            return None
        fixed = self._year_start(value.year) + 30 * (month.month - 1) + value.day - 1
        if not 1 <= fixed <= datetime.date.max.toordinal():
            raise CalendarRangeError(f"{value} is out of range")
        return datetime.date.fromordinal(fixed)

    def months(self, year: int) -> Sequence[MonthValue]:
        """Return the thirteen months of a year."""
        self._year_start(year)
        return _ETHIOPIC_MONTHS

    def days_in_month(self, year: int, month: MonthValue) -> int:
        """Return the number of days in a month of a year."""
        if month.leap or not 1 <= month.month <= 13:
            raise ValueError(f"Month {month} is not in year {year}")
        if month.month == 13:
            return 6 if year % 4 == 3 else 5
        return 30


# The built-in systems and aliases are fixed: nothing adds to or replaces them,
# so every timeline sees the same systems and recurrence caches stay valid.

# CLDR calendar identifiers that have a longer, preferred name.
_ALIASES = {"GREGORY": "GREGORIAN", "ISLAMICC": "ISLAMIC-CIVIL"}

_SYSTEMS: dict[str, CalendarSystem] = {
    "ETHIOPIC": EthiopicCalendar(),
    "GREGORIAN": GregorianCalendar(),
    "HEBREW": HebrewCalendar(),
    # The epochs are 16 July 622 (civil) and 15 July 622 (astronomical) in the
    # Julian calendar, written as proleptic Gregorian dates.
    "ISLAMIC-CIVIL": IslamicTabularCalendar(datetime.date(622, 7, 19)),
    "ISLAMIC-TBLA": IslamicTabularCalendar(datetime.date(622, 7, 18)),
}


def is_gregorian_rscale(rscale: str | None) -> bool:
    """Return True if `rscale` is omitted or names the Gregorian calendar."""
    if rscale is None:
        return True
    name = rscale.upper()
    return _ALIASES.get(name, name) == "GREGORIAN"


def is_gregorian_expandable(
    rscale: str | None, skip: str | None, by_month: Sequence[int | object]
) -> bool:
    """Return True if a rule can be expanded with plain Gregorian RFC 5545 semantics.

    Rules without RSCALE, and Gregorian rules (including the GREGORY alias)
    that omit invalid dates and have no leap months, need no RSCALE calendar
    system conversion.
    """
    if rscale is None:
        return True
    return (
        is_gregorian_rscale(rscale)
        and skip in (None, "OMIT")
        and all(isinstance(val, int) for val in by_month)
    )


_RSCALE_PERIOD_FREQS = frozenset({Frequency.YEARLY, Frequency.MONTHLY})
_RSCALE_DAY_FREQS = frozenset({Frequency.WEEKLY, Frequency.DAILY})
_RSCALE_FREQS = _RSCALE_PERIOD_FREQS | _RSCALE_DAY_FREQS


def resolve_rscale(
    rscale: str | None,
    freq: Frequency,
    skip: str | None,
    by_month: Sequence[int | object],
    *,
    has_unsupported_parts: bool,
    has_by_setpos: bool,
) -> tuple[bool, CalendarSystem | None]:
    """Return `(is_expandable, calendar_system)` for an RRULE's RSCALE parts.

    Returns `(True, None)` for plain Gregorian rules, `(True, system)` for
    supported non-Gregorian rules, and `(False, None)` when the rule cannot be
    expanded.
    """
    if is_gregorian_expandable(rscale, skip, by_month):
        return (True, None)
    assert rscale is not None
    if (
        freq not in _RSCALE_FREQS
        or has_unsupported_parts
        or (has_by_setpos and freq in _RSCALE_DAY_FREQS)
    ):
        return (False, None)
    system = get_calendar_system(rscale)
    return (system is not None, system)


def get_calendar_system(name: str) -> CalendarSystem | None:
    """Return the built-in calendar system for an RSCALE name, if there is one.

    The name is case insensitive and CLDR aliases such as GREGORY are accepted.
    """
    upper = name.upper()
    return _SYSTEMS.get(_ALIASES.get(upper, upper))
