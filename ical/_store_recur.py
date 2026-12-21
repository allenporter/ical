"""Internal recurrence, temporal, and schedule helpers for EventStore and TodoStore."""

from __future__ import annotations

from collections.abc import Generator
import datetime
from enum import Enum, auto
import logging
from typing import Any, TypeVar

from .event import Event
from .exceptions import StoreError
from .iter import as_rrule, resolve_dst_gap
from .timezone import Timezone
from .todo import Todo
from .types import Period, Recur, RecurrenceId, RelatedTo, RelationshipType
from .tzif.timezoneinfo import TimezoneInfoError
from .util import normalize_datetime

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T", bound="Event | Todo")

# We won't be able to edit dates more than 100 years in the future, but this
# should be sufficient for most use cases.
_MAX_SCAN_DATE = datetime.date.today() + datetime.timedelta(days=365 * 100)


class TemporalClass(Enum):
    """Temporal value / timezone category for RFC 5545 parity checks."""

    DATE = auto()
    FLOATING = auto()
    AWARE = auto()


def tzinfo_of(
    val: datetime.date | datetime.datetime | None,
) -> datetime.tzinfo | None:
    """Return tzinfo for a datetime, or None for a date or None."""
    return val.tzinfo if isinstance(val, datetime.datetime) else None


def temporal_class(val: datetime.date | datetime.datetime) -> TemporalClass:
    """Classify a date/datetime as DATE, FLOATING, or AWARE."""
    if not isinstance(val, datetime.datetime):
        return TemporalClass.DATE
    return TemporalClass.FLOATING if val.tzinfo is None else TemporalClass.AWARE


def is_recurring(item: Event | Todo) -> bool:
    """Return True if the component defines a recurrence set via RRULE or RDATE."""
    return bool(item.rrule or item.rdate)


def rdate_start(
    val: datetime.date | datetime.datetime | Period,
) -> datetime.date | datetime.datetime:
    """Return the start date/datetime of an RDATE entry."""
    return val.start if isinstance(val, Period) else val


def collect_missing_timezones(
    item: Event | Todo,
    timezones: list[Timezone],
    exc: type[StoreError],
) -> list[Timezone]:
    """Resolve all VTIMEZONEs needed for item without mutating timezones.

    Inspects dtstart, dtend/due, recurrence_id, rdate, and exdate so every
    referenced TZID is covered (RFC 5545 §3.2.19) and any lookup failure
    raises before the caller commits changes to calendar.timezones.
    """
    candidates: list[datetime.datetime | datetime.date | None] = [item.dtstart]
    if isinstance(item, Event):
        candidates.append(item.dtend)
    else:
        candidates.append(item.due)
    if item.recurrence_id is not None:
        candidates.append(RecurrenceId.to_value(item.recurrence_id))
    candidates.extend(rdate_start(rd) for rd in item.rdate)
    candidates.extend(item.exdate)

    seen_ids = {tz.tz_id for tz in timezones}
    added: list[Timezone] = []
    for dtvalue in candidates:
        if (
            not isinstance(dtvalue, datetime.datetime)
            or not dtvalue.tzinfo
            or dtvalue.tzinfo == datetime.UTC
        ):
            continue
        key = str(dtvalue.tzinfo)
        if key in seen_ids:
            continue
        try:
            added.append(Timezone.from_tzif(key))
        except TimezoneInfoError as err:
            raise exc(f"No timezone information available for event: {key}") from err
        seen_ids.add(key)
    return added


def parse_rid_with_default_tz(
    recurrence_id: str,
    ref_dtstart: datetime.date | datetime.datetime | None,
) -> datetime.date | datetime.datetime:
    """Parse recurrence_id and attach ref_dtstart's tzinfo if naive.

    Already-aware values (UTC or explicit TZID) are returned in their original
    timezone to avoid lossy zone re-conversion on ambiguous fall-back DST times.
    """
    rid_val = RecurrenceId.to_value(recurrence_id)
    ref_tz = tzinfo_of(ref_dtstart)
    if isinstance(rid_val, datetime.datetime):
        if rid_val.tzinfo is None and ref_tz is not None:
            rid_val = rid_val.replace(tzinfo=ref_tz)
        return resolve_dst_gap(rid_val)
    return rid_val


