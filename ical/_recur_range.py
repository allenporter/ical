"""Read-time timeline slicing and shifting for `RECURRENCE-ID;RANGE=THISANDFUTURE`.

RFC 5545 Section 3.8.4.4 allows a sibling component sharing a `UID` to carry
`RECURRENCE-ID;RANGE=THISANDFUTURE` to override that occurrence and every
subsequent occurrence of the recurring series:

1. Occurrences strictly before the boundary continue to expand from the master.
2. Each non-recurring `THISANDFUTURE` override becomes its own sorted stream
   covering `[lower, upper)`: it applies the override's properties, duration,
   and date/wall-clock start shift while keeping each occurrence's original
   unshifted `RECURRENCE-ID`.
3. Separate single-instance overrides (`Range.NONE`) are unaffected.
4. A legacy recurring `THISANDFUTURE` component (carrying its own `RRULE`
   or `RDATE`) truncates the prior master before its boundary and expands its
   own recurrence rule.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import datetime
from typing import Generic, TypeVar

from .event import Event
from .iter import SeekableIterable
from .journal import Journal
from .todo import Todo
from .types.recur import Range, RecurrenceId
from .util import is_aware, shift_wall_clock, try_to_utc

ItemType = TypeVar("ItemType", bound="Event | Todo | Journal")
_DateOrDatetime = datetime.datetime | datetime.date
ShiftFn = Callable[[_DateOrDatetime], _DateOrDatetime]


def _resolve_bound(
    value: _DateOrDatetime,
    series_dtstart: _DateOrDatetime,
) -> _DateOrDatetime | None:
    """Resolve a `RECURRENCE-ID` value into `series_dtstart`'s coordinate space.

    Returns a `date` for all-day series, a naive `datetime` for floating
    series, a UTC `datetime` for zoned series, or `None` on type mismatch.
    """
    if not isinstance(series_dtstart, datetime.datetime):
        return None if isinstance(value, datetime.datetime) else value
    if not isinstance(value, datetime.datetime):
        return None
    if series_dtstart.tzinfo is None:
        return value.replace(tzinfo=None)
    if value.tzinfo is None:
        value = value.replace(tzinfo=series_dtstart.tzinfo)
    return try_to_utc(value)


def _is_at_or_after(dt: _DateOrDatetime, bound: _DateOrDatetime) -> bool:
    """Return True if `dt >= bound` where `bound` was resolved for `dt`'s series."""
    if not isinstance(dt, datetime.datetime):
        return not isinstance(bound, datetime.datetime) and dt >= bound
    if not isinstance(bound, datetime.datetime):
        return False
    if dt.tzinfo is None or bound.tzinfo is None:
        return dt.replace(tzinfo=None) >= bound.replace(tzinfo=None)
    dt_utc = try_to_utc(dt)
    return dt_utc is not None and dt_utc >= bound


class _SlicedRecurrenceIterable(SeekableIterable[_DateOrDatetime]):
    """Wrap a recurrence iterable to yield only dates in `[lower, upper)`."""

    def __init__(
        self,
        recur: Iterable[_DateOrDatetime],
        lower: _DateOrDatetime | None = None,
        upper: _DateOrDatetime | None = None,
        shift_delta: datetime.timedelta | None = None,
    ) -> None:
        """Initialize the sliced recurrence iterable."""
        self._recur = recur
        self._lower = lower
        self._upper = upper
        self._shift_delta = shift_delta

    def __iter__(self) -> Iterator[_DateOrDatetime]:
        """Iterate over dates in `[lower, upper)`."""
        return self._slice(self._recur)

    def _clamp_to_lower(self, cutoff: datetime.datetime) -> datetime.datetime:
        """Avoid seeking earlier than `self._lower` when the slice starts later."""
        if self._lower is None:
            return cutoff
        if isinstance(self._lower, datetime.datetime):
            return cutoff if _is_at_or_after(cutoff, self._lower) else self._lower
        if cutoff.date() < self._lower:
            return datetime.datetime.combine(
                self._lower, datetime.time(), tzinfo=cutoff.tzinfo
            )
        return cutoff

    def iter_after(self, cutoff: datetime.datetime) -> Iterator[_DateOrDatetime]:
        """Fast-forward toward `cutoff`, looking back if occurrences shift later."""
        if not isinstance(self._recur, SeekableIterable):
            return self._slice(self._recur)
        if not self._shift_delta or self._shift_delta <= datetime.timedelta(0):
            return self._slice(self._recur.iter_after(self._clamp_to_lower(cutoff)))
        base = try_to_utc(cutoff) if cutoff.tzinfo is not None else cutoff
        if base is None:
            return self._slice(self._recur)
        try:
            # Look back by shift_delta + 2h DST margin so shifted
            # occurrences landing after cutoff are not skipped.
            eff = base - self._shift_delta - datetime.timedelta(hours=2)
        except OverflowError:
            return self._slice(self._recur)
        return self._slice(self._recur.iter_after(self._clamp_to_lower(eff)))

    def _slice(self, source: Iterable[_DateOrDatetime]) -> Iterator[_DateOrDatetime]:
        for dt in source:
            if self._upper is not None and _is_at_or_after(dt, self._upper):
                break
            if self._lower is not None and not _is_at_or_after(dt, self._lower):
                continue
            yield dt


