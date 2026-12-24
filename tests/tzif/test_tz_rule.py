"""Tests for the tzif library."""

import dataclasses
import datetime
import itertools
from typing import Any, cast

from dateutil import rrule as du_rrule
import pytest

from ical.types.recur import Recur
from ical.tzif import timezoneinfo, tz_rule

TEST_DATETIME = datetime.datetime(2022, 1, 1)


def expand_rule(test_rule: tz_rule.RuleDate) -> datetime.datetime:
    """Test method to expand a rule to a single value."""
    return next(iter(test_rule.as_rrule(TEST_DATETIME)))


def test_standard() -> None:
    """Test standard time with no daylight savings time."""
    rule = tz_rule.parse_tz_rule("EST5")
    assert rule.std.name == "EST"
    assert rule.std.offset == datetime.timedelta(hours=-5)
    assert rule.dst is None
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_standard_plus_offset() -> None:
    """Test standard time with an offset with an explicit plus."""
    rule = tz_rule.parse_tz_rule("EST+5")
    assert rule.std.name == "EST"
    assert rule.std.offset == datetime.timedelta(hours=-5)
    assert rule.dst is None
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_hours_minutes_offset() -> None:
    """Test standard time offset with hours and minutes."""
    rule = tz_rule.parse_tz_rule("EX05:30")
    assert rule.std.name == "EX"
    assert rule.std.offset == datetime.timedelta(hours=-5, minutes=-30)
    assert rule.dst is None
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_hours_minutes_seconds_offset() -> None:
    """Test standard time offset with hours, minutes, and seconds."""
    rule = tz_rule.parse_tz_rule("EX05:30:20")
    assert rule.std.name == "EX"
    assert rule.std.offset == datetime.timedelta(hours=-5, minutes=-30, seconds=-20)
    assert rule.dst is None
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_standard_minus_offset() -> None:
    """Test standard time offset with a negative offset."""
    rule = tz_rule.parse_tz_rule("JST-9")
    assert rule.std.name == "JST"
    assert rule.std.offset == datetime.timedelta(hours=9)
    assert rule.dst is None
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_dst_implicit_offset() -> None:
    """Test daylight savings time with an implicit offset."""
    rule = tz_rule.parse_tz_rule("EST5EDT")
    assert rule.std.name == "EST"
    assert rule.std.offset == datetime.timedelta(hours=-5)
    assert rule.dst
    assert rule.dst.name == "EDT"
    assert rule.dst.offset == datetime.timedelta(hours=-4)
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_standard_dst_implied_offset() -> None:
    """Test standard time with an offset with an explicit plus."""
    rule = tz_rule.parse_tz_rule("PST8PDT")
    assert rule.std.name == "PST"
    assert rule.std.offset == datetime.timedelta(hours=-8)
    assert rule.dst
    assert rule.dst.name == "PDT"
    assert rule.dst.offset == datetime.timedelta(hours=-7)
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_dst_explicit_offset() -> None:
    """Test standard time with no daylight savings time."""
    rule = tz_rule.parse_tz_rule("EST5EDT4")
    assert rule.std.name == "EST"
    assert rule.std.offset == datetime.timedelta(hours=-5)
    assert rule.dst
    assert rule.dst.name == "EDT"
    assert rule.dst.offset == datetime.timedelta(hours=-4)
    assert rule.dst_start is None
    assert rule.dst_end is None


