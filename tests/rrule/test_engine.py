"""Tests for the native RFC 5545 recurrence engine (`ical/rrule/engine.py`).

Validates:
1. Differential parity against `dateutil.rrule` across all 7 frequencies,
   all `BY*` parts, `WKST`, `INTERVAL`, `COUNT`, and `UNTIL` (both parametrized
   curated cases and Hypothesis property tests).
2. Differential parity against the clean-room zero-`dateutil` oracle in
   `tests/spec/checks/rrule_oracle.py` across DST transitions
   (`America/New_York`, `Europe/London`).
3. Native PEP 495 `fold` & DST fixes from #1084:
   - `FREQ=DAILY;BYHOUR=2,3;COUNT=6` spring-forward gap collision does not
     undercount `COUNT`.
   - Out-of-order `UNTIL` across spring-forward gaps.
   - `dtstart.fold=1` preservation on ambiguous fall-back hours.
   - 30-minute DST transitions (`Australia/Lord_Howe`) with `HOURLY;BYMINUTE=...`.
4. Exact O(1) seek equivalence: `iter_from(cutoff)` and `iter_after(cutoff)`
   match naive filtering from `DTSTART` across all frequencies, `BYWEEKNO`,
   `BYSETPOS`, `WKST`, `COUNT`, `UNTIL`, and DST transitions.
"""

from __future__ import annotations

import datetime
from itertools import islice, pairwise
from typing import Any, Literal
from zoneinfo import ZoneInfo

from dateutil import rrule as du_rrule
from hypothesis import given, settings, strategies as st
import pytest

from ical.rrule import RuleIterable
from ical.exceptions import RecurrenceError
from ical.types.recur import Frequency, MonthValue, Recur, Weekday, WeekdayValue

from ..spec.checks.rrule_oracle import (
    OracleFreq,
    OracleRule,
    OracleWeekday,
    expand_rrule,
)

UTC = datetime.UTC
NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
LORD_HOWE = ZoneInfo("Australia/Lord_Howe")

_WEEKDAYS = tuple(Weekday)
_ORACLE_WEEKDAYS = tuple(OracleWeekday)


_DU_FREQ: dict[Frequency, Literal[0, 1, 2, 3, 4, 5, 6]] = {
    Frequency.SECONDLY: du_rrule.SECONDLY,
    Frequency.MINUTELY: du_rrule.MINUTELY,
    Frequency.HOURLY: du_rrule.HOURLY,
    Frequency.DAILY: du_rrule.DAILY,
    Frequency.WEEKLY: du_rrule.WEEKLY,
    Frequency.MONTHLY: du_rrule.MONTHLY,
    Frequency.YEARLY: du_rrule.YEARLY,
}
_DU_WEEKDAY = {
    Weekday.MONDAY: du_rrule.MO,
    Weekday.TUESDAY: du_rrule.TU,
    Weekday.WEDNESDAY: du_rrule.WE,
    Weekday.THURSDAY: du_rrule.TH,
    Weekday.FRIDAY: du_rrule.FR,
    Weekday.SATURDAY: du_rrule.SA,
    Weekday.SUNDAY: du_rrule.SU,
}


def _dateutil_expand(
    rule: Recur, dtstart: datetime.date | datetime.datetime, limit: int = 100
) -> list[datetime.date | datetime.datetime]:
    byweekday = [
        _DU_WEEKDAY[wd.weekday]
        if wd.occurrence is None
        else _DU_WEEKDAY[wd.weekday](wd.occurrence)
        for wd in rule.by_weekday
    ] or None
    bymonth = [m for m in rule.by_month if isinstance(m, int)] or None
    du = du_rrule.rrule(
        freq=_DU_FREQ[rule.freq],
        dtstart=dtstart,
        interval=rule.interval,
        count=rule.count,
        until=rule.until,
        byweekday=byweekday,
        bymonthday=rule.by_month_day or None,
        bymonth=bymonth,
        bysetpos=rule.by_setpos or None,
        byhour=rule.by_hour or None,
        byminute=rule.by_minute or None,
        bysecond=rule.by_second or None,
        byyearday=rule.by_year_day or None,
        byweekno=rule.by_week_no or None,
        wkst=_DU_WEEKDAY[rule.wkst] if rule.wkst else None,
    )
    raw = list(islice(du, limit))
    if type(dtstart) is datetime.date:
        return [d.date() for d in raw]
    return list(raw)


def _make_native(
    rule: Recur, dtstart: datetime.date | datetime.datetime
) -> RuleIterable:
    return RuleIterable(
        rule.freq,
        dtstart,
        interval=rule.interval,
        count=rule.count,
        until=rule.until,
        wkst=rule.wkst,
        by_month=rule.by_month,
        by_week_no=rule.by_week_no,
        by_year_day=rule.by_year_day,
        by_month_day=rule.by_month_day,
        by_weekday=rule.by_weekday,
        by_hour=rule.by_hour,
        by_minute=rule.by_minute,
        by_second=rule.by_second,
        by_setpos=rule.by_setpos,
    )


def _native_expand(
    rule: Recur, dtstart: datetime.date | datetime.datetime, limit: int = 100
) -> list[datetime.date | datetime.datetime]:
    return list(islice(_make_native(rule, dtstart), limit))


def _normalize_aware(
    dt: datetime.date | datetime.datetime,
) -> tuple[object, ...]:
    if type(dt) is datetime.date:
        return ("DATE", dt)
    assert isinstance(dt, datetime.datetime)
    if dt.tzinfo is None:
        return ("FLOATING", dt)
    return (
        "AWARE",
        dt.astimezone(UTC),
        dt.replace(tzinfo=None),
        dt.utcoffset(),
        dt.fold,
    )