def _make_shifter(
    bound: _DateOrDatetime,
    override_dtstart: _DateOrDatetime | None,
    master_dtstart: _DateOrDatetime,
) -> tuple[ShiftFn | None, datetime.timedelta | None]:
    """Return `(shift_fn, delta)` for a `RANGE=THISANDFUTURE` override.

    Per RFC 5545 Section 3.8.4.4, when a `RANGE=THISANDFUTURE` override moves
    its target instance's `DTSTART`, every subsequent instance in that slice
    must shift by the same date or wall-clock delta while keeping its original
    unshifted `RECURRENCE-ID`.
    """
    if override_dtstart is None:
        return None, None
    if not isinstance(bound, datetime.datetime) or not isinstance(
        override_dtstart, datetime.datetime
    ):
        if isinstance(bound, datetime.datetime) or isinstance(
            override_dtstart, datetime.datetime
        ):
            return None, None
        delta = override_dtstart - bound
        if not delta:
            return None, None
        return (lambda dt: shift_wall_clock(dt, delta, None, None)), delta

    ov_tz = override_dtstart.tzinfo if is_aware(override_dtstart) else None
    if ov_tz is not None:
        ref_tz: datetime.tzinfo | None = ov_tz
    elif isinstance(master_dtstart, datetime.datetime) and is_aware(master_dtstart):
        ref_tz = master_dtstart.tzinfo
    else:
        ref_tz = None

    if bound.tzinfo is not None and ref_tz is not None:
        rid_wall = bound.astimezone(ref_tz).replace(tzinfo=None)
    else:
        rid_wall = bound.replace(tzinfo=None)
    delta = override_dtstart.replace(tzinfo=None) - rid_wall

    if ov_tz is None:
        return (lambda dt: shift_wall_clock(dt, delta, ref_tz, None)), delta

    bound_utc = bound if bound.tzinfo is not None else None
    bound_fold = override_dtstart.fold

    def shift_zoned(dt: _DateOrDatetime) -> _DateOrDatetime:
        fold: int | None = None
        if (
            isinstance(dt, datetime.datetime)
            and bound_utc is not None
            and dt.tzinfo is not None
            and try_to_utc(dt) == bound_utc
        ):
            fold = bound_fold
        return shift_wall_clock(dt, delta, ov_tz, ov_tz, fold=fold)

    return shift_zoned, delta


def is_this_and_future_override(item: Event | Todo | Journal) -> bool:
    """Return True if `item` carries `RECURRENCE-ID;RANGE=THISANDFUTURE`."""
    return (
        item.recurrence_id is not None
        and item.recurrence_id.range == Range.THIS_AND_FUTURE
    )


def is_non_recurring_override(item: Event | Todo | Journal) -> bool:
    """Return True if `item` is a non-recurring `RECURRENCE-ID` override."""
    return item.recurrence_id is not None and not item.recurring


def is_single_instance_override(item: Event | Todo | Journal) -> bool:
    """Return True if `item` is a non-recurring single-instance override."""
    return (
        item.recurrence_id is not None
        and item.recurrence_id.range != Range.THIS_AND_FUTURE
        and not item.recurring
    )


def _parse_rid(item: Event | Todo | Journal) -> _DateOrDatetime | None:
    """Parse an item's `RECURRENCE-ID` into a date or datetime, or None."""
    if not item.recurrence_id:
        return None
    try:
        return RecurrenceId.to_value(item.recurrence_id)
    except ValueError:
        return None


