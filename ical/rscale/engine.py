"""Expansion of RSCALE recurrence rules in a calendar system (RFC 7529).

Each period of the rule (a year or a month of the calendar system) produces a
set of dates, following the order of RFC 7529 §4.1: BYMONTH, SKIP for an
invalid month, BYMONTHDAY, SKIP for an invalid day, BYDAY, then BYSETPOS.
Weekly and daily rules step through Gregorian days with `dateutil`, and use
the calendar system only to limit them by BYMONTH and BYMONTHDAY.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Iterator, Sequence

from ical.types.recur import (
    RRULE_WEEKDAY,
    Frequency,
    MonthValue,
    Recur,
    Skip,
    WeekdayValue,
)

from .calendars import CalendarDate, CalendarRangeError, CalendarSystem


# A rule that produces nothing for this many periods in a row is assumed to
# never match again, so expansion stops instead of searching forever.
_MAX_EMPTY_PERIODS = 1000

_PERIOD_FREQS = frozenset({Frequency.YEARLY, Frequency.MONTHLY})
_DAY_FREQS = frozenset({Frequency.WEEKLY, Frequency.DAILY})
_FREQS = _PERIOD_FREQS | _DAY_FREQS


def supports(rule: Recur) -> bool:
    """Return True if the rule parts can be expanded in a calendar system."""
    if rule.freq not in _FREQS:
        return False
    if (
        rule.by_year_day
        or rule.by_week_no
        or rule.by_hour
        or rule.by_minute
        or rule.by_second
    ):
        return False
    return not (rule.by_setpos and rule.freq in _DAY_FREQS)


def iter_occurrences(
    rule: Recur,
    dtstart: datetime.date | datetime.datetime,
    system: CalendarSystem,
) -> Iterator[datetime.datetime]:
    """Yield the instances of a rule in ascending order, like `dateutil.rrule`.

    Instances are naive midnights for a date DTSTART, and otherwise have
    DTSTART's wall time and timezone. Only instances on or after DTSTART that
    match the rule are produced. The series ends at COUNT or UNTIL, where the
    calendar system's range ends, or when the rule stops matching.

    Raises `CalendarRangeError` if the range ends before the first instance.
    """
    if isinstance(dtstart, datetime.datetime):
        start = dtstart.date()
        wall_time = dtstart.timetz().replace(fold=0)
    else:
        start = dtstart
        wall_time = datetime.time()
    until = rule.until
    if until is not None and not isinstance(until, datetime.datetime):
        until = datetime.datetime.combine(until, datetime.time())
    emitted = 0
    previous: datetime.date | None = None
    try:
        if rule.freq in _DAY_FREQS:
            days = _filtered_days(rule, dtstart, system)
        else:
            days = _period_days(rule, system.to_calendar(start), system)
        for day in days:
            # SKIP=FORWARD can move a date onto the first day of the next period.
            if day < start or (previous is not None and day <= previous):
                continue
            previous = day
            value = datetime.datetime.combine(day, wall_time)
            if until is not None and value > until:
                return
            yield value
            emitted += 1
            if rule.count is not None and emitted >= rule.count:
                return
    except (CalendarRangeError, OverflowError) as err:
        if emitted == 0:
            # The caller decides what a series that never got an instance shows.
            raise CalendarRangeError(
                f"RSCALE={rule.rscale} has no instance within its range"
            ) from err
        return


def _month_value(month: int | MonthValue) -> MonthValue:
    return month if isinstance(month, MonthValue) else MonthValue(month)


def _sort_key(month: MonthValue) -> tuple[int, bool]:
    """Order months as in a year, with a leap month after its regular month."""
    return (month.month, month.leap)


def _resolve_month(
    month: MonthValue, available: Sequence[MonthValue], skip: Skip | None
) -> MonthValue | None:
    """Apply SKIP to a month that may be missing from the year.

    BACKWARD moves to the previous month of the same year and FORWARD to the
    next one, so a leap month `5L` becomes `5` or `6`.
    """
    if month in available:
        return month
    if skip is Skip.BACKWARD:
        earlier = [m for m in available if _sort_key(m) < _sort_key(month)]
        return earlier[-1] if earlier else None
    if skip is Skip.FORWARD:
        later = [m for m in available if _sort_key(m) > _sort_key(month)]
        return later[0] if later else None
    return None


def _month_dates(
    system: CalendarSystem, year: int, month: MonthValue
) -> list[datetime.date]:
    """Return the Gregorian dates of every day of a month."""
    first = system.from_calendar(CalendarDate(year, month, 1))
    # A calendar system gives a date for the first day of every month it lists.
    assert first is not None
    return [
        first + datetime.timedelta(days=offset)
        for offset in range(system.days_in_month(year, month))
    ]


def _nth(
    values: Sequence[datetime.date], positions: Iterable[int]
) -> set[datetime.date]:
    """Return the values at 1-based positions, where negative ones count from the end."""
    selected: set[datetime.date] = set()
    for position in positions:
        index = position - 1 if position > 0 else position
        if -len(values) <= index < len(values):
            selected.add(values[index])
    return selected


def _weekday_days(
    dates: Sequence[datetime.date], weekdays: Iterable[WeekdayValue]
) -> set[datetime.date]:
    """Return the dates that match BYDAY, honouring nth occurrences within `dates`."""
    result: set[datetime.date] = set()
    for weekday in weekdays:
        target = RRULE_WEEKDAY[weekday.weekday].weekday
        matches = [date for date in dates if date.weekday() == target]
        if weekday.occurrence is None:
            result.update(matches)
        else:
            result |= _nth(matches, [weekday.occurrence])
    return result


def _skip_day(
    day: int, dates: Sequence[datetime.date], skip: Skip | None
) -> datetime.date | None:
    """Return the date of a day of the month, applying SKIP past the month end."""
    if 1 <= day <= len(dates):
        return dates[day - 1]
    if day < 1:
        # RFC 7529 defines SKIP for days past the end of the month. A position
        # before day 1 is not a date that SKIP can move.
        return None
    if skip is Skip.BACKWARD:
        return dates[-1]
    if skip is Skip.FORWARD:
        return dates[-1] + datetime.timedelta(days=1)
    return None


def _in_weekdays(
    date: datetime.date,
    weekdays: Iterable[WeekdayValue],
    system: CalendarSystem,
    in_year: bool,
) -> bool:
    """Return True if a date matches BYDAY, counting nth weekdays where it falls.

    A date moved by SKIP is counted in the month (or year) it ends up in, as
    RFC 7529 §4.1 applies BYDAY after SKIP.
    """
    position: tuple[int, int] | None = None
    for weekday in weekdays:
        if date.weekday() != RRULE_WEEKDAY[weekday.weekday].weekday:
            continue
        if weekday.occurrence is None:
            return True
        if position is None:
            position = _weekday_position(date, system, in_year)
        if weekday.occurrence in position:
            return True
    return False


def _weekday_position(
    date: datetime.date, system: CalendarSystem, in_year: bool
) -> tuple[int, int]:
    """Return the nth and the nth-from-last occurrence of a date's weekday."""
    value = system.to_calendar(date)
    months = system.months(value.year) if in_year else [value.month]
    lengths = [system.days_in_month(value.year, month) for month in months]
    length = sum(lengths)
    elapsed = value.day - 1
    if in_year:
        elapsed += sum(lengths[: months.index(value.month)])
    return elapsed // 7 + 1, -((length - 1 - elapsed) // 7 + 1)


