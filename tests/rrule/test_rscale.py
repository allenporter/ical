"""Tests for RFC 7529 RSCALE calendar systems and recurrence expansion."""

from __future__ import annotations

import datetime
import warnings
import zoneinfo

import pytest
from convertdate import hebrew, islamic

from ical.calendar import Calendar
from ical.event import Event
from ical.rrule import MonthValue, RuleIterable
from ical.rrule.rscale import (
    EthiopicCalendar,
    GregorianCalendar,
    HebrewCalendar,
    IslamicTabularCalendar,
    get_calendar_system,
)
from ical.rrule.types import CalendarDate, CalendarRangeError, CalendarSystem
from ical.types.recur import Recur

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
        ("ETHIOPIC", EthiopicCalendar),
        ("ethiopic", EthiopicCalendar),
        ("GREGORIAN", GregorianCalendar),
        ("gregory", GregorianCalendar),
        ("Hebrew", HebrewCalendar),
        ("ISLAMIC-CIVIL", IslamicTabularCalendar),
        ("islamicc", IslamicTabularCalendar),
        ("ISLAMIC-TBLA", IslamicTabularCalendar),
    ],
    ids=[
        "ethiopic",
        "ethiopic-lower",
        "gregorian",
        "gregory-alias",
        "hebrew-mixed-case",
        "islamic-civil",
        "islamicc-alias",
        "islamic-tbla",
    ],
)
def test_get_calendar_system(name: str, expected: type) -> None:
    """Built-in systems are found case insensitively and by CLDR alias."""
    assert isinstance(get_calendar_system(name), expected)


def test_get_unknown_calendar_system() -> None:
    """A name with no built-in system has no calendar system."""
    assert get_calendar_system("X-UNKNOWN") is None


def _builtin(name: str) -> CalendarSystem:
    system = get_calendar_system(name)
    assert system is not None
    return system


_CIVIL = _builtin("ISLAMIC-CIVIL")
_TBLA = _builtin("ISLAMIC-TBLA")


@pytest.mark.parametrize("day", _SAMPLE_DATES, ids=str)
def test_islamic_civil_against_convertdate(day: datetime.date) -> None:
    """Civil Islamic dates match convertdate and convert back to the same day."""
    year, month, dom = islamic.from_gregorian(day.year, day.month, day.day)
    value = _CIVIL.to_calendar(day)
    assert value == CalendarDate(year, MonthValue(month), dom)
    assert _CIVIL.from_calendar(value) == day


@pytest.mark.parametrize("day", _SAMPLE_DATES, ids=str)
def test_tbla_is_one_day_ahead_of_civil(day: datetime.date) -> None:
    """The astronomical epoch is one day before the civil epoch."""
    assert _TBLA.to_calendar(day) == _CIVIL.to_calendar(
        day + datetime.timedelta(days=1)
    )


@pytest.mark.parametrize(
    ("year", "lengths"),
    [
        (1433, [30, 29, 30, 29, 30, 29, 30, 29, 30, 29, 30, 29]),
        (1434, [30, 29, 30, 29, 30, 29, 30, 29, 30, 29, 30, 30]),
    ],
    ids=["common", "leap"],
)
def test_islamic_month_lengths(year: int, lengths: list[int]) -> None:
    """Months alternate 30 and 29 days, and the last month has 30 in leap years."""
    assert [
        _CIVIL.days_in_month(year, month) for month in _CIVIL.months(year)
    ] == lengths


def test_islamic_months() -> None:
    """A year has twelve months numbered from 1."""
    assert tuple(_CIVIL.months(1434)) == tuple(MonthValue(m) for m in range(1, 13))


@pytest.mark.parametrize(
    "value",
    [
        CalendarDate(1433, MonthValue(12), 30),
        CalendarDate(1434, MonthValue(2), 30),
        CalendarDate(1434, MonthValue(1), 31),
        CalendarDate(1434, MonthValue(5, leap=True), 1),
        CalendarDate(1434, MonthValue(13), 1),
    ],
    ids=[
        "day-30-of-common-last-month",
        "day-30-of-short-month",
        "day-31",
        "leap-month",
        "month-past-year-end",
    ],
)
def test_islamic_missing_date(value: CalendarDate) -> None:
    """Dates that don't exist convert to None."""
    assert _CIVIL.from_calendar(value) is None