def _has_occurrence_at_or_after(
    recur: Iterable[_DateOrDatetime],
    bound: _DateOrDatetime,
) -> bool:
    """Return True if `recur` yields any occurrence at or after `bound`."""
    source: Iterable[_DateOrDatetime] = recur
    if isinstance(recur, SeekableIterable):
        cutoff = (
            bound
            if isinstance(bound, datetime.datetime)
            else datetime.datetime.combine(bound, datetime.time())
        )
        source = recur.iter_after(cutoff)
    return any(_is_at_or_after(dt, bound) for dt in source)


def find_stray_rrule_override_ids(uid_items: list[ItemType]) -> set[int]:
    """Identify single-instance overrides carrying a stray `RRULE`.

    Some external calendar producers (e.g. iCloud/Apple Calendar) copy the parent
    series' `RRULE` onto a single-instance `RECURRENCE-ID` override (without
    `RANGE=THISANDFUTURE`). Meanwhile, legacy pre-NEW_UID split calendars use the
    same shape after truncating the master strictly before `RECURRENCE-ID`.

    When a master component (no `RECURRENCE-ID`) in `uid_items` still generates
    occurrences at or after the override's `RECURRENCE-ID`, treat the component as
    a single-instance override rather than an independent recurring segment.
    """
    # Keep undated Events carrying RRULE out of stray_rrule_ids so they reach
    # as_rrule() (CalendarParseError) instead of crashing in Event.timespan_of().
    ambiguous = [
        item
        for item in uid_items
        if item.recurrence_id is not None
        and not is_this_and_future_override(item)
        and item.rrule
        and not (isinstance(item, Event) and item.dtstart is None)
    ]
    if not ambiguous:
        return set()

    masters: list[tuple[_DateOrDatetime, Iterable[_DateOrDatetime]]] = [
        (item.dtstart, recur)
        for item in uid_items
        if not item.recurrence_id
        and item.dtstart is not None
        and (recur := item.as_rrule()) is not None
    ]

    return {
        id(item)
        for item in ambiguous
        if (rid_val := _parse_rid(item)) is not None
        and any(
            (bound := _resolve_bound(rid_val, master_dtstart)) is not None
            and _has_occurrence_at_or_after(master_recur, bound)
            for master_dtstart, master_recur in masters
        )
    }


@dataclass(frozen=True)
class RecurringSlice(Generic[ItemType]):
    """A single sorted recurrence stream ready for `RecurAdapter` / `RecurIterable`."""

    item: ItemType
    dates: Iterable[_DateOrDatetime]
    shift_dt: ShiftFn | None = None


def _applicable_this_and_future(
    future_items: list[tuple[ItemType, _DateOrDatetime, bool]],
    series: ItemType,
    series_dtstart: _DateOrDatetime,
) -> tuple[list[tuple[_DateOrDatetime, ItemType, bool]], set[int]]:
    """Return sorted, deduplicated `THISANDFUTURE` entries applicable to `series`.

    Entries are resolved into `series_dtstart`'s coordinate space, filtered to
    bounds strictly after `series`'s own `RECURRENCE-ID` (if any), and
    deduplicated per bound keeping the highest `SEQUENCE` (tie-broken by
    input order). Also returns the `id()` set of superseded non-recurring
    overrides so callers can mark them consumed.
    """
    series_rid = _parse_rid(series)
    series_bound = (
        _resolve_bound(series_rid, series_dtstart) if series_rid is not None else None
    )

    applicable: list[tuple[_DateOrDatetime, ItemType, bool]] = []
    for ov_item, rid_val, ov_is_recurring in future_items:
        if ov_item is series:
            continue
        bound = _resolve_bound(rid_val, series_dtstart)
        if bound is None:
            continue
        if series_bound is not None and bound <= series_bound:
            continue
        applicable.append((bound, ov_item, ov_is_recurring))

    if not applicable:
        return [], set()

    applicable.sort(key=lambda entry: (entry[0], entry[1].sequence or 0))
    # Keep only the highest-SEQUENCE override at each bound; record any
    # superseded non-recurring override so it does not leak as standalone.
    superseded_ids: set[int] = set()
    by_bound: dict[_DateOrDatetime, tuple[_DateOrDatetime, ItemType, bool]] = {}
    for entry in applicable:
        if (prev := by_bound.get(entry[0])) is not None and not prev[2]:
            superseded_ids.add(id(prev[1]))
        by_bound[entry[0]] = entry
    return list(by_bound.values()), superseded_ids


