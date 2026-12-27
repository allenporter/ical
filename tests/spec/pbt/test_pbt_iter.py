"""Property-based tests for lazy iterator caching, seekable timelines, and transition caches.

Verifies cache and fast-forward equivalence across:
1. `LazyCachedIterable`: interleaved partial/full passes, `iter_from`, `extend_through`,
   `copy_empty`/`deepcopy` independence, lazy single-pass consumption, and error replay.
2. `SeekableIterable` & `Timeline`: `overlapping`, `included`, `start_after`,
   `active_after`, `at_instant`, and `materialize` on generated recurring + one-off
   calendars and combinators match brute-force linear scans and the clean-room
   half-open set-theoretic oracle in `checks/timespan.py`.
3. `CachedTransitionTimeline` & `Timezone`: repeated and out-of-order range/point
   queries match uncached evaluation across DST transitions.
"""

from __future__ import annotations

import copy
import datetime
import itertools
from collections.abc import Iterable, Iterator, Sequence
from typing import TypeVar
import zoneinfo

from hypothesis import given, strategies as st
import pytest

from ical.calendar import Calendar
from ical.event import Event
from ical.iter import (
    CachedTransitionTimeline,
    LazyCachedIterable,
    MergedIterable,
    RecurIterable,
    RulesetIterable,
    SortableItemTimeline,
    SortableItemValue,
    SortedItemIterable,
    SpanOrderedItem,
)
from ical.timeline import calendar_timeline, materialize_timeline
from ical.timespan import Timespan
from ical.timezone import IcsTimezoneInfo, Timezone
from ical.types.period import Period
from ical.types.recur import Frequency, Recur

from ..checked_timeline import _event_id, _event_interval, _to_utc
from ..checks.timespan import (
    Interval,
    QueryKind,
    check_timeline_query,
    oracle_query_ids,
)

T = TypeVar("T")

UTC = datetime.UTC
NY = zoneinfo.ZoneInfo("America/New_York")
LA = zoneinfo.ZoneInfo("America/Los_Angeles")
_VIEW_TIMEZONES = (UTC, NY, LA)
_DST_ZONE_NAMES = (
    "America/New_York",
    "Europe/London",
    "Australia/Sydney",
    "Pacific/Auckland",
)

# Anchor windows around 2025 spring-forward (Mar 9) and fall-back (Nov 2) in America/New_York.
_BASE_ANCHORS = (
    datetime.datetime(2025, 3, 7, 0, 0, tzinfo=UTC),
    datetime.datetime(2025, 11, 1, 0, 0, tzinfo=UTC),
)
_UNDATED_EVENT_UID = "undated-0"


class _SinglePassTracker(Iterable[int]):
    """Single-use iterable that records how many items have been consumed."""

    def __init__(self, items: Sequence[int]) -> None:
        self._items = list(items)
        self.iter_calls = 0
        self.consumed = 0

    def __iter__(self) -> Iterator[int]:
        self.iter_calls += 1
        assert self.iter_calls == 1, "LazyCachedIterable restarted its source iterator"
        for value in self._items:
            self.consumed += 1
            yield value


class _FailingSource(Iterable[int]):
    """Source iterable that yields a prefix and then raises a deterministic error."""

    def __init__(self, prefix: Sequence[int], message: str) -> None:
        self._prefix = list(prefix)
        self._message = message
        self.iter_calls = 0
        self.raised = 0

    def __iter__(self) -> Iterator[int]:
        self.iter_calls += 1
        yield from self._prefix
        self.raised += 1
        raise RuntimeError(self._message)


class _NonSeekableIterable(Iterable[T]):
    """Plain Iterable wrapper that deliberately does not implement SeekableIterable."""

    def __init__(self, items: Sequence[T]) -> None:
        self._items = list(items)

    def __iter__(self) -> Iterator[T]:
        return iter(self._items)


# ---------------------------------------------------------------------------
# 1. LazyCachedIterable equivalence & laziness PBTs
# ---------------------------------------------------------------------------


