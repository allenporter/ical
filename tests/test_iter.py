"""Tests for the iter library."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime
import random
import threading
import zoneinfo
from collections.abc import Generator, Iterable
from typing import Any
from unittest.mock import patch

import pytest
from dateutil import rrule

import ical.recurrence as iter_rrule_mod
from ical.recurrence import (
    as_rrule,
    build_rrule,
    has_occurrence,
    rule_is_expandable,
)
from ical.event import Event
from ical.iter import (
    MergedIterable,
    RecurIterable,
    RecurrenceError,
    RulesetIterable,
    SortableItemValue,
    SortedItemIterable,
)
from ical.calendar_stream import IcsCalendarStream
from ical.rrule import RuleIterable
from ical.rrule.ruleset import between, first_at_or_after
from ical.timeline import calendar_timeline
from ical.timespan import Timespan
from ical.types.duration import Duration
from ical.types.period import Period
from ical.types.recur import Frequency, Recur, Weekday, WeekdayValue
from ical.util import resolve_dst_gap

EMPTY_LIST: list[bool] = []
EMPTY_ITERABLE_LIST: list[Iterable[bool]] = []


def test_merged_empty() -> None:
    """Test iterating over an empty input."""

    with pytest.raises(StopIteration):
        next(iter(MergedIterable(EMPTY_ITERABLE_LIST)))

    with pytest.raises(StopIteration):
        next(iter(MergedIterable([EMPTY_LIST, EMPTY_LIST])))


def test_merge_is_sorted() -> None:
    """Test that the merge result of two sorted inputs is sorted."""
    merged_it = MergedIterable([[1, 3, 5], [2, 4, 6]])
    assert list(merged_it) == [1, 2, 3, 4, 5, 6]


def test_recur_empty() -> None:
    """Test recur with an empty input."""

    def _is_even_year(value: datetime.date) -> bool:
        return value.year % 2 == 0

    input_dates = [
        datetime.date(2022, 1, 1),
        datetime.date(2023, 1, 1),
        datetime.date(2024, 1, 1),
    ]
    recur_it = RecurIterable(_is_even_year, input_dates)
    assert list(recur_it) == [True, False, True]
    # an iterator is an iterable
    assert list(iter(iter(recur_it))) == [True, False, True]


def test_merge_false_values() -> None:
    """Test the merged iterator can handle values evaluating to False."""
    merged_it: Iterable[float | int] = MergedIterable([[0, 1], [-2, 0, 0.5, 2]])
    assert list(merged_it) == [-2, 0, 0, 0.5, 1, 2]


@pytest.mark.parametrize(
    "num_iters,num_objects",
    [
        (10, 10),
        (10, 100),
        (10, 1000),
        (100, 10),
        (100, 100),
    ],
)
def test_benchmark_merged_iter(
    num_iters: int, num_objects: int, benchmark: Any
) -> None:
    """Add a benchmark for the merged iterator."""

    def gen_items() -> Generator[float, None, None]:
        nonlocal num_objects
        for _ in range(num_objects):
            yield random.random()

    def exhaust() -> int:
        nonlocal num_iters
        merged_it = MergedIterable([gen_items() for _ in range(num_iters)])
        return sum(1 for _ in merged_it)

    result = benchmark(exhaust)
    assert result == num_iters * num_objects


def test_debug_invalid_rules() -> None:
    """Exercise debug information by creating rules not supported by dateutil."""
    recur_iter = RulesetIterable(
        datetime.datetime(2022, 12, 19, 5, 0, 0),
        [
            rrule.rrule(
                freq=rrule.DAILY,
                dtstart=datetime.datetime(2022, 12, 19, 5, 0, 0),
                count=3,
            )
        ],
        [datetime.date(2022, 12, 22)],
        [datetime.date(2022, 12, 23)],
    )
    with pytest.raises(RecurrenceError) as exc_info:
        list(recur_iter)

    assert exc_info.value.args[0].startswith(
        "Error evaluating recurrence rule (RulesetIterable(dtstart=2022-12-19 05:00:00, "
        "rrule=['DTSTART:20221219T050000\\nRRULE:FREQ=DAILY;COUNT=3'], "
        "rdate=[datetime.date(2022, 12, 22)], "
        "exdate=[datetime.date(2022, 12, 23)]))"
    )


def test_debug_invalid_rule_without_recur() -> None:
    """Test debugging information for another variation of unsupported ruleset."""
    recur_iter = RulesetIterable(
        datetime.datetime(2022, 12, 19, 5, 0, 0),
        [],
        [datetime.date(2022, 12, 22)],
        [datetime.datetime(2022, 12, 23, 5, 0, 0)],
    )
    with pytest.raises(RecurrenceError) as exc_info:
        list(recur_iter)

    assert exc_info.value.args[0].startswith(
        "Error evaluating recurrence rule (RulesetIterable(dtstart=2022-12-19 05:00:00, "
        "rrule=[], "
        "rdate=[datetime.date(2022, 12, 22)], "
        "exdate=[datetime.datetime(2022, 12, 23, 5, 0)]))"
    )


_NY = zoneinfo.ZoneInfo("America/New_York")
_UTC = datetime.UTC


@pytest.mark.parametrize(
    ("dtstart", "rdate", "exdate", "expected"),
    [
        (
            datetime.date(2026, 9, 22),
            [datetime.date(2026, 10, 27), datetime.date(2026, 12, 1)],
            [],
            [
                datetime.date(2026, 9, 22),
                datetime.date(2026, 10, 27),
                datetime.date(2026, 12, 1),
            ],
        ),
        # DTSTART also listed in RDATE is a single instance
        (
            datetime.date(2026, 9, 22),
            [datetime.date(2026, 9, 22), datetime.date(2026, 10, 27)],
            [],
            [datetime.date(2026, 9, 22), datetime.date(2026, 10, 27)],
        ),
        # EXDATE takes precedence over DTSTART
        (
            datetime.date(2026, 9, 22),
            [datetime.date(2026, 10, 27)],
            [datetime.date(2026, 9, 22)],
            [datetime.date(2026, 10, 27)],
        ),
        # An RDATE before DTSTART is still returned in order
        (
            datetime.date(2026, 9, 22),
            [datetime.date(2026, 9, 1)],
            [],
            [datetime.date(2026, 9, 1), datetime.date(2026, 9, 22)],
        ),
        # Floating times
        (
            datetime.datetime(2026, 9, 22, 12, 0),
            [datetime.datetime(2026, 10, 27, 12, 0)],
            [],
            [
                datetime.datetime(2026, 9, 22, 12, 0),
                datetime.datetime(2026, 10, 27, 12, 0),
            ],
        ),
        # Timezone aware times
        (
            datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_NY),
            [datetime.datetime(2026, 10, 27, 16, 0, tzinfo=_UTC)],
            [],
            [
                datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_NY),
                datetime.datetime(2026, 10, 27, 16, 0, tzinfo=_UTC),
            ],
        ),
        # The same instant spelled in another timezone is a single instance
        (
            datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_NY),
            [
                datetime.datetime(2026, 9, 22, 16, 0, tzinfo=_UTC),
                datetime.datetime(2026, 10, 27, 16, 0, tzinfo=_UTC),
            ],
            [],
            [
                datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_NY),
                datetime.datetime(2026, 10, 27, 16, 0, tzinfo=_UTC),
            ],
        ),
        # Aware DTSTART with floating RDATE anchors RDATE to DTSTART's zone
        (
            datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_NY),
            [datetime.datetime(2026, 10, 27, 12, 0)],
            [],
            [
                datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_NY),
                datetime.datetime(2026, 10, 27, 12, 0, tzinfo=_NY),
            ],
        ),
        # RDATE as a PERIOD
        (
            datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_UTC),
            [
                Period(
                    start=datetime.datetime(2026, 10, 27, 12, 0, tzinfo=_UTC),
                    end=datetime.datetime(2026, 10, 27, 14, 0, tzinfo=_UTC),
                )
            ],
            [],
            [
                datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_UTC),
                datetime.datetime(2026, 10, 27, 12, 0, tzinfo=_UTC),
            ],
        ),
    ],
    ids=[
        "date",
        "dtstart-also-in-rdate",
        "exdate-of-dtstart",
        "rdate-before-dtstart",
        "floating",
        "timezone-aware",
        "same-instant-other-timezone",
        "aware-dtstart-floating-rdate",
        "period",
    ],
)
def test_rdate_without_rrule_includes_dtstart(
    dtstart: datetime.datetime | datetime.date,
    rdate: list[datetime.datetime | datetime.date | Period],
    exdate: list[datetime.datetime | datetime.date],
    expected: list[datetime.datetime | datetime.date],
) -> None:
    """Test that DTSTART is the first instance of an RDATE only recurrence set."""
    result = list(RulesetIterable(dtstart, [], rdate, exdate))
    # Equality compares instants across timezones, so also compare the zone
    # and wall-clock time that each instance keeps.
    assert [value.isoformat() for value in result] == [
        value.isoformat() for value in expected
    ]


@pytest.mark.parametrize(
    ("dtstart", "rdate"),
    [
        (
            datetime.date(2026, 9, 22),
            [datetime.datetime(2026, 10, 27, 12, 0, tzinfo=_UTC)],
        ),
        (
            datetime.datetime(2026, 9, 22, 12, 0, tzinfo=_UTC),
            [datetime.date(2026, 10, 27)],
        ),
    ],
    ids=["date-dtstart", "date-rdate"],
)
def test_rdate_without_rrule_incomparable_dtstart(
    dtstart: datetime.datetime | datetime.date,
    rdate: list[datetime.datetime | datetime.date | Period],
) -> None:
    """Test a DTSTART that can't be ordered against the RDATE values."""
    with pytest.raises(RecurrenceError):
        list(RulesetIterable(dtstart, [], rdate, []))