# ---------------------------------------------------------------------------
# 1. Curated parity tests vs dateutil.rrule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rrule_str", "dtstart"),
    [
        # All 7 frequencies
        ("FREQ=YEARLY;COUNT=5", datetime.date(2020, 2, 29)),
        ("FREQ=YEARLY;INTERVAL=2;COUNT=5", datetime.datetime(2021, 3, 15, 9, 30)),
        ("FREQ=MONTHLY;COUNT=6", datetime.date(2023, 1, 31)),
        (
            "FREQ=MONTHLY;INTERVAL=2;COUNT=6",
            datetime.datetime(2023, 1, 15, 8, 0, tzinfo=UTC),
        ),
        ("FREQ=WEEKLY;COUNT=6", datetime.date(2024, 1, 1)),
        (
            "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE,FR;WKST=SU;COUNT=10",
            datetime.date(2024, 1, 3),
        ),
        ("FREQ=DAILY;COUNT=10", datetime.date(2024, 2, 25)),
        (
            "FREQ=DAILY;INTERVAL=3;BYDAY=MO,TU,WE,TH,FR;COUNT=10",
            datetime.datetime(2024, 1, 1, 10, 0),
        ),
        (
            "FREQ=HOURLY;INTERVAL=3;COUNT=10",
            datetime.datetime(2024, 6, 1, 9, 15, tzinfo=UTC),
        ),
        (
            "FREQ=HOURLY;BYHOUR=9,12,17;BYMINUTE=0,30;COUNT=10",
            datetime.datetime(2024, 6, 1, 9, 0, tzinfo=UTC),
        ),
        (
            "FREQ=MINUTELY;INTERVAL=15;COUNT=10",
            datetime.datetime(2024, 6, 1, 9, 0, tzinfo=UTC),
        ),
        (
            "FREQ=MINUTELY;BYMINUTE=0,20,40;BYSECOND=0,30;COUNT=10",
            datetime.datetime(2024, 6, 1, 9, 0, tzinfo=UTC),
        ),
        (
            "FREQ=SECONDLY;INTERVAL=20;COUNT=10",
            datetime.datetime(2024, 6, 1, 9, 0, 0, tzinfo=UTC),
        ),
        # BYWEEKNO / BYYEARDAY / BYMONTHDAY / BYDAY / BYSETPOS
        (
            "FREQ=YEARLY;BYWEEKNO=1,52,-1;BYDAY=MO;WKST=MO;COUNT=10",
            datetime.date(2020, 1, 1),
        ),
        (
            "FREQ=YEARLY;BYWEEKNO=1;BYDAY=MO,SU;WKST=SU;COUNT=10",
            datetime.date(2023, 1, 1),
        ),
        ("FREQ=YEARLY;BYYEARDAY=1,60,-1;COUNT=10", datetime.date(2020, 1, 1)),
        ("FREQ=YEARLY;BYMONTH=11;BYDAY=4TH;COUNT=5", datetime.date(2020, 11, 1)),
        ("FREQ=YEARLY;BYDAY=20MO,-1FR;COUNT=8", datetime.date(2022, 1, 1)),
        (
            "FREQ=YEARLY;BYMONTH=1,6;BYMONTHDAY=1,-1;BYSETPOS=1,-1;COUNT=8",
            datetime.date(2022, 1, 1),
        ),
        (
            "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1;COUNT=12",
            datetime.date(2024, 1, 1),
        ),
        ("FREQ=MONTHLY;BYMONTHDAY=13;BYDAY=FR;COUNT=6", datetime.date(2024, 1, 1)),
        ("FREQ=MONTHLY;BYDAY=1MO,-1FR;COUNT=10", datetime.date(2024, 1, 1)),
        # UNTIL bounds
        ("FREQ=DAILY;UNTIL=20240110", datetime.date(2024, 1, 1)),
        (
            "FREQ=HOURLY;INTERVAL=4;UNTIL=20240102T120000Z",
            datetime.datetime(2024, 1, 1, 0, 0, tzinfo=UTC),
        ),
        # Impossible rule terminates cleanly
        ("FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30", datetime.date(2024, 1, 1)),
    ],
    ids=[
        "yearly-leap-day",
        "yearly-interval-2",
        "monthly-31st",
        "monthly-interval-2-utc",
        "weekly-simple",
        "weekly-wkst-su",
        "daily-leap-feb",
        "daily-byday",
        "hourly-interval-3",
        "hourly-byhour-byminute",
        "minutely-interval-15",
        "minutely-byminute-bysecond",
        "secondly-interval-20",
        "yearly-byweekno-mo",
        "yearly-byweekno-wkst-su",
        "yearly-byyearday",
        "yearly-thanksgiving",
        "yearly-nth-weekday-in-year",
        "yearly-bysetpos",
        "monthly-last-weekday",
        "monthly-friday-13th",
        "monthly-first-mo-last-fr",
        "daily-until-date",
        "hourly-until-utc",
        "impossible-feb-30",
    ],
)
def test_curated_parity_with_dateutil(
    rrule_str: str, dtstart: datetime.date | datetime.datetime
) -> None:
    """Native engine matches dateutil.rrule exactly on non-DST Gregorian rules."""
    rule = Recur.from_rrule(rrule_str)
    assert _native_expand(rule, dtstart, limit=50) == _dateutil_expand(
        rule, dtstart, limit=50
    )


# ---------------------------------------------------------------------------
# 2. Hypothesis differential testing vs dateutil.rrule (Gregorian, UTC/naive/date)
# ---------------------------------------------------------------------------