@given(
    source=st.lists(st.integers(min_value=-50, max_value=50), max_size=30),
    steps=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=4),
            st.integers(min_value=1, max_value=6),
        ),
        min_size=1,
        max_size=25,
    ),
)
def test_lazy_cached_iterable_interleaved_passes_match_source(
    source: list[int],
    steps: list[tuple[int, int]],
) -> None:
    """Interleaved partial/full passes yield list(source) and consume source lazily once."""
    tracker = _SinglePassTracker(source)
    cached: LazyCachedIterable[int] = LazyCachedIterable(tracker)

    open_iters: dict[int, Iterator[int]] = {}
    collected: dict[int, list[int]] = {}

    for slot, count in steps:
        if slot not in open_iters:
            open_iters[slot] = iter(cached)
            collected[slot] = []
        it = open_iters[slot]
        buf = collected[slot]
        for _ in range(count):
            try:
                buf.append(next(it))
            except StopIteration:
                break
        # Underlying source must never advance past the furthest consumer.
        furthest = max(len(vals) for vals in collected.values())
        assert tracker.consumed <= furthest

    # Open one more fresh iterator mid-stream, then drain all open iterators.
    fresh = list(cached)
    assert fresh == source

    for slot, it in open_iters.items():
        collected[slot].extend(it)
        assert collected[slot] == source

    # Final repeated full pass matches source and never restarts the source generator.
    assert list(cached) == source
    assert tracker.iter_calls <= 1
    assert tracker.consumed == len(source)


@given(
    source=st.lists(st.integers(min_value=-40, max_value=40), max_size=30).map(sorted),
    cutoffs=st.lists(st.integers(min_value=-50, max_value=50), min_size=1, max_size=12),
    partial_takes=st.lists(
        st.integers(min_value=0, max_value=6), min_size=1, max_size=12
    ),
)
def test_lazy_cached_iterable_iter_from_and_extend_through_match_source(
    source: list[int],
    cutoffs: list[int],
    partial_takes: list[int],
) -> None:
    """Out-of-order iter_from and extend_through match filtered/prefix views of source."""
    tracker = _SinglePassTracker(source)
    cached: LazyCachedIterable[int] = LazyCachedIterable(tracker)

    # First run interleaved partial iter_from and extend_through calls in arbitrary order.
    for cutoff, take in zip(cutoffs, partial_takes, strict=False):
        prefix = cached.extend_through(lambda item, c=cutoff: item < c)
        expected_lt = [x for x in source if x < cutoff]
        assert list(prefix[: len(expected_lt)]) == expected_lt
        if len(prefix) < len(source):
            assert prefix[-1] >= cutoff

        it = cached.iter_from(cutoff)
        partial = list(itertools.islice(it, take))
        expected_tail = [x for x in source if x >= cutoff]
        assert partial == expected_tail[:take]
        # Drain the rest of the iter_from iterator.
        partial.extend(it)
        assert partial == expected_tail

    # Full pass after mixed seeks must still match the full sorted source.
    assert list(cached) == source
    assert tracker.iter_calls <= 1


@given(
    source=st.lists(st.integers(min_value=-30, max_value=30), max_size=25),
    split=st.integers(min_value=0, max_value=25),
)
def test_lazy_cached_iterable_copy_empty_and_deepcopy_are_independent(
    source: list[int],
    split: int,
) -> None:
    """copy_empty() and deepcopy() produce independent caches yielding the full source."""
    cached: LazyCachedIterable[int] = LazyCachedIterable(source)
    first_it = iter(cached)
    first_prefix = list(itertools.islice(first_it, split))

    copied = cached.copy_empty()
    deep = copy.deepcopy(cached)

    assert list(copied) == source
    assert list(deep) == source
    assert first_prefix + list(first_it) == source
    assert list(cached) == source


@given(
    prefix=st.lists(st.integers(min_value=-20, max_value=20), max_size=15),
    passes=st.integers(min_value=2, max_value=4),
)
def test_lazy_cached_iterable_caches_and_replays_source_exception(
    prefix: list[int],
    passes: int,
) -> None:
    """A failing source yields its prefix and replays the same error without restarting."""
    source = _FailingSource(prefix, "boom")
    cached: LazyCachedIterable[int] = LazyCachedIterable(source)

    for _ in range(passes):
        seen: list[int] = []
        with pytest.raises(RuntimeError, match="boom"):
            seen.extend(cached)
        assert seen == prefix

    with pytest.raises(RuntimeError, match="boom"):
        cached.extend_through(lambda _: True)

    assert source.iter_calls == 1
    assert source.raised == 1


# ---------------------------------------------------------------------------
# 2. SeekableIterable & Timeline fast-forward equivalence PBTs
# ---------------------------------------------------------------------------


