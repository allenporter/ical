"""Sortable, seekable, and heap-merged iterator combinators."""

from __future__ import annotations

import bisect
import datetime
import functools
import heapq
import itertools
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, Generic, TypeVar, cast

from .timespan import Timespan
from .util import normalize_datetime, to_utc

T = TypeVar("T")
K = TypeVar("K")

ItemAdapter = Callable[[datetime.datetime | datetime.date], T]
"""An adapter for an object in a sorted container (iterator).

The adapter is invoked with the date/time of the current instance and
the callback returns an object at that time (e.g. event with updated time)
"""


class SortableItem(Generic[K, T]):
    """A SortableItem is used to sort an item by an arbitrary key.

    This object is used as a holder of the actual event or recurring event
    such that the sort key used is independent of the event to avoid extra
    copies and comparisons of a large event object.
    """

    __slots__ = ("_key",)

    def __init__(self, key: K) -> None:
        """Initialize SortableItem."""
        self._key = key

    @property
    def key(self) -> K:
        """Return the sort key."""
        return self._key

    @property
    def item(self) -> T:
        """Return the underlying item."""
        raise NotImplementedError

    def __eq__(self, other: Any) -> bool:
        """Compare sortable items together for equality."""
        if not isinstance(other, SortableItem):
            return NotImplemented
        return bool(self._key == other._key)

    def __hash__(self) -> int:
        """Return hash of the sort key."""
        return hash(self._key)

    def __lt__(self, other: Any) -> bool:
        """Compare sortable items together."""
        if not isinstance(other, SortableItem):
            return NotImplemented
        return bool(self._key < other._key)


SpanOrderedItem = SortableItem[Timespan, T]
"""A sortable item with a timespan as the key."""


class SeekableIterable(Iterable[T]):
    """An iterable that supports fast-forwarding past a lower bound.

    ``iter_after`` is a conservative optimization hint: implementations may
    skip historical items known to end on or before ``cutoff``, while still
    yielding some earlier items when exact bounds cannot be determined ahead
    of time. ``cutoff`` may carry any ``tzinfo`` (including ``datetime.UTC``)
    or be naive for floating streams. Callers must still apply their own range
    predicates.
    """

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[T]:
        """Return an iterator guaranteed to include all items ending after ``cutoff``."""
        raise NotImplementedError


class SortableItemValue(SortableItem[K, T]):
    """Concrete value implementation of SortableItem."""

    __slots__ = ("_value",)

    def __init__(self, key: K, value: T) -> None:
        """Initialize SortableItemValue."""
        super().__init__(key)
        self._value = value

    @property
    def item(self) -> T:
        """Return the underlying item."""
        return self._value


class LazySortableItem(SortableItem[K, T]):
    """A SortableItem that has its value built lazily."""

    __slots__ = ("_item_cb",)

    def __init__(
        self,
        key: K,
        item_cb: Callable[[], T],
    ) -> None:
        """Initialize LazySortableItem."""
        super().__init__(key)
        self._item_cb = item_cb

    @property
    def item(self) -> T:
        """Return the underlying item."""
        return self._item_cb()


class RecurIterable(SeekableIterable[T]):
    """A series of events from a recurring event.

    The inputs are a callback that creates objects at a specific date/time, and an iterable
    of all the relevant date/times (typically a dateutil.rrule or dateutil.rruleset).
    """

    def __init__(
        self,
        item_cb: ItemAdapter[T],
        recur: Iterable[datetime.datetime | datetime.date],
        duration: datetime.timedelta | None = None,
    ) -> None:
        """Initialize RecurIterable."""
        self._item_cb = item_cb
        self._recur = recur
        self._duration = duration

    def __iter__(self) -> Iterator[T]:
        """Return an iterator as a traversal over events in chronological order."""
        for dtvalue in self._recur:
            yield self._item_cb(dtvalue)

    def _start_cutoff(self, cutoff: datetime.datetime) -> datetime.datetime | None:
        """Shift ``cutoff`` back by event duration to include in-progress occurrences."""
        if not self._duration or self._duration <= datetime.timedelta(0):
            return cutoff
        # Subtract duration in UTC so DST transitions do not skew the elapsed lookback,
        # and keep the result in UTC to avoid round-tripping through custom tzinfo.fromutc().
        base = to_utc(cutoff) if cutoff.tzinfo is not None else cutoff
        try:
            return base - self._duration
        except OverflowError:
            return None

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[T]:
        """Return an iterator fast-forwarded toward occurrences ending after ``cutoff``."""
        dt_iter: Iterable[datetime.datetime | datetime.date] = self._recur
        if (
            isinstance(self._recur, SeekableIterable)
            and (dt_cutoff := self._start_cutoff(cutoff)) is not None
        ):
            dt_iter = self._recur.iter_after(dt_cutoff)
        for dtvalue in dt_iter:
            yield self._item_cb(dtvalue)