@st.composite
def _gregorian_rule_and_start(
    draw: st.DrawFn,
) -> tuple[Recur, datetime.date | datetime.datetime]:
    freq = draw(
        st.sampled_from(
            [
                Frequency.YEARLY,
                Frequency.MONTHLY,
                Frequency.WEEKLY,
                Frequency.DAILY,
                Frequency.HOURLY,
                Frequency.MINUTELY,
                Frequency.SECONDLY,
            ]
        )
    )
    interval = draw(st.integers(min_value=1, max_value=3))
    count = draw(st.integers(min_value=1, max_value=12))
    wkst = draw(st.sampled_from(_WEEKDAYS))

    year = draw(st.integers(min_value=2020, max_value=2025))
    month = draw(st.integers(min_value=1, max_value=12))
    day = draw(st.integers(min_value=1, max_value=28))
    is_date = freq in (
        Frequency.YEARLY,
        Frequency.MONTHLY,
        Frequency.WEEKLY,
        Frequency.DAILY,
    ) and draw(st.booleans())
    if is_date:
        dtstart: datetime.date | datetime.datetime = datetime.date(year, month, day)
    else:
        hour = draw(st.integers(min_value=0, max_value=23))
        minute = draw(st.sampled_from([0, 15, 30, 45]))
        tz = UTC if draw(st.booleans()) else None
        dtstart = datetime.datetime(year, month, day, hour, minute, 0, tzinfo=tz)

    by_month: list[int] = []
    by_month_day: list[int] = []
    by_year_day: list[int] = []
    by_week_no: list[int] = []
    by_weekday: list[WeekdayValue] = []
    by_hour: list[int] = []
    by_minute: list[int] = []
    by_setpos: list[int] = []

    if freq is Frequency.YEARLY:
        mode = draw(
            st.sampled_from(
                ["none", "month", "weekno", "yearday", "monthday", "weekday"]
            )
        )
        if mode == "month":
            by_month = draw(
                st.lists(st.integers(1, 12), min_size=1, max_size=3, unique=True)
            )
        elif mode == "weekno":
            by_week_no = draw(
                st.lists(
                    st.sampled_from([1, 2, 26, 52, -1]),
                    min_size=1,
                    max_size=2,
                    unique=True,
                )
            )
            by_weekday = [WeekdayValue(draw(st.sampled_from(_WEEKDAYS)))]
        elif mode == "yearday":
            by_year_day = draw(
                st.lists(
                    st.sampled_from([1, 60, 180, -1, -30]),
                    min_size=1,
                    max_size=3,
                    unique=True,
                )
            )
        elif mode == "monthday":
            by_month_day = draw(
                st.lists(
                    st.sampled_from([1, 15, 28, 31, -1]),
                    min_size=1,
                    max_size=2,
                    unique=True,
                )
            )
        elif mode == "weekday":
            if draw(st.booleans()):
                by_month = draw(
                    st.lists(st.integers(1, 12), min_size=1, max_size=2, unique=True)
                )
            nth = draw(st.sampled_from([None, 1, 2, -1]))
            by_weekday = [WeekdayValue(draw(st.sampled_from(_WEEKDAYS)), nth)]
    elif freq is Frequency.MONTHLY:
        if draw(st.booleans()):
            by_month_day = draw(
                st.lists(
                    st.sampled_from([1, 15, 28, 31, -1]),
                    min_size=1,
                    max_size=2,
                    unique=True,
                )
            )
        if draw(st.booleans()):
            nth = draw(st.sampled_from([None, 1, -1]))
            by_weekday = [WeekdayValue(draw(st.sampled_from(_WEEKDAYS)), nth)]
    elif freq is Frequency.WEEKLY:
        if draw(st.booleans()):
            wds = draw(
                st.lists(
                    st.sampled_from(_WEEKDAYS), min_size=1, max_size=3, unique=True
                )
            )
            by_weekday = [WeekdayValue(w) for w in wds]
    elif freq is Frequency.DAILY:
        if draw(st.booleans()):
            wds = draw(
                st.lists(
                    st.sampled_from(_WEEKDAYS), min_size=1, max_size=4, unique=True
                )
            )
            by_weekday = [WeekdayValue(w) for w in wds]
    elif freq is Frequency.HOURLY:
        if draw(st.booleans()):
            by_hour = draw(
                st.lists(
                    st.sampled_from([0, 6, 12, 18]), min_size=1, max_size=3, unique=True
                )
            )
        if draw(st.booleans()):
            by_minute = draw(
                st.lists(st.sampled_from([0, 30]), min_size=1, max_size=2, unique=True)
            )

    if freq in (Frequency.YEARLY, Frequency.MONTHLY, Frequency.WEEKLY) and draw(
        st.booleans()
    ):
        by_setpos = draw(
            st.lists(st.sampled_from([1, 2, -1]), min_size=1, max_size=2, unique=True)
        )

    rule = Recur(
        freq=freq,
        interval=interval,
        count=count,
        wkst=wkst,
        by_month=by_month,
        by_month_day=by_month_day,
        by_year_day=by_year_day,
        by_week_no=by_week_no,
        by_weekday=by_weekday,
        by_hour=by_hour,
        by_minute=by_minute,
        by_setpos=by_setpos,
    )
    return rule, dtstart