def test_islamic_days_in_missing_month() -> None:
    """A month that is not in the year raises ValueError."""
    with pytest.raises(ValueError):
        _CIVIL.days_in_month(1434, MonthValue(13))


@pytest.mark.parametrize(
    "value",
    [
        CalendarDate(10000, MonthValue(1), 1),
        CalendarDate(9666, MonthValue(12), 1),
        CalendarDate(-2000, MonthValue(1), 1),
    ],
    ids=["after", "last-month-past-date-max", "before"],
)
def test_islamic_out_of_range(value: CalendarDate) -> None:
    """Dates outside the Gregorian date range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        _CIVIL.from_calendar(value)


@pytest.mark.parametrize("year", [-2000, 10000], ids=["before", "after"])
def test_islamic_months_out_of_range(year: int) -> None:
    """Years outside the Gregorian date range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        _CIVIL.months(year)


_ETHIOPIC = _builtin("ETHIOPIC")


@pytest.mark.parametrize("day", _SAMPLE_DATES, ids=str)
def test_ethiopic_roundtrip(day: datetime.date) -> None:
    """Ethiopic dates round-trip back to the exact Gregorian date."""
    value = _ETHIOPIC.to_calendar(day)
    assert _ETHIOPIC.from_calendar(value) == day


@pytest.mark.parametrize(
    ("gregorian", "expected"),
    [
        (datetime.date(8, 8, 27), CalendarDate(1, MonthValue(1), 1)),
        (datetime.date(2013, 9, 6), CalendarDate(2005, MonthValue(13), 1)),
        (datetime.date(2015, 9, 11), CalendarDate(2007, MonthValue(13), 6)),
        (datetime.date(2015, 9, 12), CalendarDate(2008, MonthValue(1), 1)),
        (datetime.date(2016, 9, 11), CalendarDate(2009, MonthValue(1), 1)),
    ],
    ids=[
        "epoch",
        "rfc7529-start",
        "leap-pagume-6",
        "after-leap-new-year",
        "common-new-year",
    ],
)
def test_ethiopic_known_dates(gregorian: datetime.date, expected: CalendarDate) -> None:
    """Known Ethiopic dates match their exact Gregorian equivalents."""
    assert _ETHIOPIC.to_calendar(gregorian) == expected
    assert _ETHIOPIC.from_calendar(expected) == gregorian


@pytest.mark.parametrize(
    ("year", "lengths"),
    [
        (2006, [30] * 12 + [5]),
        (2007, [30] * 12 + [6]),
    ],
    ids=["common", "leap"],
)
def test_ethiopic_month_lengths(year: int, lengths: list[int]) -> None:
    """Months 1-12 have 30 days and Pagume (month 13) has 5 or 6 days."""
    assert [
        _ETHIOPIC.days_in_month(year, month) for month in _ETHIOPIC.months(year)
    ] == lengths


@pytest.mark.parametrize(
    "value",
    [
        CalendarDate(2006, MonthValue(13), 6),
        CalendarDate(2007, MonthValue(13), 7),
        CalendarDate(2007, MonthValue(1), 31),
        CalendarDate(2007, MonthValue(1, leap=True), 1),
        CalendarDate(2007, MonthValue(14), 1),
    ],
    ids=[
        "day-6-of-common-pagume",
        "day-7-of-leap-pagume",
        "day-31",
        "leap-month",
        "month-past-year-end",
    ],
)
def test_ethiopic_missing_date(value: CalendarDate) -> None:
    """Dates that don't exist in the Ethiopic calendar convert to None."""
    assert _ETHIOPIC.from_calendar(value) is None


def test_ethiopic_days_in_missing_month() -> None:
    """A month that is not in the Ethiopic year raises ValueError."""
    with pytest.raises(ValueError):
        _ETHIOPIC.days_in_month(2007, MonthValue(14))