def align_recurrence_id_value(
    recurrence_id: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> datetime.datetime | datetime.date:
    """Parse a recurrence_id and align its timezone with the series DTSTART."""
    rid_val = parse_rid_with_default_tz(recurrence_id, ref_dtstart)
    ref_tz = tzinfo_of(ref_dtstart)
    if (
        isinstance(rid_val, datetime.datetime)
        and rid_val.tzinfo is not None
        and ref_tz is not None
    ):
        return rid_val.astimezone(ref_tz)
    return rid_val


def _same_temporal(
    left: datetime.date | datetime.datetime,
    right: datetime.date | datetime.datetime,
) -> bool:
    """Compare two dates/datetimes by UTC instant when aware (honoring PEP 495 fold)."""
    if isinstance(left, datetime.datetime) and isinstance(right, datetime.datetime):
        if left.tzinfo is not None and right.tzinfo is not None:
            return left.astimezone(datetime.UTC) == right.astimezone(datetime.UTC)
        return left == right
    return left == right


def aligned_recurrence_id(
    recurrence_id: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> RecurrenceId:
    """Build a RecurrenceId preserving the series DTSTART value type and TZID.

    For ambiguous fall-back ``fold=1`` occurrences, normalizes to UTC so the
    stored RECURRENCE-ID uniquely distinguishes ``fold=1`` from ``fold=0``.
    """
    aligned = align_recurrence_id_value(recurrence_id, ref_dtstart)
    if (
        isinstance(aligned, datetime.datetime)
        and aligned.tzinfo is not None
        and aligned.fold == 1
        and aligned.utcoffset() != aligned.replace(fold=0).utcoffset()
    ):
        aligned = aligned.astimezone(datetime.UTC)
    return RecurrenceId.__parse_property_value__(aligned)


def recurrence_id_matches(
    item_rid: str,
    query_rid: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> bool:
    """Return True if two recurrence IDs refer to the same occurrence."""
    if item_rid == query_rid:
        return True
    return _same_temporal(
        align_recurrence_id_value(item_rid, ref_dtstart),
        align_recurrence_id_value(query_rid, ref_dtstart),
    )


def comparable_instant(
    val: datetime.date | datetime.datetime,
    tzinfo: datetime.tzinfo | None = None,
) -> datetime.datetime:
    """Normalize date/datetime for comparison, converting aware values to UTC."""
    norm = normalize_datetime(val, tzinfo=tzinfo)
    if norm.tzinfo is not None:
        return norm.astimezone(datetime.UTC)
    return norm


def _align_until_for_dtstart(
    rrule: Recur,
    old_dtstart: datetime.date | datetime.datetime | None,
    new_dtstart: datetime.date | datetime.datetime,
) -> Recur:
    """Realign RRULE UNTIL value type/awareness when DTSTART changes temporal class."""
    if rrule.until is None:
        return rrule
    new_cls = temporal_class(new_dtstart)
    until = rrule.until
    if new_cls == TemporalClass.DATE:
        new_until: datetime.date | datetime.datetime = (
            until.date() if isinstance(until, datetime.datetime) else until
        )
    elif new_cls == TemporalClass.FLOATING:
        if isinstance(until, datetime.datetime):
            old_tz = tzinfo_of(old_dtstart)
            if until.tzinfo is not None and old_tz is not None:
                until = until.astimezone(old_tz)
            new_until = until.replace(tzinfo=None)
        else:
            new_until = datetime.datetime.combine(until, datetime.time(23, 59, 59))
    else:  # TemporalClass.AWARE
        assert isinstance(new_dtstart, datetime.datetime)
        assert new_dtstart.tzinfo is not None
        if isinstance(until, datetime.datetime):
            if until.tzinfo is None:
                until = until.replace(tzinfo=new_dtstart.tzinfo)
            new_until = until.astimezone(datetime.UTC)
        else:
            new_until = datetime.datetime.combine(
                until, datetime.time(23, 59, 59), tzinfo=datetime.UTC
            )
    return rrule.model_copy(update={"until": new_until})


def _elapsed_duration(
    store_item: Event | Todo,
    end: datetime.datetime | datetime.date,
) -> datetime.timedelta:
    """Return elapsed duration, using UTC instants for aware datetimes across DST."""
    start = store_item.dtstart
    if (
        isinstance(start, datetime.datetime)
        and isinstance(end, datetime.datetime)
        and start.tzinfo is not None
        and end.tzinfo is not None
    ):
        return end.astimezone(datetime.UTC) - start.astimezone(datetime.UTC)
    return store_item.computed_duration


def _add_elapsed_duration(
    dtstart: datetime.datetime | datetime.date,
    duration: datetime.timedelta,
) -> datetime.datetime | datetime.date:
    """Add duration in UTC for aware datetimes so end never lands in a DST gap."""
    if isinstance(dtstart, datetime.datetime) and dtstart.tzinfo is not None:
        return (dtstart.astimezone(datetime.UTC) + duration).astimezone(dtstart.tzinfo)
    return dtstart + duration


def shift_end_or_due(
    store_item: Event | Todo,
    dtstart: datetime.datetime | datetime.date,
    partial_update: dict[str, Any],
) -> dict[str, Any]:
    """Return dtend/due update aligned to dtstart using store_item's duration."""
    if (
        isinstance(store_item, Event)
        and store_item.dtend
        and "dtend" not in partial_update
        and "duration" not in partial_update
    ):
        duration = _elapsed_duration(store_item, store_item.dtend)
        return {"dtend": _add_elapsed_duration(dtstart, duration)}
    if (
        isinstance(store_item, Todo)
        and store_item.due
        and "due" not in partial_update
        and "duration" not in partial_update
    ):
        duration = _elapsed_duration(store_item, store_item.due)
        return {"due": _add_elapsed_duration(dtstart, duration)}
    return {}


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
        return True
    if item.recurrence_id and recurrence_id_matches(
        item.recurrence_id, recurrence_id, ref_dtstart or item.dtstart
    ):
        _LOGGER.debug("Matched exact recurrence_id: %s", item)
        return True
    _LOGGER.debug(
        "Expanding item %s %s to look for match of %s", uid, item.dtstart, recurrence_id
    )
    dtstart = align_recurrence_id_value(recurrence_id, item.dtstart)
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
        if _same_temporal(dt, dtstart):
            _LOGGER.debug("Found expanded recurrence_id: %s", dt)
            return True
    return False


def match_items(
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


def prune_invalid_exdates(
    exdate: list[datetime.date | datetime.datetime],
    rrule: Recur | None,
    rdate: list[datetime.date | datetime.datetime | Period],
    dtstart: datetime.date | datetime.datetime | None,
) -> list[datetime.date | datetime.datetime]:
    """Remove EXDATE values that are no longer valid recurrence occurrences."""
    if not dtstart or not (occurrences_iter := as_rrule(rrule, rdate, [], dtstart)):
        return exdate

    tzinfo = tzinfo_of(dtstart)
    exdate_instants = [comparable_instant(ex, tzinfo) for ex in exdate]
    max_exdate_instant = max(exdate_instants)
    allowed_occurrences = set()
    for occ in occurrences_iter:
        occ_instant = comparable_instant(occ, tzinfo)
        if occ_instant > max_exdate_instant:
            break
        allowed_occurrences.add(occ_instant)

    return [
        ex
        for ex, inst in zip(exdate, exdate_instants, strict=True)
        if inst in allowed_occurrences
    ]


def is_override_valid_for_master(
    override: Event | Todo,
    master: Event | Todo,
) -> bool:
    """Return True if a standalone override still matches an occurrence of master."""
    if not override.recurrence_id or not master.dtstart or not is_recurring(master):
        return False
    raw_rid_val = RecurrenceId.to_value(override.recurrence_id)
    if temporal_class(raw_rid_val) != temporal_class(master.dtstart):
        return False
    tzinfo = tzinfo_of(master.dtstart)
    target = comparable_instant(
        align_recurrence_id_value(override.recurrence_id, master.dtstart), tzinfo
    )
    # Check against the raw candidate set (ignoring master.exdate) so legacy
    # dual-EXDATE overrides remain valid across whole-series metadata edits.
    for dt in as_rrule(master.rrule, master.rdate, [], master.dtstart) or ():
        occ_instant = comparable_instant(dt, tzinfo)
        if occ_instant == target:
            return True
        if occ_instant > target:
            break
    return False


def is_first_instance(
    item: Event | Todo,
    dtstart: datetime.date | datetime.datetime,
    recurrence_id: str,
) -> bool:
    """Return True if recurrence_id matches the earliest candidate of item."""
    target = parse_rid_with_default_tz(recurrence_id, dtstart)
    candidates = as_rrule(item.rrule, item.rdate, [], dtstart)
    first = next(iter(candidates), None) if candidates is not None else None
    tzinfo = tzinfo_of(dtstart)
    return (
        first is not None
        and temporal_class(target) == temporal_class(dtstart)
        and comparable_instant(target, tzinfo) == comparable_instant(first, tzinfo)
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
        if tzinfo_of(dtstart) is not None:
            return split_dt.astimezone(datetime.UTC) - datetime.timedelta(seconds=1)
        return split_dt - datetime.timedelta(seconds=1)
    return split_dt - datetime.timedelta(days=1)


def _truncate_rrule_before(
    rrule: Recur | None,
    dtstart: datetime.date | datetime.datetime,
    split_dt: datetime.date | datetime.datetime,
    split_norm: datetime.datetime,
    tzinfo: datetime.tzinfo | None,
) -> Recur | None:
    """Return rrule capped strictly before split_dt, without mutating rrule.

    Used during THIS_AND_FUTURE deletes so the recurrence rule stops generating
    occurrences at or after split_dt without producing an invalid rule or
    needlessly rewriting rules that already ended earlier:
    - If no RRULE occurrence falls before split_dt (e.g., only an earlier RDATE
      survives), return None rather than an invalid UNTIL < DTSTART.
    - If RRULE crosses split_dt, replace COUNT with UNTIL just before split_dt.
    - If RRULE already ends strictly before split_dt, return it unchanged.
    """
    if rrule is None:
        return None
    has_prior = False
    has_future = False
    for dt in as_rrule(rrule, [], [], dtstart) or ():
        if comparable_instant(dt, tzinfo) < split_norm:
            has_prior = True
        else:
            has_future = True
            break
    if not has_prior:
        return None
    if has_future:
        return rrule.model_copy(
            update={
                "count": None,
                "until": _compute_truncation_until(split_dt, dtstart),
            }
        )
    return rrule


def _promote_earliest_rdate(
    store_item: Event | Todo,
    surviving_rdates: list[datetime.date | datetime.datetime | Period],
    tzinfo: datetime.tzinfo | None,
) -> tuple[
    datetime.date | datetime.datetime,
    list[datetime.date | datetime.datetime | Period],
    dict[str, Any],
]:
    """Return (new_dtstart, remaining_rdates, updates) promoting earliest RDATE."""
    earliest_idx = min(
        range(len(surviving_rdates)),
        key=lambda i: comparable_instant(rdate_start(surviving_rdates[i]), tzinfo),
    )
    remaining = [rd for idx, rd in enumerate(surviving_rdates) if idx != earliest_idx]
    new_start = rdate_start(surviving_rdates[earliest_idx])
    if (
        isinstance(new_start, datetime.datetime)
        and new_start.tzinfo is not None
        and tzinfo is not None
    ):
        new_start = new_start.astimezone(tzinfo)
    dur = store_item.computed_duration
    updates: dict[str, Any] = {"dtstart": new_start, "rdate": remaining}
    if isinstance(store_item, Event) and store_item.dtend:
        updates["dtend"] = _add_elapsed_duration(new_start, dur)
    elif isinstance(store_item, Todo) and store_item.due:
        updates["due"] = _add_elapsed_duration(new_start, dur)
    return new_start, remaining, updates


def truncate_item_before(
    store_item: Event | Todo,
    dtstart: datetime.date | datetime.datetime,
    split_dt: datetime.date | datetime.datetime,
) -> dict[str, Any]:
    """Return field updates truncating RRULE, RDATE, and EXDATE before split_dt.

    Called by THIS_AND_FUTURE deletes (and splits) to cut a series off at
    split_dt while keeping every earlier occurrence intact. Because a series
    can combine RRULE, RDATEs (even before DTSTART), and EXDATEs, truncating
    requires capping the RRULE, dropping RDATEs at/after split_dt, promoting
    any surviving earlier RDATE if DTSTART itself was removed, and pruning
    EXDATEs that no longer refer to surviving occurrences.
    """
    tzinfo = tzinfo_of(dtstart)
    split_norm = comparable_instant(split_dt, tzinfo)
    updates: dict[str, Any] = {}

    new_rrule = _truncate_rrule_before(
        store_item.rrule, dtstart, split_dt, split_norm, tzinfo
    )
    if new_rrule != store_item.rrule:
        updates["rrule"] = new_rrule

    new_rdate = list(store_item.rdate)
    if store_item.rdate:
        new_rdate = [
            rd
            for rd in store_item.rdate
            if comparable_instant(rdate_start(rd), tzinfo) < split_norm
        ]
        updates["rdate"] = new_rdate

    # If DTSTART itself was deleted while earlier RDATEs survive, promote the
    # earliest surviving RDATE so the deleted DTSTART does not stay on timeline.
    new_dtstart = dtstart
    if comparable_instant(dtstart, tzinfo) >= split_norm and new_rdate:
        new_dtstart, new_rdate, promo_updates = _promote_earliest_rdate(
            store_item, new_rdate, tzinfo
        )
        updates.update(promo_updates)

    if store_item.exdate:
        if new_rrule or new_rdate:
            updates["exdate"] = prune_invalid_exdates(
                store_item.exdate, new_rrule, new_rdate, new_dtstart
            )
        else:
            updates["exdate"] = []

    return updates


def link_split_segments(
    original: Event | Todo,
    new_segment: Event | Todo,
    new_uid: str,
) -> tuple[list[RelatedTo], list[RelatedTo]]:
    """Return (original_related_to, new_segment_related_to) for a split chain.

    Links original --NEXT--> new_uid and new_segment --FIRST--> first_uid.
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
    original_rels = [
        rel for rel in original.related_to if rel.reltype != RelationshipType.NEXT
    ] + [RelatedTo(uid=new_uid, reltype=RelationshipType.NEXT)]
    new_rels = [
        *inherited,
        *old_next,
        RelatedTo(uid=first_uid, reltype=RelationshipType.FIRST),
    ]
    return original_rels, new_rels


def remaining_rrule_count(
    rrule: Recur,
    dtstart: datetime.date | datetime.datetime,
    split_norm: datetime.datetime,
) -> int:
    """Return remaining COUNT for an inherited RRULE after a THIS_AND_FUTURE split.

    Counts RRULE candidates strictly before split_norm (ignoring EXDATE and RDATE)
    so rescheduling the split occurrence to a later or earlier time preserves the
    total RRULE candidate count.
    """
    assert rrule.count is not None
    tzinfo = tzinfo_of(dtstart)
    prior = 0
    for dt in as_rrule(rrule, [], [], dtstart) or ():
        if comparable_instant(dt, tzinfo) < split_norm:
            prior += 1
        else:
            break
    return max(1, rrule.count - prior)


def _wall_clock_delta(
    old_dt: datetime.date | datetime.datetime,
    new_dt: datetime.date | datetime.datetime,
) -> datetime.timedelta:
    """Return the local wall-clock difference between two same-class temporals."""
    if isinstance(old_dt, datetime.datetime) and isinstance(new_dt, datetime.datetime):
        return new_dt.replace(tzinfo=None) - old_dt.replace(tzinfo=None)
    assert not isinstance(old_dt, datetime.datetime)
    assert not isinstance(new_dt, datetime.datetime)
    return new_dt - old_dt


def _shift_temporal_wall_clock(
    val: datetime.date | datetime.datetime,
    delta: datetime.timedelta,
    old_tz: datetime.tzinfo | None,
    new_tz: datetime.tzinfo | None,
) -> datetime.date | datetime.datetime:
    """Shift a date or datetime by delta in local wall-clock coordinates."""
    if isinstance(val, datetime.datetime):
        if val.tzinfo is not None and old_tz is not None:
            local_naive = val.astimezone(old_tz).replace(tzinfo=None)
        else:
            local_naive = val.replace(tzinfo=None)
        shifted = local_naive + delta
        if new_tz is not None:
            return resolve_dst_gap(shifted.replace(tzinfo=new_tz))
        return shifted
    return val + delta


def _shift_rdate_wall_clock(
    val: datetime.date | datetime.datetime | Period,
    delta: datetime.timedelta,
    old_tz: datetime.tzinfo | None,
    new_tz: datetime.tzinfo | None,
) -> datetime.date | datetime.datetime | Period:
    """Shift an RDATE entry (date, datetime, or Period) in wall-clock time."""
    if isinstance(val, Period):
        new_start = _shift_temporal_wall_clock(val.start, delta, old_tz, new_tz)
        assert isinstance(new_start, datetime.datetime)
        updates: dict[str, Any] = {"start": new_start}
        if val.end is not None:
            updates["end"] = _shift_temporal_wall_clock(val.end, delta, old_tz, new_tz)
        return val.model_copy(update=updates)
    return _shift_temporal_wall_clock(val, delta, old_tz, new_tz)


def reanchor_first_instance_dtstart(
    first_instance_rid: str,
    store_dtstart: datetime.date | datetime.datetime,
    patch_dtstart: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Re-anchor a first-instance THIS_AND_FUTURE shift when an RDATE precedes DTSTART.

    When the earliest occurrence is an RDATE before DTSTART, shifting that first
    slot by ``delta`` shifts DTSTART by the same wall-clock ``delta`` rather
    than pulling DTSTART back to the RDATE's date.
    """
    old_slot = align_recurrence_id_value(first_instance_rid, store_dtstart)
    if temporal_class(patch_dtstart) != temporal_class(store_dtstart) or _same_temporal(
        old_slot, store_dtstart
    ):
        return patch_dtstart
    delta = _wall_clock_delta(old_slot, patch_dtstart)
    return _shift_temporal_wall_clock(
        store_dtstart, delta, tzinfo_of(store_dtstart), tzinfo_of(patch_dtstart)
    )


def realign_schedule_for_dtstart(
    old_slot: datetime.date | datetime.datetime,
    new_dtstart: datetime.date | datetime.datetime,
    store_item: Event | Todo,
    partial_update: dict[str, Any],
    pending_update: dict[str, Any],
    *,
    shift_same_class: bool,
) -> dict[str, Any]:
    """Return updates realigning inherited UNTIL, RDATE, and EXDATE for DTSTART.

    - Across temporal classes (DATE / FLOATING / AWARE): coerce RRULE UNTIL to
      the new temporal class and clear unpatched EXDATEs.
    - Within the same temporal class (when shift_same_class=True, i.e.
      THIS_AND_FUTURE edits without an explicit RRULE): shift inherited UNTIL,
      RDATE, and EXDATE by the wall-clock delta and/or re-zone to the new tz.
    """
    eff_rrule = pending_update.get("rrule", store_item.rrule)
    if temporal_class(old_slot) != temporal_class(new_dtstart):
        if isinstance(eff_rrule, Recur):
            result: dict[str, Any] = {
                "rrule": _align_until_for_dtstart(eff_rrule, old_slot, new_dtstart)
            }
            if "exdate" not in partial_update and store_item.exdate:
                result["exdate"] = []
            return result
        return {}

    if not shift_same_class or "rrule" in partial_update:
        return {}
    delta = _wall_clock_delta(old_slot, new_dtstart)
    old_tz = tzinfo_of(old_slot)
    new_tz = tzinfo_of(new_dtstart)
    if not delta and old_tz == new_tz:
        return {}

    result = {}
    if isinstance(eff_rrule, Recur) and eff_rrule.until is not None:
        shifted_until = _shift_temporal_wall_clock(
            eff_rrule.until, delta, old_tz, new_tz
        )
        if isinstance(shifted_until, datetime.datetime) and new_tz is not None:
            shifted_until = shifted_until.astimezone(datetime.UTC)
        result["rrule"] = eff_rrule.model_copy(update={"until": shifted_until})

    eff_rdate = pending_update.get("rdate", store_item.rdate)
    if "rdate" not in partial_update and eff_rdate:
        result["rdate"] = [
            _shift_rdate_wall_clock(rd, delta, old_tz, new_tz) for rd in eff_rdate
        ]

    eff_exdate = pending_update.get("exdate", store_item.exdate)
    if "exdate" not in partial_update and eff_exdate:
        result["exdate"] = [
            _shift_temporal_wall_clock(ex, delta, old_tz, new_tz) for ex in eff_exdate
        ]
    return result