def test_rdates_distinguish_folds_and_deduplicate_instants() -> None:
    """The two 01:30 occurrences are distinct, even when one is repeated in UTC."""
    first = datetime.datetime(2023, 11, 5, 1, 30, tzinfo=_NY)
    second = first.replace(fold=1)
    dates = RulesetIterable(first, [], [second, second.astimezone(_UTC)], [])
    assert [dt.isoformat() for dt in dates] == [first.isoformat(), second.isoformat()]


def test_exdate_only_excludes_the_matching_fold() -> None:
    """An EXDATE in the second hour must not exclude the first hour."""
    first = datetime.datetime(2023, 11, 5, 1, 30, tzinfo=_NY)
    second = first.replace(fold=1)
    rule = rrule.rrule(freq=rrule.DAILY, dtstart=first, count=1)
    dates = RulesetIterable(first, [rule], [second], [second])
    assert [dt.isoformat() for dt in dates] == [first.isoformat()]


@pytest.mark.parametrize("exdate_fold", [0, 1], ids=["fold0", "fold1"])
def test_aware_dtstart_floating_exdate_excludes_only_fold0(exdate_fold: int) -> None:
    """Floating EXDATE on an aware series anchors to DTSTART's zone with fold=0."""
    dtstart = datetime.datetime(2026, 11, 1, 0, 30, tzinfo=_NY)
    recur = Recur.from_rrule("FREQ=HOURLY;COUNT=4")
    floating_exdate = datetime.datetime(2026, 11, 1, 1, 30, fold=exdate_fold)
    occurrences = list(
        iter_rrule_mod.as_rrule(recur, [], [floating_exdate], dtstart) or ()
    )
    assert [
        (dt.isoformat(), dt.fold)
        for dt in occurrences
        if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T00:30:00-04:00", 0),
        ("2026-11-01T01:30:00-05:00", 1),
        ("2026-11-01T02:30:00-05:00", 0),
    ]


def test_aware_dtstart_floating_rdate_resolves_dst_gap() -> None:
    """Floating RDATE anchored to an aware DTSTART resolves spring-forward gaps."""
    dtstart = datetime.datetime(2026, 3, 7, 2, 30, tzinfo=_NY)
    gap_rdate = datetime.datetime(2026, 3, 8, 2, 30)
    occurrences = list(RulesetIterable(dtstart, [], [gap_rdate], []))
    assert [dt.isoformat() for dt in occurrences] == [
        "2026-03-07T02:30:00-05:00",
        "2026-03-08T03:30:00-04:00",
    ]