@pytest.mark.parametrize(
    "value",
    [
        CalendarDate(10000, MonthValue(1), 1),
        CalendarDate(9992, MonthValue(13), 1),
        CalendarDate(-2000, MonthValue(1), 1),
    ],
    ids=["after", "last-month-past-date-max", "before"],
)
def test_ethiopic_out_of_range(value: CalendarDate) -> None:
    """Ethiopic dates outside the Gregorian date range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        _ETHIOPIC.from_calendar(value)


@pytest.mark.parametrize("year", [-2000, 10000], ids=["before", "after"])
def test_ethiopic_months_out_of_range(year: int) -> None:
    """Ethiopic years outside the Gregorian date range raise CalendarRangeError."""
    with pytest.raises(CalendarRangeError):
        _ETHIOPIC.months(year)


@pytest.mark.parametrize(
    ("rrule", "expected"),
    [
        (
            "RSCALE=ETHIOPIC;FREQ=YEARLY;BYMONTH=13;BYMONTHDAY=6;SKIP=OMIT;COUNT=2",
            [datetime.date(2015, 9, 11), datetime.date(2019, 9, 11)],
        ),
        (
            "RSCALE=ETHIOPIC;FREQ=YEARLY;BYMONTH=13;BYMONTHDAY=6;SKIP=BACKWARD;COUNT=3",
            [
                datetime.date(2015, 9, 11),
                datetime.date(2016, 9, 10),
                datetime.date(2017, 9, 10),
            ],
        ),
        (
            "RSCALE=ETHIOPIC;FREQ=YEARLY;BYMONTH=13;BYMONTHDAY=6;SKIP=FORWARD;COUNT=3",
            [
                datetime.date(2015, 9, 11),
                datetime.date(2016, 9, 11),
                datetime.date(2017, 9, 11),
            ],
        ),
    ],
    ids=["pagume-6-omit", "pagume-6-backward", "pagume-6-forward"],
)
def test_ethiopic_pagume_skip_modes(rrule: str, expected: list[datetime.date]) -> None:
    """SKIP=OMIT/BACKWARD/FORWARD resolve Ethiopic leap day Pagume 6 across common years."""
    event = Event(
        dtstart=datetime.date(2015, 9, 11),
        rrule=Recur.from_rrule(rrule),
    )
    assert [ev.start for ev in Calendar(events=[event]).timeline] == expected


def iter_occurrences(
    rule: Recur,
    dtstart: datetime.date | datetime.datetime,
    system: CalendarSystem,
) -> list[datetime.date | datetime.datetime]:
    """Expand an RSCALE rule directly through `RuleIterable`."""
    return list(
        RuleIterable(
            rule.freq,
            dtstart,
            interval=rule.interval,
            count=rule.count,
            until=rule.until,
            wkst=rule.wkst,
            by_month=rule.by_month,
            by_month_day=rule.by_month_day,
            by_weekday=rule.by_weekday,
            by_setpos=rule.by_setpos,
            calendar_system=system,
            skip=rule.skip,
        )
    )


def _timeline_starts(
    rrule: str, dtstart: datetime.date | datetime.datetime
) -> list[datetime.date | datetime.datetime]:
    """Return the start of every instance of a single recurring event."""
    calendar = Calendar(
        events=[Event(summary="Event", dtstart=dtstart, rrule=Recur.from_rrule(rrule))]
    )
    return [event.start for event in calendar.timeline]


def _engine_dates(
    rrule: str, dtstart: datetime.date, system: CalendarSystem
) -> list[datetime.date]:
    """Return the dates of every instance the engine yields for a rule."""
    rule = Recur.from_rrule(rrule)
    return [
        value.date() if isinstance(value, datetime.datetime) else value
        for value in iter_occurrences(rule, dtstart, system)
    ]


def _dates(values: str) -> list[datetime.date]:
    """Parse a comma separated list of YYYYMMDD dates."""
    return [
        datetime.datetime.strptime(value, "%Y%m%d").date()
        for value in values.split(",")
    ]


# Vectors from libical src/test/icalrecur_test_rscale_withicu.txt.
@pytest.mark.parametrize(
    ("rrule", "dtstart", "instances"),
    [
        (
            "RSCALE=HEBREW;FREQ=YEARLY;COUNT=4",
            "20140205",
            "20140205,20160214,20190210,20220206",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;SKIP=FORWARD;COUNT=4",
            "20140205",
            "20140205,20150224,20160214,20170303",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=8;SKIP=FORWARD;COUNT=5",
            "20140208",
            "20140208,20150227,20160217,20170306,20180223",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=30;SKIP=FORWARD;COUNT=5",
            "20140302",
            "20140302,20150321,20160310,20170328,20180317",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=-1;SKIP=FORWARD;COUNT=5",
            "20140302",
            "20140302,20150320,20160310,20170327,20180316",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=30;SKIP=BACKWARD;COUNT=5",
            "20140302",
            "20140302,20150219,20160310,20170226,20180215",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=-1;SKIP=BACKWARD;COUNT=5",
            "20140302",
            "20140302,20150219,20160310,20170226,20180215",
        ),
        (
            "RSCALE=ISLAMIC-CIVIL;FREQ=MONTHLY;COUNT=4",
            "20131025",
            "20131025,20131124,20131224,20140122",
        ),
        (
            "RSCALE=ISLAMIC-CIVIL;FREQ=YEARLY;BYMONTH=9;COUNT=5",
            "20130709",
            "20130709,20140629,20150618,20160607,20170527",
        ),
        (
            "RSCALE=ISLAMIC-TBLA;FREQ=YEARLY;BYMONTH=9;COUNT=4",
            "20130708",
            "20130708,20140628,20150617,20160606",
        ),
    ],
    ids=[
        "hebrew-leap-omit",
        "hebrew-leap-forward",
        "hebrew-5L-day8-forward",
        "hebrew-5L-day30-forward",
        "hebrew-5L-last-forward",
        "hebrew-5L-day30-backward",
        "hebrew-5L-last-backward",
        "islamic-civil-monthly",
        "islamic-civil-ramadan",
        "islamic-tbla-ramadan",
    ],
)
def test_libical_vectors(rrule: str, dtstart: str, instances: str) -> None:
    """Hebrew and Islamic rules expand like libical does."""
    assert _timeline_starts(rrule, _dates(dtstart)[0]) == _dates(instances)


@pytest.mark.parametrize(
    "rrule",
    [
        "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=14",
        "RSCALE=HEBREW;FREQ=MONTHLY;BYMONTH=14",
        "RSCALE=HEBREW;FREQ=DAILY;BYMONTH=14",
    ],
    ids=["yearly", "monthly", "daily"],
)
def test_never_matching_rule_terminates(rrule: str) -> None:
    """A rule that never matches ends instead of searching forever."""
    assert _timeline_starts(rrule, datetime.date(2024, 1, 1)) == []


@pytest.mark.parametrize(
    "rrule",
    [
        "FREQ=MONTHLY;BYDAY=FR;BYMONTHDAY=13;COUNT=5",
        "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1,1;COUNT=6",
        "FREQ=MONTHLY;BYDAY=2TU,-1FR;COUNT=6",
        "FREQ=MONTHLY;BYMONTHDAY=31,-31;COUNT=6",
        "FREQ=MONTHLY;BYMONTHDAY=8,9,10,11,12,13,14;BYDAY=2FR;COUNT=4",
        "FREQ=MONTHLY;BYMONTHDAY=1;COUNT=3",
        "FREQ=MONTHLY;INTERVAL=5;BYMONTH=1,6,11;COUNT=5",
        "FREQ=YEARLY;BYDAY=20MO;COUNT=3",
        "FREQ=YEARLY;BYDAY=FR;BYMONTHDAY=13;COUNT=4",
        "FREQ=YEARLY;BYMONTHDAY=1,-1;COUNT=6",
        "FREQ=YEARLY;BYMONTH=3,11;BYDAY=2SU;COUNT=4",
        "FREQ=YEARLY;INTERVAL=2;UNTIL=20300101",
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,TH;BYMONTH=2;COUNT=5",
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU,SU;WKST=SU;COUNT=4",
        "FREQ=DAILY;BYMONTH=2,3;BYMONTHDAY=-1;COUNT=4",
    ],
    ids=[
        "monthly-byday-filter",
        "monthly-bysetpos",
        "monthly-nth-weekday",
        "monthly-missing-day",
        "monthly-bymonthday-nth-weekday",
        "monthly-before-dtstart",
        "monthly-bymonth-interval",
        "yearly-nth-weekday-of-year",
        "yearly-byday-filter",
        "yearly-bymonthday",
        "yearly-bymonth-byday",
        "yearly-until",
        "weekly-bymonth",
        "weekly-week-start",
        "daily-bymonthday",
    ],
)
def test_matches_dateutil_in_gregorian(rrule: str) -> None:
    """The engine expands the Gregorian calendar system like dateutil."""
    dtstart = datetime.date(2024, 1, 15)
    expected = [
        value.date() if isinstance(value, datetime.datetime) else value
        for value in Recur.from_rrule(rrule).as_rrule(dtstart)
    ]
    assert (
        _engine_dates(f"RSCALE=GREGORIAN;{rrule}", dtstart, GregorianCalendar())
        == expected
    )


def test_matches_dateutil_with_aware_until() -> None:
    """A UTC UNTIL ends a series with a zoned DTSTART like dateutil."""
    dtstart = datetime.datetime(
        2024, 1, 28, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
    )
    rrule = "FREQ=MONTHLY;BYDAY=-1SU;UNTIL=20240630T000000Z"
    instances = iter_occurrences(
        Recur.from_rrule(f"RSCALE=GREGORIAN;{rrule}"), dtstart, GregorianCalendar()
    )
    assert list(instances) == list(Recur.from_rrule(rrule).as_rrule(dtstart))


def test_range_end_ends_series() -> None:
    """The series ends quietly where the calendar system's range ends."""
    assert _timeline_starts(
        "RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=FORWARD", datetime.date(9997, 5, 1)
    ) == [
        datetime.date(9997, 5, 1),
        datetime.date(9998, 5, 1),
        datetime.date(9999, 5, 1),
    ]