class MergedIterable(SeekableIterable[T]):
    """An iterator that merges results from underlying sorted iterables."""

    def __init__(self, iters: Sequence[Iterable[T]]) -> None:
        """Initialize MergedIterable."""
        self._iters = iters

    def __iter__(self) -> Iterator[T]:
        return heapq.merge(*cast(list[Iterator[Any]], [iter(it) for it in self._iters]))

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[T]:
        """Return a merged iterator fast-forwarded toward ``cutoff``."""
        return heapq.merge(
            *cast(
                list[Iterator[Any]],
                [
                    it.iter_after(cutoff)
                    if isinstance(it, SeekableIterable)
                    else iter(it)
                    for it in self._iters
                ],
            )
        )


def _iter_sorted_after(
    items: list[SpanOrderedItem[T]],
    start_idx: int,
    cutoff_utc: datetime.datetime,
) -> Iterator[SpanOrderedItem[T]]:
    """Yield items from ``items[start_idx:]`` active at or starting on/after ``cutoff_utc``."""
    for item in itertools.islice(items, start_idx, None):
        if item.key.end_utc > cutoff_utc or item.key.start_utc >= cutoff_utc:
            yield item


class SortedItemIterable(SeekableIterable[SpanOrderedItem[T]]):
    """Iterable that returns sortable items in sorted order.

    This is useful when iterating over a subset of non-recurring events. Items
    are sorted once on first access and indexed with a monotonic prefix-max
    upper bound so ``iter_after`` seeks in ``O(log N)`` via ``bisect`` without
    re-sorting.
    """

    def __init__(
        self,
        iterable: Callable[[], Iterable[SpanOrderedItem[T]]],
        tzinfo: datetime.tzinfo,
    ) -> None:
        """Initialize SortedItemIterable."""
        self._iterable = iterable
        self._tzinfo = tzinfo

    @functools.cached_property
    def _indexed(
        self,
    ) -> tuple[list[SpanOrderedItem[T]], list[datetime.datetime]]:
        """Sort items once and build a monotonic prefix-max upper bound index."""
        sorted_items = sorted(self._iterable())
        prefix_max_bound: list[datetime.datetime] = []
        running_max: datetime.datetime | None = None
        for item in sorted_items:
            # Include start_utc in the bound so zero-duration and inverted
            # (end < start) spans are never skipped by bisect_left.
            bound = max(item.key.start_utc, item.key.end_utc)
            if running_max is None or bound > running_max:
                running_max = bound
            prefix_max_bound.append(running_max)
        return sorted_items, prefix_max_bound

    def __iter__(self) -> Iterator[SpanOrderedItem[T]]:
        """Return an iterator as a traversal over events in chronological order."""
        sorted_items, _ = self._indexed
        return iter(sorted_items)

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[SpanOrderedItem[T]]:
        """Return an iterator of items ending after ``cutoff`` in sorted order."""
        cutoff_utc = to_utc(normalize_datetime(cutoff, self._tzinfo))
        sorted_items, prefix_max_bound = self._indexed
        start_idx = bisect.bisect_left(prefix_max_bound, cutoff_utc)
        return _iter_sorted_after(sorted_items, start_idx, cutoff_utc)