@given(data=_gregorian_rule_and_start())
@settings(max_examples=150)
def test_pbt_parity_with_dateutil(
    data: tuple[Recur, datetime.date | datetime.datetime],
) -> None:
    """Native engine matches dateutil.rrule across randomized Gregorian rules."""
    rule, dtstart = data
    try:
        expected = _dateutil_expand(rule, dtstart, limit=20)
    except ValueError:
        # dateutil rejects unreachable BYHOUR/INTERVAL combinations (e.g.
        # FREQ=HOURLY;INTERVAL=2;BYHOUR=0 starting at 01:00) that produce no
        # occurrences; our engine terminates cleanly with an empty sequence.
        assert _native_expand(rule, dtstart, limit=20) == []
        return
    assert _native_expand(rule, dtstart, limit=20) == expected


# ---------------------------------------------------------------------------
# 3. Differential testing vs zero-dateutil DST oracle (rrule_oracle.py)
# ---------------------------------------------------------------------------


def _oracle_to_recur(rule: OracleRule) -> Recur:
    return Recur(
        freq=Frequency(rule.freq.value),
        interval=rule.interval,
        count=rule.count,
        until=rule.until,
        by_weekday=[
            WeekdayValue(Weekday(bd.weekday.name), bd.nth) for bd in rule.byday
        ],
        by_month_day=list(rule.bymonthday),
        by_hour=list(rule.byhour),
        by_minute=list(rule.byminute),
        wkst=Weekday(rule.wkst.name),
    )


@pytest.mark.parametrize(
    ("dtstart", "oracle_rule"),
    [
        # #1084: spring-forward gap collision COUNT undercounting (formerly xfail!)
        (
            datetime.datetime(2025, 3, 8, 2, 0, tzinfo=NY),
            OracleRule(
                freq=OracleFreq.DAILY,
                count=6,
                byhour=(2, 3),
            ),
        ),
        (
            datetime.datetime(2025, 3, 29, 1, 0, tzinfo=LONDON),
            OracleRule(
                freq=OracleFreq.DAILY,
                count=6,
                byhour=(1, 2),
            ),
        ),
        # Fall-back ambiguous hour: stays fold=0 per RFC 5545 §3.3.5
        (
            datetime.datetime(2025, 11, 1, 1, 30, tzinfo=NY),
            OracleRule(freq=OracleFreq.DAILY, count=4),
        ),
        # HOURLY across spring-forward and fall-back (with and without BYMINUTE)
        (
            datetime.datetime(2025, 3, 9, 0, 30, tzinfo=NY),
            OracleRule(freq=OracleFreq.HOURLY, count=6),
        ),
        (
            datetime.datetime(2025, 11, 2, 0, 30, tzinfo=NY),
            OracleRule(freq=OracleFreq.HOURLY, count=6),
        ),
        (
            datetime.datetime(2025, 11, 2, 0, 0, tzinfo=NY),
            OracleRule(freq=OracleFreq.HOURLY, count=8, byminute=(15, 45)),
        ),
        (
            datetime.datetime(2025, 3, 9, 0, 0, tzinfo=NY),
            OracleRule(freq=OracleFreq.HOURLY, count=6, byhour=(1, 2, 3, 4)),
        ),
    ],
    ids=[
        "ny-spring-gap-collision-count-6",
        "london-spring-gap-collision-count-6",
        "ny-fallback-daily-fold0",
        "ny-spring-hourly-pure",
        "ny-fallback-hourly-pure",
        "ny-fallback-hourly-byminute",
        "ny-spring-hourly-byhour",
    ],
)
def test_dst_parity_with_zero_dateutil_oracle(
    dtstart: datetime.datetime, oracle_rule: OracleRule
) -> None:
    """Native engine matches the zero-dateutil DST oracle, including #1084 fixes."""
    expected = [_normalize_aware(d) for d in expand_rrule(dtstart, oracle_rule)]
    actual = [
        _normalize_aware(d)
        for d in _make_native(_oracle_to_recur(oracle_rule), dtstart)
    ]
    assert actual == expected


# ---------------------------------------------------------------------------
# 4. Native PEP 495 fold & 30-min DST edge cases (#1084)
# ---------------------------------------------------------------------------


def test_dtstart_fold1_preserved_while_future_fallbacks_stay_fold0() -> None:
    """An explicit dtstart with fold=1 is preserved; subsequent fall-backs use fold=0."""
    # First Sunday of November is fall-back day in America/New_York (2024-11-03, 2025-11-02).
    dtstart = datetime.datetime(2024, 11, 3, 1, 30, tzinfo=NY, fold=1)
    rule = Recur(
        freq=Frequency.YEARLY,
        by_month=[11],
        by_weekday=[WeekdayValue(Weekday.SUNDAY, 1)],
        count=2,
    )
    occurrences = list(_make_native(rule, dtstart))
    assert len(occurrences) == 2
    first, second = occurrences
    assert isinstance(first, datetime.datetime)
    assert isinstance(second, datetime.datetime)
    assert first == datetime.datetime(2024, 11, 3, 1, 30, tzinfo=NY, fold=1)
    assert first.fold == 1
    assert first.utcoffset() == datetime.timedelta(hours=-5)
    assert second == datetime.datetime(2025, 11, 2, 1, 30, tzinfo=NY, fold=0)
    assert second.fold == 0
    assert second.utcoffset() == datetime.timedelta(hours=-4)