@pytest.mark.parametrize(
    ("target_safe_cutoff", "expected_indices"),
    [
        (datetime.datetime(2023, 11, 5, 1, 30, tzinfo=_NY, fold=0), [0, 1, 2]),
        (datetime.datetime(2023, 11, 5, 1, 50, tzinfo=_NY, fold=0), [1, 2]),
        (datetime.datetime(2023, 11, 5, 1, 10, tzinfo=_NY, fold=1), [1, 2]),
        (datetime.datetime(2023, 11, 5, 1, 30, tzinfo=_NY, fold=1), [2]),
    ],
    ids=[
        "before-first",
        "between-first-and-second-fold0",
        "before-second-fold1",
        "after-second",
    ],
)
def test_iter_after_across_dst_fallback_repeated_hour(
    target_safe_cutoff: datetime.datetime,
    expected_indices: list[int],
) -> None:
    """iter_after bisects by UTC instant even when safe_cutoff lands in a repeated hour."""
    first = datetime.datetime(2023, 11, 5, 1, 45, tzinfo=_NY, fold=0)
    second = datetime.datetime(2023, 11, 5, 1, 15, tzinfo=_NY, fold=1)
    third = datetime.datetime(2023, 11, 6, 1, 45, tzinfo=_NY, fold=0)
    all_dates = [first, second, third]
    rule = rrule.rrule(freq=rrule.DAILY, dtstart=first, count=2)
    ruleset = RulesetIterable(first, [rule], [second], [])
    # Populate the cache first so iter_after exercises bisect_left on cached local times.
    assert [dt.isoformat() for dt in ruleset] == [dt.isoformat() for dt in all_dates]

    got = [
        dt.isoformat() for dt in ruleset.iter_after(target_safe_cutoff.astimezone(_UTC))
    ]
    assert got == [all_dates[i].isoformat() for i in expected_indices]


def test_aware_rdate_with_naive_rrule_raises_recurrence_error_without_poisoning_cache() -> (
    None
):
    """A naive RRULE with aware DTSTART/RDATE raises RecurrenceError on every iteration."""
    dtstart = datetime.datetime(2024, 11, 3, 1, 45, tzinfo=_NY)
    naive_rule = rrule.rrule(
        freq=rrule.DAILY, dtstart=datetime.datetime(2024, 11, 3, 1, 45), count=2
    )
    rdate = [datetime.datetime(2024, 11, 3, 1, 15, tzinfo=_NY, fold=1)]
    ruleset = RulesetIterable(dtstart, [naive_rule], rdate, [])

    for _ in range(2):
        with pytest.raises(RecurrenceError):
            list(ruleset)


def test_instant_merged_ruleset_is_reiterable() -> None:
    """The instant-merged ruleset can be iterated more than once."""
    first = datetime.datetime(2023, 11, 5, 1, 45, tzinfo=_NY, fold=0)
    second = datetime.datetime(2023, 11, 5, 1, 15, tzinfo=_NY, fold=1)
    rule = rrule.rrule(freq=rrule.DAILY, dtstart=first, count=1)
    source = RulesetIterable(first, [rule], [second], [])
    expected = [first.isoformat(), second.isoformat()]
    assert [dt.isoformat() for dt in source] == expected
    assert [dt.isoformat() for dt in source] == expected


def test_without_rrule_or_rdate_is_dtstart() -> None:
    """Test that a set with neither RRULE nor RDATE is just DTSTART."""
    dtstart = datetime.datetime(2026, 9, 22, 12, 0)
    assert list(RulesetIterable(dtstart, [], [], [])) == [dtstart]


def test_rrule_and_rdate_dtstart_not_duplicated() -> None:
    """Test that an RRULE with RDATE still returns DTSTART exactly once."""
    dtstart = datetime.date(2026, 9, 22)
    recur_iter = RulesetIterable(
        dtstart,
        [rrule.rrule(freq=rrule.WEEKLY, dtstart=dtstart, count=2)],
        [datetime.date(2026, 9, 22), datetime.date(2026, 12, 1)],
        [],
    )
    assert list(recur_iter) == [
        datetime.date(2026, 9, 22),
        datetime.date(2026, 9, 29),
        datetime.date(2026, 12, 1),
    ]


def test_ruleset_iterable_independent_instances() -> None:
    """Test that separate RulesetIterable instances for the same rule produce identical results."""
    dtstart = datetime.date(2020, 1, 1)
    rule = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2020, 1, 1))

    r1 = RulesetIterable(dtstart, [rule], [], [])
    it1 = iter(r1)
    first_3 = [next(it1) for _ in range(3)]
    assert first_3 == [
        datetime.date(2020, 1, 1),
        datetime.date(2021, 1, 1),
        datetime.date(2022, 1, 1),
    ]

    r2 = RulesetIterable(dtstart, [rule], [], [])
    it2 = iter(r2)
    assert [next(it2) for _ in range(4)] == [
        datetime.date(2020, 1, 1),
        datetime.date(2021, 1, 1),
        datetime.date(2022, 1, 1),
        datetime.date(2023, 1, 1),
    ]


def test_ruleset_iterable_different_exdates() -> None:
    """Test that modifying exdate produces an independent occurrence stream."""
    dtstart = datetime.date(2020, 1, 1)
    rule = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2020, 1, 1))

    r1 = RulesetIterable(dtstart, [rule], [], [])
    it1 = iter(r1)
    assert next(it1) == datetime.date(2020, 1, 1)
    assert next(it1) == datetime.date(2021, 1, 1)

    r2 = RulesetIterable(dtstart, [rule], [], [datetime.date(2021, 1, 1)])
    it2 = iter(r2)
    assert next(it2) == datetime.date(2020, 1, 1)
    assert next(it2) == datetime.date(2022, 1, 1)


def test_ruleset_distinct_timezones_with_same_initial_offset() -> None:
    """Test that rules in distinct timezones with the same initial UTC offset stay distinct."""
    tz_ny = zoneinfo.ZoneInfo("America/New_York")
    tz_cancun = zoneinfo.ZoneInfo("America/Cancun")

    e_ny = Event(
        summary="NY",
        dtstart=datetime.datetime(2025, 3, 8, 9, 0, tzinfo=tz_ny),
        dtend=datetime.datetime(2025, 3, 8, 10, 0, tzinfo=tz_ny),
        rrule=Recur(freq=Frequency.DAILY, count=3),
    )
    e_cancun = Event(
        summary="Cancun",
        dtstart=datetime.datetime(2025, 3, 8, 9, 0, tzinfo=tz_cancun),
        dtend=datetime.datetime(2025, 3, 8, 10, 0, tzinfo=tz_cancun),
        rrule=Recur(freq=Frequency.DAILY, count=3),
    )
    e_utc = Event(
        summary="UTC",
        dtstart=datetime.datetime(2025, 3, 8, 14, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 3, 8, 15, 0, tzinfo=datetime.UTC),
        rrule=Recur(freq=Frequency.DAILY, count=3),
    )

    ny_rule = e_ny.as_rrule()
    assert ny_rule is not None
    ny_dates = list(ny_rule)
    assert all(isinstance(d, datetime.datetime) and d.tzinfo is tz_ny for d in ny_dates)

    cancun_rule = e_cancun.as_rrule()
    assert cancun_rule is not None
    cancun_dates = list(cancun_rule)
    assert all(
        isinstance(d, datetime.datetime) and d.tzinfo is tz_cancun for d in cancun_dates
    )
    assert ny_dates[1] != cancun_dates[1]

    utc_rule = e_utc.as_rrule()
    assert utc_rule is not None
    utc_dates = list(utc_rule)
    assert all(
        isinstance(d, datetime.datetime) and d.tzinfo is datetime.UTC for d in utc_dates
    )


