"""Component specific iterable functions.

This module contains functions that are helpful for iterating over components
in a calendar. This includes expanding recurring components or other functions
for managing components from a list (e.g. grouping by uid).
"""

import datetime
from collections.abc import Callable, Iterable, Iterator
from typing import Generic, TypeVar

from ._iter_combinators import SpanOrderedItem
from ._iter_rrule import rule_is_expandable
from .iter import (
    MergedIterable,
    RecurIterable,
    SeekableIterable,
    SortableItemValue,
    SortedItemIterable,
    LazySortableItem,
    SortableItem,
)
from ._recur_range import (
    find_stray_rrule_override_ids,
    is_single_instance_override,
    is_this_and_future_override,
    plan_this_and_future_uid,
)
from .types.duration import add_duration
from .types.recur import RecurrenceId
from .types.period import Period
from .event import Event
from .todo import Todo
from .journal import Journal
from .timespan import Timespan
from .util import elapsed_duration, is_ambiguous_fold1, try_to_utc


ItemType = TypeVar("ItemType", bound="Event | Todo | Journal")
_DateOrDatetime = datetime.datetime | datetime.date


class FilteredRecurrenceIterable(SeekableIterable[_DateOrDatetime]):
    """An iterable that filters out dates from a recurrence expansion.

    This wraps a recurrence iterable and excludes dates that have been
    overridden by edited instances (identified by RECURRENCE-ID).
    """

    def __init__(
        self,
        recur: Iterable[_DateOrDatetime],
        exclude_ids: Iterable[RecurrenceId],
    ) -> None:
        """Initialize the filtered iterable."""
        self._recur = recur
        # A RECURRENCE-ID may be written as a date, a floating time, a time
        # with a TZID or a UTC time, independently of how DTSTART is written.
        # Timed values with a zone name an instant, so they are compared as
        # instants. A floating value is read in the zone of the series. A
        # floating series has no instant to compare against, so it is matched
        # by the wall time each value was written in, zoned values included,
        # as a TZID RECURRENCE-ID was already matched by its string.
        self._dates: set[datetime.date] = set()
        self._wall_times: set[datetime.datetime] = set()
        self._floating: set[datetime.datetime] = set()
        self._instants: set[datetime.datetime] = set()
        for recurrence_id in exclude_ids:
            try:
                value = RecurrenceId.to_value(recurrence_id)
            except ValueError:
                continue
            if not isinstance(value, datetime.datetime):
                self._dates.add(value)
                continue
            self._wall_times.add(value.replace(tzinfo=None))
            if value.tzinfo is None:
                self._floating.add(value)
            elif (utc := try_to_utc(value)) is not None:
                self._instants.add(utc)
        self._has_exclusions = bool(self._dates or self._wall_times)

    def __iter__(self) -> Iterator[_DateOrDatetime]:
        """Iterate over recurrence dates, excluding overridden ones."""
        return self._filter(self._recur)

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[_DateOrDatetime]:
        """Iterate over recurrence dates fast-forwarded toward `cutoff`, excluding overridden ones."""
        source = (
            self._recur.iter_after(cutoff)
            if isinstance(self._recur, SeekableIterable)
            else self._recur
        )
        return self._filter(source)

    def _is_excluded(self, dt: _DateOrDatetime) -> bool:
        """Return True if an edited instance replaces this recurrence date."""
        if not isinstance(dt, datetime.datetime):
            return dt in self._dates
        if dt.tzinfo is None:
            return dt in self._wall_times
        # RFC 5545 §3.3.5: a floating local time refers to the first
        # occurrence (fold=0) on an ambiguous DST fall-back wall time.
        if (
            self._floating
            and not is_ambiguous_fold1(dt)
            and dt.replace(tzinfo=None) in self._floating
        ):
            return True
        if self._instants and (utc := try_to_utc(dt)) is not None:
            return utc in self._instants
        return False

    def _filter(self, source: Iterable[_DateOrDatetime]) -> Iterator[_DateOrDatetime]:
        if not self._has_exclusions:
            yield from source
            return
        for dt in source:
            if not self._is_excluded(dt):
                yield dt