def test_out_of_order_until_across_spring_forward_gap() -> None:
    """UNTIL does not prematurely terminate or emit out-of-order across a DST gap."""
    # NY springs forward 2025-03-09 02:00 EST -> 03:00 EDT (07:00Z).
    # 02:30 shifts to 03:30 EDT (07:30Z), while 03:00 is 07:00Z.
    # With UNTIL=07:15Z, 03:00 EDT (07:00Z) MUST be included and 03:30 EDT (07:30Z) excluded.
    dtstart = datetime.datetime(2025, 3, 9, 1, 0, tzinfo=NY)
    rule = Recur(
        freq=Frequency.DAILY,
        by_hour=[2, 3],
        by_minute=[0, 30],
        until=datetime.datetime(2025, 3, 9, 7, 15, tzinfo=UTC),
    )
    occurrences = list(_make_native(rule, dtstart))
    # 02:00->03:00 EDT (07:00Z) and 03:00 EDT (07:00Z) deduplicate to one 03:00 EDT;
    # 02:30->03:30 EDT (07:30Z) is after UNTIL and excluded.
    assert occurrences == [datetime.datetime(2025, 3, 9, 3, 0, tzinfo=NY)]


def test_lord_howe_30_minute_dst_hourly_byminute() -> None:
    """Australia/Lord_Howe 30-min DST transition preserves local BYMINUTE values."""
    # Lord Howe springs forward 2025-10-05 02:00 (+10:30) -> 02:30 (+11:00).
    dtstart = datetime.datetime(2025, 10, 5, 1, 0, tzinfo=LORD_HOWE)
    rule = Recur(freq=Frequency.HOURLY, by_minute=[15, 45], count=6)
    occurrences = list(_make_native(rule, dtstart))
    assert len(occurrences) == 6
    # Every occurrence must have local minute in {15, 45} and strictly increasing UTC.
    utc_instants = [
        d.astimezone(UTC) for d in occurrences if isinstance(d, datetime.datetime)
    ]
    assert utc_instants == sorted(set(utc_instants))
    assert all(
        isinstance(d, datetime.datetime) and d.minute in (15, 45) for d in occurrences
    )


# ---------------------------------------------------------------------------
# 5. O(1) seek equivalence tests (iter_from & iter_after)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rrule_str", "dtstart", "cutoff"),
    [
        # Unbounded rules queried years later
        (
            "FREQ=YEARLY;INTERVAL=2",
            datetime.date(1601, 3, 25),
            datetime.date(2025, 1, 1),
        ),
        (
            "FREQ=YEARLY;BYWEEKNO=1;BYDAY=MO;WKST=MO",
            datetime.date(2000, 1, 1),
            datetime.date(2025, 12, 28),
        ),
        (
            "FREQ=MONTHLY;BYDAY=-1FR",
            datetime.date(2010, 1, 1),
            datetime.date(2025, 6, 15),
        ),
        (
            "FREQ=MONTHLY;INTERVAL=3;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
            datetime.date(2015, 1, 1),
            datetime.date(2025, 7, 1),
        ),
        (
            "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE,FR;WKST=SU",
            datetime.date(2015, 1, 1),
            datetime.date(2025, 5, 10),
        ),
        ("FREQ=DAILY;INTERVAL=3", datetime.date(2015, 1, 1), datetime.date(2025, 8, 1)),
        (
            "FREQ=HOURLY;INTERVAL=2",
            datetime.datetime(2025, 1, 1, 0, 0, tzinfo=NY),
            datetime.datetime(2025, 11, 2, 0, 0, tzinfo=NY),
        ),
        (
            "FREQ=MINUTELY;INTERVAL=15",
            datetime.datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
            datetime.datetime(2025, 6, 1, 12, 0, tzinfo=UTC),
        ),
        (
            "FREQ=SECONDLY;INTERVAL=30",
            datetime.datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC),
            datetime.datetime(2025, 1, 2, 0, 0, 0, tzinfo=UTC),
        ),
        # Uniform single-occurrence COUNT rules (O(1) seek with exact COUNT)
        (
            "FREQ=DAILY;INTERVAL=2;COUNT=50",
            datetime.date(2025, 1, 1),
            datetime.date(2025, 3, 1),
        ),
        (
            "FREQ=MONTHLY;COUNT=24",
            datetime.date(2024, 1, 15),
            datetime.date(2025, 6, 1),
        ),
        # Filtered COUNT rules (falls back to exact count from DTSTART)
        (
            "FREQ=MONTHLY;BYDAY=5FR;COUNT=5",
            datetime.date(2024, 1, 1),
            datetime.date(2024, 10, 1),
        ),
        (
            "FREQ=MONTHLY;COUNT=10",
            datetime.date(2024, 1, 31),
            datetime.date(2024, 6, 1),
        ),
        # UNTIL-bounded rules
        (
            "FREQ=DAILY;UNTIL=20250410",
            datetime.date(2025, 1, 1),
            datetime.date(2025, 4, 5),
        ),
    ],
    ids=[
        "yearly-1601-outlook",
        "yearly-byweekno-boundary",
        "monthly-last-friday",
        "monthly-bysetpos-interval-3",
        "weekly-wkst-su",
        "daily-interval-3",
        "hourly-ny-fallback-dst",
        "minutely-6-months-ahead",
        "secondly-1-day-ahead",
        "daily-uniform-count",
        "monthly-uniform-count",
        "monthly-filtered-count",
        "monthly-31st-count",
        "daily-until",
    ],
)
def test_iter_from_matches_linear_scan(
    rrule_str: str,
    dtstart: datetime.date | datetime.datetime,
    cutoff: datetime.date | datetime.datetime,
) -> None:
    """`iter_from(cutoff)` yields the exact same occurrences as filtering from DTSTART."""
    rule = Recur.from_rrule(rrule_str)
    engine = _make_native(rule, dtstart)
    sought = list(islice(engine.iter_from(cutoff), 10))

    # For very distant high-frequency rules (like 1601 or 6 months of MINUTELY),
    # compare against a dateutil-free or bounded check; for reasonable distances,
    # compare directly against full linear scan from DTSTART.
    if rrule_str.startswith(("FREQ=MINUTELY", "FREQ=SECONDLY")):
        assert len(sought) == 10
        assert sought[0] >= cutoff
        step_delta = (
            datetime.timedelta(minutes=15)
            if "MINUTELY" in rrule_str
            else datetime.timedelta(seconds=30)
        )
        for a, b in pairwise(sought):
            assert isinstance(a, datetime.datetime) and isinstance(b, datetime.datetime)
            assert b - a == step_delta
        return

    expected = list(islice((d for d in engine if d >= cutoff), 10))
    assert sought == expected