def test_ruleset_iterable_concurrent_error() -> None:
    """Test that concurrent consumers all receive RecurrenceError when a rule fails."""
    num_threads = 4
    barrier = threading.Barrier(num_threads)

    def consume_invalid() -> None:
        recur_iter = RulesetIterable(
            datetime.datetime(2022, 12, 19, 5, 0, 0),
            [
                rrule.rrule(
                    freq=rrule.DAILY,
                    dtstart=datetime.datetime(2022, 12, 19, 5, 0, 0),
                    count=3,
                )
            ],
            [datetime.date(2022, 12, 22)],
            [datetime.date(2022, 12, 23)],
        )
        barrier.wait()
        with pytest.raises(RecurrenceError):
            list(recur_iter)

    with ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(consume_invalid) for _ in range(num_threads)]
        for f in futures:
            f.result()


@pytest.mark.parametrize(
    ("dt", "expected"),
    [
        pytest.param(
            datetime.date(2026, 3, 8),
            datetime.date(2026, 3, 8),
            id="date-unchanged",
        ),
        pytest.param(
            datetime.datetime(2026, 3, 8, 2, 30),
            datetime.datetime(2026, 3, 8, 2, 30),
            id="naive-unchanged",
        ),
        pytest.param(
            datetime.datetime(2026, 3, 8, 2, 30, tzinfo=datetime.UTC),
            datetime.datetime(2026, 3, 8, 2, 30, tzinfo=datetime.UTC),
            id="utc-unchanged",
        ),
        pytest.param(
            datetime.datetime(
                2026, 3, 8, 2, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            datetime.datetime(
                2026, 3, 8, 3, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            id="ny-gap-start-0200",
        ),
        pytest.param(
            datetime.datetime(
                2026, 3, 8, 2, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            datetime.datetime(
                2026, 3, 8, 3, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            id="ny-gap-mid-0230",
        ),
        pytest.param(
            datetime.datetime(
                2026, 3, 8, 3, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            datetime.datetime(
                2026, 3, 8, 3, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            id="ny-post-gap-0300",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=0
            ),
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=0
            ),
            id="ny-fallback-fold0-unchanged",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=1
            ),
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=1
            ),
            id="ny-fallback-fold1-unchanged",
        ),
        pytest.param(
            datetime.datetime(
                2026, 10, 4, 2, 15, tzinfo=zoneinfo.ZoneInfo("Australia/Lord_Howe")
            ),
            datetime.datetime(
                2026, 10, 4, 2, 45, tzinfo=zoneinfo.ZoneInfo("Australia/Lord_Howe")
            ),
            id="lord-howe-30m-gap",
        ),
    ],
)
def test_resolve_dst_gap(
    dt: datetime.date | datetime.datetime,
    expected: datetime.date | datetime.datetime,
) -> None:
    """RFC 5545 §3.3.5 resolves spring-forward gaps while preserving valid times."""
    result = resolve_dst_gap(dt)
    assert result == expected
    if isinstance(result, datetime.datetime) and isinstance(
        expected, datetime.datetime
    ):
        assert result.fold == expected.fold


def test_ruleset_iterable_resolves_spring_forward_dst_gap() -> None:
    """RulesetIterable shifts spring-forward RRULE and RDATE gap times forward."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 3, 7, 2, 30, tzinfo=ny)
    rule = RuleIterable(Frequency.DAILY, dtstart, count=3)

    occurrences = list(RulesetIterable(dtstart, [rule], [], []))
    assert [
        dt.isoformat() for dt in occurrences if isinstance(dt, datetime.datetime)
    ] == [
        "2026-03-07T02:30:00-05:00",
        "2026-03-08T03:30:00-04:00",
        "2026-03-09T02:30:00-04:00",
    ]

    # Explicit RDATE in spring-forward gap also resolves forward; EXDATE excludes it.
    gap_rdate = datetime.datetime(2026, 3, 8, 2, 45, tzinfo=ny)
    resolved_exdate = datetime.datetime(2026, 3, 8, 3, 30, tzinfo=ny)
    with_rdate_exdate = list(
        RulesetIterable(dtstart, [rule], [gap_rdate], [resolved_exdate])
    )
    assert [
        dt.isoformat() for dt in with_rdate_exdate if isinstance(dt, datetime.datetime)
    ] == [
        "2026-03-07T02:30:00-05:00",
        "2026-03-08T03:45:00-04:00",
        "2026-03-09T02:30:00-04:00",
    ]


def test_subdaily_rrule_expands_physical_intervals_across_dst_fallback() -> None:
    """Pure FREQ=HOURLY expands in physical UTC intervals across DST fall-back."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 11, 1, 0, 30, tzinfo=ny)
    recur = Recur.from_rrule("FREQ=HOURLY;COUNT=4")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        (dt.isoformat(), dt.fold)
        for dt in occurrences
        if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T00:30:00-04:00", 0),
        ("2026-11-01T01:30:00-04:00", 0),
        ("2026-11-01T01:30:00-05:00", 1),
        ("2026-11-01T02:30:00-05:00", 0),
    ]


def test_subdaily_rrule_expands_physical_intervals_across_dst_spring_forward() -> None:
    """Pure FREQ=HOURLY expands in physical UTC intervals across spring-forward."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 3, 8, 0, 30, tzinfo=ny)
    recur = Recur.from_rrule("FREQ=HOURLY;COUNT=4")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        dt.isoformat() for dt in occurrences if isinstance(dt, datetime.datetime)
    ] == [
        "2026-03-08T00:30:00-05:00",
        "2026-03-08T01:30:00-05:00",
        "2026-03-08T03:30:00-04:00",
        "2026-03-08T04:30:00-04:00",
    ]


def test_subdaily_rrule_with_byhour_steps_across_fall_back() -> None:
    """FREQ=HOURLY with BYHOUR steps in elapsed hours, visiting both fold=0 and fold=1."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny)
    recur = Recur.from_rrule("FREQ=HOURLY;BYHOUR=1,2;COUNT=2")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        (dt.isoformat(), dt.fold)
        for dt in occurrences
        if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T01:30:00-04:00", 0),
        ("2026-11-01T01:30:00-05:00", 1),
    ]