def test_dst_rules() -> None:
    """Test daylight savings start/end value."""
    rule = tz_rule.parse_tz_rule("EST+5EDT,M3.2.0/2,M11.1.0/2")
    assert rule.std.name == "EST"
    assert rule.std.offset == datetime.timedelta(hours=-5)
    assert rule.dst
    assert rule.dst.name == "EDT"
    assert rule.dst.offset == datetime.timedelta(hours=-4)
    assert rule.dst_start
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert rule.dst_start.month == 3
    assert rule.dst_start.week_of_month == 2
    assert rule.dst_start.day_of_week == 0
    assert rule.dst_start.time == datetime.timedelta(hours=2)
    assert rule.dst_end
    assert isinstance(rule.dst_end, tz_rule.RuleDate)
    assert rule.dst_end.month == 11
    assert rule.dst_end.week_of_month == 1
    assert rule.dst_end.day_of_week == 0
    assert rule.dst_end.time == datetime.timedelta(hours=2)

    assert next(
        iter(rule.dst_start.as_rrule(datetime.datetime(2022, 1, 1)))
    ) == datetime.datetime(2022, 3, 13, 2, 0, 0)
    assert next(
        iter(rule.dst_end.as_rrule(datetime.datetime(2022, 1, 1)))
    ) == datetime.datetime(2022, 11, 6, 2, 0, 0)

    assert rule.dst_start.rrule_str == "FREQ=YEARLY;BYMONTH=3;BYDAY=2SU"
    assert rule.dst_end.rrule_str == "FREQ=YEARLY;BYMONTH=11;BYDAY=1SU"


def test_dst_implement_time_rules() -> None:
    """Test daylight savings values rules with no explicit time."""
    rule = tz_rule.parse_tz_rule("EST+5EDT,M3.2.0,M11.1.0")
    assert rule.std.name == "EST"
    assert rule.std.offset == datetime.timedelta(hours=-5)
    assert rule.dst
    assert rule.dst.name == "EDT"
    assert rule.dst.offset == datetime.timedelta(hours=-4)
    assert rule.dst_start
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert rule.dst_start.month == 3
    assert rule.dst_start.week_of_month == 2
    assert rule.dst_start.day_of_week == 0
    assert rule.dst_start.time == datetime.timedelta(hours=2)
    assert rule.dst_end
    assert isinstance(rule.dst_end, tz_rule.RuleDate)
    assert rule.dst_end.month == 11
    assert rule.dst_end.week_of_month == 1
    assert rule.dst_end.day_of_week == 0
    assert rule.dst_end.time == datetime.timedelta(hours=2)


@pytest.mark.parametrize(
    "tz_string",
    [
        "",
        "1234",
        "EST+5EDT,M3.2.0/2",
        "EST+5EDT,M3.2.0/2,M11.1.0/2,M3",
        "EST+5EDT,3.2.0/2,M11.1.0/2",
        "EST+5EDT,M3.2/2,M11.1.0/2",
        "EST+5EDT,M3.2.0.4/2,M11.1.0/2",
        "EST5,M3.2.0,M11.1.0",
        "EST5,M3.2.0",
        "<>0",
        "<bad name>0",
    ],
)
def test_invalid(tz_string: str) -> None:
    """Test an invalid rule occurrence"""
    with pytest.raises(ValueError, match="Unable to parse TZ string"):
        tz_rule.parse_tz_rule(tz_string)


def test_tz_offset() -> None:
    """Test standard time offset with hours and minutes."""
    rule = tz_rule.parse_tz_rule("<-03>3<-02>,M3.5.0/-2,M10.5.0/-1")
    assert rule.std.name == "-03"
    assert rule.std.offset == datetime.timedelta(hours=-3)
    assert rule.dst
    assert rule.dst.name == "-02"
    assert rule.dst.offset == datetime.timedelta(hours=-2)
    assert rule.dst_start
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert rule.dst_start.month == 3
    assert rule.dst_start.week_of_month == 5
    assert rule.dst_start.day_of_week == 0
    assert rule.dst_start.time == datetime.timedelta(hours=-2)
    assert rule.dst_end
    assert isinstance(rule.dst_end, tz_rule.RuleDate)
    assert rule.dst_end.month == 10
    assert rule.dst_end.week_of_month == 5
    assert rule.dst_end.day_of_week == 0
    assert rule.dst_end.time == datetime.timedelta(hours=-1)


