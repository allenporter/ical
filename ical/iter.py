"""Library for iterators used in ical.

These iterators are primarily used for implementing recurrence rules where an
object should be returned for a series of date/time, with some modification
based on that date/time. Additionally, it is often necessary to handle multiple
recurrence rules together as a single view of recurring date/times.

Some of the iterators here are primarily used to extend functionality of `dateutil.rrule`
and work around some of the limitations when building real world calendar applications
such as the ability to make recurring all day events.

Most of the things in this library should not be consumed directly by calendar users,
but instead for implementing another calendar library as they support behind the
scenes things like timelines. These internals may be subject to a higher degree of
backwards incompatibility due to the internal nature.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Iterator
from typing import TypeVar

from ._iter_cache import CachedTransitionTimeline, LazyCachedIterable
from ._iter_combinators import (
    ItemAdapter,
    LazySortableItem,
    MergedIterable,
    RecurIterable,
    SeekableIterable,
    SortableItem,
    SortableItemValue,
    SortedItemIterable,
    SpanOrderedItem,
)
from ._iter_rrule import RulesetIterable
from .exceptions import RecurrenceError
from .timespan import Timespan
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
    "CachedTransitionTimeline",
    "LazyCachedIterable",
]

T = TypeVar("T")


class SortableItemTimeline(Iterable[T]):
    """A set of components on a calendar.

    Accepts any `Iterable[SpanOrderedItem[T]]` yielding items in ascending
    `Timespan` order for accurate ordering and range queries. When passed a
    :class:`SeekableIterable`, range queries (such as :meth:`included`,
    :meth:`overlapping`, :meth:`start_after`, :meth:`active_after`, and
    :meth:`at_instant`) automatically use :meth:`SeekableIterable.iter_after`
    to fast-forward past historical events.
    """

    def __init__(
        self,
        iterable: Iterable[SpanOrderedItem[T]],
        tzinfo: datetime.tzinfo | None = None,
    ) -> None:
        self._iterable = iterable
        self._tzinfo = tzinfo

    def _iter_after(self, min_end: datetime.datetime) -> Iterable[SpanOrderedItem[T]]:
        """Return an iterable fast-forwarded toward `min_end` when supported.

        Does not strictly filter out items ending on or before `min_end`;
        callers must still check their own range predicates.
        """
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
        """Return an iterator for all events active during the timespan.

        The end date is exclusive.
        """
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
        """Yield span-ordered items active during `[start, end)`."""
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
        """Yield span-ordered items active after `instant`."""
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
        """Return an iterator containing events active during the timespan.

        The end date is exclusive.
        """
        for item in self._iter_overlapping(start, end):
            yield item.item

    def start_after(
        self,
        instant: datetime.datetime | datetime.date,
    ) -> Iterator[T]:
        """Return an iterator containing events starting after the specified time."""
        instant_value = normalize_datetime(instant, self._tzinfo)
        instant_utc = to_utc(instant_value)
        for item in self._iter_after(instant_value):
            if item.key.start_utc > instant_utc:
                yield item.item

    def active_after(
        self,
        instant: datetime.datetime | datetime.date,
    ) -> Iterator[T]:
        """Return an iterator containing events active after the specified time."""
        for item in self._iter_active_after(instant):
            yield item.item

    def materialize(
        self,
        start: datetime.date | datetime.datetime,
        stop: datetime.date | datetime.datetime | None = None,
        max_number_of_events: int | None = None,
    ) -> SortableItemTimeline[T]:
        """Return a new timeline with matching items expanded into memory.

        When `stop` is provided, includes items overlapping `[start, stop)`
        (matching :meth:`overlapping`); when `stop` is `None`, includes
        items active strictly after `start` (matching :meth:`active_after`).
        Either `stop` or `max_number_of_events` must be specified to bound
        the materialized timeline. The underlying stream must yield items in
        ascending `Timespan` order for accurate ordering and range queries.
        """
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
        """Return an iterator containing events active at the specified instant."""
        timespan = Timespan.of(instant, instant, self._tzinfo)
        for item in self._iter_after(timespan.start):
            if item.key.includes(timespan):
                yield item.item
            elif item.key.start_utc > timespan.start_utc:
                break

    def on_date(self, day: datetime.date) -> Iterator[T]:
        """Return an iterator containing all events active on the specified day."""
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