@pytest.mark.parametrize(
    ("tz_name", "dtstart_tuple", "rrule_str", "expected"),
    [
        pytest.param(
            "America/New_York",
            (2026, 3, 8, 0, 30, 0),
            "FREQ=HOURLY;BYMINUTE=30;COUNT=4",
            [
                "2026-03-08T00:30:00-05:00",
                "2026-03-08T01:30:00-05:00",
                "2026-03-08T03:30:00-04:00",
                "2026-03-08T04:30:00-04:00",
            ],
            id="byminute-spring-forward",
        ),
        pytest.param(
            "America/New_York",
            (2026, 3, 8, 1, 59, 30),
            "FREQ=MINUTELY;BYSECOND=0,30;COUNT=4",
            [
                "2026-03-08T01:59:30-05:00",
                "2026-03-08T03:00:00-04:00",
                "2026-03-08T03:00:30-04:00",
                "2026-03-08T03:01:00-04:00",
            ],
            id="bysecond-spring-forward",
        ),
        pytest.param(
            "America/St_Johns",
            (2026, 1, 15, 10, 30, 0),
            "FREQ=HOURLY;BYMINUTE=30;COUNT=3",
            [
                "2026-01-15T10:30:00-03:30",
                "2026-01-15T11:30:00-03:30",
                "2026-01-15T12:30:00-03:30",
            ],
            id="byminute-half-hour-zone",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            (2026, 4, 5, 0, 30, 0),
            "FREQ=HOURLY;BYMINUTE=30;COUNT=4",
            [
                "2026-04-05T00:30:00+11:00",
                "2026-04-05T01:30:00+11:00",
                "2026-04-05T01:30:00+10:30",
                "2026-04-05T02:30:00+10:30",
            ],
            id="byminute-lord-howe-30m-dst",
        ),
        pytest.param(
            "America/New_York",
            (1880, 6, 1, 12, 0, 15),
            "FREQ=MINUTELY;BYSECOND=15;COUNT=2",
            [
                "1880-06-01T12:00:15-04:56:02",
                "1880-06-01T12:01:15-04:56:02",
            ],
            id="bysecond-subminute-lmt",
        ),
        pytest.param(
            "America/New_York",
            (2026, 1, 18, 20, 0, 0),
            "FREQ=HOURLY;BYDAY=MO;COUNT=2",
            [
                "2026-01-19T00:00:00-05:00",
                "2026-01-19T01:00:00-05:00",
            ],
            id="byday-local-weekday",
        ),
    ],
)
def test_subdaily_rrule_dst_and_zone_alignment(
    tz_name: str,
    dtstart_tuple: tuple[int, int, int, int, int, int],
    rrule_str: str,
    expected: list[str],
) -> None:
    """Sub-daily RRULEs step in UTC only when BY* parts stay aligned with local time."""
    dtstart = datetime.datetime(*dtstart_tuple, tzinfo=zoneinfo.ZoneInfo(tz_name))
    recur = Recur.from_rrule(rrule_str)
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        dt.isoformat() for dt in occurrences if isinstance(dt, datetime.datetime)
    ] == expected


def test_subdaily_rrule_with_byminute_steps_in_utc_across_fall_back() -> None:
    """FREQ=HOURLY;BYMINUTE=30 includes both fold=0 and fold=1 passes on fall-back."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 11, 1, 0, 30, tzinfo=ny)
    recur = Recur.from_rrule("FREQ=HOURLY;BYMINUTE=30;COUNT=4")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        (dt.isoformat(), dt.fold)
        for dt in occurrences
        if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T00:30:00-04:00", 0),
        ("2026-11-01T01:30:00-04:00", 0),
        ("2026-11-01T01:30:00-05:00", 1),
        ("2026-11-01T02:30:00-05:00", 0),
    ]


def test_dst_until_filters_after_dtstart_fold1_resolution() -> None:
    """UNTIL between fold=0 and fold=1 excludes a dtstart fold=1 occurrence past UNTIL."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    # 01:30 EST (fold=1) is 06:30Z; UNTIL at 06:00Z is strictly before dtstart.
    dtstart = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    recur = Recur.from_rrule("FREQ=DAILY;UNTIL=20261101T060000Z")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert occurrences == []


def test_ruleset_iterable_preserves_dtstart_fold1() -> None:
    """RulesetIterable preserves dtstart fold=1 when dateutil.rrule drops it."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    recur = Recur.from_rrule("FREQ=DAILY;COUNT=2")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        (dt.isoformat(), dt.fold)
        for dt in occurrences
        if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T01:30:00-05:00", 1),
        ("2026-11-02T01:30:00-05:00", 0),
    ]


def test_ruleset_iterable_future_fallback_stays_fold0() -> None:
    """Future ambiguous fall-back occurrences stay fold=0 per RFC 5545 §3.3.5."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    dtstart = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    recur = Recur.from_rrule("FREQ=YEARLY;BYMONTH=11;BYDAY=1SU;COUNT=2")
    occurrences = list(iter_rrule_mod.as_rrule(recur, [], [], dtstart) or ())
    assert [
        (dt.isoformat(), dt.fold)
        for dt in occurrences
        if isinstance(dt, datetime.datetime)
    ] == [
        ("2026-11-01T01:30:00-05:00", 1),
        ("2027-11-07T01:30:00-04:00", 0),
    ]


def _span_item(
    name: str, start: datetime.datetime, end: datetime.datetime
) -> SortableItemValue[Timespan, str]:
    return SortableItemValue(Timespan(start, end), name)