@pytest.mark.parametrize(
    "rrule",
    [
        "RSCALE=HEBREW;FREQ=MONTHLY;INTERVAL=1000000000",
        "RSCALE=GREGORIAN;FREQ=MONTHLY;INTERVAL=1000000000;SKIP=FORWARD",
        "RSCALE=HEBREW;FREQ=YEARLY;INTERVAL=1000000000",
    ],
    ids=["hebrew-monthly", "gregorian-monthly", "hebrew-yearly"],
)
def test_huge_interval_ends_at_range(rrule: str) -> None:
    """An INTERVAL that jumps past the calendar system's range ends after DTSTART."""
    assert _timeline_starts(rrule, datetime.date(2024, 5, 1)) == [
        datetime.date(2024, 5, 1)
    ]


def test_no_instance_within_range_shows_dtstart() -> None:
    """DTSTART is shown when the range ends before the rule's first match."""
    assert _timeline_starts(
        "RSCALE=GREGORIAN;FREQ=YEARLY;BYMONTH=1;SKIP=FORWARD",
        datetime.date(9999, 6, 1),
    ) == [datetime.date(9999, 6, 1)]


def test_skipped_day_still_matches_byday() -> None:
    """BYDAY applies to the date a skipped BYMONTHDAY moved to."""
    assert _timeline_starts(
        "RSCALE=GREGORIAN;FREQ=MONTHLY;BYMONTHDAY=31;BYDAY=FR;SKIP=FORWARD;COUNT=2",
        datetime.date(2019, 1, 1),
    ) == [datetime.date(2019, 3, 1), datetime.date(2019, 5, 31)]