def test_iran_rule_offset() -> None:
    """Test a more complex timezone rule."""
    rule = tz_rule.parse_tz_rule("<+0330>-3:30<+0430>,J79/24,J263/24")
    assert rule.std.name == "+0330"
    assert rule.std.offset == datetime.timedelta(hours=3, minutes=30)
    assert rule.dst
    assert rule.dst.name == "+0430"
    assert rule.dst.offset == datetime.timedelta(hours=4, minutes=30)
    assert rule.dst_start
    assert isinstance(rule.dst_start, tz_rule.RuleDay)
    assert rule.dst_start.day_of_year == 79
    assert rule.dst_start.time == datetime.timedelta(hours=24)
    assert rule.dst_end
    assert isinstance(rule.dst_end, tz_rule.RuleDay)
    assert rule.dst_end.day_of_year == 263
    assert rule.dst_end.time == datetime.timedelta(hours=24)


def test_parse_tz_rule_benchmark(benchmark: Any) -> None:
    """Benchmark to measure the speed of parsing."""

    def parse() -> None:
        tz_rule.parse_tz_rule("EST5")
        tz_rule.parse_tz_rule("EST+5EDT,M3.2.0,M11.1.0")
        tz_rule.parse_tz_rule("<-03>3<-02>,M3.5.0/-2,M10.5.0/-1")

    benchmark(parse)


def test_explicit_zero_dst_offset_dublin() -> None:
    """Test explicit 0 DST offset (Europe/Dublin) is not overwritten."""
    rule = tz_rule.parse_tz_rule("IST-1GMT0,M10.5.0,M3.5.0/1")
    assert rule.std.offset == datetime.timedelta(hours=1)
    assert rule.dst is not None
    assert rule.dst.name == "GMT"
    assert rule.dst.offset == datetime.timedelta(hours=0)


def test_zero_transition_time_azores() -> None:
    """Test /0 transition time and implicit 0 DST offset (Atlantic/Azores)."""
    rule = tz_rule.parse_tz_rule("<-01>1<+00>,M3.5.0/0,M10.5.0/1")
    assert rule.std.offset == datetime.timedelta(hours=-1)
    assert rule.dst is not None
    assert rule.dst.offset == datetime.timedelta(hours=0)
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert rule.dst_start.time == datetime.timedelta(hours=0)
    assert isinstance(rule.dst_end, tz_rule.RuleDate)
    assert rule.dst_end.time == datetime.timedelta(hours=1)


@pytest.mark.parametrize(
    ("tz_str", "year", "expected_start", "expected_end"),
    [
        pytest.param(
            "IST-2IDT,M3.4.4/26,M10.5.0",
            2026,
            datetime.datetime(2026, 3, 27, 2, 0),  # Fri 02:00 (Thu 4th + 26h)
            datetime.datetime(2026, 10, 25, 2, 0),
            id="asia-jerusalem-26h",
        ),
        pytest.param(
            "<-02>2<-01>,M3.5.0/-1,M10.5.0/0",
            2026,
            datetime.datetime(2026, 3, 28, 23, 0),  # Sat 23:00 (Sun last - 1h)
            datetime.datetime(2026, 10, 25, 0, 0),
            id="america-nuuk-neg-1h",
        ),
        pytest.param(
            "EET-2EEST,M4.5.5/0,M10.5.4/24",
            2026,
            datetime.datetime(2026, 4, 24, 0, 0),
            datetime.datetime(2026, 10, 30, 0, 0),  # Fri 00:00 (Thu last + 24h)
            id="africa-cairo-24h",
        ),
        pytest.param(
            "EET-2EEST,M3.4.4/50,M10.4.4/50",
            2026,
            datetime.datetime(2026, 3, 28, 2, 0),  # Sat 02:00 (Thu 4th + 50h)
            datetime.datetime(2026, 10, 24, 2, 0),  # Sat 02:00 (Thu 4th + 50h)
            id="asia-gaza-50h",
        ),
    ],
)
def test_rule_date_as_rrule_negative_and_overflow_times(
    tz_str: str,
    year: int,
    expected_start: datetime.datetime,
    expected_end: datetime.datetime,
) -> None:
    """Verify daylight-saving rules shift to the previous or next day when the transition hour is negative or 24+."""
    rule = tz_rule.parse_tz_rule(tz_str)
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert isinstance(rule.dst_end, tz_rule.RuleDate)
    jan1 = datetime.datetime(year, 1, 1)

    start_rrule = rule.dst_start.as_rrule(jan1)
    assert next(iter(start_rrule)) == expected_start
    # Reusable iterable: second iteration returns the same first occurrence
    assert next(iter(start_rrule)) == expected_start

    end_rrule = rule.dst_end.as_rrule(jan1)
    assert next(iter(end_rrule)) == expected_end