def test_sorted_item_iterable_caches_full_iteration() -> None:
    """Full iteration sorts once and reuses the sorted list on subsequent passes."""
    t0 = datetime.datetime(2025, 1, 1, 10, 0, tzinfo=_UTC)
    items = [
        _span_item(
            "third", t0 + datetime.timedelta(hours=4), t0 + datetime.timedelta(hours=5)
        ),
        _span_item("first", t0, t0 + datetime.timedelta(hours=1)),
        _span_item(
            "second", t0 + datetime.timedelta(hours=2), t0 + datetime.timedelta(hours=3)
        ),
    ]
    calls = 0

    def source() -> list[SortableItemValue[Timespan, str]]:
        nonlocal calls
        calls += 1
        return items

    iterable = SortedItemIterable(source, _UTC)
    assert [x.item for x in iterable] == ["first", "second", "third"]
    assert [x.item for x in iterable] == ["first", "second", "third"]
    assert calls == 1


_SEEK_CASES = [
    pytest.param(
        datetime.datetime(2025, 1, 1, 8, 0, tzinfo=_UTC),
        ["long-span", "early", "zero", "inverted", "late"],
        id="before-all",
    ),
    pytest.param(
        datetime.datetime(2025, 1, 1, 11, 0, tzinfo=_UTC),
        ["long-span", "zero", "inverted", "late"],
        id="at-exact-end-and-zero-duration",
    ),
    pytest.param(
        datetime.datetime(2025, 1, 1, 12, 0, tzinfo=_UTC),
        ["long-span", "inverted", "late"],
        id="at-inverted-start",
    ),
    pytest.param(
        datetime.datetime(2025, 1, 1, 15, 0, tzinfo=_UTC),
        ["long-span", "late"],
        id="during-long-span",
    ),
    pytest.param(
        datetime.datetime(2025, 1, 2, 0, 0, tzinfo=_UTC),
        [],
        id="after-all",
    ),
]


def _sorted_seek_items() -> list[SortableItemValue[Timespan, str]]:
    """Return representative span items already sorted by ascending Timespan."""
    return [
        _span_item(
            "long-span",
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=_UTC),
            datetime.datetime(2025, 1, 1, 18, 0, tzinfo=_UTC),
        ),
        _span_item(
            "early",
            datetime.datetime(2025, 1, 1, 10, 0, tzinfo=_UTC),
            datetime.datetime(2025, 1, 1, 11, 0, tzinfo=_UTC),
        ),
        _span_item(
            "zero",
            datetime.datetime(2025, 1, 1, 11, 0, tzinfo=_UTC),
            datetime.datetime(2025, 1, 1, 11, 0, tzinfo=_UTC),
        ),
        _span_item(
            "inverted",
            datetime.datetime(2025, 1, 1, 12, 0, tzinfo=_UTC),
            datetime.datetime(2025, 1, 1, 10, 30, tzinfo=_UTC),
        ),
        _span_item(
            "late",
            datetime.datetime(2025, 1, 1, 16, 0, tzinfo=_UTC),
            datetime.datetime(2025, 1, 1, 17, 0, tzinfo=_UTC),
        ),
    ]


@pytest.mark.parametrize(("cutoff", "expected"), _SEEK_CASES)
def test_sorted_item_iterable_iter_after_caches_and_seeks(
    cutoff: datetime.datetime,
    expected: list[str],
) -> None:
    """iter_after sorts once, seeks via bisect, and reuses the index on repeat calls."""
    items = _sorted_seek_items()
    # Reverse input so sorting is actively exercised.
    items.reverse()
    calls = 0

    def source() -> list[SortableItemValue[Timespan, str]]:
        nonlocal calls
        calls += 1
        return items

    iterable = SortedItemIterable(source, _UTC)
    assert [x.item for x in iterable.iter_after(cutoff)] == expected
    assert [x.item for x in iterable.iter_after(cutoff)] == expected
    assert calls == 1


def test_sorted_item_iterable_empty() -> None:
    """Empty SortedItemIterable handles __iter__ and repeated iter_after cleanly."""
    iterable: SortedItemIterable[str] = SortedItemIterable(list, _UTC)
    cutoff = datetime.datetime(2025, 1, 1, 12, 0, tzinfo=_UTC)
    assert list(iterable.iter_after(cutoff)) == []
    assert list(iterable.iter_after(cutoff)) == []
    assert list(iterable) == []


def test_sorted_item_iterable_concurrent_queries() -> None:
    """Concurrent iter_after and __iter__ calls on a shared SortedItemIterable are safe."""
    base = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=_UTC)
    items = [
        _span_item(
            f"ev-{i}",
            base + datetime.timedelta(hours=i),
            base + datetime.timedelta(hours=i, minutes=30),
        )
        for i in reversed(range(200))
    ]
    iterable = SortedItemIterable(lambda: items, _UTC)
    cutoff = base + datetime.timedelta(hours=150)
    expected = [f"ev-{i}" for i in range(150, 200)]

    num_threads = 8
    barrier = threading.Barrier(num_threads)

    def worker() -> list[str]:
        barrier.wait()
        return [x.item for x in iterable.iter_after(cutoff)]

    with ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(worker) for _ in range(num_threads)]
        results = [f.result() for f in futures]

    for result in results:
        assert result == expected


def test_sorted_item_iterable_from_sorted_skips_sort() -> None:
    """from_sorted indexes already-sorted items without invoking sorted()."""
    t0 = datetime.datetime(2025, 1, 1, 10, 0, tzinfo=_UTC)
    items = [
        _span_item("first", t0, t0 + datetime.timedelta(hours=1)),
        _span_item(
            "second", t0 + datetime.timedelta(hours=2), t0 + datetime.timedelta(hours=3)
        ),
        _span_item(
            "third", t0 + datetime.timedelta(hours=4), t0 + datetime.timedelta(hours=5)
        ),
    ]
    with patch("builtins.sorted", side_effect=AssertionError("sorted called")):
        iterable = SortedItemIterable.from_sorted(items, _UTC)
        first_pass = [x.item for x in iterable]
        second_pass = [x.item for x in iterable]
    assert first_pass == ["first", "second", "third"]
    assert second_pass == ["first", "second", "third"]


@pytest.mark.parametrize(("cutoff", "expected"), _SEEK_CASES)
def test_sorted_item_iterable_from_sorted_iter_after(
    cutoff: datetime.datetime,
    expected: list[str],
) -> None:
    """from_sorted builds the same prefix-max seek index as SortedItemIterable."""
    iterable = SortedItemIterable.from_sorted(_sorted_seek_items(), _UTC)
    assert [x.item for x in iterable.iter_after(cutoff)] == expected


