"""A Timeline is a set of events on a calendar.

A timeline can be used to iterate over all events, including expanded
recurring events. A timeline also supports methods to scan ranges of events
like returning all events happening today or after a specific date.
"""

from __future__ import annotations

import datetime

from .event import Event
from .timespan import Timespan
from .iter import (
    SortableItemTimeline,
    SortableItemValue,
    SortedItemIterable,
)
from .util import local_timezone, normalize_datetime, to_utc
from .recur_adapter import merge_and_expand_items, ItemType

__all__ = ["Timeline", "generic_timeline"]

Timeline = SortableItemTimeline[Event]
"""A timeline of :class:`ical.event.Event` objects.

Supports iteration and range queries such as
:meth:`~ical.iter.SortableItemTimeline.on_date`,
:meth:`~ical.iter.SortableItemTimeline.overlapping`, and
:meth:`~ical.iter.SortableItemTimeline.at_instant`.
"""


def calendar_timeline(events: list[Event], tzinfo: datetime.tzinfo) -> Timeline:
    """Create a timeline for events on a calendar, including recurrence."""
    return generic_timeline(events, tzinfo)


def generic_timeline(
    items: list[ItemType], tzinfo: datetime.tzinfo
) -> SortableItemTimeline[ItemType]:
    """Return a timeline view of the given items.

    Works with any :data:`ical.recur_adapter.ItemType` (events, todos, etc.).
    All items are returned as if viewed from the specified timezone — for
    example, this affects the order that all-day items are returned.
    """
    return SortableItemTimeline(
        merge_and_expand_items(
            items,
            tzinfo,
        ),
        tzinfo,
    )


def materialize_timeline(
    timeline: SortableItemTimeline[ItemType],
    start: datetime.date | datetime.datetime,
    stop: datetime.date | datetime.datetime | None = None,
    max_number_of_events: int | None = None,
) -> SortableItemTimeline[ItemType]:
    """Materialize a timeline of events between start and optionally stop.

    This functions returns a new Timeline that contains all events
    between start and stop (if specified), but with all recurrence rules
    expanded and instances materialized. This is useful for performance when
    iterating over the same timeline multiple times or for caching
    the results of expensive recurrence calculations.

    Either stop or max_number_of_events must be specified to provide an
    upper bound on the materialized timeline.
    """
    tzinfo = timeline._tzinfo
    start_dt = normalize_datetime(start, tzinfo)
    if stop:
        timespan = Timespan(start_dt, normalize_datetime(stop, tzinfo))
        if timespan.start_utc >= timespan.end_utc:
            return SortableItemTimeline[ItemType]([], tzinfo)
        start_utc = timespan.start_utc
    elif max_number_of_events is not None:
        timespan = None
        start_utc = to_utc(start_dt)
    else:
        raise ValueError("Either stop or max_number_of_events must be specified")

    items: list[SortableItemValue[Timespan, ItemType]] = []
    for item in timeline._iter_after(start_dt):
        if max_number_of_events is not None and len(items) >= max_number_of_events:
            break
        if timespan:
            if item.key.intersects(timespan):
                items.append(SortableItemValue(item.key, item.item))
            elif item.key.start_utc >= timespan.end_utc:
                break
        else:
            # No stop specified, so include all events active after start.
            if item.key.start_utc > start_utc or item.key.end_utc > start_utc:
                items.append(SortableItemValue(item.key, item.item))

    return SortableItemTimeline[ItemType](
        SortedItemIterable(lambda: items, tzinfo or local_timezone()),
        tzinfo,
    )