@st.composite
def _calendar_scenario(
    draw: st.DrawFn,
) -> tuple[
    list[Event],
    datetime.tzinfo,
    datetime.datetime,
    list[tuple[datetime.datetime, datetime.datetime]],
]:
    """Generate a Calendar with recurring + one-off events and query windows."""
    anchor = draw(st.sampled_from(_BASE_ANCHORS))
    view_tz = draw(st.sampled_from(_VIEW_TIMEZONES))
    events: list[Event] = []

    # 0..4 one-off events (timed positive, zero-duration, multi-day, or all-day)
    n_oneoff = draw(st.integers(min_value=0, max_value=4))
    for i in range(n_oneoff):
        is_all_day = draw(st.booleans())
        offset_hours = draw(st.integers(min_value=-24, max_value=144))
        if is_all_day:
            day_start = (anchor + datetime.timedelta(hours=offset_hours)).date()
            span_days = draw(st.integers(min_value=1, max_value=2))
            events.append(
                Event(
                    uid=f"oneoff-day-{i}",
                    summary=f"AllDay {i}",
                    start=day_start,
                    end=day_start + datetime.timedelta(days=span_days),
                )
            )
        else:
            ev_tz = draw(st.sampled_from([UTC, NY, None]))
            base_dt = anchor + datetime.timedelta(hours=offset_hours)
            if ev_tz is None:
                start_dt = base_dt.replace(tzinfo=None)
            else:
                start_dt = base_dt.astimezone(ev_tz)
            dur_minutes = draw(st.sampled_from([0, 30, 120, 1800]))
            end_dt = start_dt + datetime.timedelta(minutes=dur_minutes)
            events.append(
                Event(
                    uid=f"oneoff-dt-{i}",
                    summary=f"OneOff {i}",
                    start=start_dt,
                    end=end_dt,
                )
            )

    # 0..3 recurring events (DAILY, WEEKLY, or HOURLY; timed or all-day; EXDATE/RDATE/Period)
    n_recur = draw(st.integers(min_value=0, max_value=3))
    for i in range(n_recur):
        is_all_day = draw(st.booleans())
        interval = draw(st.integers(min_value=1, max_value=2))
        count = draw(st.integers(min_value=2, max_value=6))
        offset_hours = draw(st.integers(min_value=-12, max_value=72))
        if is_all_day:
            freq = draw(st.sampled_from([Frequency.DAILY, Frequency.WEEKLY]))
            day_start = (anchor + datetime.timedelta(hours=offset_hours)).date()
            span_days = draw(st.integers(min_value=1, max_value=2))
            rrule = Recur(freq=freq, interval=interval, count=count)
            day_exdates: list[datetime.datetime | datetime.date] = []
            day_rdates: list[datetime.datetime | datetime.date | Period] = []
            if draw(st.booleans()):
                step_days = interval if freq == Frequency.DAILY else 7 * interval
                day_exdates.append(day_start + datetime.timedelta(days=step_days))
            if draw(st.booleans()):
                day_rdates.append(day_start + datetime.timedelta(days=3))
            events.append(
                Event(
                    uid=f"recur-day-{i}",
                    summary=f"RecurDay {i}",
                    start=day_start,
                    end=day_start + datetime.timedelta(days=span_days),
                    rrule=rrule,
                    exdate=day_exdates,
                    rdate=day_rdates,
                )
            )
            continue

        freq = draw(
            st.sampled_from([Frequency.DAILY, Frequency.WEEKLY, Frequency.HOURLY])
        )
        ev_tz = draw(st.sampled_from([UTC, NY, None]))
        base_dt = anchor + datetime.timedelta(hours=offset_hours)
        start_dt = (
            base_dt.replace(tzinfo=None) if ev_tz is None else base_dt.astimezone(ev_tz)
        )
        dur_minutes = draw(st.sampled_from([0, 45, 180, 1500]))
        end_dt = start_dt + datetime.timedelta(minutes=dur_minutes)

        rrule = Recur(freq=freq, interval=interval, count=count)
        exdates: list[datetime.datetime | datetime.date] = []
        rdates: list[datetime.datetime | datetime.date | Period] = []
        if draw(st.booleans()):
            step = (
                datetime.timedelta(hours=interval)
                if freq == Frequency.HOURLY
                else datetime.timedelta(days=interval)
                if freq == Frequency.DAILY
                else datetime.timedelta(weeks=interval)
            )
            exdates.append(start_dt + step)
        if draw(st.booleans()):
            rdate_dt = start_dt + datetime.timedelta(hours=36)
            if ev_tz is not None and draw(st.booleans()):
                rdates.append(
                    Period(start=rdate_dt, duration=datetime.timedelta(hours=2))
                )
            else:
                rdates.append(rdate_dt)

        events.append(
            Event(
                uid=f"recur-{i}",
                summary=f"Recur {i}",
                start=start_dt,
                end=end_dt,
                rrule=rrule,
                exdate=exdates,
                rdate=rdates,
            )
        )

    # Optionally include an undated Event (valid when METHOD is set; omitted on timelines).
    if draw(st.booleans()):
        events.append(Event(uid=_UNDATED_EVENT_UID, summary="Undated"))

    # Generate 2..6 random query windows (including empty/inverted, cross-TZ, DST-straddling)
    n_windows = draw(st.integers(min_value=2, max_value=6))
    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    for _ in range(n_windows):
        s_off = draw(st.integers(min_value=-36, max_value=180))
        delta = draw(st.sampled_from([-12, 0, 1, 6, 24, 72]))
        query_tz = draw(st.sampled_from(_VIEW_TIMEZONES))
        w_start = (anchor + datetime.timedelta(hours=s_off)).astimezone(query_tz)
        w_end = (anchor + datetime.timedelta(hours=s_off + delta)).astimezone(query_tz)
        windows.append((w_start, w_end))

    return events, view_tz, anchor, windows