def test_sorted_item_iterable_from_sorted_empty() -> None:
    """Empty from_sorted handles __iter__ and iter_after cleanly."""
    iterable: SortedItemIterable[str] = SortedItemIterable.from_sorted([], _UTC)
    cutoff = datetime.datetime(2025, 1, 1, 12, 0, tzinfo=_UTC)
    assert list(iterable.iter_after(cutoff)) == []
    assert list(iterable) == []


def test_sorted_item_iterable_from_sorted_copies_input() -> None:
    """Mutating the input list after from_sorted does not affect iteration."""
    t0 = datetime.datetime(2025, 1, 1, 10, 0, tzinfo=_UTC)
    items = [_span_item("first", t0, t0 + datetime.timedelta(hours=1))]
    iterable = SortedItemIterable.from_sorted(items, _UTC)
    items.clear()
    assert [x.item for x in iterable] == ["first"]


def test_has_occurrence_date_max_does_not_overflow() -> None:
    """has_occurrence with datetime.date.max on a datetime series returns False."""
    start = datetime.datetime(2025, 1, 1, 9, 0, tzinfo=_UTC)
    recur = as_rrule(Recur.from_rrule("FREQ=DAILY;COUNT=3"), [], [], start)
    assert recur is not None
    assert has_occurrence(recur, datetime.date.max) is False


@pytest.mark.parametrize(
    ("rrule_str", "dtstart"),
    [
        pytest.param(
            "FREQ=HOURLY;INTERVAL=4;BYHOUR=2",
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=_UTC),
            id="unreachable-hourly-byset",
        ),
        pytest.param(
            "FREQ=SECONDLY;INTERVAL=3600;BYHOUR=2;BYMINUTE=3",
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=_UTC),
            id="unreachable-secondly-byset",
        ),
        pytest.param(
            "FREQ=WEEKLY;COUNT=1;BYHOUR=18;BYYEARDAY=1,60",
            datetime.date(9999, 12, 31),
            id="weekly-year-10000-overflow",
        ),
    ],
)
def test_unreachable_or_maxyear_rules_terminate_cleanly(
    rrule_str: str,
    dtstart: datetime.datetime | datetime.date,
) -> None:
    """Unreachable BY* rules and MAXYEAR boundaries terminate cleanly as empty."""
    recur = as_rrule(Recur.from_rrule(rrule_str), [], [], dtstart)
    assert recur is not None
    assert list(recur) == []


def test_year_9999_utc_step_overflow_wrapped_as_recurrence_error() -> None:
    """UTC conversion overflow at datetime.max is wrapped as RecurrenceError."""
    with pytest.raises(RecurrenceError):
        recur = as_rrule(
            Recur.from_rrule("FREQ=HOURLY;COUNT=2"),
            [],
            [],
            datetime.datetime(9999, 12, 31, 23, 0, tzinfo=_NY),
        )
        assert recur is not None
        list(recur)


@pytest.mark.parametrize(
    ("rrule_str", "expandable"),
    [
        ("FREQ=YEARLY", True),
        ("RSCALE=GREGORIAN;FREQ=YEARLY", True),
        ("RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=FORWARD", True),
        ("RSCALE=HEBREW;FREQ=YEARLY", True),
        ("RSCALE=HEBREW;FREQ=HOURLY", False),
        ("RSCALE=X-UNKNOWN;FREQ=YEARLY", False),
    ],
    ids=["plain", "gregorian", "skip", "other-calendar", "unsupported-freq", "unknown"],
)
def test_rule_is_expandable(rrule_str: str, expandable: bool) -> None:
    """Only rules with no calendar system to expand them are unexpandable."""
    assert rule_is_expandable(Recur.from_rrule(rrule_str)) is expandable


@pytest.mark.parametrize(
    "dtstart",
    [
        datetime.datetime(2025, 3, 1, 9, 30),
        datetime.date(2025, 3, 1),
    ],
    ids=["datetime", "date"],
)
def test_unexpandable_rule_yields_dtstart(
    dtstart: datetime.datetime | datetime.date,
) -> None:
    """An unexpandable RSCALE rule falls back to yielding DTSTART only."""
    rule = build_rrule(Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"), dtstart)
    assert list(rule) == [dtstart]


def test_first_at_or_after_and_between() -> None:
    """`first_at_or_after` and `between` seek and bound date and aware series."""
    daily = RuleIterable(Frequency.DAILY, datetime.date(2025, 1, 1), count=10)
    assert first_at_or_after(daily, datetime.date(2025, 1, 5)) == datetime.date(
        2025, 1, 5
    )
    assert first_at_or_after(daily, datetime.date(2025, 1, 20)) is None
    assert list(
        between(daily, datetime.date(2025, 1, 3), datetime.date(2025, 1, 5))
    ) == [
        datetime.date(2025, 1, 3),
        datetime.date(2025, 1, 4),
        datetime.date(2025, 1, 5),
    ]
    assert list(
        between(
            daily, datetime.date(2025, 1, 3), datetime.date(2025, 1, 5), inc_end=False
        )
    ) == [
        datetime.date(2025, 1, 3),
        datetime.date(2025, 1, 4),
    ]
    # Non-seekable plain iterables work and mismatched date/datetime bounds terminate.
    plain = [datetime.date(2025, 1, 2), datetime.date(2025, 1, 4)]
    assert first_at_or_after(plain, datetime.date(2025, 1, 3)) == datetime.date(
        2025, 1, 4
    )
    infinite_dt = RuleIterable(Frequency.DAILY, datetime.datetime(2025, 1, 1, 9, 0))
    assert (
        list(between(infinite_dt, datetime.date(2025, 1, 1), datetime.date(2025, 1, 3)))
        == []
    )


@pytest.mark.parametrize(
    ("dtstart", "rrule_obj", "cutoff"),
    [
        pytest.param(
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=datetime.UTC),
            Recur(
                freq=Frequency.DAILY,
                count=10,
                by_weekday=[
                    WeekdayValue(Weekday.MONDAY),
                    WeekdayValue(Weekday.WEDNESDAY),
                    WeekdayValue(Weekday.FRIDAY),
                ],
            ),
            datetime.datetime(2025, 1, 15, 0, 0, tzinfo=datetime.UTC),
            id="daily_byday_count",
        ),
        pytest.param(
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=datetime.UTC),
            Recur(
                freq=Frequency.WEEKLY,
                count=15,
                by_weekday=[
                    WeekdayValue(Weekday.MONDAY),
                    WeekdayValue(Weekday.WEDNESDAY),
                    WeekdayValue(Weekday.FRIDAY),
                ],
            ),
            datetime.datetime(2025, 1, 25, 0, 0, tzinfo=datetime.UTC),
            id="weekly_byday_count",
        ),
        pytest.param(
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=datetime.UTC),
            Recur(freq=Frequency.MONTHLY, count=10, by_monthday=[1, 15]),
            datetime.datetime(2025, 4, 10, 0, 0, tzinfo=datetime.UTC),
            id="monthly_bymonthday_count",
        ),
        pytest.param(
            datetime.datetime(2025, 1, 29, 9, 0, tzinfo=datetime.UTC),
            Recur(freq=Frequency.MONTHLY, count=6),
            datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
            id="monthly_day29_past_feb",
        ),
        pytest.param(
            datetime.datetime(2025, 1, 30, 9, 0, tzinfo=datetime.UTC),
            Recur(freq=Frequency.MONTHLY, count=6),
            datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
            id="monthly_day30_past_feb",
        ),
        pytest.param(
            datetime.datetime(2025, 1, 31, 9, 0, tzinfo=datetime.UTC),
            Recur(freq=Frequency.MONTHLY, count=6),
            datetime.datetime(2025, 6, 1, 0, 0, tzinfo=datetime.UTC),
            id="monthly_day31_past_feb_apr",
        ),
        pytest.param(
            datetime.datetime(2024, 2, 29, 9, 0, tzinfo=datetime.UTC),
            Recur(freq=Frequency.YEARLY, count=4),
            datetime.datetime(2030, 1, 1, 0, 0, tzinfo=datetime.UTC),
            id="yearly_feb29_leap_seek",
        ),
    ],
)
def test_count_start_after_matches_full_scan(
    dtstart: datetime.datetime,
    rrule_obj: Recur,
    cutoff: datetime.datetime,
) -> None:
    """COUNT rules with BY* or end-of-month anchors match full-scan parity when seeking."""
    event = Event(
        uid="seek-count",
        summary="Seek COUNT",
        start=dtstart,
        duration=datetime.timedelta(hours=1),
        rrule=rrule_obj,
    )
    timeline = calendar_timeline([event], datetime.UTC)
    full_starts = [ev.start for ev in timeline]
    expected = [
        s for s in full_starts if isinstance(s, datetime.datetime) and s > cutoff
    ]
    actual = [ev.start for ev in timeline.start_after(cutoff)]
    assert expected
    assert actual == expected