def _period_key(dt: _DateOrDatetime) -> _DateOrDatetime | None:
    """Return the lookup key for a Period RDATE start (UTC instant for aware datetimes)."""
    if isinstance(dt, datetime.datetime) and dt.tzinfo is not None:
        return try_to_utc(dt)
    return dt


class RecurAdapter(Generic[ItemType]):
    """An adapter that expands an Event instance for a recurrence rule.

    This adapter is given an event, then invoked with a specific date/time instance
    that the event occurs on due to a recurrence rule. The event is copied with
    necessary updated fields to act as a flattened instance of the event.
    """

    def __init__(
        self,
        item: ItemType,
        tzinfo: datetime.tzinfo | None = None,
        shift_dt: Callable[[_DateOrDatetime], _DateOrDatetime] | None = None,
    ) -> None:
        """Initialize the RecurAdapter."""
        self._item = item
        self._tzinfo = tzinfo
        self._shift_dt = shift_dt
        self._duration: datetime.timedelta
        if isinstance(item, Event | Todo) and item.duration is None:
            end = item.dtend if isinstance(item, Event) else item.due
            if item.dtstart is not None and end is not None:
                self._duration = elapsed_duration(item.dtstart, end, tzinfo)
            else:
                self._duration = item.computed_duration
        else:
            self._duration = item.computed_duration
        self._period_starts: dict[_DateOrDatetime, Period] = {}
        for p in self._item.rdate:
            if isinstance(p, Period):
                key = _period_key(p.start)
                if key is not None:
                    self._period_starts[key] = p

    @property
    def duration(self) -> datetime.timedelta:
        """Return the effective occurrence duration resolved for this adapter's timezone."""
        return self._duration

    def get(
        self, dtstart: datetime.datetime | datetime.date
    ) -> SortableItem[Timespan, ItemType]:
        """Return a lazy sortable item."""
        orig_dtstart = dtstart
        if self._shift_dt is not None:
            dtstart = self._shift_dt(dtstart)

        period: Period | None = None
        if self._period_starts:
            dt_key = _period_key(orig_dtstart)
            if dt_key is not None:
                period = self._period_starts.get(dt_key)

        is_floating_dt = (
            isinstance(dtstart, datetime.datetime) and dtstart.tzinfo is None
        )
        ts_end: _DateOrDatetime
        if period:
            if self._shift_dt is not None:
                period_dur = (
                    period.duration
                    if period.duration is not None
                    else elapsed_duration(
                        period.start,
                        period.end_value_in(self._tzinfo),
                        self._tzinfo,
                    )
                )
                ts_end = add_duration(dtstart, period_dur, self._tzinfo)
            else:
                ts_end = period.end_value_in(self._tzinfo)
        elif self._duration:
            ts_end = add_duration(dtstart, self._duration, self._tzinfo)
        else:
            ts_end = dtstart

        dtend: _DateOrDatetime = (
            ts_end.replace(tzinfo=None)
            if is_floating_dt and isinstance(ts_end, datetime.datetime)
            else ts_end
        )

        def build() -> ItemType:
            recurrence_id = RecurrenceId.from_value(orig_dtstart)
            updates: dict[str, object] = {
                "dtstart": dtstart,
                "recurrence_id": recurrence_id,
            }
            if isinstance(self._item, Event) and (self._item.dtend or period):
                updates["dtend"] = dtend
                if period:
                    updates["duration"] = None
            elif isinstance(self._item, Todo) and (self._item.due or period):
                updates["due"] = dtend
                if period:
                    updates["duration"] = None
            return self._item.model_copy(update=updates)

        ts = Timespan.of(dtstart, ts_end, self._tzinfo)
        return LazySortableItem(ts, build)


def items_by_uid(items: list[ItemType]) -> dict[str, list[ItemType]]:
    items_by_uid: dict[str, list[ItemType]] = {}
    for item in items:
        if item.uid is None:
            raise ValueError("Todo must have a UID")
        if (values := items_by_uid.get(item.uid)) is None:
            values = []
            items_by_uid[item.uid] = values
        values.append(item)
    return items_by_uid