def test_skipped_day_matches_nth_byday_in_its_new_month() -> None:
    """An nth BYDAY is counted in the month a skipped BYMONTHDAY moved into."""
    assert _timeline_starts(
        "RSCALE=GREGORIAN;FREQ=MONTHLY;BYMONTHDAY=29,30,31;BYDAY=1FR;SKIP=FORWARD;COUNT=2",
        datetime.date(2019, 1, 1),
    ) == [datetime.date(2019, 3, 1), datetime.date(2020, 5, 1)]


@pytest.mark.parametrize(
    ("rrule", "dtstart", "expected"),
    [
        (
            "RSCALE=GREGORIAN;FREQ=YEARLY;BYMONTHDAY=29,30,31;BYDAY=-1FR;SKIP=FORWARD;COUNT=1",
            datetime.date(2019, 1, 1),
            [datetime.date(2021, 12, 31)],
        ),
        (
            "RSCALE=HEBREW;FREQ=MONTHLY;BYMONTH=5L;SKIP=FORWARD;COUNT=3",
            datetime.date(2024, 2, 10),
            [
                datetime.date(2024, 2, 10),
                datetime.date(2027, 2, 8),
                datetime.date(2030, 2, 4),
            ],
        ),
    ],
    ids=["yearly-last-weekday-of-year", "monthly-leap-month-only-leap-years"],
)
def test_nth_weekday_and_leap_month_pins(
    rrule: str, dtstart: datetime.date, expected: list[datetime.date]
) -> None:
    """Pin nth weekdays counted across a year and MONTHLY with a leap BYMONTH."""
    assert _timeline_starts(rrule, dtstart) == expected