def plan_this_and_future_uid(
    uid_items: list[ItemType],
    stray_rrule_ids: set[int],
) -> tuple[list[RecurringSlice[ItemType]], list[ItemType]]:
    """Plan recurring slices and standalone items for a UID with `RANGE=THISANDFUTURE`."""
    recurring_streams: list[tuple[ItemType, Iterable[_DateOrDatetime]]] = []
    non_recurring_items: list[ItemType] = []
    future_items: list[tuple[ItemType, _DateOrDatetime, bool]] = []

    for item in uid_items:
        recur = None if id(item) in stray_rrule_ids else item.as_rrule()
        if recur is not None:
            recurring_streams.append((item, recur))
        else:
            non_recurring_items.append(item)

        if is_this_and_future_override(item):
            rid_val = _parse_rid(item)
            if rid_val is not None:
                future_items.append((item, rid_val, recur is not None))

    consumed_ids: set[int] = set()
    slices: list[RecurringSlice[ItemType]] = []

    for series, recur in recurring_streams:
        if series.dtstart is None:
            slices.append(RecurringSlice(item=series, dates=recur))
            continue

        applicable, superseded_ids = _applicable_this_and_future(
            future_items, series, series.dtstart
        )
        consumed_ids.update(superseded_ids)
        if not applicable:
            slices.append(RecurringSlice(item=series, dates=recur))
            continue

        # Master segment: everything strictly before the first THISANDFUTURE bound.
        slices.append(
            RecurringSlice(
                item=series,
                dates=_SlicedRecurrenceIterable(recur, upper=applicable[0][0]),
            )
        )

        # Emit one shifted slice per non-recurring THISANDFUTURE override; stop at
        # the first recurring THISANDFUTURE segment since it supersedes this rule.
        for pos, (bound, ov_item, ov_is_recurring) in enumerate(applicable):
            if ov_is_recurring:
                break
            consumed_ids.add(id(ov_item))
            next_upper = applicable[pos + 1][0] if pos + 1 < len(applicable) else None
            shift_fn, shift_delta = _make_shifter(
                bound, ov_item.dtstart, series.dtstart
            )
            slices.append(
                RecurringSlice(
                    item=ov_item,
                    dates=_SlicedRecurrenceIterable(
                        recur, lower=bound, upper=next_upper, shift_delta=shift_delta
                    ),
                    shift_dt=shift_fn,
                )
            )

    standalone_items = [
        item for item in non_recurring_items if id(item) not in consumed_ids
    ]
    return slices, standalone_items


def active_this_and_future_override(
    items: Iterable[ItemType],
    master: ItemType,
    target_slot: _DateOrDatetime,
) -> tuple[ItemType, ShiftFn | None] | None:
    """Return `(override, shift_fn)` for the active non-recurring THISANDFUTURE override.

    Finds the highest-bound (tie-broken by `SEQUENCE`) non-recurring
    `RANGE=THISANDFUTURE` override sharing `master.uid` whose bound is at or
    before `target_slot`, stopping if a recurring `RANGE=THISANDFUTURE`
    segment supersedes `master` at or before `target_slot`.
    """
    if (
        master.uid is None
        or master.dtstart is None
        or (target_bound := _resolve_bound(target_slot, master.dtstart)) is None
    ):
        return None

    future_items: list[tuple[ItemType, _DateOrDatetime, bool]] = []
    for other in items:
        if other.uid != master.uid or not is_this_and_future_override(other):
            continue
        if (rid_val := _parse_rid(other)) is not None:
            future_items.append((other, rid_val, other.recurring))

    applicable, _ = _applicable_this_and_future(future_items, master, master.dtstart)
    best_bound: _DateOrDatetime | None = None
    best_item: ItemType | None = None
    for bound, ov_item, ov_is_recurring in applicable:
        if target_bound < bound:
            break
        if ov_is_recurring:
            # A recurring THISANDFUTURE segment at or before target_bound
            # supersedes master and any earlier non-recurring override.
            return None
        best_bound = bound
        best_item = ov_item

    if best_item is None or best_bound is None:
        return None
    shift_fn, _ = _make_shifter(best_bound, best_item.dtstart, master.dtstart)
    return best_item, shift_fn