def _linear_universe(
    timeline: SortableItemTimeline[Event],
    tzinfo: datetime.tzinfo,
) -> list[tuple[Interval, str]]:
    """Build the brute-force full-scan universe from `list(timeline)`."""
    universe = [(_event_interval(ev, tzinfo), _event_id(ev, tzinfo)) for ev in timeline]
    assert not any(ev_id.startswith(f"{_UNDATED_EVENT_UID}@") for _, ev_id in universe)
    return universe


@given(scenario=_calendar_scenario())
def test_calendar_timeline_overlapping_matches_linear_oracle(
    scenario: tuple[
        list[Event],
        datetime.tzinfo,
        datetime.datetime,
        list[tuple[datetime.datetime, datetime.datetime]],
    ],
) -> None:
    """timeline.overlapping(s, e) matches linear scan + half-open set-theoretic oracle."""
    events, view_tz, _, windows = scenario
    cal = Calendar(events=events)
    timeline = calendar_timeline(cal.events, view_tz)
    universe = _linear_universe(timeline, view_tz)

    for w_start, w_end in windows:
        actual = [_event_id(ev, view_tz) for ev in timeline.overlapping(w_start, w_end)]
        violations = check_timeline_query(
            universe,
            QueryKind.OVERLAPPING,
            _to_utc(w_start, view_tz),
            _to_utc(w_end, view_tz),
            actual,
        )
        assert not violations, violations


@given(scenario=_calendar_scenario())
def test_calendar_timeline_included_matches_linear_oracle(
    scenario: tuple[
        list[Event],
        datetime.tzinfo,
        datetime.datetime,
        list[tuple[datetime.datetime, datetime.datetime]],
    ],
) -> None:
    """timeline.included(s, e) matches linear scan + half-open set-theoretic oracle."""
    events, view_tz, _, windows = scenario
    cal = Calendar(events=events)
    timeline = calendar_timeline(cal.events, view_tz)
    universe = _linear_universe(timeline, view_tz)

    for w_start, w_end in windows:
        actual = [_event_id(ev, view_tz) for ev in timeline.included(w_start, w_end)]
        violations = check_timeline_query(
            universe,
            QueryKind.INCLUDED,
            _to_utc(w_start, view_tz),
            _to_utc(w_end, view_tz),
            actual,
        )
        assert not violations, violations


