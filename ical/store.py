"""Library for managing the lifecycle of components in a calendar.

A store is like a manager for events within a Calendar, updating the necessary
properties such as modification times, sequence numbers, and ids. This higher
level API is a more convenient API than working with the lower level objects
directly.

Recurring edits follow the common RFC 5545 / RFC 8984 write model. Editing a
whole series (no recurrence_id) updates the master in place. Editing a single
instance (Range.NONE) forks a RECURRENCE-ID override on the same UID, while
deleting a single instance adds an EXDATE to the master. THIS_AND_FUTURE edits
truncate the original master with UNTIL and fork a new-UID copy of the master
linked with RELATED-TO (NEXT/FIRST), rather than emitting
RECURRENCE-ID;RANGE=THISANDFUTURE.

Most of the recurrence complexity here comes from supporting full RFC 5545
recurrence sets (RRULE combined with RDATE, RDATE before DTSTART, and PERIOD
values), handling externally imported idioms like RANGE=THISANDFUTURE or
dual-EXDATE overrides, and keeping DATE/floating/zoned conversions and DST
transitions atomic.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import datetime
from enum import Enum, auto
import logging
from typing import Any, Generic, TypeVar

from ._recur_range import (
    ShiftFn,
    active_this_and_future_override,
    is_non_recurring_override,
    is_single_instance_override,
    is_this_and_future_override,
)
from ._store_recur import (
    align_recurrence_id_value,
    aligned_recurrence_id,
    collect_missing_timezones,
    find_unused_timezones,
    is_first_instance,
    is_override_valid_for_master,
    item_tzids,
    link_split_segments,
    match_items,
    parse_rid_with_default_tz,
    prune_invalid_exdates,
    rdate_start,
    realign_schedule_for_dtstart,
    reanchor_first_instance_dtstart,
    reanchor_first_instance_end,
    recurrence_id_matches,
    remaining_rrule_count,
    shift_end_or_due,
    truncate_item_before,
    tzinfo_of,
)
from .calendar import Calendar
from .event import Event
from .exceptions import EventStoreError, JournalStoreError, StoreError, TodoStoreError
from .recurrence import as_rrule, rule_is_expandable
from .journal import Journal
from .list import todo_list_view
from .timezone import Timezone
from .todo import Todo, TodoStatus
from .types import Range, Recur, RecurrenceId, RelationshipType
from .util import comparable_in_series
from .util import dtstamp_factory, local_timezone, resolve_dst_gap

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "EventStore",
    "EventStoreError",
    "JournalStore",
    "JournalStoreError",
    "TodoStore",
    "TodoStoreError",
    "StoreError",
]

_T = TypeVar("_T", bound="Event | Todo | Journal")


@dataclass(frozen=True)
class _SplitFuturePlan(Generic[_T]):
    """Computed future-segment plan for a recurring THIS_AND_FUTURE split."""

    base_item: _T
    future_update: dict[str, Any]
    split_uid: str
    split_dt: datetime.date | datetime.datetime
    split_norm: datetime.datetime


@dataclass(frozen=True)
class _SingleInstanceTarget(Generic[_T]):
    """Resolved target context for a `Range.NONE` single-instance edit.

    Packages the base item and any active `RANGE=THISANDFUTURE` override covering
    the requested occurrence so update construction and boundary advancement
    share one validated view.
    """

    base_item: _T
    """Component whose properties the edit inherits from (`store_item` or an active `RANGE=THISANDFUTURE` override)."""

    slot: datetime.datetime | datetime.date | None
    """Occurrence start aligned to the master's `dtstart` when forking from a recurring master, or `None` when updating a standalone override."""

    taf_at_boundary: _T | None
    """Active `RANGE=THISANDFUTURE` override sitting directly on `slot` that must be advanced (or replaced) to keep `(UID, RECURRENCE-ID)` unique."""

    taf_shift_fn: ShiftFn | None
    """Start-time shift from the active `RANGE=THISANDFUTURE` override, or `None` when no shift applies."""


@dataclass(frozen=True)
class _StoreMutation(Generic[_T]):
    """Validated mutation plan against a store's item list and calendar timezones.

    Edit planners compute and validate all updated or newly forked components up
    front and return a `_StoreMutation` instead of mutating `self._items` or
    `self._calendar` directly. `GenericStore._commit_mutation` then applies the
    plan in one place, keeping failed edits atomic and centralizing `VTIMEZONE`
    pruning.
    """

    replacements: dict[int, _T] = field(default_factory=dict)
    """Pre-mutation `self._items` indices mapped to validated replacement items."""

    remove_indices: set[int] = field(default_factory=set)
    """Pre-mutation `self._items` indices to drop (disjoint from `replacements`; e.g., invalidated or split future overrides)."""

    added: tuple[_T, str] | None = None
    """Optional `(new_item, after_uid)` to insert after replacements and removals."""

    new_timezones: list[Timezone] = field(default_factory=list)
    """`VTIMEZONE` blocks required by the replacement and added items."""


class _DeleteAction(Enum):
    """Non-update actions when planning a store deletion."""

    SKIP = auto()
    REMOVE = auto()


def _split_norm(
    dtstart: datetime.date | datetime.datetime, recurrence_id: str
) -> datetime.datetime:
    """Return the comparable split instant for a recurrence_id in dtstart's series."""
    split_dt = parse_rid_with_default_tz(recurrence_id, dtstart)
    return comparable_in_series(split_dt, tzinfo_of(dtstart))


# Identity, recurrence, revision, and timing fields that are computed by the
# split plan rather than inherited from a pre-existing THISANDFUTURE override.
_TAF_INHERIT_EXCLUDED_FIELDS = frozenset(
    {
        "uid",
        "recurrence_id",
        "rrule",
        "rdate",
        "exdate",
        "related_to",
        "dtstamp",
        "created",
        "last_modified",
        "sequence",
        "dtstart",
        "dtend",
        "due",
        "duration",
    }
)

