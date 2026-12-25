"""Tests for the iter library."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import datetime
import itertools
import random
import threading
import zoneinfo
from collections.abc import Generator, Iterable, Iterator
from typing import Any
from unittest.mock import patch

import pytest
from dateutil import rrule

import ical._iter_rrule as iter_rrule_mod
from ical._iter_cache import _CacheLimitExceeded
from ical._iter_rrule import (
    AllDayConverter,
    as_rrule,
    build_rrule,
    has_occurrence,
    rule_is_expandable,
)
from ical.event import Event
from ical.iter import (
    CachedTransitionTimeline,
    LazyCachedIterable,
    MergedIterable,
    RecurIterable,
    RecurrenceError,
    RulesetIterable,
    SortableItemValue,
    SortedItemIterable,
)
from ical.timespan import Timespan
from ical.types.period import Period
from ical.types.recur import Frequency, Recur
from ical.util import resolve_dst_gap

EMPTY_LIST: list[bool] = []
EMPTY_ITERABLE_LIST: list[Iterable[bool]] = []


@pytest.fixture(autouse=True)
def _reset_recurrence_cache() -> Iterator[None]:
    """Keep the process-wide recurrence cache isolated between tests."""
    with iter_rrule_mod._RECURRENCE_CACHE_LOCK:
        iter_rrule_mod._RECURRENCE_CACHE.clear()
    yield
    with iter_rrule_mod._RECURRENCE_CACHE_LOCK:
        iter_rrule_mod._RECURRENCE_CACHE.clear()


def test_merged_empty() -> None:
    """Test iterating over an empty input."""

    with pytest.raises(StopIteration):
        next(iter(MergedIterable(EMPTY_ITERABLE_LIST)))

    with pytest.raises(StopIteration):
        next(iter(MergedIterable([EMPTY_LIST, EMPTY_LIST])))


def test_lazy_cached_iterable_mid_stream_exception_does_not_duplicate() -> None:
    """A mid-stream exception must not reset _iter and duplicate cached prefix items."""

    def failing_source() -> Iterator[int]:
        yield 1
        yield 2
        raise RuntimeError("boom")

    cached = LazyCachedIterable(failing_source())
    seen: list[int] = []
    with pytest.raises(RuntimeError, match="boom"):
        seen.extend(cached)
    assert seen == [1, 2]

    seen_again: list[int] = []
    with pytest.raises(RuntimeError, match="boom"):
        seen_again.extend(cached)
    assert seen_again == [1, 2]

    with pytest.raises(RuntimeError, match="boom"):
        cached.extend_through(lambda x: x < 5)
    assert list(cached.extend_through(lambda x: x < 2)) == [1, 2]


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

    # _coerce_cutoff subtracts 2 days before bisecting.
    cutoff = target_safe_cutoff.astimezone(_UTC) + datetime.timedelta(days=2)
    got = [dt.isoformat() for dt in ruleset.iter_after(cutoff)]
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
    """The instant-merged ruleset source can be iterated more than once."""
    first = datetime.datetime(2023, 11, 5, 1, 45, tzinfo=_NY, fold=0)
    second = datetime.datetime(2023, 11, 5, 1, 15, tzinfo=_NY, fold=1)
    rule = rrule.rrule(freq=rrule.DAILY, dtstart=first, count=1)
    source = RulesetIterable(first, [rule], [second], [])._ruleset()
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
        [AllDayConverter(rrule.rrule(freq=rrule.WEEKLY, dtstart=dtstart, count=2))],
        [datetime.date(2026, 9, 22), datetime.date(2026, 12, 1)],
        [],
    )
    assert list(recur_iter) == [
        datetime.date(2026, 9, 22),
        datetime.date(2026, 9, 29),
        datetime.date(2026, 12, 1),
    ]


class _YearTransitions:
    """Re-iterable source of `(Jan 1 of 2000 + i, i)` transitions, ascending.

    Tracks how many times it is iterated and how many items are pulled so tests
    can assert lazy, single consumption via public behavior alone.
    """

    def __init__(self, count: int | None = None) -> None:
        self.count = count
        self.iterations = 0
        self.pulls = 0

    def __iter__(self) -> Iterator[tuple[datetime.datetime, int]]:
        self.iterations += 1
        indices: Iterable[int] = (
            itertools.count() if self.count is None else range(self.count)
        )

        def _gen() -> Iterator[tuple[datetime.datetime, int]]:
            for i in indices:
                self.pulls += 1
                yield (datetime.datetime(2000 + i, 1, 1), i)

        return _gen()


def _year(value: int) -> datetime.datetime:
    return datetime.datetime(value, 6, 1)


def test_cached_transition_timeline_active_at() -> None:
    """Test resolving items across an unbounded sorted transition source."""
    timeline: CachedTransitionTimeline[int] = CachedTransitionTimeline(
        _YearTransitions()
    )

    # Before the first onset there is no active item.
    assert timeline.active_at(_year(1999)) is None
    # Latest onset at or before the value wins, in any query order.
    assert timeline.active_at(_year(2003)) == 3
    assert timeline.active_at(_year(2001)) == 1
    assert timeline.active_at(_year(2010)) == 10
    # An onset exactly equal to the value is inclusive.
    assert timeline.active_at(datetime.datetime(2007, 1, 1)) == 7


@pytest.mark.parametrize(
    "queries",
    [
        pytest.param([2003, 2001, 2010, 2005], id="out-of-order"),
        pytest.param([2010, 2008, 2006, 2004, 2002], id="descending"),
        pytest.param([2002, 2004, 2006, 2008, 2010], id="ascending"),
        pytest.param([2005, 2005, 2005], id="repeated"),
        pytest.param([2010, 2001, 2010, 2001], id="interleaved-extremes"),
    ],
)
def test_cached_transition_timeline_request_order(queries: list[int]) -> None:
    """Results are correct regardless of the order values are requested in."""
    timeline: CachedTransitionTimeline[int] = CachedTransitionTimeline(
        _YearTransitions()
    )
    # The active item for June of year N is N - 2000 (the Jan 1 onset of year N).
    assert [timeline.active_at(_year(year)) for year in queries] == [
        year - 2000 for year in queries
    ]


def test_cached_transition_timeline_caches_transitions() -> None:
    """The transition source is iterated once and consumed lazily."""
    source = _YearTransitions()
    timeline: CachedTransitionTimeline[int] = CachedTransitionTimeline(source)
    for _ in range(100):
        assert timeline.active_at(_year(2005)) == 5

    # Iterated once, and only far enough to resolve 2005 (not the whole source).
    assert source.iterations == 1
    assert source.pulls <= 8


def test_cached_transition_timeline_deepcopy() -> None:
    """A deep copy resolves independently by re-iterating the shared source."""
    source = _YearTransitions()
    timeline: CachedTransitionTimeline[int] = CachedTransitionTimeline(source)
    assert timeline.active_at(_year(2005)) == 5

    clone = copy.deepcopy(timeline)
    assert clone.active_at(_year(2010)) == 10
    # The original keeps working independently of the copy.
    assert timeline.active_at(_year(2020)) == 20
    # The copy took its own fresh iterator from the shared source.
    assert source.iterations == 2


def test_cached_transition_timeline_iter_and_overlapping() -> None:
    """Verify __iter__() and overlapping() on populated and empty timelines."""
    empty: CachedTransitionTimeline[int] = CachedTransitionTimeline([])
    assert next(iter(empty), None) is None
    assert empty.overlapping(_year(2000), _year(2005)) == []

    source = _YearTransitions()
    timeline: CachedTransitionTimeline[int] = CachedTransitionTimeline(source)
    assert next(iter(timeline), None) == 0
    assert source.pulls == 1

    # Before any transition is active
    assert (
        timeline.overlapping(
            datetime.datetime(1999, 1, 1), datetime.datetime(1999, 12, 31)
        )
        == []
    )

    # Strictly within a single active interval (year 2003 -> item 3)
    assert timeline.overlapping(
        datetime.datetime(2003, 3, 1), datetime.datetime(2003, 6, 1)
    ) == [3]

    # End bound is exclusive: [2002-01-01, 2004-01-01) covers 2002 and 2003 only
    assert timeline.overlapping(
        datetime.datetime(2002, 1, 1), datetime.datetime(2004, 1, 1)
    ) == [2, 3]

    # Spanning across multiple transitions includes the entering item and each new one
    assert timeline.overlapping(
        datetime.datetime(2002, 6, 1), datetime.datetime(2004, 6, 1)
    ) == [2, 3, 4]

    # Starting before the first transition includes only transitions starting before end
    assert timeline.overlapping(
        datetime.datetime(1999, 6, 1), datetime.datetime(2001, 6, 1)
    ) == [0, 1]

    # Empty or inverted range returns no items
    assert timeline.overlapping(_year(2005), _year(2005)) == []
    assert timeline.overlapping(_year(2005), _year(2004)) == []


def test_lazy_cached_iterable() -> None:
    """Test LazyCachedIterable materializes lazily and can be iterated repeatedly."""
    calls = 0

    def gen() -> Iterator[int]:
        nonlocal calls
        for i in range(10):
            calls += 1
            yield i

    cached = LazyCachedIterable(gen())
    # First consumer consumes 3 items
    it1 = iter(cached)
    assert next(it1) == 0
    assert next(it1) == 1
    assert next(it1) == 2
    assert calls == 3

    # Second consumer starts from the beginning without re-running source
    it2 = iter(cached)
    assert next(it2) == 0
    assert next(it2) == 1
    assert next(it2) == 2
    assert calls == 3  # No extra pulls

    # Second consumer advances past what was cached
    assert next(it2) == 3
    assert calls == 4

    # Both can consume to exhaustion
    assert list(it1) == list(range(3, 10))
    assert list(iter(cached)) == list(range(10))
    assert calls == 10


@pytest.mark.parametrize(
    ("values", "cutoff", "expected"),
    [
        pytest.param([], 0, [], id="empty"),
        pytest.param([1, 3, 5, 7], -1, [1, 3, 5, 7], id="before-all"),
        pytest.param([1, 3, 3, 5], 3, [3, 3, 5], id="duplicate-exact-match"),
        pytest.param([1, 3, 5, 7], 4, [5, 7], id="between-items"),
        pytest.param([1, 3, 5, 7], 9, [], id="after-all"),
    ],
)
def test_lazy_cached_iterable_iter_from(
    values: list[int], cutoff: int, expected: list[int]
) -> None:
    """iter_from yields items >= cutoff from both cold and exhausted caches."""
    cached = LazyCachedIterable(values)
    assert list(cached.iter_from(cutoff)) == expected
    assert list(cached.iter_from(cutoff)) == expected


def test_lazy_cached_iterable_deepcopy() -> None:
    """A deep copy starts with an empty cache over the same re-iterable source."""
    source = _YearTransitions(count=3)
    cached = LazyCachedIterable(source)
    assert next(iter(cached))[1] == 0
    clone = copy.deepcopy(cached)
    assert next(iter(clone))[1] == 0
    assert source.iterations == 2


def test_ruleset_iterable_shared_cache() -> None:
    """Test that separate RulesetIterable instances for the same rule share occurrence cache."""
    dtstart = datetime.date(2020, 1, 1)
    rule = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2020, 1, 1))

    r1 = RulesetIterable(dtstart, [rule], [], [])
    it1 = iter(r1)
    # Pull first 3 items
    first_3 = [next(it1) for _ in range(3)]
    assert first_3 == [
        datetime.date(2020, 1, 1),
        datetime.date(2021, 1, 1),
        datetime.date(2022, 1, 1),
    ]

    # New RulesetIterable instance with identical rule definition
    r2 = RulesetIterable(dtstart, [rule], [], [])
    it2 = iter(r2)
    # The first 3 are already cached and served immediately
    assert next(it2) == datetime.date(2020, 1, 1)
    assert next(it2) == datetime.date(2021, 1, 1)
    assert next(it2) == datetime.date(2022, 1, 1)
    # Advance to item 4
    assert next(it2) == datetime.date(2023, 1, 1)


def test_ruleset_iterable_cache_different_rules() -> None:
    """Test that modifying exdate produces an independent cache entry."""
    dtstart = datetime.date(2020, 1, 1)
    rule = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2020, 1, 1))

    r1 = RulesetIterable(dtstart, [rule], [], [])
    it1 = iter(r1)
    assert next(it1) == datetime.date(2020, 1, 1)
    assert next(it1) == datetime.date(2021, 1, 1)

    # With exdate excluding 2021-01-01
    r2 = RulesetIterable(dtstart, [rule], [], [datetime.date(2021, 1, 1)])
    it2 = iter(r2)
    assert next(it2) == datetime.date(2020, 1, 1)
    assert next(it2) == datetime.date(2022, 1, 1)


def test_recurrence_cache_rule_lru_eviction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that cache evicts oldest rules when the rule count exceeds the limit."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_RULES", 2)
    iter_rrule_mod._RECURRENCE_CACHE.clear()

    rule1 = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2020, 1, 1))
    r1 = RulesetIterable(datetime.date(2020, 1, 1), [rule1], [], [])
    it1 = iter(r1)
    [next(it1) for _ in range(3)]
    assert len(iter_rrule_mod._RECURRENCE_CACHE) == 1

    rule2 = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2030, 1, 1))
    r2 = RulesetIterable(datetime.date(2030, 1, 1), [rule2], [], [])
    it2 = iter(r2)
    [next(it2) for _ in range(3)]
    assert len(iter_rrule_mod._RECURRENCE_CACHE) == 2

    # Add 3rd rule; since limit is 2, rule1 (oldest) must be evicted
    rule3 = rrule.rrule(freq=rrule.YEARLY, dtstart=datetime.datetime(2040, 1, 1))
    r3 = RulesetIterable(datetime.date(2040, 1, 1), [rule3], [], [])
    it3 = iter(r3)
    [next(it3) for _ in range(3)]
    assert len(iter_rrule_mod._RECURRENCE_CACHE) == 2

    key1 = iter_rrule_mod._rule_cache_key(datetime.date(2020, 1, 1), [rule1], [], [])
    key2 = iter_rrule_mod._rule_cache_key(datetime.date(2030, 1, 1), [rule2], [], [])
    key3 = iter_rrule_mod._rule_cache_key(datetime.date(2040, 1, 1), [rule3], [], [])
    assert key1 not in iter_rrule_mod._RECURRENCE_CACHE
    assert key2 in iter_rrule_mod._RECURRENCE_CACHE
    assert key3 in iter_rrule_mod._RECURRENCE_CACHE

    # Querying evicted rule1 again cleanly starts a fresh generator: zero missing data
    r1_again = RulesetIterable(datetime.date(2020, 1, 1), [rule1], [], [])
    it1_again = iter(r1_again)
    assert [next(it1_again) for _ in range(3)] == [
        datetime.date(2020, 1, 1),
        datetime.date(2021, 1, 1),
        datetime.date(2022, 1, 1),
    ]


def test_lazy_cached_iterable_max_items_single_pass_source() -> None:
    """Test a capped cache raises with the next item and the remaining source."""
    cached = LazyCachedIterable(iter(range(10)), max_items=5)
    with pytest.raises(_CacheLimitExceeded) as exc_info:
        list(cached)
    err = exc_info.value
    assert err.cached_count == 5
    assert err.next_item == 5
    assert err.remaining is not None
    assert [err.next_item, *err.remaining] == list(range(5, 10))

    # The cache is overflowed: the cached prefix replays, then the limit raises
    # again without a remainder to drain.
    assert list(itertools.islice(cached, 5)) == list(range(5))
    with pytest.raises(_CacheLimitExceeded) as again:
        list(cached)
    assert again.value.cached_count == 5
    assert again.value.remaining is None


def test_lazy_cached_iterable_deepcopy_preserves_max_items() -> None:
    """Test deepcopy keeps the item cap."""
    cached = LazyCachedIterable(range(10), max_items=3)
    assert next(iter(cached)) == 0
    copied = copy.deepcopy(cached)
    assert isinstance(copied, LazyCachedIterable)
    with pytest.raises(_CacheLimitExceeded) as exc_info:
        list(copied)
    assert exc_info.value.cached_count == 3


def test_lazy_cached_iterable_cap_edges() -> None:
    """Test a cache whose source stops exactly at the cap does not overflow."""
    exhausted = LazyCachedIterable(range(5), max_items=5)
    assert list(exhausted) == [0, 1, 2, 3, 4]
    assert list(exhausted) == [0, 1, 2, 3, 4]


def test_recurrence_cache_oversized_rule_exhausts_uncached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a finite rule over the cap streams to the end from a fresh ruleset."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE", 2)
    start = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC)
    event = Event(
        summary="Finite high frequency",
        dtstart=start,
        dtend=start + datetime.timedelta(minutes=1),
        rrule=Recur.from_rrule("FREQ=MINUTELY;COUNT=4"),
    )
    rule = event.as_rrule()
    assert isinstance(rule, RulesetIterable)
    expected = [start + datetime.timedelta(minutes=i) for i in range(4)]
    assert list(rule) == expected
    assert list(rule) == expected


def _finite_minutely_rule(start: datetime.datetime, count: int = 10) -> RulesetIterable:
    event = Event(
        summary="Finite high frequency",
        dtstart=start,
        dtend=start + datetime.timedelta(minutes=1),
        rrule=Recur.from_rrule(f"FREQ=MINUTELY;COUNT={count}"),
    )
    rule = event.as_rrule()
    assert isinstance(rule, RulesetIterable)
    return rule


def test_recurrence_cache_iter_after_past_oversized_finite_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """iter_after past the end of a finite oversized rule must not poison the cache."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE", 5)
    start = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC)
    rule = _finite_minutely_rule(start)
    expected = [start + datetime.timedelta(minutes=i) for i in range(10)]

    assert list(rule.iter_after(start + datetime.timedelta(days=5))) == []
    assert list(rule) == expected