@pytest.mark.parametrize(
    ("tz_str", "expected_std", "expected_dst"),
    [
        pytest.param(
            "<GMT+3>-3",
            tz_rule.RuleOccurrence("GMT+3", datetime.timedelta(hours=3)),
            None,
            id="quoted-alphanumeric-std-only",
        ),
        pytest.param(
            "<UTC+1>-1<UTC+2>,M3.2.0,M11.1.0",
            tz_rule.RuleOccurrence("UTC+1", datetime.timedelta(hours=1)),
            tz_rule.RuleOccurrence("UTC+2", datetime.timedelta(hours=2)),
            id="quoted-alphanumeric-with-dst",
        ),
    ],
)
def test_quoted_alphanumeric_designations(
    tz_str: str,
    expected_std: tz_rule.RuleOccurrence,
    expected_dst: tz_rule.RuleOccurrence | None,
) -> None:
    """RFC 8536 §3.3.1 quoted designations allow alphanumeric characters and signs."""
    rule = tz_rule.parse_tz_rule(tz_str)
    assert rule.std == expected_std
    assert rule.dst == expected_dst


@pytest.mark.parametrize(
    "tz_str",
    [
        pytest.param("IST-2IDT,M3.4.4/26,M10.5.0", id="asia-jerusalem-26h"),
        pytest.param("<-02>2<-01>,M3.5.0/-1,M10.5.0/0", id="america-nuuk-neg-1h"),
        pytest.param("EET-2EEST,M4.5.5/0,M10.5.4/24", id="africa-cairo-24h"),
        pytest.param("EET-2EEST,M3.4.4/50,M10.4.4/50", id="asia-gaza-50h"),
        pytest.param("<-04>4<-03>,M9.1.6/24,M4.1.6/24", id="america-santiago-24h"),
        pytest.param("TEST0TDST,M3.1.0/-1,M2.5.0/24", id="month-boundary-feb-leap"),
        pytest.param("TEST0TDST,M2.5.0/-1,M1.1.0/-1", id="feb-neg-and-jan-dec-wrap"),
        pytest.param("TEST0TDST,M4.4.4/72,M10.5.0/0", id="week4-next-month-overflow"),
        pytest.param("TEST0TDST,M2.4.0/50,M10.5.0/0", id="feb-week4-50h"),
        pytest.param("TEST0TDST,M2.4.1/26,M10.5.0/0", id="feb-week4-26h"),
        pytest.param("TEST0TDST,M2.4.0/167,M10.5.0/0", id="feb-week4-167h"),
    ],
)
def test_rrule_observances_matches_as_rrule_across_years(tz_str: str) -> None:
    """Verify rrule_observances expands identically to as_rrule across 2020-2040."""
    rule = tz_rule.parse_tz_rule(tz_str)
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert isinstance(rule.dst_end, tz_rule.RuleDate)
    start = datetime.datetime(2020, 1, 1)
    end = datetime.datetime(2040, 12, 31, 23, 59, 59)

    for rule_date in (rule.dst_start, rule.dst_end):
        expected: list[datetime.datetime] = []
        for dt in rule_date.as_rrule(start):
            if dt > end:
                break
            if dt >= start:
                expected.append(dt)

        actual: list[datetime.datetime] = []
        for obs_start, rrule_str in rule_date.rrule_observances(start):
            for dt in du_rrule.rrulestr(rrule_str, dtstart=obs_start):
                if dt > end:
                    break
                actual.append(dt)
        actual.sort()
        assert actual == expected