def test_iter_after_includes_all_items_at_or_after_cutoff() -> None:
    """`iter_after` conservatively includes everything >= cutoff."""
    dtstart = datetime.datetime(2020, 1, 1, 9, 0, tzinfo=NY)
    rule = Recur(freq=Frequency.WEEKLY, by_weekday=[WeekdayValue(Weekday.MONDAY)])
    engine = _make_native(rule, dtstart)
    cutoff = datetime.datetime(2025, 6, 1, 0, 0, tzinfo=UTC)
    sought = [
        d
        for d in islice(engine.iter_after(cutoff), 10)
        if isinstance(d, datetime.datetime) and d.astimezone(UTC) >= cutoff
    ][:5]
    expected = list(
        islice(
            (
                d
                for d in engine
                if isinstance(d, datetime.datetime) and d.astimezone(UTC) >= cutoff
            ),
            5,
        )
    )
    assert sought == expected


def test_validation_errors() -> None:
    """Invalid leap month or mismatched UNTIL tz raises RecurrenceError."""
    leap_rule = Recur(
        freq=Frequency.YEARLY,
        rscale="HEBREW",
        by_month=[MonthValue(5, leap=True)],
    )
    with pytest.raises(RecurrenceError, match="Leap month"):
        _make_native(leap_rule, datetime.date(2025, 1, 1))

    naive_until_rule = Recur(
        freq=Frequency.DAILY,
        until=datetime.datetime(2025, 1, 10, 0, 0),
    )
    with pytest.raises(RecurrenceError, match="timezone-aware"):
        _make_native(naive_until_rule, datetime.datetime(2025, 1, 1, 0, 0, tzinfo=UTC))

    aware_until_rule = Recur(
        freq=Frequency.DAILY,
        until=datetime.datetime(2025, 1, 10, 0, 0, tzinfo=UTC),
    )
    with pytest.raises(RecurrenceError, match="naive"):
        _make_native(aware_until_rule, datetime.datetime(2025, 1, 1, 0, 0))


# ---------------------------------------------------------------------------
# 6. Adversarial edge-case regression tests
# ---------------------------------------------------------------------------


def test_weekday_num_attribute() -> None:
    """Each Weekday enum member exposes its Python date.weekday() integer."""
    assert [
        Weekday.MONDAY.weekday_num,
        Weekday.TUESDAY.weekday_num,
        Weekday.WEDNESDAY.weekday_num,
        Weekday.THURSDAY.weekday_num,
        Weekday.FRIDAY.weekday_num,
        Weekday.SATURDAY.weekday_num,
        Weekday.SUNDAY.weekday_num,
    ] == [0, 1, 2, 3, 4, 5, 6]
    assert Weekday("mo") is Weekday.MONDAY
    assert str(Weekday.MONDAY) == "MO"


def test_sparse_subdaily_rule_not_truncated_by_empty_period_limit() -> None:
    """FREQ=MINUTELY;BYHOUR=9 crosses 1,380 empty minutes per day without truncating."""
    rule = Recur(freq=Frequency.MINUTELY, by_hour=[9], count=70)
    dtstart = datetime.datetime(2025, 1, 1, 9, 0)
    got = _native_expand(rule, dtstart, limit=100)
    assert len(got) == 70
    assert got == _dateutil_expand(rule, dtstart, limit=100)


def test_subdaily_date_only_iter_from() -> None:
    """Seeking a sub-daily rule anchored on a DATE dtstart does not crash."""
    engine = RuleIterable(Frequency.HOURLY, datetime.date(2025, 1, 1), count=30)
    sought = list(engine.iter_from(datetime.date(2025, 1, 2)))
    assert sought == [datetime.date(2025, 1, 2)] * 6


def test_year_one_with_wkst_sunday_no_overflow() -> None:
    """Year 1 with WKST=SU does not overflow subtracting days before 0001-01-01."""
    engine = RuleIterable(
        Frequency.YEARLY,
        datetime.date(1, 1, 1),
        wkst=Weekday.SUNDAY,
        by_week_no=[1],
        by_weekday=[WeekdayValue(Weekday.MONDAY)],
        count=2,
    )
    # 0002-01-01 is Tuesday, so with WKST=SU week 1 of year 2 starts 0001-12-30
    # and its Monday is 0001-12-31.
    assert list(engine) == [datetime.date(1, 1, 1), datetime.date(1, 12, 31)]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"interval": 0},
        {"interval": -2},
        {"by_month": [0]},
        {"by_month": [13]},
        {"by_week_no": [0]},
        {"by_year_day": [367]},
        {"by_month_day": [0]},
        {"by_hour": [24]},
        {"by_minute": [60]},
        {"by_second": [61]},
        {"by_setpos": [0]},
    ],
    ids=[
        "interval-0",
        "interval-neg",
        "bymonth-0",
        "bymonth-13",
        "byweekno-0",
        "byyearday-367",
        "bymonthday-0",
        "byhour-24",
        "byminute-60",
        "bysecond-61",
        "bysetpos-0",
    ],
)
def test_direct_constructor_validates_inputs(kwargs: dict[str, Any]) -> None:
    """Invalid interval or out-of-range BY* values raise RecurrenceError immediately."""
    with pytest.raises(RecurrenceError):
        RuleIterable(
            Frequency.DAILY,
            datetime.date(2025, 1, 1),
            **kwargs,
        )


