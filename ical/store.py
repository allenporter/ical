"""Library for managing the lifecycle of components in a calendar.

A store is like a manager for events within a Calendar, updating the necessary
properties such as modification times, sequence numbers, and ids. This higher
level API is a more convenient API than working with the lower level objects
directly.
"""

# pylint: disable=unnecessary-lambda

from __future__ import annotations

import datetime
from enum import Enum, auto
import logging
from collections.abc import Callable, Iterable, Generator
from typing import Any, TypeVar, Generic, cast

from .calendar import Calendar
from .component import validate_recurrence_dates
from .event import Event
from .exceptions import StoreError, TodoStoreError, EventStoreError
from .iter import RulesetIterable, as_rrule
from .list import todo_list_view
from .timezone import Timezone
from .todo import Todo, TodoStatus
from .types import Range, Recur, RecurrenceId, RelatedTo, RelationshipType, Period
from .tzif.timezoneinfo import TimezoneInfoError
from .util import dtstamp_factory, local_timezone, normalize_datetime, uid_factory


_LOGGER = logging.getLogger(__name__)


__all__ = [
    "EventStore",
    "EventStoreError",
    "TodoStore",
    "TodoStoreError",
    "StoreError",
]

_T = TypeVar("_T", bound="Event | Todo")
# We won't be able to edit dates more than 100 years in the future, but this
# should be sufficient for most use cases.
_MAX_SCAN_DATE = datetime.date.today() + datetime.timedelta(days=365 * 100)


def _ensure_timezone(
    dtvalue: datetime.datetime | datetime.date | None,
    timezones: list[Timezone],
    exc: type[StoreError] = EventStoreError,
) -> Timezone | None:
    """Create a timezone object for the specified date if it does not already exist."""
    if (
        not isinstance(dtvalue, datetime.datetime)
        or not dtvalue.tzinfo
        or dtvalue.tzinfo == datetime.timezone.utc
    ):
        return None

    # Verify this timezone does not already exist. The number of timezones
    # in a calendar is typically very small so iterate over the whole thing
    # to avoid any synchronization/cache issues.
    key = str(dtvalue.tzinfo)
    for timezone in timezones:
        if timezone.tz_id == key:
            return None

    try:
        return Timezone.from_tzif(key)
    except TimezoneInfoError as err:
        raise exc(f"No timezone information available for event: {key}") from err