def test_recurrence_cache_interleaved_iterators_past_item_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Interleaved iterators opened before the cap each yield all occurrences."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE", 5)
    start = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC)
    rule = _finite_minutely_rule(start)
    expected = [start + datetime.timedelta(minutes=i) for i in range(10)]

    it1 = iter(rule)
    it2 = iter(rule)
    seen1 = [next(it1)]
    seen2 = [next(it2)]
    for _ in range(9):
        seen1.append(next(it1))
        seen2.append(next(it2))
    assert seen1 == expected
    assert seen2 == expected
    assert list(rule) == expected


def test_recurrence_cache_drain_first_iterator_past_item_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An iterator drained first past the cap leaves the second one complete."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE", 5)
    start = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC)
    rule = _finite_minutely_rule(start)
    expected = [start + datetime.timedelta(minutes=i) for i in range(10)]

    it1 = iter(rule)
    it2 = iter(rule)
    seen1 = [next(it1), *it1]
    seen2 = [next(it2), *it2]
    assert seen1 == expected
    assert seen2 == expected
    assert list(rule) == expected


class _CountingIterable(Iterable[datetime.datetime]):
    """Re-iterable stream that counts how many times it is iterated."""

    def __init__(self, values: list[datetime.datetime], label: str) -> None:
        self._values = values
        self._label = label
        self.iterations = 0

    def __iter__(self) -> Iterator[datetime.datetime]:
        self.iterations += 1
        return iter(self._values)

    def __str__(self) -> str:
        return self._label