@given(scenario=_calendar_scenario())
def test_calendar_timeline_start_after_active_after_and_at_instant_match_oracle(
    scenario: tuple[
        list[Event],
        datetime.tzinfo,
        datetime.datetime,
        list[tuple[datetime.datetime, datetime.datetime]],
    ],
) -> None:
    """start_after, active_after, and at_instant match linear scan + oracle."""
    events, view_tz, _, windows = scenario
    cal = Calendar(events=events)
    timeline = calendar_timeline(cal.events, view_tz)
    universe = _linear_universe(timeline, view_tz)

    for instant, _ in windows:
        instant_utc = _to_utc(instant, view_tz)
        for kind, results in (
            (QueryKind.START_AFTER, timeline.start_after(instant)),
            (QueryKind.ACTIVE_AFTER, timeline.active_after(instant)),
            (QueryKind.AT_INSTANT, timeline.at_instant(instant)),
        ):
            actual = [_event_id(ev, view_tz) for ev in results]
            violations = check_timeline_query(universe, kind, instant_utc, None, actual)
            assert not violations, violations


@given(
    scenario=_calendar_scenario(),
    max_events=st.one_of(st.none(), st.integers(min_value=0, max_value=5)),
)
def test_calendar_timeline_materialize_matches_linear_oracle(
    scenario: tuple[
        list[Event],
        datetime.tzinfo,
        datetime.datetime,
        list[tuple[datetime.datetime, datetime.datetime]],
    ],
    max_events: int | None,
) -> None:
    """materialize_timeline bounded and unbounded modes match the linear oracle."""
    events, view_tz, _, windows = scenario
    cal = Calendar(events=events)
    timeline = calendar_timeline(cal.events, view_tz)
    universe = _linear_universe(timeline, view_tz)

    w_start, w_end = windows[0]
    s_utc = _to_utc(w_start, view_tz)
    e_utc = _to_utc(w_end, view_tz)

    # Bounded materialization (matching overlapping, optionally capped)
    mat_bounded = materialize_timeline(
        timeline, w_start, w_end, max_number_of_events=max_events
    )
    expected_bounded = oracle_query_ids(universe, QueryKind.MATERIALIZE, s_utc, e_utc)
    if max_events is not None:
        expected_bounded = expected_bounded[:max_events]
    assert [_event_id(ev, view_tz) for ev in mat_bounded] == expected_bounded

    # Unbounded materialization with max_number_of_events (matching active_after)
    cap = 3 if max_events is None else max_events
    mat_unbounded = materialize_timeline(timeline, w_start, max_number_of_events=cap)
    expected_unbounded = oracle_query_ids(universe, QueryKind.MATERIALIZE, s_utc, None)[
        :cap
    ]
    assert [_event_id(ev, view_tz) for ev in mat_unbounded] == expected_unbounded


@st.composite
def _combinator_items(
    draw: st.DrawFn,
) -> tuple[
    list[SpanOrderedItem[str]],
    RulesetIterable,
    datetime.timedelta,
    list[tuple[datetime.datetime, datetime.datetime]],
]:
    """Build raw SortedItemIterable items (including zero/inverted spans) + a RulesetIterable."""
    anchor = datetime.datetime(2025, 3, 8, 0, 0, tzinfo=UTC)
    static_items: list[SpanOrderedItem[str]] = []
    n_static = draw(st.integers(min_value=0, max_value=8))
    for i in range(n_static):
        s_off = draw(st.integers(min_value=-12, max_value=72))
        # Include inverted (-2), zero-duration (0), and positive (1, 3, 24) durations.
        dur_h = draw(st.sampled_from([-2, 0, 1, 3, 24]))
        start = anchor + datetime.timedelta(hours=s_off)
        end = start + datetime.timedelta(hours=dur_h)
        static_items.append(SortableItemValue(Timespan(start, end), f"static-{i}"))

    rec_start = anchor + datetime.timedelta(
        hours=draw(st.integers(min_value=-6, max_value=24))
    )
    rec_dur = datetime.timedelta(hours=draw(st.sampled_from([0, 2, 18])))
    rec_count = draw(st.integers(min_value=2, max_value=8))
    rrule = Recur(freq=Frequency.DAILY, count=rec_count).as_rrule(rec_start)
    ruleset = RulesetIterable(rec_start, [rrule], [], [])

    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    for _ in range(draw(st.integers(min_value=2, max_value=5))):
        s_off = draw(st.integers(min_value=-24, max_value=120))
        delta = draw(st.sampled_from([-6, 0, 2, 12, 48]))
        w_start = anchor + datetime.timedelta(hours=s_off)
        w_end = anchor + datetime.timedelta(hours=s_off + delta)
        windows.append((w_start, w_end))

    return static_items, ruleset, rec_dur, windows