def test_aware_dtstart_keeps_wall_time() -> None:
    """Instances keep DTSTART's wall time and zone across a DST change."""
    tzinfo = zoneinfo.ZoneInfo("America/New_York")
    starts = _timeline_starts(
        "RSCALE=HEBREW;FREQ=MONTHLY;COUNT=4",
        datetime.datetime(2024, 1, 11, 9, 0, tzinfo=tzinfo),
    )
    assert [start.isoformat() for start in starts] == [
        "2024-01-11T09:00:00-05:00",
        "2024-02-10T09:00:00-05:00",
        "2024-03-11T09:00:00-04:00",
        "2024-04-09T09:00:00-04:00",
    ]
    assert all(
        isinstance(start, datetime.datetime) and start.tzinfo is tzinfo
        for start in starts
    )


def test_until_is_gregorian() -> None:
    """UNTIL is a Gregorian date."""
    assert _timeline_starts(
        "RSCALE=HEBREW;FREQ=YEARLY;UNTIL=20170101", datetime.date(2014, 2, 5)
    ) == [datetime.date(2014, 2, 5), datetime.date(2016, 2, 14)]


def test_weekly_filtered_by_hebrew_month() -> None:
    """A weekly rule is limited to the Fridays of Nisan."""
    starts = _timeline_starts(
        "RSCALE=HEBREW;FREQ=WEEKLY;BYDAY=FR;BYMONTH=7;COUNT=3",
        datetime.date(2024, 4, 12),
    )
    assert starts == [
        datetime.date(2024, 4, 12),
        datetime.date(2024, 4, 19),
        datetime.date(2024, 4, 26),
    ]
    hebrew = HebrewCalendar()
    assert {hebrew.to_calendar(start).month for start in starts} == {MonthValue(7)}


@pytest.mark.parametrize(
    "skip",
    ["", ";SKIP=OMIT", ";SKIP=FORWARD", ";SKIP=BACKWARD"],
    ids=["no-skip", "omit", "forward", "backward"],
)
def test_daily_ignores_skip(skip: str) -> None:
    """A daily rule only filters days that exist, so SKIP moves nothing."""
    assert _timeline_starts(
        f"RSCALE=HEBREW;FREQ=DAILY;BYMONTH=5L;BYMONTHDAY=30{skip};COUNT=2",
        datetime.date(2024, 3, 10),
    ) == [datetime.date(2024, 3, 10), datetime.date(2027, 3, 9)]


def test_unsupported_part_falls_back() -> None:
    """A rule part the engine can't expand yields the first occurrence only."""
    assert _timeline_starts(
        "RSCALE=HEBREW;FREQ=YEARLY;BYYEARDAY=1", datetime.date(2024, 1, 1)
    ) == [datetime.date(2024, 1, 1)]


@pytest.mark.parametrize(
    ("week_start", "expected"),
    [
        ("MO", ["2024-01-16", "2024-01-21", "2024-01-30", "2024-02-04"]),
        ("SU", ["2024-01-16", "2024-01-28", "2024-01-30", "2024-02-11"]),
    ],
    ids=["monday", "sunday"],
)
def test_engine_week_start(week_start: str, expected: list[str]) -> None:
    """The week start decides which weeks a biweekly rule skips."""
    dates = _engine_dates(
        f"RSCALE=HEBREW;FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST={week_start}",
        datetime.date(2024, 1, 16),
        HebrewCalendar(),
    )
    assert [value.isoformat() for value in dates] == expected


def test_rscale_yearly_seek_matches_full_scan() -> None:
    """Unbounded YEARLY RSCALE iter_from jumps directly to the target year."""
    rule = RuleIterable(
        Recur.from_rrule("RSCALE=HEBREW;FREQ=YEARLY;INTERVAL=2").freq,
        datetime.date(1920, 1, 1),
        interval=2,
        until=datetime.date(2030, 1, 1),
        calendar_system=HebrewCalendar(),
    )
    cutoff = datetime.date(2020, 1, 1)
    expected = [d for d in rule if isinstance(d, datetime.date) and d >= cutoff]
    assert list(rule.iter_from(cutoff)) == expected
    assert len(expected) == 6