def test_recurrence_cache_evicts_oversized_rule_and_streams_uncached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a rule over the item cap stops being reused and later queries re-read the source."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE", 3)
    start = datetime.datetime(2025, 1, 1, 0, 0)
    occurrences = [start + datetime.timedelta(minutes=i) for i in range(6)]
    source = _CountingIterable(occurrences, "counting-rule")
    rule = RulesetIterable(start, [source], [], [])

    assert list(itertools.islice(rule, 2)) == occurrences[:2]
    assert source.iterations == 1

    # Crossing the cap evicts the cached rule; the in-flight stream finishes the rest.
    assert list(rule) == occurrences
    assert source.iterations == 1

    # A later query starts a fresh source instead of serving a cached prefix.
    assert list(rule) == occurrences
    assert source.iterations == 2


def test_recurrence_cache_bounds_cached_items_per_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a rule over the item cap is evicted and streams uncached."""
    monkeypatch.setattr(iter_rrule_mod, "_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE", 5)

    start = datetime.datetime(2025, 1, 1, 0, 0, tzinfo=datetime.UTC)
    event = Event(
        summary="High frequency",
        dtstart=start,
        dtend=start + datetime.timedelta(minutes=1),
        rrule=Recur.from_rrule("FREQ=MINUTELY"),
    )
    rule = event.as_rrule()
    assert isinstance(rule, RulesetIterable)
    occurrences = [start + datetime.timedelta(minutes=i) for i in range(16)]

    first = list(itertools.islice(rule, 4))
    assert first == occurrences[:4]

    # The in-flight iterator hits the cap and finishes draining its own stream.
    iterator = iter(rule)
    next(iterator)  # replay cached prefix
    assert list(itertools.islice(iterator, 15)) == occurrences[1:16]

    # Later queries stream from a fresh ruleset and leave the sentinel in place.
    assert list(itertools.islice(rule, 16)) == occurrences

    # iter_after past the cached prefix still fast-forwards to the cutoff.
    cutoff = start + datetime.timedelta(minutes=12)
    after = list(
        itertools.islice(rule.iter_after(cutoff + datetime.timedelta(days=2)), 3)
    )
    assert after == [
        cutoff,
        cutoff + datetime.timedelta(minutes=1),
        cutoff + datetime.timedelta(minutes=2),
    ]


def test_recurrence_cache_distinct_timezones_with_same_initial_offset() -> None:
    """Test that _RECURRENCE_CACHE does not collide across timezones with the same initial UTC offset."""
    tz_ny = zoneinfo.ZoneInfo("America/New_York")
    tz_cancun = zoneinfo.ZoneInfo("America/Cancun")

    # On 2025-03-08 09:00, both America/New_York and America/Cancun are at UTC-5,
    # so their dtstart datetimes compare equal (dt_ny == dt_cancun) and hash equal.
    # On 2025-03-09, New York springs forward to EDT (UTC-4) while Cancun stays at EST (UTC-5).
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
    # On March 9, 09:00 NY (UTC-4) != 09:00 Cancun (UTC-5)
    assert ny_dates[1] != cancun_dates[1]

    utc_rule = e_utc.as_rrule()
    assert utc_rule is not None
    utc_dates = list(utc_rule)
    assert all(
        isinstance(d, datetime.datetime) and d.tzinfo is datetime.UTC for d in utc_dates
    )

    # Also verify Period duration is part of the cache key
    p1 = Period(
        start=datetime.datetime(2025, 3, 10, 9, 0, tzinfo=tz_ny),
        duration=datetime.timedelta(hours=1),
    )
    p2 = Period(
        start=datetime.datetime(2025, 3, 10, 9, 0, tzinfo=tz_ny),
        duration=datetime.timedelta(hours=2),
    )
    assert e_ny.dtstart is not None
    assert iter_rrule_mod._rule_cache_key(
        e_ny.dtstart, [], [p1], []
    ) != iter_rrule_mod._rule_cache_key(e_ny.dtstart, [], [p2], [])


def test_ruleset_iterable_concurrent_error() -> None:
    """Test that concurrent consumers all receive RecurrenceError when a shared rule fails."""
    iter_rrule_mod._RECURRENCE_CACHE.clear()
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
    rule = rrule.rrule(freq=rrule.DAILY, dtstart=dtstart, count=3)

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


def test_subdaily_rrule_with_byhour_uses_wall_clock() -> None:
    """FREQ=HOURLY with BYHOUR remains wall-clock anchored rather than UTC-stepped."""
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
        ("2026-11-01T02:30:00-05:00", 0),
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
                "2026-04-05T02:30:00+10:30",
                "2026-04-05T03:30:00+10:30",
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
            id="build-time-hourly-empty-byset",
        ),
        pytest.param(
            "FREQ=SECONDLY;INTERVAL=3600;BYHOUR=2;BYMINUTE=3",
            datetime.datetime(2025, 1, 1, 9, 0, tzinfo=_UTC),
            id="iter-time-secondly-empty-rule",
        ),
        pytest.param(
            "FREQ=WEEKLY;COUNT=1;BYHOUR=18;BYYEARDAY=1,60",
            datetime.date(9999, 12, 31),
            id="weekly-year-10000-overflow",
        ),
        pytest.param(
            "FREQ=HOURLY;COUNT=2",
            datetime.datetime(9999, 12, 31, 23, 0, tzinfo=_NY),
            id="utc-step-year-9999-overflow",
        ),
    ],
)
def test_dateutil_errors_wrapped_as_recurrence_error(
    rrule_str: str,
    dtstart: datetime.datetime | datetime.date,
) -> None:
    """dateutil construction and iteration ValueError/OverflowError become RecurrenceError."""
    with pytest.raises(RecurrenceError):
        recur = as_rrule(Recur.from_rrule(rrule_str), [], [], dtstart)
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
    ("dtstart", "expected"),
    [
        (
            datetime.datetime(2025, 3, 1, 9, 30),
            [datetime.datetime(2025, 3, 1, 9, 30)],
        ),
        (datetime.date(2025, 3, 1), [datetime.datetime(2025, 3, 1)]),
    ],
    ids=["datetime", "date"],
)
def test_first_occurrence_iterable_matches_dateutil_form(
    dtstart: datetime.datetime | datetime.date,
    expected: list[datetime.datetime],
) -> None:
    """The fallback yields DTSTART as a datetime, as dateutil would."""
    rule = build_rrule(Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"), dtstart)
    assert list(rule) == expected


@pytest.mark.parametrize(
    ("rrule_str", "expected"),
    [
        ("RSCALE=X-UNKNOWN;FREQ=YEARLY", "FREQ=YEARLY;RSCALE=X-UNKNOWN"),
        ("RSCALE=HEBREW;FREQ=YEARLY", "FREQ=YEARLY;RSCALE=HEBREW"),
    ],
    ids=["first-occurrence", "calendar-system"],
)
def test_rscale_iterable_string_is_rule(rrule_str: str, expected: str) -> None:
    """RSCALE rule iterables stringify as their rule for cache keys."""
    rule = build_rrule(Recur.from_rrule(rrule_str), datetime.datetime(2025, 3, 1))
    assert str(rule) == expected