@given(data=_combinator_items())
def test_seekable_combinators_match_non_seekable_timeline(
    data: tuple[
        list[SpanOrderedItem[str]],
        RulesetIterable,
        datetime.timedelta,
        list[tuple[datetime.datetime, datetime.datetime]],
    ],
) -> None:
    """MergedIterable + SortedItemIterable + RecurIterable seek matches non-seekable scan."""
    static_items, ruleset, rec_dur, windows = data

    def _adapt_recur(dt: datetime.datetime | datetime.date) -> SpanOrderedItem[str]:
        assert isinstance(dt, datetime.datetime)
        return SortableItemValue(Timespan(dt, dt + rec_dur), f"rec-{dt.isoformat()}")

    sorted_static = SortedItemIterable(lambda: list(static_items), UTC)
    from_sorted_static = SortedItemIterable.from_sorted(sorted(static_items), UTC)
    recur_iter = RecurIterable(_adapt_recur, ruleset, duration=rec_dur)

    merged_seekable = MergedIterable([sorted_static, recur_iter])
    merged_from_sorted = MergedIterable([from_sorted_static, recur_iter])
    non_seekable = _NonSeekableIterable(list(merged_seekable))

    seekable_tl = SortableItemTimeline(merged_seekable, UTC)
    from_sorted_tl = SortableItemTimeline(merged_from_sorted, UTC)
    linear_tl = SortableItemTimeline(non_seekable, UTC)

    for w_start, w_end in windows:
        expected_ov = list(linear_tl.overlapping(w_start, w_end))
        assert list(seekable_tl.overlapping(w_start, w_end)) == expected_ov
        assert list(from_sorted_tl.overlapping(w_start, w_end)) == expected_ov

        expected_inc = list(linear_tl.included(w_start, w_end))
        assert list(seekable_tl.included(w_start, w_end)) == expected_inc
        assert list(from_sorted_tl.included(w_start, w_end)) == expected_inc

        expected_sa = list(linear_tl.start_after(w_start))
        assert list(seekable_tl.start_after(w_start)) == expected_sa
        assert list(from_sorted_tl.start_after(w_start)) == expected_sa

        expected_aa = list(linear_tl.active_after(w_start))
        assert list(seekable_tl.active_after(w_start)) == expected_aa
        assert list(from_sorted_tl.active_after(w_start)) == expected_aa

        expected_at = list(linear_tl.at_instant(w_start))
        assert list(seekable_tl.at_instant(w_start)) == expected_at
        assert list(from_sorted_tl.at_instant(w_start)) == expected_at


# ---------------------------------------------------------------------------
# 3. CachedTransitionTimeline & DST transition cache equivalence PBTs
# ---------------------------------------------------------------------------


def _uncached_active_at(
    transitions: Sequence[tuple[datetime.datetime, str]],
    value: datetime.datetime,
) -> str | None:
    """Uncached linear reference for CachedTransitionTimeline.active_at."""
    active: str | None = None
    for onset, item in transitions:
        if onset <= value:
            active = item
        else:
            break
    return active


def _uncached_overlapping(
    transitions: Sequence[tuple[datetime.datetime, str]],
    start: datetime.datetime,
    end: datetime.datetime,
) -> list[str]:
    """Uncached linear reference for CachedTransitionTimeline.overlapping."""
    if start >= end or not transitions:
        return []
    result: list[str] = []
    active_at_start: str | None = None
    for onset, item in transitions:
        if onset <= start:
            active_at_start = item
        elif onset < end:
            if active_at_start is not None:
                result.append(active_at_start)
                active_at_start = None
            result.append(item)
        else:
            break
    if active_at_start is not None:
        result.append(active_at_start)
    return result