# Identity and revision metadata managed by the store rather than copied from
# caller patch items during edit().
_BASE_UPDATE_EXCLUDED_FIELDS = frozenset(
    {"dtstamp", "uid", "sequence", "created", "last_modified"}
)


def _inherit_this_and_future_override(
    items: list[_T],
    store_item: _T,
    orig_slot: datetime.date | datetime.datetime,
) -> tuple[_T, _T, datetime.date | datetime.datetime]:
    """Return (base_item, duration_source, effective_slot) with any active THISANDFUTURE override."""
    taf = active_this_and_future_override(items, store_item, orig_slot)
    if taf is None:
        return store_item, store_item, orig_slot
    taf_override, shift_fn = taf
    # Copy live field values rather than via model_dump() so nested Pydantic
    # models stay typed instances on the intermediate base_item.
    inherited_props = {
        field: getattr(taf_override, field)
        for field in type(taf_override).model_fields
        if field not in _TAF_INHERIT_EXCLUDED_FIELDS
    }
    base_item = store_item.model_copy(update=inherited_props)
    effective_slot = shift_fn(orig_slot) if shift_fn is not None else orig_slot
    return base_item, taf_override, effective_slot


def _base_update(
    store_item: Event | Todo | Journal,
    item: Event | Todo | Journal,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build (partial_update, update) with common revision metadata and field fixes."""
    # Extract live field values via model_fields_set rather than model_dump()
    # so nested Pydantic models (Recur, RelatedTo, Period, etc.) stay typed.
    partial_update = {
        field: getattr(item, field)
        for field in item.model_fields_set
        if field not in _BASE_UPDATE_EXCLUDED_FIELDS
    }
    _LOGGER.debug("Preparing update update=%s", item)
    update: dict[str, Any] = {
        "created": store_item.created or store_item.dtstamp,
        "sequence": (store_item.sequence + 1) if store_item.sequence else 1,
        "last_modified": item.dtstamp,
        **partial_update,
        "dtstamp": item.dtstamp,
    }
    if (
        isinstance(item, Todo)
        and isinstance(store_item, Todo)
        and item.status
        and not item.completed
    ):
        if (
            store_item.status != TodoStatus.COMPLETED
            and item.status == TodoStatus.COMPLETED
        ):
            update["completed"] = item.dtstamp
        if store_item.completed and item.status != TodoStatus.COMPLETED:
            update["completed"] = None
    # RFC 5545 §3.6.1 / §3.6.2: DTEND/DUE and DURATION are mutually exclusive.
    # Switching from one to the other via a partial edit clears the old field.
    if not isinstance(store_item, Journal):
        end_field = "due" if isinstance(store_item, Todo) else "dtend"
        if (
            partial_update.get("duration") is not None
            and end_field not in partial_update
        ):
            update[end_field] = None
        elif (
            partial_update.get(end_field) is not None
            and "duration" not in partial_update
        ):
            update["duration"] = None
    return partial_update, update


def _build_single_instance_update(
    store_item: _T,
    item: _T,
    recurrence_id: str,
    target: _SingleInstanceTarget[_T],
) -> dict[str, Any]:
    """Build the update dictionary for a Range.NONE single-instance edit."""
    base_item = target.base_item
    partial_update, update = _base_update(base_item, item)
    if base_item is not store_item:
        # Keep master's created fallback when the override omits CREATED, and
        # never let SEQUENCE regress below either the master or the override.
        update["created"] = (
            base_item.created or store_item.created or store_item.dtstamp
        )
        update["sequence"] = max(store_item.sequence or 0, base_item.sequence or 0) + 1
    if target.slot is not None or store_item.recurrence_id is not None:
        # Single-instance overrides never carry recurrence properties.
        update["rrule"] = None
        update["rdate"] = []
        update["exdate"] = []
    if target.slot is not None:
        effective_slot = (
            target.taf_shift_fn(target.slot)
            if target.taf_shift_fn is not None
            else target.slot
        )
        update["uid"] = store_item.uid
        update["recurrence_id"] = aligned_recurrence_id(
            recurrence_id, store_item.dtstart
        )
        dtstart = partial_update.get("dtstart") or effective_slot
        update["dtstart"] = dtstart
        update.update(shift_end_or_due(base_item, dtstart, partial_update))
    elif partial_update.get("dtstart") is not None:
        update.update(
            shift_end_or_due(store_item, partial_update["dtstart"], partial_update)
        )
    return update


class GenericStore(Generic[_T]):
    """A store manages the lifecycle of items on a Calendar."""

    def __init__(
        self,
        calendar: Calendar,
        items: list[_T],
        exc: type[StoreError],
        dtstamp_fn: Callable[[], datetime.datetime] | None = None,
        tzinfo: datetime.tzinfo | None = None,
        *,
        synthesize_dtstart: bool,
    ):
        """Initialize the GenericStore."""
        self._calendar = calendar
        self._items = items
        self._exc = exc
        self._dtstamp_fn = dtstamp_fn
        self._tzinfo = tzinfo or local_timezone()
        self._synthesize_dtstart = synthesize_dtstart

    def _revision_update(self, store_item: _T) -> dict[str, Any]:
        """Return field updates advancing dtstamp, last_modified, and sequence."""
        now = self._dtstamp_fn() if self._dtstamp_fn is not None else dtstamp_factory()
        return {
            "dtstamp": now,
            "last_modified": now,
            "sequence": (store_item.sequence + 1) if store_item.sequence else 1,
        }

    def _add_timezones(self, *tz_lists: Iterable[Timezone]) -> None:
        """Append new VTIMEZONEs to `self._calendar.timezones` without duplicates."""
        timezones = self._calendar.timezones
        seen_ids = {tz.tz_id for tz in timezones}
        for tz_list in tz_lists:
            for tz in tz_list:
                if tz.tz_id not in seen_ids:
                    timezones.append(tz)
                    seen_ids.add(tz.tz_id)

    def _prune_timezones(self, dropped_tzids: set[str]) -> None:
        """Remove VTIMEZONEs in `dropped_tzids` no longer referenced on the calendar."""
        if unused := find_unused_timezones(self._calendar, dropped_tzids):
            # Mutate in place so callers holding a reference to calendar.timezones stay synced.
            self._calendar.timezones[:] = [
                tz for tz in self._calendar.timezones if tz.tz_id not in unused
            ]

    def _validate_and_finalize(
        self, source: _T, update: dict[str, Any]
    ) -> tuple[_T, list[Timezone]]:
        """Validate updated copy, prune invalid EXDATEs, and collect VTIMEZONEs."""
        new_item = source.copy_and_validate(update=update)
        final_item = new_item
        if new_item.exdate:
            pruned = (
                prune_invalid_exdates(
                    new_item.exdate, new_item.rrule, new_item.rdate, new_item.dtstart
                )
                if new_item.recurring
                else []
            )
            if pruned != new_item.exdate:
                final_item = new_item.copy_and_validate(update={"exdate": pruned})
        new_timezones = collect_missing_timezones(
            final_item, self._calendar.timezones, self._exc
        )
        return final_item, new_timezones

    def _resolve_split_uid(self, item: _T) -> str:
        """Return a unique UID for a newly forked THIS_AND_FUTURE segment."""
        existing = {existing_item.uid for existing_item in self._items}
        if not item.uid or item.uid in existing:
            raise self._exc(f"Split UID {item.uid!r} is invalid or already exists")
        return item.uid

    def add(self, item: _T) -> _T:
        """Add the specified item to the calendar.

        This will handle assigning modification dates, sequence numbers, etc
        if those fields are unset.

        The store will ensure the `ical.calendar.Calendar` has the necessary
        `ical.timezone.Timezone` needed to fully specify the time information
        when encoded. Custom `IcsTimezoneInfo` timezones are added to the
        calendar automatically if not already present. Fixed-offset
        `datetime.timezone` values other than UTC on item datetimes raise
        `StoreError`; convert them to `datetime.UTC` or an IANA
        `zoneinfo.ZoneInfo`.
        """
        update: dict[str, Any] = {}
        if not item.created:
            update["created"] = item.dtstamp
        if item.sequence is None:
            update["sequence"] = 0
        if self._synthesize_dtstart and isinstance(item, Todo) and not item.dtstart:
            if item.due:
                update["dtstart"] = resolve_dst_gap(
                    item.due - datetime.timedelta(days=1)
                )
            else:
                # local_timezone() returns a fixed-offset datetime.timezone;
                # normalize fixed offsets to UTC so the store's synthesized
                # DTSTART stays RFC 5545 serializable without a VTIMEZONE.
                synth_tz = (
                    datetime.UTC
                    if isinstance(self._tzinfo, datetime.timezone)
                    else self._tzinfo
                )
                update["dtstart"] = datetime.datetime.now(tz=synth_tz)
        if (
            isinstance(item, Todo)
            and not item.completed
            and item.status == TodoStatus.COMPLETED
        ):
            update["completed"] = item.dtstamp
        new_item = item.copy_and_validate(update=update)
        self._check_rscale_override_conflict(new_item)

        _LOGGER.debug("Adding item: %s", new_item)
        new_timezones = collect_missing_timezones(
            new_item, self._calendar.timezones, self._exc
        )
        self._add_timezones(new_timezones)
        if new_item.recurrence_id is not None:
            self._insert_item(new_item, new_item.uid)
        else:
            self._items.append(new_item)
        return new_item

    def delete(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: Range = Range.NONE,
    ) -> None:
        """Delete the item from the calendar.

        This method is used to delete an existing item. For a recurring item
        either the whole item or instances of an item may be deleted. To
        delete the complete range of a recurring item, the `uid` property
        for the item must be specified and the `recurrence_id` should not
        be specified. To delete an individual instance of the item the
        `recurrence_id` must be specified.

        When deleting individual instances, the range property may specify
        if deletion of just a specific instance, or a range of instances.
        """
        if self._is_first_instance_split(uid, recurrence_id, recurrence_range):
            # Deleting from the first instance onward removes the entire series
            # (master and all standalone overrides).
            recurrence_id = None
        self._check_instances_editable(uid, recurrence_id)

        is_taf_delete = (
            recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE
        )
        matched = list(
            match_items(self._items, uid, recurrence_id, include_exdates=is_taf_delete)
        )
        if not matched:
            raise self._exc(
                f"No existing item with uid/recurrence_id: {uid}/{recurrence_id}"
            )

        # Compute and validate all removals and replacements before mutating
        # self._items so a mid-operation failure leaves state unchanged.
        remove_indices: set[int] = set()
        pending_updates: list[tuple[int, _T, dict[str, Any]]] = []
        for idx, store_item in matched:
            plan = self._plan_delete(store_item, recurrence_id, recurrence_range)
            if plan is _DeleteAction.REMOVE:
                remove_indices.add(idx)
            elif isinstance(plan, dict):
                pending_updates.append((idx, store_item, plan))

        if is_taf_delete and recurrence_id is not None:
            remove_indices, pending_updates = self._apply_taf_delete_overrides(
                uid, recurrence_id, remove_indices, pending_updates
            )

        replacements: dict[int, _T] = {
            idx: store_item.copy_and_validate(update=update)
            for idx, store_item, update in pending_updates
        }
        self._commit_mutation(
            _StoreMutation(
                replacements=replacements,
                remove_indices=remove_indices,
            )
        )

        # Cascade-delete PARENT-related children only when the entire UID is removed.
        if not any(item.uid == uid for item in self._items):
            self._prune_timezones(self._cascade_delete_children(uid))

    def _apply_taf_delete_overrides(
        self,
        uid: str,
        recurrence_id: str,
        remove_indices: set[int],
        pending_updates: list[tuple[int, _T, dict[str, Any]]],
    ) -> tuple[set[int], list[tuple[int, _T, dict[str, Any]]]]:
        """Purge future overrides on a THIS_AND_FUTURE delete and keep surviving masters."""
        # Collect all purged future overrides before checking survivors so
        # every truncated master sees the full post-delete override set.
        updated_removes = set(remove_indices)
        master_indices: set[int] = set()
        for idx, store_item, _ in pending_updates:
            if store_item.recurrence_id is None and store_item.dtstart is not None:
                master_indices.add(idx)
                split_norm = _split_norm(store_item.dtstart, recurrence_id)
                updated_removes.update(
                    ov_idx
                    for ov_idx, _ in self._future_overrides(
                        uid, store_item.dtstart, split_norm
                    )
                )
        updated_pending = [
            (
                idx,
                store_item,
                self._keep_recurring_for_surviving_overrides(
                    store_item, update, updated_removes
                )
                if idx in master_indices
                else update,
            )
            for idx, store_item, update in pending_updates
        ]
        return updated_removes, updated_pending

    def _check_rscale_override_conflict(self, new_item: _T) -> None:
        """Reject pairing an unexpandable RSCALE master with a same-UID override (RFC 7529 §6)."""
        if new_item.recurrence_id is not None and new_item.uid:
            master = self._find_master(new_item.uid)
            if (
                master is not None
                and (rule := master.rrule) is not None
                and not rule_is_expandable(rule)
            ):
                raise self._exc(
                    f"Cannot add override for {new_item.uid!r}: cannot expand its "
                    f"RSCALE={rule.rscale} rule"
                )
        if (
            new_item.uid
            and (rule := new_item.rrule) is not None
            and not rule_is_expandable(rule)
            and any(
                other.uid == new_item.uid and other.recurrence_id is not None
                for other in self._items
            )
        ):
            raise self._exc(
                f"Cannot add unexpandable RSCALE={rule.rscale} master for "
                f"{new_item.uid!r} while RECURRENCE-ID overrides exist"
            )

    def _check_instances_editable(self, uid: str, recurrence_id: str | None) -> None:
        """Reject instance-level changes to a series that can't be expanded."""
        if recurrence_id is None:
            return
        master = self._find_master(uid)
        if (
            master is not None
            and (rule := master.rrule) is not None
            and not rule_is_expandable(rule)
        ):
            raise self._exc(
                f"Cannot change an instance of {uid!r}: cannot expand its "
                f"RSCALE={rule.rscale} rule"
            )

    def _find_master(self, uid: str) -> _T | None:
        """Return the master component (recurrence_id is None) for uid, if any."""
        return next(
            (
                item
                for item in self._items
                if item.uid == uid and item.recurrence_id is None
            ),
            None,
        )

    def _future_overrides(
        self,
        uid: str,
        dtstart: datetime.date | datetime.datetime,
        split_norm: datetime.datetime,
    ) -> list[tuple[int, _T]]:
        """Return (index, override) pairs for standalone overrides at/after split_norm."""
        tzinfo = tzinfo_of(dtstart)
        return [
            (idx, other)
            for idx, other in enumerate(self._items)
            if other.uid == uid
            and is_non_recurring_override(other)
            and other.recurrence_id is not None
            and comparable_in_series(
                parse_rid_with_default_tz(other.recurrence_id, dtstart), tzinfo
            )
            >= split_norm
        ]

    def _keep_recurring_for_surviving_overrides(
        self,
        store_item: _T,
        trunc_updates: dict[str, Any],
        exclude_indices: set[int],
    ) -> dict[str, Any]:
        """Keep a truncated master recurring while a prior override still references it."""
        eff_rrule = trunc_updates.get("rrule", store_item.rrule)
        eff_rdate = trunc_updates.get("rdate", store_item.rdate)
        if eff_rrule or eff_rdate or store_item.uid is None:
            return trunc_updates
        # Without an RRULE or RDATE, the timeline treats the master as standalone
        # and stops suppressing its DTSTART in favor of surviving overrides.
        has_survivor = any(
            idx not in exclude_indices
            and other is not store_item
            and other.uid == store_item.uid
            and other.recurrence_id is not None
            for idx, other in enumerate(self._items)
        )
        if not has_survivor:
            return trunc_updates
        eff_dtstart = trunc_updates.get("dtstart", store_item.dtstart)
        return {**trunc_updates, "rdate": [eff_dtstart]}

    def _strip_discarded_override_exdates(
        self,
        uid: str,
        dtstart: datetime.date | datetime.datetime,
        split_norm: datetime.datetime,
        exdates: list[datetime.date | datetime.datetime],
    ) -> list[datetime.date | datetime.datetime]:
        """Drop legacy dual-EXDATEs for overrides that THIS_AND_FUTURE will discard."""
        tzinfo = tzinfo_of(dtstart)
        discarded = {
            comparable_in_series(
                parse_rid_with_default_tz(ov.recurrence_id, dtstart), tzinfo
            )
            for _, ov in self._future_overrides(uid, dtstart, split_norm)
            if ov.recurrence_id is not None
        }
        return [
            ex for ex in exdates if comparable_in_series(ex, tzinfo) not in discarded
        ]

    def _is_first_instance_split(
        self,
        uid: str,
        recurrence_id: str | None,
        recurrence_range: Range,
    ) -> bool:
        """Return True if a THIS_AND_FUTURE operation targets the series's first instance."""
        if recurrence_id is None or recurrence_range != Range.THIS_AND_FUTURE:
            return False
        master = self._find_master(uid)
        return (
            master is not None
            and master.recurring
            and master.dtstart is not None
            and is_first_instance(master, master.dtstart, recurrence_id)
        )

    def _cascade_delete_children(self, parent_uid: str) -> set[str]:
        """Remove items that reference parent_uid with reltype PARENT and return their TZIDs."""
        dropped_tzids: set[str] = set()
        queue = deque([parent_uid])
        while queue:
            current_uid = queue.popleft()
            children = [
                event
                for event in self._items
                if any(
                    relation.reltype == RelationshipType.PARENT
                    and relation.uid == current_uid
                    for relation in (event.related_to or ())
                )
            ]
            for child in children:
                dropped_tzids.update(item_tzids(child))
                self._items.remove(child)
                if child.uid is not None and not any(
                    item.uid == child.uid for item in self._items
                ):
                    queue.append(child.uid)
        return dropped_tzids

    def _plan_delete(
        self,
        store_item: _T,
        recurrence_id: str | None,
        recurrence_range: Range,
    ) -> _DeleteAction | dict[str, Any]:
        # Deleting a single instance at a RANGE=THISANDFUTURE override's boundary
        # must leave the THISANDFUTURE override intact for subsequent instances;
        # the master's EXDATE suppresses the single boundary occurrence.
        if (
            recurrence_id
            and recurrence_range == Range.NONE
            and is_this_and_future_override(store_item)
        ):
            return _DeleteAction.SKIP

        # Deleting all instances in the series, a standalone override, or the
        # first instance of a recurring segment with Range.THIS_AND_FUTURE.
        if (
            not recurrence_id
            or not store_item.recurring
            or not store_item.dtstart
            or (
                recurrence_range == Range.THIS_AND_FUTURE
                and is_first_instance(store_item, store_item.dtstart, recurrence_id)
            )
        ):
            return _DeleteAction.REMOVE

        if recurrence_range == Range.NONE:
            # A single recurrence instance is removed. Add an exclusion to
            # the event.
            exdate = align_recurrence_id_value(recurrence_id, store_item.dtstart)
            return {
                "exdate": [*store_item.exdate, exdate],
                **self._revision_update(store_item),
            }

        split_dt = parse_rid_with_default_tz(recurrence_id, store_item.dtstart)
        trunc_updates = truncate_item_before(store_item, store_item.dtstart, split_dt)
        return {**trunc_updates, **self._revision_update(store_item)}

    def edit(
        self,
        uid: str,
        item: _T,
        recurrence_id: str | None = None,
        recurrence_range: Range = Range.NONE,
    ) -> None:
        """Update the item with the specified uid.

        The specified item should be created with minimal fields, just
        including the fields that should be updated. The default fields such
        as `uid` and `dtstamp` may be used to set the uid for a new created item
        when updating a recurring item, or for any modification times.

        For a recurring item, either the whole item or individual instances
        of the item may be edited. To edit the complete range of a recurring
        item the `uid` property must be specified and the `recurrence_id` should
        not be specified. To edit an individual instances of the item the
        `recurrence_id` must be specified. The `recurrence_range` determines if
        just that individual instance is updated or all items following as well.

        The store will ensure the `ical.calendar.Calendar` has the necessary
        `ical.timezone.Timezone` needed to fully specify the item time information
        when encoded. Custom `IcsTimezoneInfo` timezones are added to the
        calendar automatically if not already present. Fixed-offset
        `datetime.timezone` values other than UTC raise `StoreError`; convert
        them to `datetime.UTC` or an IANA `zoneinfo.ZoneInfo`.
        """
        first_instance_rid: str | None = None
        if self._is_first_instance_split(uid, recurrence_id, recurrence_range):
            # Editing from the first instance onward is equivalent to editing
            # the entire series in place (no split needed).
            first_instance_rid = recurrence_id
            recurrence_id = None
        self._check_instances_editable(uid, recurrence_id)

        include_exdates = (
            recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE
        )
        matched = list(
            match_items(
                self._items, uid, recurrence_id, include_exdates=include_exdates
            )
        )
        if not matched:
            raise self._exc(
                f"No existing item with uid/recurrence_id: {uid}/{recurrence_id}"
            )

        if recurrence_id is None:
            # Whole-series edit targets the master component (recurrence_id is None);
            # overrides are preserved (MASTER_ONLY) or pruned (PRUNE_INVALID).
            master_match = next(
                ((idx, itm) for idx, itm in matched if itm.recurrence_id is None),
                None,
            )
            targets = [master_match] if master_match is not None else matched
            mutation = self._plan_whole_series_edit(
                targets, item, first_instance_rid=first_instance_rid
            )
        elif recurrence_range == Range.NONE:
            # Prefer an existing single-instance override over the master series
            # so re-editing an override updates it in place without creating
            # duplicates. Never edit a RANGE=THISANDFUTURE override in place on
            # a Range.NONE edit, since that would mutate all future instances.
            single_override = next(
                (
                    (idx, itm)
                    for idx, itm in matched
                    if is_single_instance_override(itm)
                ),
                None,
            )
            if single_override is not None:
                target = single_override
            else:
                target = next(
                    ((idx, itm) for idx, itm in matched if itm.recurring),
                    matched[0],
                )
            mutation = self._plan_single_instance_edit(
                target[0], target[1], item, recurrence_id
            )
        else:
            # THIS_AND_FUTURE targets the recurring master (not a standalone override
            # that happens to sit at the split point).
            target = next(
                ((idx, itm) for idx, itm in matched if itm.recurring),
                matched[0],
            )
            mutation = self._plan_this_and_future_edit(
                target[0], target[1], item, recurrence_id
            )
        self._commit_mutation(mutation)

    def _insert_item(self, new_item: _T, after_uid: str) -> None:
        """Insert `new_item` after the last item matching `after_uid`, or append.

        RFC 5545 does not require any component ordering, so this placement is
        not required by the spec, but it is harmless and improves compatibility
        with broken CalDAV servers that assume a series master appears before
        its overrides while keeping related components grouped together.
        """
        for idx in range(len(self._items) - 1, -1, -1):
            if self._items[idx].uid == after_uid:
                self._items.insert(idx + 1, new_item)
                return
        self._items.append(new_item)

    def _commit_mutation(self, mutation: _StoreMutation[_T]) -> None:
        """Apply a validated mutation plan to self._items and sync calendar timezones."""
        dropped_tzids: set[str] = set()
        for idx in mutation.replacements:
            dropped_tzids.update(item_tzids(self._items[idx]))
        for idx in mutation.remove_indices:
            dropped_tzids.update(item_tzids(self._items[idx]))
        for new_item in mutation.replacements.values():
            dropped_tzids -= item_tzids(new_item)
        if mutation.added is not None:
            dropped_tzids -= item_tzids(mutation.added[0])

        self._add_timezones(mutation.new_timezones)
        self._items[:] = [
            mutation.replacements.get(idx, item)
            for idx, item in enumerate(self._items)
            if idx not in mutation.remove_indices
        ]
        if mutation.added is not None:
            new_item, after_uid = mutation.added
            self._insert_item(new_item, after_uid)
        self._prune_timezones(dropped_tzids)

    def _plan_whole_series_edit(
        self,
        targets: list[tuple[int, _T]],
        item: _T,
        *,
        first_instance_rid: str | None,
    ) -> _StoreMutation[_T]:
        """Plan and validate a whole-series (or non-recurring) edit in place."""
        replacements: dict[int, _T] = {}
        remove_indices: set[int] = set()
        all_timezones: list[Timezone] = []
        for store_index, store_item in targets:
            partial_update, update = _base_update(store_item, item)
            if (
                first_instance_rid is not None
                and "exdate" not in partial_update
                and store_item.exdate
                and store_item.dtstart is not None
                and store_item.uid is not None
            ):
                # Strip legacy dual-EXDATEs for standalone overrides that this
                # first-instance THIS_AND_FUTURE edit is about to discard.
                split_norm = _split_norm(store_item.dtstart, first_instance_rid)
                update["exdate"] = self._strip_discarded_override_exdates(
                    store_item.uid,
                    store_item.dtstart,
                    split_norm,
                    store_item.exdate,
                )
            if "dtstart" in partial_update and partial_update["dtstart"] is not None:
                new_dtstart = partial_update["dtstart"]
                old_slot = store_item.dtstart
                if first_instance_rid is not None and old_slot is not None:
                    old_slot, new_dtstart = reanchor_first_instance_dtstart(
                        first_instance_rid, old_slot, store_item.rrule, partial_update
                    )
                    update["dtstart"] = new_dtstart
                    update.update(
                        reanchor_first_instance_end(partial_update, new_dtstart)
                    )
                update.update(shift_end_or_due(store_item, new_dtstart, partial_update))
                if old_slot is not None:
                    update.update(
                        realign_schedule_for_dtstart(
                            old_slot,
                            new_dtstart,
                            store_item,
                            partial_update,
                            update,
                            shift_same_class=first_instance_rid is not None,
                        )
                    )

            new_item, new_timezones = self._validate_and_finalize(store_item, update)
            replacements[store_index] = new_item
            all_timezones.extend(new_timezones)
            if store_item.recurrence_id is None:
                remove_indices.update(
                    self._invalidated_override_indices(
                        store_index,
                        new_item,
                        discard_standalone=first_instance_rid is not None,
                    )
                )
        return _StoreMutation(
            replacements=replacements,
            remove_indices=remove_indices,
            new_timezones=all_timezones,
        )

    def _invalidated_override_indices(
        self, master_index: int, new_item: _T, *, discard_standalone: bool
    ) -> set[int]:
        """Return indices of overrides invalidated by a whole-series edit."""
        # First-instance THIS_AND_FUTURE discards all standalone overrides
        # (matching split DISCARD mode); plain whole-series edits prune only
        # overrides invalidated by the new master schedule.
        return {
            idx
            for idx, other in enumerate(self._items)
            if idx != master_index
            and other.uid == new_item.uid
            and other.recurrence_id is not None
            and (
                (discard_standalone and not other.recurring)
                or not is_override_valid_for_master(other, new_item)
            )
        }

    def _validate_single_instance_rrule(self, store_item: _T, item: _T) -> None:
        """Reject RRULE changes on a single-instance edit."""
        if not item.rrule:
            return
        rrule_changed = (
            store_item.rrule is None
            or item.rrule.as_rrule_str() != store_item.rrule.as_rrule_str()
        )
        if (store_item.recurring and rrule_changed) or is_non_recurring_override(
            store_item
        ):
            raise self._exc(
                f"Can't update single instance with rrule (rrule={item.rrule})"
            )

    def _resolve_single_instance_target(
        self, store_item: _T, recurrence_id: str
    ) -> _SingleInstanceTarget[_T]:
        """Resolve the base item and any active THISANDFUTURE override for an instance."""
        if not store_item.recurring:
            return _SingleInstanceTarget(
                base_item=store_item,
                slot=None,
                taf_at_boundary=None,
                taf_shift_fn=None,
            )
        slot = align_recurrence_id_value(recurrence_id, store_item.dtstart)
        taf = active_this_and_future_override(self._items, store_item, slot)
        if taf is None:
            return _SingleInstanceTarget(
                base_item=store_item,
                slot=slot,
                taf_at_boundary=None,
                taf_shift_fn=None,
            )
        base_item, taf_shift_fn = taf
        taf_at_boundary = (
            base_item
            if base_item.recurrence_id is not None
            and recurrence_id_matches(
                base_item.recurrence_id, recurrence_id, store_item.dtstart
            )
            else None
        )
        return _SingleInstanceTarget(
            base_item=base_item,
            slot=slot,
            taf_at_boundary=taf_at_boundary,
            taf_shift_fn=taf_shift_fn,
        )

    def _plan_single_instance_edit(
        self,
        store_index: int,
        store_item: _T,
        item: _T,
        recurrence_id: str,
    ) -> _StoreMutation[_T]:
        """Plan and validate a Range.NONE edit: update an override or fork a new one."""
        self._validate_single_instance_rrule(store_item, item)
        target = self._resolve_single_instance_target(store_item, recurrence_id)
        update = _build_single_instance_update(store_item, item, recurrence_id, target)

        new_item, new_timezones = self._validate_and_finalize(target.base_item, update)
        # If a RANGE=THISANDFUTURE override sits at this exact boundary, advance
        # its RECURRENCE-ID to the next occurrence (or replace it if none
        # remain) so the calendar never has two components with the same
        # (UID, RECURRENCE-ID) (RFC 5545 / I-K-001).
        if target.taf_at_boundary is not None and target.slot is not None:
            return self._plan_advance_this_and_future_override(
                store_item,
                target.taf_at_boundary,
                target.taf_shift_fn,
                target.slot,
                new_item,
                new_timezones,
            )

        if is_non_recurring_override(store_item):
            return _StoreMutation(
                replacements={store_index: new_item},
                new_timezones=new_timezones,
            )
        # Forking from a recurring master uses RFC_OVERRIDE_ONLY (no EXDATE).
        return _StoreMutation(
            added=(new_item, new_item.uid),
            new_timezones=new_timezones,
        )

    def _plan_advance_this_and_future_override(
        self,
        store_item: _T,
        taf_override: _T,
        taf_shift_fn: ShiftFn | None,
        slot: datetime.date | datetime.datetime,
        new_item: _T,
        new_timezones: list[Timezone],
    ) -> _StoreMutation[_T]:
        """Plan advancing a boundary RANGE=THISANDFUTURE override to the next slot."""
        tzinfo = tzinfo_of(store_item.dtstart)
        slot_key = comparable_in_series(slot, tzinfo)
        rrule_iter = as_rrule(
            store_item.rrule,
            store_item.rdate,
            store_item.exdate,
            store_item.dtstart,
        )
        next_occ = next(
            (
                occ
                for occ in (rrule_iter or ())
                if comparable_in_series(occ, tzinfo) > slot_key
            ),
            None,
        )
        taf_idx = next(
            idx for idx, itm in enumerate(self._items) if itm is taf_override
        )
        if next_occ is None:
            return _StoreMutation(
                replacements={taf_idx: new_item},
                new_timezones=new_timezones,
            )
        next_base_rid = RecurrenceId.from_value(next_occ)
        next_rid = RecurrenceId(
            str(next_base_rid),
            tzinfo=next_base_rid.tzinfo,
            range=Range.THIS_AND_FUTURE,
        )
        next_start = taf_shift_fn(next_occ) if taf_shift_fn is not None else next_occ
        adv_updates: dict[str, Any] = {
            "recurrence_id": next_rid,
            "dtstart": next_start,
            **shift_end_or_due(taf_override, next_start, {}),
            **self._revision_update(taf_override),
        }
        advanced_taf, adv_timezones = self._validate_and_finalize(
            taf_override, adv_updates
        )
        return _StoreMutation(
            replacements={taf_idx: advanced_taf},
            added=(new_item, new_item.uid),
            new_timezones=[*new_timezones, *adv_timezones],
        )

    def _build_split_future_updates(
        self,
        store_item: _T,
        store_dtstart: datetime.date | datetime.datetime,
        item: _T,
        partial_update: dict[str, Any],
        base_update: dict[str, Any],
        recurrence_id: str,
    ) -> _SplitFuturePlan[_T]:
        """Build the future-segment update plan for a recurring THIS_AND_FUTURE split."""
        split_uid = self._resolve_split_uid(item)
        tzinfo = tzinfo_of(store_dtstart)
        split_dt = parse_rid_with_default_tz(recurrence_id, store_dtstart)
        split_norm = comparable_in_series(split_dt, tzinfo)
        orig_slot = align_recurrence_id_value(recurrence_id, store_dtstart)
        new_base_item, duration_source, effective_slot = (
            _inherit_this_and_future_override(self._items, store_item, orig_slot)
        )
        dtstart = partial_update.get("dtstart") or effective_slot
        future_update: dict[str, Any] = {
            **base_update,
            "uid": split_uid,
            "recurrence_id": None,
            "created": item.dtstamp,
            "sequence": 0,
            "last_modified": None,
            "dtstart": dtstart,
            **shift_end_or_due(duration_source, dtstart, partial_update),
        }
        # If the original RRULE already ended strictly before split_dt
        # (e.g., splitting at a later RDATE), drop the dead RRULE.
        if (
            "rrule" not in partial_update
            and store_item.rrule is not None
            and not any(
                comparable_in_series(dt, tzinfo) >= split_norm
                for dt in as_rrule(store_item.rrule, [], [], store_dtstart) or ()
            )
        ):
            future_update["rrule"] = None
        if "rdate" not in partial_update and store_item.rdate:
            future_update["rdate"] = [
                rd
                for rd in store_item.rdate
                if comparable_in_series(rdate_start(rd), tzinfo) >= split_norm
            ]
        if "exdate" not in partial_update and store_item.exdate:
            future_exdates = [
                ex
                for ex in store_item.exdate
                if comparable_in_series(ex, tzinfo) >= split_norm
            ]
            if future_exdates and store_item.uid is not None:
                future_exdates = self._strip_discarded_override_exdates(
                    store_item.uid, store_dtstart, split_norm, future_exdates
                )
            future_update["exdate"] = future_exdates
        if partial_update.get("dtstart") is not None or effective_slot != orig_slot:
            future_update.update(
                realign_schedule_for_dtstart(
                    orig_slot,
                    dtstart,
                    store_item,
                    partial_update,
                    future_update,
                    shift_same_class=True,
                )
            )
        eff_rrule = future_update.get("rrule", store_item.rrule)
        if (
            "rrule" not in partial_update
            and isinstance(eff_rrule, Recur)
            and eff_rrule.count is not None
        ):
            new_count = remaining_rrule_count(eff_rrule, store_dtstart, split_norm)
            future_update["rrule"] = eff_rrule.model_copy(update={"count": new_count})
        return _SplitFuturePlan(
            base_item=new_base_item,
            future_update=future_update,
            split_uid=split_uid,
            split_dt=split_dt,
            split_norm=split_norm,
        )

    def _plan_this_and_future_edit(
        self,
        store_index: int,
        store_item: _T,
        item: _T,
        recurrence_id: str,
    ) -> _StoreMutation[_T]:
        """Plan and validate splitting a recurring series at recurrence_id."""
        partial_update, update = _base_update(store_item, item)
        if not store_item.recurring or store_item.dtstart is None:
            if not store_item.recurring and partial_update.get("dtstart") is not None:
                update.update(
                    shift_end_or_due(
                        store_item, partial_update["dtstart"], partial_update
                    )
                )
            new_item, new_timezones = self._validate_and_finalize(store_item, update)
            return _StoreMutation(
                replacements={store_index: new_item},
                new_timezones=new_timezones,
            )

        store_dtstart = store_item.dtstart
        plan = self._build_split_future_updates(
            store_item, store_dtstart, item, partial_update, update, recurrence_id
        )

        trunc_updates: dict[str, Any] = {
            **truncate_item_before(store_item, store_dtstart, plan.split_dt),
            **self._revision_update(store_item),
        }
        future_overrides = (
            self._future_overrides(store_item.uid, store_dtstart, plan.split_norm)
            if store_item.uid is not None
            else []
        )
        future_indices = {ov_idx for ov_idx, _ in future_overrides}
        trunc_updates = self._keep_recurring_for_surviving_overrides(
            store_item, trunc_updates, future_indices
        )

        orig_rels, new_rels = link_split_segments(
            store_item,
            plan.future_update.get("related_to", store_item.related_to),
            plan.split_uid,
        )
        trunc_updates["related_to"] = orig_rels
        future_update = {**plan.future_update, "related_to": new_rels}

        new_item, new_timezones = self._validate_and_finalize(
            plan.base_item, future_update
        )
        truncated_master, trunc_timezones = self._validate_and_finalize(
            store_item, trunc_updates
        )
        return _StoreMutation(
            replacements={store_index: truncated_master},
            remove_indices=future_indices,
            added=(new_item, store_item.uid),
            new_timezones=[*new_timezones, *trunc_timezones],
        )


class EventStore(GenericStore[Event]):
    """An event store manages the lifecycle of events on a Calendar.

    An `ical.calendar.Calendar` is a lower level object that can be directly
    manipulated to add/remove an `ical.event.Event`. That is, it does not
    handle updating timestamps, incrementing sequence numbers, or managing
    lifecycle of a recurring event during an update.


    Here is an example for setting up an `EventStore`:

    ```python
    import datetime
    from ical.calendar import Calendar
    from ical.event import Event
    from ical.store import EventStore
    from ical.types import Recur

    calendar = Calendar()
    store = EventStore(calendar)

    event = Event(
        summary="Event summary",
        start="2022-07-03",
        end="2022-07-04",
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
    )
    store.add(event)
    ```

    This will add events to the calendar:
    ```python3
    for event in calendar.timeline:
        print(event.summary, event.uid, event.recurrence_id, event.dtstart)
    ```
    With output like this:
    ```
    Event summary a521cf45-2c02-11ed-9e5c-066a07ffbaf5 20220703 2022-07-03
    Event summary a521cf45-2c02-11ed-9e5c-066a07ffbaf5 20220710 2022-07-10
    Event summary a521cf45-2c02-11ed-9e5c-066a07ffbaf5 20220717 2022-07-17
    ```

    You may also delete an event, or a specific instance of a recurring event:
    ```python
    # Delete a single instance of the recurring event
    store.delete(uid=event.uid, recurrence_id="20220710")
    ```

    Then viewing the store using the `print` example removes the individual
    instance in the event:
    ```
    Event summary a521cf45-2c02-11ed-9e5c-066a07ffbaf5 20220703 2022-07-03
    Event summary a521cf45-2c02-11ed-9e5c-066a07ffbaf5 20220717 2022-07-17
    ```

    Editing an event is also supported:
    ```python
    store.edit("event-uid-1", Event(summary="New Summary"))
    ```
    """

    def __init__(
        self,
        calendar: Calendar,
        dtstamp_fn: Callable[[], datetime.datetime] | None = None,
    ):
        """Initialize the EventStore."""
        super().__init__(
            calendar,
            calendar.events,
            EventStoreError,
            dtstamp_fn,
            tzinfo=None,
            synthesize_dtstart=False,
        )


class JournalStore(GenericStore[Journal]):
    """A journal store manages the lifecycle of journal entries on a Calendar."""

    def __init__(
        self,
        calendar: Calendar,
        dtstamp_fn: Callable[[], datetime.datetime] | None = None,
    ):
        """Initialize the JournalStore."""
        super().__init__(
            calendar,
            calendar.journal,
            JournalStoreError,
            dtstamp_fn,
            tzinfo=None,
            synthesize_dtstart=False,
        )


class TodoStore(GenericStore[Todo]):
    """A To-do store manages the lifecycle of to-dos on a Calendar."""

    def __init__(
        self,
        calendar: Calendar,
        tzinfo: datetime.tzinfo | None = None,
        dtstamp_fn: Callable[[], datetime.datetime] | None = None,
        *,
        synthesize_dtstart: bool = True,
    ):
        """Initialize the TodoStore.

        `tzinfo` (defaulting to the host local timezone) is used when
        synthesizing a missing `dtstart` for an undated todo and by
        `todo_list()` when `dtstart` is omitted or naive. Fixed-offset
        `datetime.timezone` values are normalized to `datetime.UTC` when
        synthesizing `dtstart` so it can be encoded without a `VTIMEZONE`.

        Set `synthesize_dtstart=False` to preserve undated and `DUE`-only
        todos without automatically filling in `dtstart`.
        """
        super().__init__(
            calendar,
            calendar.todos,
            TodoStoreError,
            dtstamp_fn,
            tzinfo=tzinfo,
            synthesize_dtstart=synthesize_dtstart,
        )

    def todo_list(self, dtstart: datetime.datetime | None = None) -> Iterable[Todo]:
        """Return a list of all todos on the calendar.

        This view accounts for recurring todos. When `dtstart` is omitted or
        naive, the store's `tzinfo` is used to determine the reference time.
        """
        return todo_list_view(self._calendar.todos, dtstart, tzinfo=self._tzinfo)