def _expand_month(
    rule: Recur,
    seed: CalendarDate,
    dates: Sequence[datetime.date],
    system: CalendarSystem,
    in_year: bool,
) -> set[datetime.date]:
    """Return the dates of one month of a period, before BYSETPOS."""
    if not rule.by_month_day and rule.by_weekday:
        return _weekday_days(dates, rule.by_weekday)
    days = [
        value if value > 0 else len(dates) + 1 + value for value in rule.by_month_day
    ] or [seed.day]
    result = {
        date for day in days if (date := _skip_day(day, dates, rule.skip)) is not None
    }
    if rule.by_weekday:
        result = {
            date
            for date in result
            if _in_weekdays(date, rule.by_weekday, system, in_year)
        }
    return result


def _periods(
    rule: Recur, seed: CalendarDate, system: CalendarSystem
) -> Iterator[tuple[int, list[MonthValue]]]:
    """Yield each period of a YEARLY or MONTHLY rule as a year and its months."""
    by_month = [_month_value(month) for month in rule.by_month]
    if rule.freq is Frequency.YEARLY:
        year = seed.year
        while True:
            if by_month:
                months = by_month
            elif rule.by_month_day or rule.by_weekday:
                months = list(system.months(year))
            else:
                months = [seed.month]
            yield year, months
            year += rule.interval
    year = seed.year
    available = system.months(year)
    index = available.index(seed.month)
    while True:
        month = available[index]
        yield year, [month] if not by_month or month in by_month else []
        index += rule.interval
        while index >= len(available):
            index -= len(available)
            year += 1
            # Raises CalendarRangeError once the year is past the system's range.
            available = system.months(year)