@st.composite
def _transition_stream_and_queries(
    draw: st.DrawFn,
) -> tuple[
    list[tuple[datetime.datetime, str]],
    list[datetime.datetime],
    list[tuple[datetime.datetime, datetime.datetime]],
]:
    """Generate strictly sorted DST-like UTC transitions and out-of-order queries."""
    base = datetime.datetime(2020, 1, 1, 0, 0, tzinfo=UTC)
    offsets_hours = sorted(
        draw(
            st.sets(
                st.integers(min_value=0, max_value=24 * 365 * 4),
                min_size=0,
                max_size=20,
            )
        )
    )
    transitions = [
        (base + datetime.timedelta(hours=h), f"obs-{idx}")
        for idx, h in enumerate(offsets_hours)
    ]

    # Build a pool of interesting timestamps: before first, exact onsets, +/- 1s, and random.
    candidate_times: list[datetime.datetime] = [
        base - datetime.timedelta(hours=1),
        base + datetime.timedelta(hours=24 * 365 * 4 + 1),
    ]
    for onset, _ in transitions:
        candidate_times.append(onset - datetime.timedelta(seconds=1))
        candidate_times.append(onset)
        candidate_times.append(onset + datetime.timedelta(seconds=1))

    time_st = st.one_of(
        st.sampled_from(candidate_times),
        st.integers(min_value=-48, max_value=24 * 365 * 4 + 48).map(
            lambda h: base + datetime.timedelta(hours=h)
        ),
    )
    point_queries = draw(st.lists(time_st, min_size=1, max_size=15))
    range_queries = draw(st.lists(st.tuples(time_st, time_st), min_size=1, max_size=15))
    return transitions, point_queries, range_queries


@given(data=_transition_stream_and_queries())
def test_cached_transition_timeline_matches_uncached_out_of_order(
    data: tuple[
        list[tuple[datetime.datetime, str]],
        list[datetime.datetime],
        list[tuple[datetime.datetime, datetime.datetime]],
    ],
) -> None:
    """Repeated and out-of-order active_at/overlapping/iter match uncached evaluation."""
    transitions, point_queries, range_queries = data
    timeline: CachedTransitionTimeline[str] = CachedTransitionTimeline(transitions)

    # Interleave range queries and point queries in arbitrary out-of-order jumps.
    for (w_start, w_end), point in zip(range_queries, point_queries, strict=False):
        assert timeline.overlapping(w_start, w_end) == _uncached_overlapping(
            transitions, w_start, w_end
        )
        assert timeline.active_at(point) == _uncached_active_at(transitions, point)

    # Repeat queries in reversed order to verify cache hits agree with first evaluation.
    for w_start, w_end in reversed(range_queries):
        assert timeline.overlapping(w_start, w_end) == _uncached_overlapping(
            transitions, w_start, w_end
        )
    for point in reversed(point_queries):
        assert timeline.active_at(point) == _uncached_active_at(transitions, point)

    # Deep copy starts with an empty cache and matches on all queries.
    cloned = copy.deepcopy(timeline)
    for w_start, w_end in range_queries:
        assert cloned.overlapping(w_start, w_end) == _uncached_overlapping(
            transitions, w_start, w_end
        )

    assert list(timeline) == [item for _, item in transitions]
    assert list(cloned) == [item for _, item in transitions]


@given(
    tz_name=st.sampled_from(_DST_ZONE_NAMES),
    queries=st.lists(
        st.tuples(
            st.integers(min_value=2018, max_value=2030),
            st.sampled_from([3, 4, 10, 11]),
            st.integers(min_value=1, max_value=28),
            st.integers(min_value=0, max_value=23),
            st.sampled_from([0, 30]),
            st.sampled_from([0, 1]),
        ),
        min_size=2,
        max_size=12,
    ),
)
def test_timezone_cached_transitions_match_uncached_across_dst(
    tz_name: str,
    queries: list[tuple[int, int, int, int, int, int]],
) -> None:
    """Out-of-order DST queries on one cached IcsTimezoneInfo match fresh uncached instances."""
    shared_tzinfo = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_name))

    def _probe(
        tzinfo: IcsTimezoneInfo,
        spec: tuple[int, int, int, int, int, int],
    ) -> tuple[datetime.timedelta | None, datetime.timedelta | None, str | None]:
        year, month, day, hour, minute, fold = spec
        dt = datetime.datetime(year, month, day, hour, minute, fold=fold, tzinfo=tzinfo)
        return (tzinfo.utcoffset(dt), tzinfo.dst(dt), tzinfo.tzname(dt))

    # Query shared cached instance in generated out-of-order sequence vs fresh instance.
    for spec in queries:
        fresh_tzinfo = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_name))
        assert _probe(shared_tzinfo, spec) == _probe(fresh_tzinfo, spec)

    # Query shared cached instance again in reverse order to verify cache stability.
    for spec in reversed(queries):
        fresh_tzinfo = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_name))
        assert _probe(shared_tzinfo, spec) == _probe(fresh_tzinfo, spec)