def test_lord_howe_gap_dtstart_hourly_preserves_first_occurrence() -> None:
    """DTSTART inside Australia/Lord_Howe 30-min spring-forward gap starts at resolved 02:45."""
    dtstart = datetime.datetime(2025, 10, 5, 2, 15, tzinfo=LORD_HOWE)
    occurrences = list(RuleIterable(Frequency.HOURLY, dtstart, count=4))
    assert occurrences == [
        datetime.datetime(2025, 10, 5, 2, 45, tzinfo=LORD_HOWE),
        datetime.datetime(2025, 10, 5, 3, 45, tzinfo=LORD_HOWE),
        datetime.datetime(2025, 10, 5, 4, 45, tzinfo=LORD_HOWE),
        datetime.datetime(2025, 10, 5, 5, 45, tzinfo=LORD_HOWE),
    ]


def test_subdaily_preserves_dtstart_microseconds() -> None:
    """Sub-daily rules preserve dtstart.microsecond and never drop DTSTART."""
    dtstart = datetime.datetime(2025, 1, 1, 9, 0, 0, 500000)
    rule = Recur(freq=Frequency.HOURLY, count=3)
    assert _native_expand(rule, dtstart, limit=10) == [
        datetime.datetime(2025, 1, 1, 9, 0, 0, 500000),
        datetime.datetime(2025, 1, 1, 10, 0, 0, 500000),
        datetime.datetime(2025, 1, 1, 11, 0, 0, 500000),
    ]


def test_yearly_interval_2_byweekno_1_december_spillover() -> None:
    """YEARLY;INTERVAL=2;BYWEEKNO=1;BYDAY=MO matches dateutil on Dec 30 spillover."""
    dtstart = datetime.date(2024, 12, 30)
    rule = Recur(
        freq=Frequency.YEARLY,
        interval=2,
        by_week_no=[1],
        by_weekday=[WeekdayValue(Weekday.MONDAY)],
        count=5,
    )
    assert _native_expand(rule, dtstart, limit=10) == _dateutil_expand(
        rule, dtstart, limit=10
    )


def test_iter_from_rejects_tz_mismatch() -> None:
    """`iter_from` raises TypeError when cutoff and dtstart disagree on tz awareness."""
    aware = RuleIterable(
        Frequency.DAILY, datetime.datetime(2025, 1, 1, 9, 0, tzinfo=UTC), count=5
    )
    with pytest.raises(TypeError, match="naive cutoff"):
        list(aware.iter_from(datetime.datetime(2025, 1, 3, 9, 0)))

    naive = RuleIterable(Frequency.DAILY, datetime.datetime(2025, 1, 1, 9, 0), count=5)
    with pytest.raises(TypeError, match="timezone-aware cutoff"):
        list(naive.iter_from(datetime.datetime(2025, 1, 3, 9, 0, tzinfo=UTC)))


def test_aware_dst_minutely_and_secondly() -> None:
    """Aware MINUTELY and SECONDLY rules step in UTC across DST fall-back."""
    dtstart = datetime.datetime(2025, 11, 2, 1, 58, 0, tzinfo=NY)
    minutely = RuleIterable(Frequency.MINUTELY, dtstart, by_second=(0, 30), count=6)
    assert [dt.isoformat() for dt in minutely] == [
        "2025-11-02T01:58:00-04:00",
        "2025-11-02T01:58:30-04:00",
        "2025-11-02T01:59:00-04:00",
        "2025-11-02T01:59:30-04:00",
        "2025-11-02T01:00:00-05:00",
        "2025-11-02T01:00:30-05:00",
    ]

    secondly = RuleIterable(
        Frequency.SECONDLY,
        datetime.datetime(2025, 11, 2, 1, 59, 58, tzinfo=NY),
        by_second=(0, 58, 59),
        count=3,
    )
    assert [dt.isoformat() for dt in secondly] == [
        "2025-11-02T01:59:58-04:00",
        "2025-11-02T01:59:59-04:00",
        "2025-11-02T01:00:00-05:00",
    ]


def test_lord_howe_hourly_byminute_across_30min_transition() -> None:
    """HOURLY;BYMINUTE aligns local minutes across Australia/Lord_Howe's 30-min DST."""
    dtstart = datetime.datetime(2025, 4, 6, 1, 15, tzinfo=LORD_HOWE)
    engine = RuleIterable(Frequency.HOURLY, dtstart, by_minute=(15, 45), count=6)
    assert [dt.isoformat() for dt in engine] == [
        "2025-04-06T01:15:00+11:00",
        "2025-04-06T01:45:00+11:00",
        "2025-04-06T01:45:00+10:30",
        "2025-04-06T02:15:00+10:30",
        "2025-04-06T02:45:00+10:30",
        "2025-04-06T03:15:00+10:30",
    ]