def _align_recurrence_id_value(
    recurrence_id: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> datetime.datetime | datetime.date:
    """Parse a recurrence_id and align its timezone with the series DTSTART."""
    rid_val = RecurrenceId.to_value(recurrence_id)
    if isinstance(rid_val, datetime.datetime) and isinstance(
        ref_dtstart, datetime.datetime
    ):
        if rid_val.tzinfo is None and ref_dtstart.tzinfo is not None:
            return rid_val.replace(tzinfo=ref_dtstart.tzinfo)
        if rid_val.tzinfo is not None and ref_dtstart.tzinfo is not None:
            return rid_val.astimezone(ref_dtstart.tzinfo)
    return rid_val


def _aligned_recurrence_id(
    recurrence_id: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> RecurrenceId:
    """Build a RecurrenceId preserving the series DTSTART value type and TZID."""
    aligned = _align_recurrence_id_value(recurrence_id, ref_dtstart)
    return RecurrenceId.__parse_property_value__(aligned)


def _recurrence_id_matches(
    item_rid: str,
    query_rid: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> bool:
    """Return True if two recurrence IDs refer to the same occurrence."""
    if item_rid == query_rid:
        return True
    return _align_recurrence_id_value(
        item_rid, ref_dtstart
    ) == _align_recurrence_id_value(query_rid, ref_dtstart)


class _TemporalClass(Enum):
    """Temporal value / timezone category for RFC 5545 parity checks."""

    DATE = auto()
    FLOATING = auto()
    AWARE = auto()


def _temporal_class(val: datetime.date | datetime.datetime) -> _TemporalClass:
    """Classify a date/datetime as DATE, FLOATING, or AWARE."""
    if not isinstance(val, datetime.datetime):
        return _TemporalClass.DATE
    return _TemporalClass.FLOATING if val.tzinfo is None else _TemporalClass.AWARE


def _align_until_for_dtstart(
    rrule: Recur,
    old_dtstart: datetime.date | datetime.datetime | None,
    new_dtstart: datetime.date | datetime.datetime,
) -> Recur:
    """Realign RRULE UNTIL value type/awareness when DTSTART changes temporal class."""
    if rrule.until is None:
        return rrule
    new_cls = _temporal_class(new_dtstart)
    until = rrule.until
    if new_cls == _TemporalClass.DATE:
        new_until: datetime.date | datetime.datetime = (
            until.date() if isinstance(until, datetime.datetime) else until
        )
    elif new_cls == _TemporalClass.FLOATING:
        if isinstance(until, datetime.datetime):
            if (
                until.tzinfo is not None
                and isinstance(old_dtstart, datetime.datetime)
                and old_dtstart.tzinfo is not None
            ):
                until = until.astimezone(old_dtstart.tzinfo)
            new_until = until.replace(tzinfo=None)
        else:
            new_until = datetime.datetime.combine(until, datetime.time(23, 59, 59))
    else:  # _TemporalClass.AWARE
        assert isinstance(new_dtstart, datetime.datetime)
        assert new_dtstart.tzinfo is not None
        if isinstance(until, datetime.datetime):
            if until.tzinfo is None:
                until = until.replace(tzinfo=new_dtstart.tzinfo)
            new_until = until.astimezone(datetime.timezone.utc)
        else:
            new_until = datetime.datetime.combine(
                until, datetime.time(23, 59, 59), tzinfo=datetime.timezone.utc
            )
    return rrule.model_copy(update={"until": new_until})


def _is_recurring(item: Event | Todo) -> bool:
    """Return True if the component defines a recurrence set via RRULE or RDATE."""
    return bool(item.rrule or item.rdate)


def _match_item(
    item: _T,
    uid: str,
    recurrence_id: str | None,
    ref_dtstart: datetime.datetime | datetime.date | None,
    *,
    include_exdates: bool,
) -> bool:
    """Return True if the item is an instance of a recurring event."""
    if item.uid != uid:
        return False
    if recurrence_id is None:
        # Match all items with the specified uids
        return True
    # Match a single item with the specified recurrence_id. If the item is an
    # edited instance match return it
    if item.recurrence_id and _recurrence_id_matches(
        item.recurrence_id, recurrence_id, ref_dtstart or item.dtstart
    ):
        _LOGGER.debug("Matched exact recurrence_id: %s", item)
        return True
    # Otherwise, determine if this instance is in the series
    _LOGGER.debug(
        "Expanding item %s %s to look for match of %s", uid, item.dtstart, recurrence_id
    )
    dtstart = _align_recurrence_id_value(recurrence_id, item.dtstart)
    rrule_iter = as_rrule(
        item.rrule,
        item.rdate,
        [] if include_exdates else item.exdate,
        item.dtstart,
    )
    for dt in rrule_iter or ():
        if isinstance(dt, datetime.datetime):
            if dt.date() > _MAX_SCAN_DATE:
                _LOGGER.debug("Aborting scan, date %s is beyond max scan date", dt)
                break
        elif dt > _MAX_SCAN_DATE:
            _LOGGER.debug("Aborting scan, date %s is beyond max scan date", dt)
            break
        if dt == dtstart:
            _LOGGER.debug("Found expanded recurrence_id: %s", dt)
            return True
    return False


def _match_items(
    items: list[_T],
    uid: str,
    recurrence_id: str | None,
    *,
    include_exdates: bool,
) -> Generator[tuple[int, _T], None, None]:
    """Return items from the list that match the uid and recurrence_id."""
    ref_dtstart = next(
        (
            item.dtstart
            for item in items
            if item.uid == uid and item.recurrence_id is None and item.dtstart
        ),
        None,
    )
    for index, item in enumerate(items):
        if _match_item(
            item,
            uid,
            recurrence_id,
            ref_dtstart,
            include_exdates=include_exdates,
        ):
            yield index, item


def _shift_end_or_due(
    store_item: Event | Todo,
    dtstart: datetime.datetime | datetime.date,
    partial_update: dict[str, Any],
    update: dict[str, Any],
) -> None:
    """Realign dtend/due to dtstart using store_item's duration when unset in patch."""
    if (
        isinstance(store_item, Event)
        and store_item.dtend
        and "dtend" not in partial_update
        and "duration" not in partial_update
    ):
        update["dtend"] = dtstart + store_item.computed_duration
    elif (
        isinstance(store_item, Todo)
        and store_item.due
        and "due" not in partial_update
        and "duration" not in partial_update
    ):
        update["due"] = dtstart + store_item.computed_duration


def _prepare_update(
    store_item: Event | Todo,
    item: Event | Todo,
    recurrence_id: str | None = None,
    recurrence_range: Range = Range.NONE,
) -> dict[str, Any]:
    """Prepare an update to an existing event or todo."""
    partial_update = item.model_dump(
        exclude_unset=True,
        exclude={"dtstamp", "uid", "sequence", "created", "last_modified"},
    )
    _LOGGER.debug("Preparing update update=%s", item)
    update = {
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
    if rrule := update.get("rrule"):
        update["rrule"] = Recur.model_validate(rrule)
    if not recurrence_id:
        if "dtstart" in partial_update and partial_update["dtstart"] is not None:
            new_dtstart = partial_update["dtstart"]
            _shift_end_or_due(store_item, new_dtstart, partial_update, update)
            eff_rrule = update.get("rrule", store_item.rrule)
            if (
                isinstance(eff_rrule, Recur)
                and store_item.dtstart is not None
                and _temporal_class(new_dtstart) != _temporal_class(store_item.dtstart)
            ):
                update["rrule"] = _align_until_for_dtstart(
                    eff_rrule, store_item.dtstart, new_dtstart
                )
                if "exdate" not in partial_update and store_item.exdate:
                    update["exdate"] = []
    if recurrence_id and recurrence_range == Range.NONE:
        # Single-instance override (either newly forked from a recurring master
        # or edited in place): never carries recurrence properties.
        update["rrule"] = None
        update["rdate"] = []
        update["exdate"] = []
        if _is_recurring(store_item):
            update["uid"] = store_item.uid
            update["recurrence_id"] = _aligned_recurrence_id(
                recurrence_id, store_item.dtstart
            )
            dtstart = partial_update.get("dtstart") or _align_recurrence_id_value(
                recurrence_id, store_item.dtstart
            )
            update["dtstart"] = dtstart
            _shift_end_or_due(store_item, dtstart, partial_update, update)
        elif partial_update.get("dtstart") is not None:
            _shift_end_or_due(
                store_item, partial_update["dtstart"], partial_update, update
            )
    elif recurrence_id and _is_recurring(store_item):
        # Splitting THIS_AND_FUTURE into a new independent recurring segment
        # (RFC 8984 §4.1.3): fresh UID (assigned by caller), no RECURRENCE-ID,
        # fresh lifecycle metadata, and future-only RDATE/EXDATE.
        update.update(
            {
                "recurrence_id": None,
                "created": item.dtstamp,
                "sequence": 0,
                "last_modified": None,
            }
        )
        dtstart = partial_update.get("dtstart") or _align_recurrence_id_value(
            recurrence_id, store_item.dtstart
        )
        update["dtstart"] = dtstart
        _shift_end_or_due(store_item, dtstart, partial_update, update)
        if store_item.dtstart is not None:
            tzinfo = (
                store_item.dtstart.tzinfo
                if isinstance(store_item.dtstart, datetime.datetime)
                else None
            )
            split_norm = _comparable_instant(
                _parse_rid_with_default_tz(recurrence_id, store_item.dtstart), tzinfo
            )
            # If the original RRULE already ended strictly before split_dt (e.g.,
            # splitting at a later RDATE), do not carry over a dead RRULE.
            if (
                "rrule" not in partial_update
                and store_item.rrule is not None
                and not any(
                    _comparable_instant(dt, tzinfo) >= split_norm
                    for dt in as_rrule(store_item.rrule, [], [], store_item.dtstart)
                    or ()
                )
            ):
                update["rrule"] = None
            if "rdate" not in partial_update and store_item.rdate:
                update["rdate"] = [
                    rd
                    for rd in store_item.rdate
                    if _comparable_instant(_rdate_start(rd), tzinfo) >= split_norm
                ]
            if "exdate" not in partial_update and store_item.exdate:
                update["exdate"] = [
                    ex
                    for ex in store_item.exdate
                    if _comparable_instant(ex, tzinfo) >= split_norm
                ]
    return update


def _prune_invalid_exdates(
    exdate: list[datetime.date | datetime.datetime],
    rrule: Recur | None,
    rdate: list[datetime.date | datetime.datetime | Period],
    dtstart: datetime.date | datetime.datetime | None,
) -> list[datetime.date | datetime.datetime]:
    """Remove EXDATE values that are no longer valid occurrences of the recurrence rule."""
    if not dtstart or not (occurrences_iter := as_rrule(rrule, rdate, [], dtstart)):
        return exdate

    tzinfo = dtstart.tzinfo if isinstance(dtstart, datetime.datetime) else None
    exdate_normalized = {ex: normalize_datetime(ex, tzinfo=tzinfo) for ex in exdate}
    max_exdate_normalized = max(exdate_normalized.values())
    allowed_occurrences = set()
    for occ in occurrences_iter:
        occ_normalized = normalize_datetime(occ, tzinfo=tzinfo)
        if occ_normalized > max_exdate_normalized:
            break
        allowed_occurrences.add(occ_normalized)

    return [ex for ex in exdate if exdate_normalized[ex] in allowed_occurrences]


def _is_override_valid_for_master(
    override: Event | Todo,
    master: Event | Todo,
) -> bool:
    """Return True if a standalone override still matches an occurrence of master."""
    if not override.recurrence_id or not master.dtstart or not _is_recurring(master):
        return False
    raw_rid_val = RecurrenceId.to_value(override.recurrence_id)
    if _temporal_class(raw_rid_val) != _temporal_class(master.dtstart):
        return False
    rid_val = _align_recurrence_id_value(override.recurrence_id, master.dtstart)
    # Check against the raw candidate set (ignoring master.exdate) so legacy
    # dual-EXDATE overrides remain valid across whole-series metadata edits.
    for dt in as_rrule(master.rrule, master.rdate, [], master.dtstart) or ():
        if dt == rid_val:
            return True
        if dt > rid_val:
            break
    return False


def _parse_rid_with_default_tz(
    recurrence_id: str,
    ref_dtstart: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Parse recurrence_id and attach ref_dtstart's tzinfo if naive.

    Already-aware values (UTC or explicit TZID) are returned in their original
    timezone to avoid lossy zone re-conversion on ambiguous fall-back DST times.
    """
    rid_val = RecurrenceId.to_value(recurrence_id)
    if (
        isinstance(rid_val, datetime.datetime)
        and isinstance(ref_dtstart, datetime.datetime)
        and rid_val.tzinfo is None
        and ref_dtstart.tzinfo is not None
    ):
        return rid_val.replace(tzinfo=ref_dtstart.tzinfo)
    return rid_val


def _comparable_instant(
    val: datetime.date | datetime.datetime,
    tzinfo: datetime.tzinfo | None = None,
) -> datetime.datetime:
    """Normalize date/datetime for comparison, converting aware values to UTC."""
    norm = normalize_datetime(val, tzinfo=tzinfo)
    if norm.tzinfo is not None:
        return norm.astimezone(datetime.timezone.utc)
    return norm


def _is_first_instance(
    item: Event | Todo,
    dtstart: datetime.date | datetime.datetime,
    recurrence_id: str,
) -> bool:
    """Return True if recurrence_id matches the earliest candidate of item."""
    target = _parse_rid_with_default_tz(recurrence_id, dtstart)
    candidates = as_rrule(item.rrule, item.rdate, [], dtstart)
    first = next(iter(candidates), None) if candidates is not None else None
    tzinfo = dtstart.tzinfo if isinstance(dtstart, datetime.datetime) else None
    return (
        first is not None
        and _temporal_class(target) == _temporal_class(dtstart)
        and _comparable_instant(target, tzinfo) == _comparable_instant(first, tzinfo)
    )


def _compute_truncation_until(
    split_dt: datetime.date | datetime.datetime,
    dtstart: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Compute inclusive RFC 5545 UNTIL strictly before split_dt.

    UNTIL is inclusive, so it must fall strictly before split_dt: subtract 1
    second for datetimes (in UTC when DTSTART is timezone-aware) and 1 day for
    all-day DATE values (subtracting 1 second from datetime.date is a no-op).
    """
    if isinstance(split_dt, datetime.datetime):
        if isinstance(dtstart, datetime.datetime) and dtstart.tzinfo is not None:
            return split_dt.astimezone(datetime.timezone.utc) - datetime.timedelta(
                seconds=1
            )
        return split_dt - datetime.timedelta(seconds=1)
    return split_dt - datetime.timedelta(days=1)


def _rdate_start(
    val: datetime.date | datetime.datetime | Period,
) -> datetime.date | datetime.datetime:
    """Return the start date/datetime of an RDATE entry."""
    return val.start if isinstance(val, Period) else val


def _truncate_rrule_before(
    store_item: Event | Todo,
    dtstart: datetime.date | datetime.datetime,
    split_dt: datetime.date | datetime.datetime,
    split_norm: datetime.datetime,
    tzinfo: datetime.tzinfo | None,
) -> None:
    """Cap store_item.rrule strictly before split_dt.

    Used during THIS_AND_FUTURE deletes so the recurrence rule stops generating
    occurrences at or after split_dt without producing an invalid rule or
    needlessly rewriting rules that already ended earlier:
    - If no RRULE occurrence falls before split_dt (e.g., only an earlier RDATE
      survives), clear RRULE rather than writing an invalid UNTIL < DTSTART.
    - If RRULE crosses split_dt, replace COUNT with UNTIL just before split_dt.
    - If RRULE already ends strictly before split_dt, leave it untouched.
    """
    if store_item.rrule is None:
        return
    has_prior = False
    has_future = False
    for dt in as_rrule(store_item.rrule, [], [], dtstart) or ():
        if _comparable_instant(dt, tzinfo) < split_norm:
            has_prior = True
        else:
            has_future = True
            break
    if not has_prior:
        store_item.rrule = None
    elif has_future:
        store_item.rrule.count = None
        store_item.rrule.until = _compute_truncation_until(split_dt, dtstart)


def _promote_earliest_rdate(
    store_item: Event | Todo,
    tzinfo: datetime.tzinfo | None,
) -> datetime.date | datetime.datetime:
    """Promote the earliest surviving RDATE to DTSTART, preserving duration."""
    earliest_idx = min(
        range(len(store_item.rdate)),
        key=lambda i: _comparable_instant(_rdate_start(store_item.rdate[i]), tzinfo),
    )
    new_start = _rdate_start(store_item.rdate.pop(earliest_idx))
    dur = store_item.computed_duration
    store_item.dtstart = new_start
    if isinstance(store_item, Event) and store_item.dtend:
        store_item.dtend = new_start + dur
    elif isinstance(store_item, Todo) and store_item.due:
        store_item.due = new_start + dur
    return new_start


def _truncate_item_before(
    store_item: Event | Todo,
    dtstart: datetime.date | datetime.datetime,
    split_dt: datetime.date | datetime.datetime,
) -> None:
    """Truncate a recurring item's RRULE, RDATE, and EXDATE strictly before split_dt.

    Called by THIS_AND_FUTURE deletes (and splits) to cut a series off at
    split_dt while keeping every earlier occurrence intact. Because a series
    can combine RRULE, RDATEs (even before DTSTART), and EXDATEs, truncating
    requires capping the RRULE, dropping RDATEs at/after split_dt, promoting
    any surviving earlier RDATE if DTSTART itself was removed, and pruning
    EXDATEs that no longer refer to surviving occurrences.
    """
    tzinfo = dtstart.tzinfo if isinstance(dtstart, datetime.datetime) else None
    split_norm = _comparable_instant(split_dt, tzinfo)

    _truncate_rrule_before(store_item, dtstart, split_dt, split_norm, tzinfo)

    if store_item.rdate:
        store_item.rdate = [
            rd
            for rd in store_item.rdate
            if _comparable_instant(_rdate_start(rd), tzinfo) < split_norm
        ]

    # If DTSTART itself was deleted while earlier RDATEs survive, promote the
    # earliest surviving RDATE so the deleted DTSTART does not stay on timeline.
    if _comparable_instant(dtstart, tzinfo) >= split_norm and store_item.rdate:
        dtstart = _promote_earliest_rdate(store_item, tzinfo)

    if store_item.exdate:
        if _is_recurring(store_item):
            store_item.exdate = _prune_invalid_exdates(
                store_item.exdate,
                store_item.rrule,
                store_item.rdate,
                dtstart,
            )
        else:
            store_item.exdate = []


def _link_split_segments(
    original: Event | Todo,
    new_segment: Event | Todo,
    new_uid: str,
) -> None:
    """Link a split series via RELTYPE=NEXT (original -> new) and RELTYPE=FIRST.

    If original already had a NEXT link (re-splitting an earlier segment), that
    NEXT link is transferred to new_segment so the chain order is preserved.
    """
    inherited = [
        rel
        for rel in new_segment.related_to
        if rel.reltype not in (RelationshipType.NEXT, RelationshipType.FIRST)
    ]
    old_next = [
        rel for rel in original.related_to if rel.reltype == RelationshipType.NEXT
    ]
    first_uid = next(
        (
            rel.uid
            for rel in original.related_to
            if rel.reltype == RelationshipType.FIRST and rel.uid
        ),
        original.uid,
    )
    original.related_to = [
        rel for rel in original.related_to if rel.reltype != RelationshipType.NEXT
    ] + [RelatedTo(uid=new_uid, reltype=RelationshipType.NEXT)]
    new_segment.related_to = [
        *inherited,
        *old_next,
        RelatedTo(uid=first_uid, reltype=RelationshipType.FIRST),
    ]


class GenericStore(Generic[_T]):
    """A store manages the lifecycle of items on a Calendar."""

    def __init__(
        self,
        items: list[_T],
        timezones: list[Timezone],
        exc: type[StoreError],
        dtstamp_fn: Callable[[], datetime.datetime] = lambda: dtstamp_factory(),
        tzinfo: datetime.tzinfo | None = None,
        uid_fn: Callable[[], str] | None = None,
    ):
        """Initialize the EventStore."""
        self._items = items
        self._timezones = timezones
        self._exc = exc
        self._dtstamp_fn = dtstamp_fn
        self._tzinfo = tzinfo or local_timezone()
        self._uid_fn = uid_fn

    def _resolve_split_uid(self, item: _T) -> str:
        """Return a unique UID for a newly forked THIS_AND_FUTURE segment."""
        existing = {existing_item.uid for existing_item in self._items}
        if self._uid_fn is not None:
            candidate = self._uid_fn()
            if not candidate or candidate in existing:
                raise self._exc(
                    f"Split UID {candidate!r} is invalid or already exists"
                )
            return candidate
        if item.uid and item.uid not in existing:
            return item.uid
        return uid_factory()

    def add(self, item: _T) -> _T:
        """Add the specified item to the calendar.

        This will handle assigning modification dates, sequence numbers, etc
        if those fields are unset.

        The store will ensure the `ical.calendar.Calendar` has the necessary
        `ical.timezone.Timezone` needed to fully specify the time information
        when encoded.
        """
        update: dict[str, Any] = {}
        if not item.created:
            update["created"] = item.dtstamp
        if item.sequence is None:
            update["sequence"] = 0
        if isinstance(item, Todo) and not item.dtstart:
            if item.due:
                update["dtstart"] = item.due - datetime.timedelta(days=1)
            else:
                update["dtstart"] = datetime.datetime.now(tz=self._tzinfo)
        if (
            isinstance(item, Todo)
            and not item.completed
            and item.status == TodoStatus.COMPLETED
        ):
            update["completed"] = item.dtstamp
        new_item = cast(_T, item.copy_and_validate(update=update))

        _LOGGER.debug("Adding item: %s", new_item)
        self._ensure_timezone(new_item.dtstart)
        if isinstance(new_item, Event) and new_item.dtend:
            self._ensure_timezone(new_item.dtend)
        elif isinstance(new_item, Todo) and new_item.due:
            self._ensure_timezone(new_item.due)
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
        self._delete(
            uid,
            recurrence_id=recurrence_id,
            recurrence_range=recurrence_range,
            cascade=True,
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

    def _purge_future_overrides(
        self,
        uid: str,
        master: _T,
        dtstart: datetime.date | datetime.datetime,
        recurrence_id: str,
    ) -> None:
        """Remove standalone overrides at/after recurrence_id and keep master valid."""
        tzinfo = dtstart.tzinfo if isinstance(dtstart, datetime.datetime) else None
        split_norm = _comparable_instant(RecurrenceId.to_value(recurrence_id), tzinfo)
        future_overrides = [
            other
            for other in self._items
            if other.uid == uid
            and other.recurrence_id is not None
            and not _is_recurring(other)
            and _comparable_instant(RecurrenceId.to_value(other.recurrence_id), tzinfo)
            >= split_norm
        ]
        for ov in future_overrides:
            self._items.remove(ov)
        # Keep master recurring if a prior override still references it so the
        # timeline suppresses master's DTSTART in favor of the override.
        if not _is_recurring(master) and any(
            other.uid == uid and other.recurrence_id is not None
            for other in self._items
        ):
            master.rdate = [dtstart]

    def _delete(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: Range = Range.NONE,
        *,
        cascade: bool = True,
    ) -> None:
        if recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE:
            # Deleting from the first instance onward removes the entire series
            # (master and all standalone overrides).
            master = self._find_master(uid)
            if (
                master is not None
                and _is_recurring(master)
                and master.dtstart is not None
                and _is_first_instance(master, master.dtstart, recurrence_id)
            ):
                recurrence_id = None

        include_exdates = (
            recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE
        )
        items_to_delete: list[_T] = [
            item
            for _, item in _match_items(
                self._items, uid, recurrence_id, include_exdates=include_exdates
            )
        ]
        if not items_to_delete:
            raise self._exc(
                f"No existing item with uid/recurrence_id: {uid}/{recurrence_id}"
            )

        for store_item in items_to_delete:
            self._apply_delete(store_item, recurrence_id, recurrence_range)

        if recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE:
            truncated_master = next(
                (item for item in items_to_delete if item.recurrence_id is None),
                None,
            )
            if truncated_master is not None and truncated_master.dtstart is not None:
                self._purge_future_overrides(
                    uid, truncated_master, truncated_master.dtstart, recurrence_id
                )

        # Cascade-delete PARENT-related children only when the entire UID is removed.
        if cascade and not any(item.uid == uid for item in self._items):
            self._cascade_delete_children(uid)

    def _cascade_delete_children(self, parent_uid: str) -> None:
        """Remove items that reference parent_uid with reltype PARENT."""
        queue = [parent_uid]
        while queue:
            current_uid = queue.pop(0)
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
                self._items.remove(child)
                if child.uid is not None and not any(
                    item.uid == child.uid for item in self._items
                ):
                    queue.append(child.uid)

    def _apply_delete(
        self,
        store_item: _T,
        recurrence_id: str | None = None,
        recurrence_range: Range = Range.NONE,
    ) -> None:
        # Deleting all instances in the series, a standalone override, or the
        # first instance of a recurring segment with Range.THIS_AND_FUTURE.
        if (
            not recurrence_id
            or not _is_recurring(store_item)
            or not store_item.dtstart
            or (
                recurrence_range == Range.THIS_AND_FUTURE
                and _is_first_instance(store_item, store_item.dtstart, recurrence_id)
            )
        ):
            self._items.remove(store_item)
            return

        if recurrence_range == Range.NONE:
            # A single recurrence instance is removed. Add an exclusion to
            # the event.
            exdate = _align_recurrence_id_value(recurrence_id, store_item.dtstart)
            store_item.exdate.append(exdate)
            now = self._dtstamp_fn()
            store_item.dtstamp = now
            store_item.last_modified = now
            store_item.sequence = (
                (store_item.sequence + 1) if store_item.sequence else 1
            )
            return

        split_dt = _parse_rid_with_default_tz(recurrence_id, store_item.dtstart)
        _truncate_item_before(store_item, store_item.dtstart, split_dt)
        now = self._dtstamp_fn()
        store_item.dtstamp = now
        store_item.last_modified = now
        store_item.sequence = (store_item.sequence + 1) if store_item.sequence else 1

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
        when encoded.
        """
        if recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE:
            # Editing from the first instance onward is equivalent to editing
            # the entire series in place (no split needed).
            master = self._find_master(uid)
            if (
                master is not None
                and _is_recurring(master)
                and master.dtstart is not None
                and _is_first_instance(master, master.dtstart, recurrence_id)
            ):
                recurrence_id = None

        include_exdates = (
            recurrence_id is not None and recurrence_range == Range.THIS_AND_FUTURE
        )
        items_to_edit: list[tuple[int, _T]] = [
            (store_idx, store_itm)
            for store_idx, store_itm in _match_items(
                self._items, uid, recurrence_id, include_exdates=include_exdates
            )
        ]
        if not items_to_edit:
            raise self._exc(
                f"No existing item with uid/recurrence_id: {uid}/{recurrence_id}"
            )

        if recurrence_id is None:
            # Whole-series edit targets the master component (recurrence_id is None);
            # standalone overrides are preserved if still valid (MASTER_ONLY) or pruned
            # if invalidated by the schedule/type change (PRUNE_INVALID).
            master_match = next(
                ((idx, itm) for idx, itm in items_to_edit if itm.recurrence_id is None),
                None,
            )
            if master_match is not None:
                items_to_edit = [master_match]
        elif recurrence_range == Range.NONE:
            # Prefer an existing standalone override over the master series so
            # re-editing an override updates it in place without creating duplicates.
            existing_override = next(
                (
                    (idx, itm)
                    for idx, itm in items_to_edit
                    if itm.recurrence_id is not None and not _is_recurring(itm)
                ),
                None,
            )
            if existing_override is not None:
                items_to_edit = [existing_override]
            else:
                items_to_edit = [items_to_edit[0]]
        else:
            # THIS_AND_FUTURE targets the recurring master (not a standalone override
            # that happens to sit at the split point).
            recurring_match = next(
                ((idx, itm) for idx, itm in items_to_edit if _is_recurring(itm)),
                items_to_edit[0],
            )
            items_to_edit = [recurring_match]

        for store_index, store_item in items_to_edit:
            self._apply_edit(
                store_index, store_item, item, recurrence_id, recurrence_range
            )

    def _apply_edit(
        self,
        store_index: int,
        store_item: _T,
        item: _T,
        recurrence_id: str | None = None,
        recurrence_range: Range = Range.NONE,
    ) -> None:
        update = _prepare_update(store_item, item, recurrence_id, recurrence_range)
        split_uid: str | None = None
        if (
            recurrence_id
            and recurrence_range == Range.THIS_AND_FUTURE
            and _is_recurring(store_item)
        ):
            split_uid = self._resolve_split_uid(item)
            update["uid"] = split_uid
            # Strip legacy dual-EXDATE entries whose companion overrides at/after
            # the split point will be discarded, so those occurrences aren't lost.
            if (
                update.get("exdate")
                and store_item.dtstart is not None
                and "exdate" not in item.model_fields_set
            ):
                tzinfo = (
                    store_item.dtstart.tzinfo
                    if isinstance(store_item.dtstart, datetime.datetime)
                    else None
                )
                split_norm = _comparable_instant(
                    _parse_rid_with_default_tz(recurrence_id, store_item.dtstart),
                    tzinfo,
                )
                discarded_ov_instants = {
                    _comparable_instant(
                        RecurrenceId.to_value(other.recurrence_id), tzinfo
                    )
                    for other in self._items
                    if other.uid == store_item.uid
                    and other.recurrence_id is not None
                    and not _is_recurring(other)
                    and _comparable_instant(
                        RecurrenceId.to_value(other.recurrence_id), tzinfo
                    )
                    >= split_norm
                }
                if discarded_ov_instants:
                    update["exdate"] = [
                        ex
                        for ex in update["exdate"]
                        if _comparable_instant(ex, tzinfo) not in discarded_ov_instants
                    ]
        if recurrence_id and recurrence_range == Range.NONE:
            # Changing the recurrence rule of a single item in the middle of the series
            # is not allowed. It is allowed to convert a single instance item to recurring.
            if item.rrule and store_item.rrule:
                if item.rrule.as_rrule_str() != store_item.rrule.as_rrule_str():
                    raise self._exc(
                        f"Can't update single instance with rrule (rrule={item.rrule})"
                    )
                item.rrule = None

        # Make a deep copy since deletion may update this objects recurrence rules
        new_item = cast(_T, store_item.copy_and_validate(update=update))
        if (
            recurrence_id
            and new_item.rrule
            and new_item.rrule.count
            and store_item.dtstart
        ):
            # The recurring item count needs to skip any items that
            # come before the start of the new item. Use a RulesetIterable
            # to handle workarounds for dateutil.rrule limitations.
            dtstart: datetime.date | datetime.datetime = update["dtstart"]
            ruleset = RulesetIterable(
                store_item.dtstart,
                [new_item.rrule.as_rrule(store_item.dtstart)],
                [],
                [],
            )
            for dtvalue in ruleset:
                if dtvalue >= dtstart:
                    break
                new_item.rrule.count = new_item.rrule.count - 1

        self._ensure_timezone(new_item.dtstart)
        if isinstance(new_item, Event) and new_item.dtend:
            self._ensure_timezone(new_item.dtend)
        elif isinstance(new_item, Todo) and new_item.due:
            self._ensure_timezone(new_item.due)

        # Clean up EXDATE entries that are no longer valid occurrences of the recurrence rule
        if new_item.exdate:
            if _is_recurring(new_item):
                new_item.exdate = _prune_invalid_exdates(
                    new_item.exdate, new_item.rrule, new_item.rdate, new_item.dtstart
                )
            else:
                new_item.exdate = []

        # Single-instance edits (Range.NONE):
        # - Editing an existing override replaces it in place.
        # - Forking a new override from a recurring master uses RFC_OVERRIDE_ONLY
        #   (insert the override without adding an EXDATE to the master).
        if recurrence_id and recurrence_range == Range.NONE:
            if store_item.recurrence_id is not None and not _is_recurring(store_item):
                self._items[store_index] = new_item
            else:
                self._items.insert(store_index, new_item)
            return

        # Whole-series edit (recurrence_id is None): update the master in place,
        # keep valid standalone overrides untouched (MASTER_ONLY), and prune
        # overrides that are no longer valid occurrences (PRUNE_INVALID).
        if recurrence_id is None and store_item.recurrence_id is None:
            self._items[store_index] = new_item
            invalid_overrides = [
                other
                for other in self._items
                if other is not new_item
                and other.uid == new_item.uid
                and other.recurrence_id is not None
                and not _is_override_valid_for_master(other, new_item)
            ]
            for ov in invalid_overrides:
                self._items.remove(ov)
            return

        # Editing a THIS_AND_FUTURE range splits the series: truncate the
        # original segment before recurrence_id, link NEXT/FIRST relations,
        # and insert the new recurring segment with a fresh UID.
        self._delete(
            store_item.uid,
            recurrence_id=recurrence_id,
            recurrence_range=recurrence_range,
            cascade=False,
        )
        if store_item in self._items and split_uid is not None:
            _link_split_segments(store_item, new_item, split_uid)
            self._items.insert(self._items.index(store_item), new_item)
        else:
            self._items.insert(min(store_index, len(self._items)), new_item)

    def _ensure_timezone(
        self, dtvalue: datetime.datetime | datetime.date | None
    ) -> None:
        if (
            new_timezone := _ensure_timezone(dtvalue, self._timezones, self._exc)
        ) is not None:
            self._timezones.append(new_timezone)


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
        dtstamp_fn: Callable[[], datetime.datetime] = lambda: dtstamp_factory(),
        uid_fn: Callable[[], str] | None = None,
    ):
        """Initialize the EventStore."""
        super().__init__(
            calendar.events,
            calendar.timezones,
            EventStoreError,
            dtstamp_fn,
            tzinfo=None,
            uid_fn=uid_fn,
        )


class TodoStore(GenericStore[Todo]):
    """A To-do store manages the lifecycle of to-dos on a Calendar."""

    def __init__(
        self,
        calendar: Calendar,
        tzinfo: datetime.tzinfo | None = None,
        dtstamp_fn: Callable[[], datetime.datetime] = lambda: dtstamp_factory(),
        uid_fn: Callable[[], str] | None = None,
    ):
        """Initialize the TodoStore."""
        super().__init__(
            calendar.todos,
            calendar.timezones,
            TodoStoreError,
            dtstamp_fn,
            tzinfo=tzinfo,
            uid_fn=uid_fn,
        )
        self._calendar = calendar

    def todo_list(self, dtstart: datetime.datetime | None = None) -> Iterable[Todo]:
        """Return a list of all todos on the calendar.

        This view accounts for recurring todos.
        """
        return todo_list_view(self._calendar.todos, dtstart)