def test_feb_week4_rrule_observances_round_trips_through_recur() -> None:
    """Feb week-4 extended offsets emit BYYEARDAY rules tracking Feb 29 and Mar 1."""
    rule = tz_rule.parse_tz_rule("TEST0TDST,M2.4.0/50,M10.5.0/0")
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    start = datetime.datetime(2020, 1, 1)
    observances = rule.dst_start.rrule_observances(start)
    assert len(observances) == 1
    obs_start, rrule_str = observances[0]
    recur = Recur.from_rrule(rrule_str)
    end = datetime.datetime(2028, 12, 31, 23, 59, 59)
    occurrences = list(
        itertools.takewhile(lambda dt: dt <= end, recur.as_rrule(obs_start))
    )
    assert datetime.datetime(2022, 3, 1, 2, 0) in occurrences
    assert datetime.datetime(2028, 2, 29, 2, 0) in occurrences
    assert datetime.datetime(2028, 3, 1, 2, 0) not in occurrences


@pytest.mark.parametrize(
    "tz_string",
    [
        pytest.param("EST25", id="std-offset-over-24h"),
        pytest.param("EST5:60", id="std-minutes-60"),
        pytest.param("EST5:00:60", id="std-seconds-60"),
        pytest.param("EST5EDT,M0.1.0,M11.1.0", id="month-0"),
        pytest.param("EST5EDT,M13.1.0,M11.1.0", id="month-13"),
        pytest.param("EST5EDT,M3.0.0,M11.1.0", id="week-0"),
        pytest.param("EST5EDT,M3.6.0,M11.1.0", id="week-6"),
        pytest.param("EST5EDT,M3.1.7,M11.1.0", id="day-of-week-7"),
        pytest.param("EST5EDT,J0,J365", id="julian-0"),
        pytest.param("EST5EDT,J366,J1", id="julian-366"),
        pytest.param("EST5EDT,M3.1.0/168,M11.1.0", id="transition-hour-168"),
        pytest.param("EST5EDT,M3.1.0/-168,M11.1.0", id="transition-hour-neg-168"),
        pytest.param("EST5EDT,M3.1.0/2:60,M11.1.0", id="transition-minutes-60"),
    ],
)
def test_parse_tz_rule_rejects_out_of_range_values(tz_string: str) -> None:
    """Out-of-range POSIX TZ rule fields raise ValueError instead of crashing later."""
    with pytest.raises(ValueError):
        tz_rule.parse_tz_rule(tz_string)


@pytest.mark.parametrize(
    "tz_str",
    [
        pytest.param("EST5EDT,M1.1.0/-167,M12.5.6/167", id="northern-extreme"),
        pytest.param("EST5EDT,M12.5.6/167,M1.1.0/-167", id="southern-extreme"),
    ],
)
def test_tzinfo_boundary_years_with_extended_posix_offsets_do_not_overflow(
    tz_str: str,
) -> None:
    """Valid RFC 8536 extended transition offsets clamp cleanly at year 1 and year 9999."""
    rule = tz_rule.parse_tz_rule(tz_str)
    tz = timezoneinfo.TzInfo(rule)
    for dt in (
        datetime.datetime(1, 1, 1, 0, 0, fold=0),
        datetime.datetime(1, 1, 1, 0, 0, fold=1),
        datetime.datetime(9999, 12, 31, 23, 59, fold=0),
        datetime.datetime(9999, 12, 31, 23, 59, fold=1),
    ):
        assert tz.utcoffset(dt) in (
            datetime.timedelta(hours=-5),
            datetime.timedelta(hours=-4),
        )


def test_rule_date_is_frozen_and_hashable() -> None:
    """Verify RuleDate is immutable and supports value-based hashing."""
    rule_date = tz_rule.RuleDate(
        month=3,
        day_of_week=0,
        week_of_month=2,
        time=datetime.timedelta(hours=2),
    )
    equal_rule_date = tz_rule.RuleDate(
        month=3,
        day_of_week=0,
        week_of_month=2,
        time=datetime.timedelta(hours=2),
    )
    assert hash(rule_date) == hash(equal_rule_date)
    assert len({rule_date, equal_rule_date}) == 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        cast(Any, rule_date).month = 4