@pytest.mark.parametrize(
    ("dtstart", "cutoff", "expected"),
    [
        (
            datetime.date(2025, 1, 1),
            datetime.datetime(2025, 1, 6, 0, 0),
            [datetime.date(2025, 1, 4), datetime.date(2025, 1, 5)],
        ),
        (
            datetime.datetime(2025, 1, 1, 9, 0),
            datetime.datetime(2025, 1, 6, 0, 0),
            [
                datetime.datetime(2025, 1, 4, 9, 0),
                datetime.datetime(2025, 1, 5, 9, 0),
            ],
        ),
        (
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=UTC),
            datetime.datetime(2025, 1, 6, 0, 0, tzinfo=UTC),
            [
                datetime.datetime(2025, 1, 4, 9, 0, tzinfo=UTC),
                datetime.datetime(2025, 1, 5, 9, 0, tzinfo=UTC),
            ],
        ),
        (
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=UTC),
            datetime.datetime(2025, 1, 6, 0, 0),
            [datetime.datetime(2025, 1, d, 9, 0, tzinfo=UTC) for d in range(1, 6)],
        ),
        (
            datetime.date(2025, 1, 1),
            datetime.datetime.min,
            [datetime.date(2025, 1, d) for d in range(1, 6)],
        ),
    ],
    ids=["date", "naive", "aware", "naive-cutoff-on-aware", "min-overflow"],
)
def test_iter_after_modes(
    dtstart: datetime.date | datetime.datetime,
    cutoff: datetime.datetime,
    expected: list[datetime.date | datetime.datetime],
) -> None:
    """`iter_after` fast-forwards across date, naive, aware, and boundary cutoffs."""
    engine = RuleIterable(Frequency.DAILY, dtstart, count=5)
    assert list(engine.iter_after(cutoff)) == expected


@pytest.mark.parametrize(
    ("freq", "dtstart", "by_week_no", "by_weekday", "expected"),
    [
        (
            Frequency.YEARLY,
            datetime.date(9999, 12, 27),
            (52,),
            (WeekdayValue(Weekday.MONDAY),),
            [datetime.date(9999, 12, 27)],
        ),
        (
            Frequency.MONTHLY,
            datetime.date(9999, 12, 1),
            (),
            (),
            [datetime.date(9999, 12, 1)],
        ),
        (
            Frequency.WEEKLY,
            datetime.date(9999, 12, 27),
            (),
            (),
            [datetime.date(9999, 12, 27)],
        ),
    ],
    ids=["yearly-maxyear", "monthly-maxyear", "weekly-maxyear"],
)
def test_maxyear_overflow_terminates_cleanly(
    freq: Frequency,
    dtstart: datetime.date,
    by_week_no: tuple[int, ...],
    by_weekday: tuple[WeekdayValue, ...],
    expected: list[datetime.date],
) -> None:
    """Rules reaching datetime.MAXYEAR terminate cleanly instead of raising OverflowError."""
    engine = RuleIterable(
        freq, dtstart, count=5, by_week_no=by_week_no, by_weekday=by_weekday
    )
    assert list(engine) == expected


@pytest.mark.parametrize(
    ("dtstart", "rule"),
    [
        (
            datetime.date(2025, 1, 1),
            Recur(freq=Frequency.YEARLY, by_week_no=[1, 20], by_month=[5], count=3),
        ),
        (
            datetime.date(2025, 1, 1),
            Recur(freq=Frequency.YEARLY, by_year_day=[1, 100], by_month=[4], count=3),
        ),
        (
            datetime.date(2025, 1, 1),
            Recur(
                freq=Frequency.MONTHLY, by_month=[3, 6], by_year_day=[60, 152], count=3
            ),
        ),
        (
            datetime.date(2025, 1, 1),
            Recur(
                freq=Frequency.WEEKLY, by_month=[1, 3], by_month_day=[1, 15], count=3
            ),
        ),
        (
            datetime.datetime(2025, 1, 1, 9, 0, 0),
            Recur(freq=Frequency.SECONDLY, by_second=[0, 5], count=3),
        ),
    ],
    ids=[
        "yearly-byweekno-bymonth",
        "yearly-byyearday-bymonth",
        "monthly-bymonth-byyearday",
        "weekly-bymonth-bymonthday",
        "secondly-bysecond",
    ],
)
def test_combined_bypart_filters_match_dateutil(
    dtstart: datetime.date | datetime.datetime,
    rule: Recur,
) -> None:
    """Combined BY* filter intersections match dateutil.rrule."""
    assert _native_expand(rule, dtstart, limit=10) == _dateutil_expand(
        rule, dtstart, limit=10
    )


def test_bound_coercion_empty_rules_and_repr() -> None:
    """Empty bounds, date-on-datetime coercion, MonthValue, and repr behave cleanly."""
    dtstart = datetime.datetime(2025, 3, 1, 9, 0)
    assert list(RuleIterable(Frequency.DAILY, dtstart, count=0)) == []
    assert (
        list(
            RuleIterable(
                Frequency.DAILY, dtstart, until=datetime.datetime(2025, 2, 1, 9, 0)
            )
        )
        == []
    )
    engine = RuleIterable(
        Frequency.MONTHLY,
        dtstart,
        by_month=(MonthValue(3),),
        count=2,
    )
    assert list(engine.iter_from(datetime.date(2025, 1, 1))) == [
        datetime.datetime(2025, 3, 1, 9, 0),
        datetime.datetime(2026, 3, 1, 9, 0),
    ]
    assert list(engine.iter_from(datetime.datetime(2030, 1, 1, 0, 0))) == []
    assert "RuleIterable(freq='MONTHLY'" in repr(engine)


def test_seek_scan_cap_aborts_non_uniform_dense_rule() -> None:
    """Seeking a non-uniform dense COUNT rule raises RecurrenceError instead of spinning."""
    engine = RuleIterable(
        Frequency.SECONDLY,
        datetime.datetime(2020, 1, 1, 0, 0, tzinfo=UTC),
        by_second=(0, 30),
        count=200_000,
    )
    with pytest.raises(RecurrenceError, match="maximum seek scan steps"):
        list(engine.iter_from(datetime.datetime(2026, 6, 1, 12, 0, tzinfo=UTC)))