def _period_days(
    rule: Recur, seed: CalendarDate, system: CalendarSystem
) -> Iterator[datetime.date]:
    """Yield the Gregorian dates of a YEARLY or MONTHLY rule in ascending order."""
    # Without BYMONTH, a yearly BYDAY counts its weekdays across the year.
    in_year = (
        rule.freq is Frequency.YEARLY and bool(rule.by_weekday) and not rule.by_month
    )
    empty_periods = 0
    for year, months in _periods(rule, seed, system):
        available = system.months(year)
        if in_year and not rule.by_month_day:
            year_dates = [
                date
                for month in available
                for date in _month_dates(system, year, month)
            ]
            dates = _weekday_days(year_dates, rule.by_weekday)
        else:
            dates = set()
            for month in months:
                if (
                    resolved := _resolve_month(month, available, rule.skip)
                ) is not None:
                    dates |= _expand_month(
                        rule,
                        seed,
                        _month_dates(system, year, resolved),
                        system,
                        in_year,
                    )
        ordered = sorted(dates)
        if rule.by_setpos:
            ordered = sorted(_nth(ordered, rule.by_setpos))
        if not ordered:
            empty_periods += 1
            if empty_periods >= _MAX_EMPTY_PERIODS:
                return
            continue
        empty_periods = 0
        yield from ordered


def _filtered_days(
    rule: Recur,
    dtstart: datetime.date | datetime.datetime,
    system: CalendarSystem,
) -> Iterator[datetime.date]:
    """Yield the days of a WEEKLY or DAILY rule limited in the calendar system.

    A calendar month in which no day matched counts as an empty period.
    """
    months = {_month_value(month) for month in rule.by_month}
    # BYMONTH and BYMONTHDAY only filter existing days here, so no invalid
    # date arises for SKIP to move (RFC 7529 section 4.1).
    gregorian = rule.model_copy(
        update={
            "rscale": None,
            "skip": None,
            "by_month": [],
            "by_month_day": [],
            "count": None,
            "until": None,
        }
    )
    empty_periods = 0
    current: tuple[int, MonthValue] | None = None
    # The caller caches the filtered days, so dateutil need not keep every
    # unfiltered day of a sparse rule.
    for value in gregorian.as_rrule(dtstart).replace(cache=False):
        day = value.date()
        date = system.to_calendar(day)
        if (date.year, date.month) != current:
            current = (date.year, date.month)
            empty_periods += 1
        if _matches(rule, months, date, system):
            empty_periods = 0
            yield day
        elif empty_periods >= _MAX_EMPTY_PERIODS:
            return


def _matches(
    rule: Recur, months: set[MonthValue], date: CalendarDate, system: CalendarSystem
) -> bool:
    """Return True if a date passes the BYMONTH and BYMONTHDAY limits."""
    if months and date.month not in months:
        return False
    if not rule.by_month_day:
        return True
    length = system.days_in_month(date.year, date.month)
    return any(
        date.day == (value if value > 0 else length + 1 + value)
        for value in rule.by_month_day
    )