def test_dst_fallback_nominal_p1d_seek_matches_full_scan() -> None:
    """Fast-path seek during the 25th hour of a fall-back P1D occurrence matches full scan."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    start = datetime.datetime(2026, 11, 1, 0, 0, tzinfo=ny)
    event = Event(
        uid="dst-fallback-p1d",
        summary="Fall-back P1D",
        start=start,
        duration=Duration(nominal_days=1),
        rrule=Recur(freq=Frequency.DAILY, count=3),
    )
    timeline = calendar_timeline([event], ny)
    instant = datetime.datetime(2026, 11, 2, 4, 30, tzinfo=datetime.UTC)
    window_end = instant + datetime.timedelta(minutes=15)

    full = list(timeline)
    expected_at = [
        ev.start
        for ev in full
        if ev.timespan_of(ny).includes(Timespan.of(instant, instant, ny))
    ]
    expected_ov = [
        ev.start
        for ev in full
        if ev.timespan_of(ny).intersects(Timespan.of(instant, window_end, ny))
    ]
    assert expected_at == [start]
    assert [ev.start for ev in timeline.at_instant(instant)] == expected_at
    assert [ev.start for ev in timeline.overlapping(instant, window_end)] == expected_ov


def test_sorted_item_iterable_iter_after_excludes_item_ending_at_cutoff() -> None:
    """SortedItemIterable.iter_after(cutoff) excludes a positive-duration item ending at cutoff."""
    cutoff = datetime.datetime(2026, 6, 1, 10, 0, tzinfo=datetime.UTC)
    ending_at_cutoff = SortableItemValue(
        Timespan(datetime.datetime(2026, 6, 1, 9, 0, tzinfo=datetime.UTC), cutoff),
        "ending-at-cutoff",
    )
    starting_at_cutoff = SortableItemValue(
        Timespan(cutoff, datetime.datetime(2026, 6, 1, 11, 0, tzinfo=datetime.UTC)),
        "starting-at-cutoff",
    )
    items = [ending_at_cutoff, starting_at_cutoff]

    from_sorted = SortedItemIterable.from_sorted(items, datetime.UTC)
    from_factory = SortedItemIterable(lambda: list(items), datetime.UTC)

    assert [item.item for item in from_sorted.iter_after(cutoff)] == [
        "starting-at-cutoff"
    ]
    assert [item.item for item in from_factory.iter_after(cutoff)] == [
        "starting-at-cutoff"
    ]


def test_hourly_byminute_mid_hour_fractional_dst_vtimezone() -> None:
    """`FREQ=HOURLY;BYMINUTE=45` re-aligns local minute across a mid-hour 30-min DST shift."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//MidHourFractionalDST//EN",
            "BEGIN:VTIMEZONE",
            "TZID:X-HalfHour-DST",
            "BEGIN:STANDARD",
            "DTSTART:20250101T000000",
            "TZOFFSETFROM:+0100",
            "TZOFFSETTO:+0030",
            "TZNAME:XST",
            "END:STANDARD",
            "BEGIN:DAYLIGHT",
            "DTSTART:20250330T021500",
            "TZOFFSETFROM:+0030",
            "TZOFFSETTO:+0100",
            "TZNAME:XDT",
            "END:DAYLIGHT",
            "END:VTIMEZONE",
            "BEGIN:VEVENT",
            "UID:mid-hour-frac-dst-1",
            "DTSTAMP:20250101T000000Z",
            "SUMMARY:Mid-Hour Fractional DST",
            "DTSTART;TZID=X-HalfHour-DST:20250330T010000",
            "DURATION:PT15M",
            "RRULE:FREQ=HOURLY;BYMINUTE=45;COUNT=3",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    actual = [
        (ev.start.isoformat(), ev.start.fold)
        for ev in cal.timeline_tz(datetime.UTC)
        if isinstance(ev.start, datetime.datetime)
    ]
    assert actual == [
        ("2025-03-30T01:45:00+00:30", 0),
        ("2025-03-30T02:45:00+01:00", 0),
        ("2025-03-30T03:45:00+01:00", 0),
    ]
