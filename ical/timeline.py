"""A Timeline is a set of events on a calendar.

A timeline can be used to iterate over all events, including expanded
recurring events. A timeline also supports methods to scan ranges of events
like returning all events happening today or after a specific date.
"""

from __future__ import annotations

import datetime

from .event import Event
from .iter import SortableItemTimeline
from .recur_adapter import merge_and_expand_items, ItemType
from .rrule.types import max_recurrence_steps

__all__ = [
    "Timeline",
    "calendar_timeline",
    "generic_timeline",
    "materialize_timeline",
    "max_recurrence_steps",
]

Timeline = SortableItemTimeline[Event]
"""A timeline of :class:`ical.event.Event` objects.

Supports iteration and range queries such as
:meth:`~ical.iter.SortableItemTimeline.on_date`,
:meth:`~ical.iter.SortableItemTimeline.overlapping`, and
:meth:`~ical.iter.SortableItemTimeline.at_instant`.
"""


def calendar_timeline(events: list[Event], tzinfo: datetime.tzinfo) -> Timeline:
    """Create a timeline for events on a calendar, including recurrence.

    Non-recurring events without `dtstart` are omitted from the timeline;
    recurring events without `dtstart` raise `CalendarParseError`.
    """
    return generic_timeline(events, tzinfo)


def generic_timeline(
    items: list[ItemType], tzinfo: datetime.tzinfo
) -> SortableItemTimeline[ItemType]:
    """Return a timeline view of the given items.

    Works with any :data:`ical.recur_adapter.ItemType` (events, todos, etc.).
    All items are returned as if viewed from the specified timezone — for
    example, this affects the order that all-day items are returned.
    Non-recurring events without `dtstart` are omitted, while recurring events
    without `dtstart` raise `CalendarParseError`; todos and journals keep their
    default placement.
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
    return timeline.materialize(start, stop, max_number_of_events)
