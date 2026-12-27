"""Library for iterators and timelines used in ical.

These iterators are primarily used for implementing recurrence rules where an
object should be returned for a series of date/time, with some modification
based on that date/time. Additionally, it is often necessary to handle multiple
recurrence rules together as a single view of recurring date/times.

Most of the things in this library should not be consumed directly by calendar users,
but instead for implementing another calendar library as they support behind the
scenes things like timelines. These internals may be subject to a higher degree of
backwards incompatibility due to the internal nature.
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable, Iterator, Sequence
import datetime
import heapq
import itertools
from typing import Any, Generic, Protocol, Self, TypeVar

from .exceptions import RecurrenceError
from .rrule import RulesetIterable, SeekableIterable
from .timespan import Timespan
from .types.duration import Duration
from .util import normalize_datetime, to_utc

__all__ = [
    "RecurrenceError",
    "RulesetIterable",
    "SeekableIterable",
    "SortableItemTimeline",
    "SortableItem",
    "SortableItemValue",
    "SortedItemIterable",
    "MergedIterable",
    "RecurIterable",
    "ItemAdapter",
    "LazySortableItem",
]

T = TypeVar("T")
K = TypeVar("K")


class _SupportsLt(Protocol):
    """Structural protocol for values ordered with `<`."""

    def __lt__(self, other: Self, /) -> bool: ...


_ComparableT = TypeVar("_ComparableT", bound=_SupportsLt)

ItemAdapter = Callable[[datetime.datetime | datetime.date], T]
"""An adapter for an object in a sorted container (iterator)."""


class SortableItem(Generic[K, T]):
    """A SortableItem is used to sort an item by an arbitrary key."""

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
        """Compare sortable items together for ordering."""
        if not isinstance(other, SortableItem):
            return NotImplemented
        return bool(self._key < other._key)


SpanOrderedItem = SortableItem[Timespan, T]
"""A sortable item with a timespan as the key."""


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

    def __init__(self, key: K, item_cb: Callable[[], T]) -> None:
        """Initialize LazySortableItem."""
        super().__init__(key)
        self._item_cb = item_cb

    @property
    def item(self) -> T:
        """Return the underlying item."""
        return self._item_cb()


class RecurIterable(SeekableIterable[T]):
    """A series of events from a recurring event."""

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
        """Shift `cutoff` back by event duration to include in-progress occurrences."""
        if not self._duration or self._duration <= datetime.timedelta(0):
            return cutoff
        base = to_utc(cutoff) if cutoff.tzinfo is not None else cutoff
        lookback = self._duration
        if isinstance(lookback, Duration) and lookback.nominal_days > 0:
            lookback = datetime.timedelta(
                days=lookback.nominal_days + 1, seconds=lookback.elapsed_seconds
            )
        try:
            return base - lookback
        except OverflowError:
            return None

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[T]:
        """Return an iterator fast-forwarded toward occurrences ending after `cutoff`."""
        dt_iter: Iterable[datetime.datetime | datetime.date] = self._recur
        if (
            isinstance(self._recur, SeekableIterable)
            and (dt_cutoff := self._start_cutoff(cutoff)) is not None
        ):
            dt_iter = self._recur.iter_after(dt_cutoff)
        for dtvalue in dt_iter:
            yield self._item_cb(dtvalue)


class MergedIterable(SeekableIterable[_ComparableT]):
    """An iterator that merges results from underlying sorted iterables."""

    def __init__(self, iters: Sequence[Iterable[_ComparableT]]) -> None:
        """Initialize MergedIterable."""
        self._iters = iters

    def __iter__(self) -> Iterator[_ComparableT]:
        return heapq.merge(*[iter(it) for it in self._iters])

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[_ComparableT]:
        """Return a merged iterator fast-forwarded toward `cutoff`."""
        return heapq.merge(
            *[
                it.iter_after(cutoff) if isinstance(it, SeekableIterable) else iter(it)
                for it in self._iters
            ]
        )


def _iter_sorted_after(
    items: list[SpanOrderedItem[T]],
    start_idx: int,
    cutoff_utc: datetime.datetime,
) -> Iterator[SpanOrderedItem[T]]:
    for item in itertools.islice(items, start_idx, None):
        if item.key.end_utc > cutoff_utc or item.key.start_utc >= cutoff_utc:
            yield item


def _build_prefix_max_bound(
    sorted_items: Sequence[SpanOrderedItem[T]],
) -> list[datetime.datetime]:
    prefix_max_bound: list[datetime.datetime] = []
    running_max: datetime.datetime | None = None
    for item in sorted_items:
        bound = max(item.key.start_utc, item.key.end_utc)
        if running_max is None or bound > running_max:
            running_max = bound
        prefix_max_bound.append(running_max)
    return prefix_max_bound


class SortedItemIterable(SeekableIterable[SpanOrderedItem[T]]):
    """Iterable that returns sortable items in sorted order with O(log N) seek."""

    def __init__(
        self,
        iterable: Callable[[], Iterable[SpanOrderedItem[T]]],
        tzinfo: datetime.tzinfo | None,
    ) -> None:
        """Initialize SortedItemIterable."""
        self._iterable = iterable
        self._tzinfo = tzinfo
        self._cached_index: (
            tuple[list[SpanOrderedItem[T]], list[datetime.datetime]] | None
        ) = None

    @classmethod
    def from_sorted(
        cls,
        items: Iterable[SpanOrderedItem[T]],
        tzinfo: datetime.tzinfo | None,
    ) -> Self:
        """Create a SortedItemIterable from already-sorted items without re-sorting."""
        sorted_items = list(items)
        instance = cls.__new__(cls)
        instance._tzinfo = tzinfo
        instance._cached_index = (
            sorted_items,
            _build_prefix_max_bound(sorted_items),
        )
        return instance

    def _get_indexed(
        self,
    ) -> tuple[list[SpanOrderedItem[T]], list[datetime.datetime]]:
        indexed = self._cached_index
        if indexed is None:
            sorted_items = sorted(self._iterable())
            indexed = (sorted_items, _build_prefix_max_bound(sorted_items))
            self._cached_index = indexed
        return indexed

    def __iter__(self) -> Iterator[SpanOrderedItem[T]]:
        """Return an iterator as a traversal over events in chronological order."""
        sorted_items, _ = self._get_indexed()
        return iter(sorted_items)

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[SpanOrderedItem[T]]:
        """Return an iterator of items ending after `cutoff` in sorted order."""
        cutoff_utc = to_utc(normalize_datetime(cutoff, self._tzinfo))
        sorted_items, prefix_max_bound = self._get_indexed()
        start_idx = bisect.bisect_left(prefix_max_bound, cutoff_utc)
        return _iter_sorted_after(sorted_items, start_idx, cutoff_utc)


class SortableItemTimeline(Iterable[T]):
    """A set of components on a calendar in chronological `Timespan` order."""

    def __init__(
        self,
        iterable: Iterable[SpanOrderedItem[T]],
        tzinfo: datetime.tzinfo | None = None,
    ) -> None:
        self._iterable = iterable
        self._tzinfo = tzinfo

    def _iter_after(self, min_end: datetime.datetime) -> Iterable[SpanOrderedItem[T]]:
        if isinstance(self._iterable, SeekableIterable):
            return self._iterable.iter_after(min_end)
        return self._iterable

    def __iter__(self) -> Iterator[T]:
        """Return an iterator as a traversal over events in chronological order."""
        for item in iter(self._iterable):
            yield item.item

    def included(
        self,
        start: datetime.date | datetime.datetime,
        end: datetime.date | datetime.datetime,
    ) -> Iterator[T]:
        """Return an iterator for all events active during `[start, end)`."""
        timespan = Timespan.of(start, end, self._tzinfo)
        if timespan.start_utc >= timespan.end_utc:
            return
        for item in self._iter_after(timespan.start):
            if item.key.is_included_in(timespan):
                yield item.item
            elif item.key.start_utc >= timespan.end_utc:
                break

    def _iter_overlapping(
        self,
        start: datetime.date | datetime.datetime,
        end: datetime.date | datetime.datetime,
    ) -> Iterator[SpanOrderedItem[T]]:
        timespan = Timespan.of(start, end, self._tzinfo)
        if timespan.start_utc >= timespan.end_utc:
            return
        for item in self._iter_after(timespan.start):
            if item.key.intersects(timespan):
                yield item
            elif item.key.start_utc >= timespan.end_utc:
                break

    def _iter_active_after(
        self,
        instant: datetime.datetime | datetime.date,
    ) -> Iterator[SpanOrderedItem[T]]:
        instant_value = normalize_datetime(instant, self._tzinfo)
        instant_utc = to_utc(instant_value)
        for item in self._iter_after(instant_value):
            if item.key.start_utc > instant_utc or item.key.end_utc > instant_utc:
                yield item

    def overlapping(
        self,
        start: datetime.date | datetime.datetime,
        end: datetime.date | datetime.datetime,
    ) -> Iterator[T]:
        """Return an iterator containing events active during `[start, end)`."""
        for item in self._iter_overlapping(start, end):
            yield item.item

    def start_after(
        self,
        instant: datetime.datetime | datetime.date,
    ) -> Iterator[T]:
        """Return an iterator containing events starting after `instant`."""
        instant_value = normalize_datetime(instant, self._tzinfo)
        instant_utc = to_utc(instant_value)
        for item in self._iter_after(instant_value):
            if item.key.start_utc > instant_utc:
                yield item.item

    def active_after(
        self,
        instant: datetime.datetime | datetime.date,
    ) -> Iterator[T]:
        """Return an iterator containing events active after `instant`."""
        for item in self._iter_active_after(instant):
            yield item.item

    def materialize(
        self,
        start: datetime.date | datetime.datetime,
        stop: datetime.date | datetime.datetime | None = None,
        max_number_of_events: int | None = None,
    ) -> SortableItemTimeline[T]:
        """Return a new timeline with matching items expanded into memory."""
        if stop is None and max_number_of_events is None:
            raise ValueError("Either stop or max_number_of_events must be specified")
        if max_number_of_events is not None and max_number_of_events <= 0:
            return SortableItemTimeline(
                SortedItemIterable.from_sorted([], self._tzinfo),
                self._tzinfo,
            )

        if stop is not None:
            span_iter = self._iter_overlapping(start, stop)
        else:
            span_iter = self._iter_active_after(start)

        items: list[SortableItemValue[Timespan, T]] = []
        for item in span_iter:
            items.append(SortableItemValue(item.key, item.item))
            if max_number_of_events is not None and len(items) >= max_number_of_events:
                break

        return SortableItemTimeline(
            SortedItemIterable.from_sorted(items, self._tzinfo),
            self._tzinfo,
        )

    def at_instant(
        self,
        instant: datetime.date | datetime.datetime,
    ) -> Iterator[T]:
        """Return an iterator containing events active at `instant`."""
        timespan = Timespan.of(instant, instant, self._tzinfo)
        for item in self._iter_after(timespan.start):
            if item.key.includes(timespan):
                yield item.item
            elif item.key.start_utc > timespan.start_utc:
                break

    def on_date(self, day: datetime.date) -> Iterator[T]:
        """Return an iterator containing all events active on `day`."""
        return self.overlapping(day, day + datetime.timedelta(days=1))

    def today(self) -> Iterator[T]:
        """Return an iterator containing all events active today."""
        if self._tzinfo is not None:
            today = datetime.datetime.now(tz=self._tzinfo).date()
        else:
            today = datetime.date.today()
        return self.on_date(today)

    def now(self, tz: datetime.tzinfo | None = None) -> Iterator[T]:
        """Return an iterator containing all events active at the current instant."""
        return self.at_instant(datetime.datetime.now(tz=tz or self._tzinfo))