def _has_unexpandable_master(uid_items: list[ItemType]) -> bool:
    """Return True if the series master has a rule that can't be expanded."""
    return any(
        item.recurrence_id is None
        and (rule := item.rrule) is not None
        and not rule_is_expandable(rule)
        for item in uid_items
    )


def merge_and_expand_items(
    items: list[ItemType], tzinfo: datetime.tzinfo
) -> Iterable[SpanOrderedItem[ItemType]]:
    """Merge and expand items that are recurring.

    This function handles the case where a recurring event has been modified
    by creating a separate event with a RECURRENCE-ID. The modified instance
    should replace the original instance from the recurrence expansion, not
    appear as a duplicate. When the separate event also specifies
    RANGE=THISANDFUTURE, it replaces and shifts that instance and all
    subsequent instances while leaving separate single-instance overrides
    untouched.
    """
    # Events without DTSTART (valid in RFC 5545 §3.6.1 when METHOD is set)
    # have no start time or timespan, so omit them before grouping while
    # keeping recurring events without DTSTART raising CalendarParseError.
    dated_items = [
        item
        for item in items
        if not (isinstance(item, Event) and item.dtstart is None and not item.recurring)
    ]
    # Group by UID to find edited instances that override recurrence dates
    grouped = items_by_uid(dated_items)

    iters: list[Iterable[SpanOrderedItem[ItemType]]] = []
    non_recurring: list[SpanOrderedItem[ItemType]] = []
    for uid_items in grouped.values():
        if _has_unexpandable_master(uid_items):
            # Overrides can't be matched to instances that are not expanded, so
            # they stay stored but leave the timeline.
            uid_items = [item for item in uid_items if item.recurrence_id is None]
        stray_rrule_ids = find_stray_rrule_override_ids(uid_items)
        # Collect recurrence_ids from edited single-instance overrides (including
        # overrides carrying a stray RRULE while the master still continues).
        # Kept as a list (not a set) because RecurrenceId inherits str hashing,
        # so overrides sharing a wall time in different TZIDs would collide.
        exclude_ids = [
            item.recurrence_id
            for item in uid_items
            if item.recurrence_id is not None
            and (is_single_instance_override(item) or id(item) in stray_rrule_ids)
        ]

        # Imported calendars may carry RECURRENCE-ID;RANGE=THISANDFUTURE overrides
        # (RFC 5545 Section 3.8.4.4) that replace and shift all subsequent instances
        # of a recurring series. Split the series into one bounded, shifted stream
        # per slice so each stream stays chronologically sorted for MergedIterable,
        # while still excluding separate single-instance overrides.
        if any(is_this_and_future_override(item) for item in uid_items):
            slices, standalone_items = plan_this_and_future_uid(
                uid_items, stray_rrule_ids
            )
            for recur_slice in slices:
                adapter = RecurAdapter(
                    recur_slice.item,
                    tzinfo=tzinfo,
                    shift_dt=recur_slice.shift_dt,
                )
                iters.append(
                    RecurIterable(
                        adapter.get,
                        FilteredRecurrenceIterable(recur_slice.dates, exclude_ids),
                        adapter.duration,
                    )
                )
            non_recurring.extend(
                SortableItemValue(item.timespan_of(tzinfo), item)
                for item in standalone_items
            )
            continue

        for item in uid_items:
            if id(item) in stray_rrule_ids or not (recur := item.as_rrule()):
                # Non-recurring item (includes edited instances and stray-RRULE overrides)
                non_recurring.append(
                    SortableItemValue(
                        item.timespan_of(tzinfo),
                        item,
                    )
                )
            else:
                # Recurring item - filter out overridden instances if any
                dates = (
                    FilteredRecurrenceIterable(recur, exclude_ids)
                    if exclude_ids
                    else recur
                )
                adapter = RecurAdapter(item, tzinfo=tzinfo)
                iters.append(
                    RecurIterable(
                        adapter.get,
                        dates,
                        adapter.duration,
                    )
                )

    if non_recurring:
        non_recurring_iter = SortedItemIterable(lambda: non_recurring, tzinfo)
        if not iters:
            return non_recurring_iter
        iters.append(non_recurring_iter)

    return MergedIterable(iters)
