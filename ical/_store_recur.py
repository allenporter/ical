"""Internal recurrence, temporal, and schedule helpers for EventStore, TodoStore, and JournalStore."""

from __future__ import annotations

from collections.abc import Generator, Sequence
import datetime
from enum import Enum, auto
from itertools import chain
import logging
from typing import Any, TypeVar

from .availability import Availability
from .calendar import Calendar
from .component import adjust_recurrence_date
from .event import Event
from .exceptions import StoreError
from .recurrence import as_rrule, rule_is_expandable
from .rrule.ruleset import between, first_at_or_after, has_occurrence
from .journal import Journal
from .timezone import Timezone, tzinfo_tz_id
from .todo import Todo
from .types import (
    ExtraComponent,
    ExtraProperty,
    Period,
    Recur,
    RecurrenceId,
    RelatedTo,
    RelationshipType,
)
from .types.duration import add_duration
from .tzif.timezoneinfo import TimezoneInfoError
from .util import (
    comparable_in_series,
    elapsed_duration,
    resolve_dst_gap,
    shift_wall_clock,
)

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T", bound="Event | Todo | Journal")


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


def rdate_start(
    val: datetime.date | datetime.datetime | Period,
) -> datetime.date | datetime.datetime:
    """Return the start date/datetime of an RDATE entry."""
    return val.start if isinstance(val, Period) else val


def _item_tz_datetimes(
    item: Event | Todo | Journal,
) -> list[datetime.date | datetime.datetime | None]:
    """Return all date/datetime fields on a component that may carry a TZID."""
    candidates: list[datetime.date | datetime.datetime | None] = [item.dtstart]
    if isinstance(item, Event):
        candidates.append(item.dtend)
    elif isinstance(item, Todo):
        candidates.append(item.due)
    if item.recurrence_id is not None:
        candidates.append(RecurrenceId.to_value(item.recurrence_id))
    for rd in item.rdate:
        if isinstance(rd, Period):
            candidates.append(rd.start)
            candidates.append(rd.end)
        else:
            candidates.append(rd)
    candidates.extend(item.exdate)
    return candidates


def _tzids_from_extras(
    properties: Sequence[ExtraProperty],
    components: Sequence[ExtraComponent] = (),
) -> set[str]:
    """Collect TZID parameter values from unrecognized properties and components."""
    tzids: set[str] = set()
    for prop in properties:
        for param in prop.params or ():
            if param.name.upper() == "TZID":
                tzids.update(param.values)
    for comp in components:
        tzids.update(_tzids_from_extras(comp.properties, comp.components))
    return tzids


def _tzids_from_datetimes(
    values: Sequence[datetime.date | datetime.datetime | None],
) -> set[str]:
    """Return all non-UTC TZID strings referenced by date/datetime values."""
    tzids: set[str] = set()
    for dtvalue in values:
        if (
            not isinstance(dtvalue, datetime.datetime)
            or dtvalue.tzinfo is None
            or isinstance(dtvalue.tzinfo, datetime.timezone)
        ):
            continue
        tzids.add(tzinfo_tz_id(dtvalue.tzinfo))
    return tzids


def item_tzids(item: Event | Todo | Journal) -> set[str]:
    """Return all TZID strings referenced by an item's date/time fields and extras."""
    tzids = _tzids_from_extras(item.extras)
    tzids.update(_tzids_from_datetimes(_item_tz_datetimes(item)))
    for loc in item.locations:
        tzids.update(_tzids_from_extras(loc.extras))
    for res in item.structured_resources:
        tzids.update(_tzids_from_extras(res.extras))
    for part in item.participants:
        tzids.update(_tzids_from_extras(part.extras))
        for loc in part.locations:
            tzids.update(_tzids_from_extras(loc.extras))
        for res in part.structured_resources:
            tzids.update(_tzids_from_extras(res.extras))
    if isinstance(item, Event):
        for alarm in item.alarm:
            tzids.update(_tzids_from_extras(alarm.extras))
    elif isinstance(item, Todo):
        for alarm in item.alarms:
            tzids.update(_tzids_from_extras(alarm.extras))
    return tzids


def _availability_tzids(availability: Availability) -> set[str]:
    """Return all TZID strings referenced by a VAVAILABILITY and its AVAILABLE children."""
    tzids = _tzids_from_extras(availability.extras)
    candidates: list[datetime.date | datetime.datetime | None] = [
        availability.dtstart,
        availability.dtend,
    ]
    for avail in availability.available:
        tzids.update(_tzids_from_extras(avail.extras))
        candidates.extend((avail.dtstart, avail.dtend))
        if avail.recurrence_id is not None:
            candidates.append(RecurrenceId.to_value(avail.recurrence_id))
        for rd in avail.rdate:
            if isinstance(rd, Period):
                candidates.extend((rd.start, rd.end))
            else:
                candidates.append(rd)
        candidates.extend(avail.exdate)
    tzids.update(_tzids_from_datetimes(candidates))
    return tzids


def _iter_calendar_tzid_sets(calendar: Calendar) -> Generator[set[str], None, None]:
    """Lazily yield TZID sets referenced across calendar for early-exit scans."""
    if calendar.x_wr_timezone is not None:
        yield {calendar.x_wr_timezone}
    if cal_extra := _tzids_from_extras(calendar.extras, calendar.extra_components):
        yield cal_extra
    for item in chain(calendar.events, calendar.todos, calendar.journal):
        if tzids := item_tzids(item):
            yield tzids
    for avail in calendar.availability:
        if tzids := _availability_tzids(avail):
            yield tzids
    for fb in calendar.freebusy:
        if tzids := _tzids_from_extras(fb.extras):
            yield tzids
        for loc in fb.locations:
            if tzids := _tzids_from_extras(loc.extras):
                yield tzids
        for res in fb.structured_resources:
            if tzids := _tzids_from_extras(res.extras):
                yield tzids
        for part in fb.participants:
            if tzids := _tzids_from_extras(part.extras):
                yield tzids
            for loc in part.locations:
                if tzids := _tzids_from_extras(loc.extras):
                    yield tzids
            for res in part.structured_resources:
                if tzids := _tzids_from_extras(res.extras):
                    yield tzids


def find_unused_timezones(
    calendar: Calendar,
    candidate_tzids: set[str],
) -> set[str]:
    """Return the subset of candidate_tzids no longer referenced on calendar.

    Stops scanning as soon as every candidate TZID is confirmed in use.
    """
    if not candidate_tzids or not calendar.timezones:
        return set()
    remaining = candidate_tzids & {tz.tz_id for tz in calendar.timezones}
    if not remaining:
        return set()
    for used in _iter_calendar_tzid_sets(calendar):
        remaining -= used
        if not remaining:
            return set()
    return remaining


def collect_missing_timezones(
    item: Event | Todo | Journal,
    timezones: list[Timezone],
    exc: type[StoreError],
) -> list[Timezone]:
    """Return any VTIMEZONEs needed by item that are not already in timezones.

    Inspects dtstart, dtend/due, recurrence_id, rdate, and exdate so every
    referenced TZID is covered (RFC 5545 §3.2.19) and any invalid or
    unresolvable timezone raises exc before calendar.timezones is mutated.
    Custom IcsTimezoneInfo definitions are copied when absent; non-UTC
    fixed-offset datetime.timezone values raise exc.
    """
    candidates = _item_tz_datetimes(item)

    seen_ids = {tz.tz_id for tz in timezones}
    added: list[Timezone] = []
    for dtvalue in candidates:
        if (
            not isinstance(dtvalue, datetime.datetime)
            or dtvalue.tzinfo is None
            or (
                isinstance(dtvalue.tzinfo, datetime.timezone)
                and dtvalue.tzinfo == datetime.UTC
            )
        ):
            continue
        tzinfo = dtvalue.tzinfo
        key = tzinfo_tz_id(tzinfo)
        # Skip already-registered TZIDs, except fixed-offset datetime.timezone
        # which must always fail even if its name collides with a registered TZID.
        if not isinstance(tzinfo, datetime.timezone) and key and key in seen_ids:
            continue
        try:
            tz = Timezone.from_tzinfo(tzinfo)
        except TimezoneInfoError as err:
            raise exc(
                f"No timezone information available for event: {key}: {err}"
            ) from err
        added.append(tz)
        seen_ids.add(tz.tz_id)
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
    """Compare two dates/datetimes by class and UTC instant (honoring PEP 495 fold)."""
    if temporal_class(left) != temporal_class(right):
        return False
    return comparable_in_series(left, tzinfo_of(left)) == comparable_in_series(
        right, tzinfo_of(right)
    )


def aligned_recurrence_id(
    recurrence_id: str,
    ref_dtstart: datetime.datetime | datetime.date | None,
) -> RecurrenceId:
    """Build a RecurrenceId preserving the series DTSTART value type and TZID.

    For ambiguous fall-back `fold=1` occurrences, normalizes to UTC so the
    stored RECURRENCE-ID uniquely distinguishes `fold=1` from `fold=0`.
    """
    return RecurrenceId.from_value(
        align_recurrence_id_value(recurrence_id, ref_dtstart)
    )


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


def _align_until_for_dtstart(
    rrule: Recur,
    old_dtstart: datetime.date | datetime.datetime | None,
    new_dtstart: datetime.date | datetime.datetime,
) -> Recur:
    """Realign RRULE UNTIL value type/awareness when DTSTART changes temporal class."""
    if rrule.until is None:
        return rrule
    until = rrule.until
    if isinstance(until, datetime.datetime) and until.tzinfo is not None:
        new_cls = temporal_class(new_dtstart)
        if new_cls == TemporalClass.FLOATING:
            old_tz = tzinfo_of(old_dtstart)
            if old_tz is not None:
                until = until.astimezone(old_tz)
            return rrule.model_copy(update={"until": until.replace(tzinfo=None)})
        if new_cls == TemporalClass.AWARE:
            return rrule.model_copy(update={"until": until.astimezone(datetime.UTC)})
    new_until = adjust_recurrence_date(until, new_dtstart)
    return rrule.model_copy(update={"until": new_until})


def shift_end_or_due(
    store_item: Event | Todo | Journal,
    dtstart: datetime.datetime | datetime.date,
    partial_update: dict[str, Any],
) -> dict[str, Any]:
    """Return dtend/due and duration updates aligned to dtstart from store_item.

    Explicitly clears unused timing field(s) when neither the end field nor
    duration is present in partial_update so inheriting from a different
    timing source never retains a stale end or duration value.
    """
    if isinstance(store_item, Journal):
        return {}
    if isinstance(store_item, Todo):
        end_field, end_value = "due", store_item.due
    else:
        end_field, end_value = "dtend", store_item.dtend
    if end_field in partial_update or "duration" in partial_update:
        return {}
    if end_value is not None:
        return {
            end_field: add_duration(dtstart, store_item.computed_duration),
            "duration": None,
        }
    return {
        end_field: None,
        "duration": store_item.duration,
    }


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
    if rrule_iter is None:
        return False
    return has_occurrence(rrule_iter, dtstart)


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
    """Remove EXDATE values that are no longer valid recurrence occurrences.

    A rule that cannot be expanded has no occurrences to judge EXDATEs
    against, so they are all kept.
    """
    if (
        not exdate
        or not dtstart
        or (rrule is not None and not rule_is_expandable(rrule))
        or not (occurrences_iter := as_rrule(rrule, rdate, [], dtstart))
    ):
        return exdate

    tzinfo = tzinfo_of(dtstart)
    exdate_instants = [comparable_in_series(ex, tzinfo) for ex in exdate]
    min_ex = exdate[min(range(len(exdate)), key=exdate_instants.__getitem__)]
    max_ex = exdate[max(range(len(exdate)), key=exdate_instants.__getitem__)]
    allowed_occurrences = {
        comparable_in_series(occ, tzinfo)
        for occ in between(occurrences_iter, min_ex, max_ex)
    }

    return [
        ex
        for ex, inst in zip(exdate, exdate_instants, strict=True)
        if inst in allowed_occurrences
    ]


def is_override_valid_for_master(
    override: Event | Todo | Journal,
    master: Event | Todo | Journal,
) -> bool:
    """Return True if a standalone override still matches an occurrence of master."""
    if not override.recurrence_id or not master.dtstart or not master.recurring:
        return False
    raw_rid_val = RecurrenceId.to_value(override.recurrence_id)
    if temporal_class(raw_rid_val) != temporal_class(master.dtstart):
        return False
    target = align_recurrence_id_value(override.recurrence_id, master.dtstart)
    # Check against the raw candidate set (ignoring master.exdate) so legacy
    # dual-EXDATE overrides remain valid if a reschedule keeps their occurrence.
    rrule_iter = as_rrule(master.rrule, master.rdate, [], master.dtstart)
    if rrule_iter is None:
        return False
    return has_occurrence(rrule_iter, target)


def _schedule_key(
    val: datetime.date | datetime.datetime | None,
) -> (
    tuple[datetime.date | None]
    | tuple[datetime.datetime, str | None, datetime.timedelta | None]
):
    """Return a comparable value for a DTSTART or the start of an RDATE.

    `==` alone ignores the DST fold and, across time zones, the wall-clock time.
    Time zones are compared by TZID because equal ones may be different objects.
    """
    if not isinstance(val, datetime.datetime):
        return (val,)
    tzid = tzinfo_tz_id(val.tzinfo) if val.tzinfo is not None else None
    return (val.replace(tzinfo=None), tzid, val.utcoffset())


def has_same_schedule(
    old: Event | Todo | Journal,
    new: Event | Todo | Journal,
) -> bool:
    """Return True if DTSTART, RRULE, and RDATE are the same in both items."""
    old_starts = [old.dtstart, *map(rdate_start, old.rdate)]
    new_starts = [new.dtstart, *map(rdate_start, new.rdate)]
    return old.rrule == new.rrule and (
        [_schedule_key(val) for val in old_starts]
        == [_schedule_key(val) for val in new_starts]
    )


def is_first_instance(
    item: Event | Todo | Journal,
    dtstart: datetime.date | datetime.datetime,
    recurrence_id: str,
) -> bool:
    """Return True if recurrence_id matches the earliest candidate of item."""
    target = parse_rid_with_default_tz(recurrence_id, dtstart)
    candidates = as_rrule(item.rrule, item.rdate, [], dtstart)
    first = next(iter(candidates), None) if candidates is not None else None
    return first is not None and _same_temporal(target, first)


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
    if rrule is None or (rrule_iter := as_rrule(rrule, [], [], dtstart)) is None:
        return None
    first = next(iter(rrule_iter), None)
    if first is None or comparable_in_series(first, tzinfo) >= split_norm:
        return None
    if first_at_or_after(rrule_iter, split_dt) is not None:
        return rrule.model_copy(
            update={
                "count": None,
                "until": _compute_truncation_until(split_dt, dtstart),
            }
        )
    return rrule


def _promote_earliest_rdate(
    store_item: Event | Todo | Journal,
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
        key=lambda i: comparable_in_series(rdate_start(surviving_rdates[i]), tzinfo),
    )
    remaining = [rd for idx, rd in enumerate(surviving_rdates) if idx != earliest_idx]
    new_start = rdate_start(surviving_rdates[earliest_idx])
    if (
        isinstance(new_start, datetime.datetime)
        and new_start.tzinfo is not None
        and tzinfo is not None
    ):
        new_start = new_start.astimezone(tzinfo)
    updates: dict[str, Any] = {
        "dtstart": new_start,
        "rdate": remaining,
        **shift_end_or_due(store_item, new_start, {}),
    }
    return new_start, remaining, updates


def truncate_item_before(
    store_item: Event | Todo | Journal,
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
    split_norm = comparable_in_series(split_dt, tzinfo)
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
            if comparable_in_series(rdate_start(rd), tzinfo) < split_norm
        ]
        updates["rdate"] = new_rdate

    # If DTSTART itself was deleted while earlier RDATEs survive, promote the
    # earliest surviving RDATE so the deleted DTSTART does not stay on timeline.
    new_dtstart = dtstart
    if comparable_in_series(dtstart, tzinfo) >= split_norm and new_rdate:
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
    original: Event | Todo | Journal,
    new_related_to: Sequence[RelatedTo],
    new_uid: str,
) -> tuple[list[RelatedTo], list[RelatedTo]]:
    """Return (original_related_to, new_segment_related_to) for a split chain.

    Links original --NEXT--> new_uid and new_segment --FIRST--> first_uid.
    If original already had a NEXT link (re-splitting an earlier segment), that
    NEXT link is transferred to new_segment so the chain order is preserved.
    """
    inherited = [
        rel
        for rel in new_related_to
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
        if comparable_in_series(dt, tzinfo) < split_norm:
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


def _shift_rdate_wall_clock(
    val: datetime.date | datetime.datetime | Period,
    delta: datetime.timedelta,
    old_tz: datetime.tzinfo | None,
    new_tz: datetime.tzinfo | None,
) -> datetime.date | datetime.datetime | Period:
    """Shift an RDATE entry (date, datetime, or Period) in wall-clock time."""
    if isinstance(val, Period):
        new_start = shift_wall_clock(val.start, delta, old_tz, new_tz, fold=0)
        assert isinstance(new_start, datetime.datetime)
        updates: dict[str, Any] = {"start": new_start}
        if val.end is not None:
            updates["end"] = shift_wall_clock(val.end, delta, old_tz, new_tz, fold=0)
        return val.model_copy(update=updates)
    return shift_wall_clock(val, delta, old_tz, new_tz, fold=0)


def _is_leading_rdate(
    first_slot: datetime.date | datetime.datetime,
    dtstart: datetime.date | datetime.datetime,
    rrule: Recur | None,
) -> bool:
    """Return True if the first instance comes from an RDATE, not DTSTART or RRULE."""
    if _same_temporal(first_slot, dtstart):
        return False
    rrule_start = next(iter(as_rrule(rrule, [], [], dtstart) or ()), dtstart)
    return not _same_temporal(first_slot, rrule_start)


def realign_schedule_for_dtstart(
    old_slot: datetime.date | datetime.datetime,
    new_dtstart: datetime.date | datetime.datetime,
    store_item: Event | Todo | Journal,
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
        result: dict[str, Any] = {}
        if isinstance(eff_rrule, Recur):
            result["rrule"] = _align_until_for_dtstart(eff_rrule, old_slot, new_dtstart)
        if "exdate" not in partial_update and store_item.exdate:
            result["exdate"] = []
        if "rdate" not in partial_update and store_item.rdate:
            result["rdate"] = []
        return result

    if not shift_same_class or "rrule" in partial_update:
        return {}
    delta = _wall_clock_delta(old_slot, new_dtstart)
    old_tz = tzinfo_of(old_slot)
    new_tz = tzinfo_of(new_dtstart)
    if not delta and old_tz == new_tz:
        return {}

    result = {}
    if isinstance(eff_rrule, Recur) and eff_rrule.until is not None:
        shifted_until = shift_wall_clock(eff_rrule.until, delta, old_tz, new_tz, fold=0)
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
            shift_wall_clock(ex, delta, old_tz, new_tz, fold=0) for ex in eff_exdate
        ]
    return result


def realign_dtstart_update(
    store_item: Event | Todo | Journal,
    partial_update: dict[str, Any],
    pending_update: dict[str, Any],
    *,
    first_instance_rid: str | None,
) -> dict[str, Any]:
    """Return the updates for an in-place edit that sets DTSTART.

    In a THIS_AND_FUTURE edit of the first instance (`first_instance_rid`), that
    instance becomes DTSTART, also when the old DTSTART didn't match the RRULE.
    When the instance is an RDATE other than DTSTART and the RRULE is inherited,
    DTSTART and the patched dtend/due are shifted by the same wall-clock delta
    instead, so the RRULE keeps its own dates.
    """
    old_slot = store_item.dtstart
    new_dtstart = patch_dtstart = partial_update["dtstart"]
    result: dict[str, Any] = {}
    if first_instance_rid is not None and old_slot is not None:
        first_slot = align_recurrence_id_value(first_instance_rid, old_slot)
        if (
            "rrule" not in partial_update
            and temporal_class(patch_dtstart) == temporal_class(old_slot)
            and _is_leading_rdate(first_slot, old_slot, store_item.rrule)
        ):
            new_dtstart = shift_wall_clock(
                old_slot,
                _wall_clock_delta(first_slot, patch_dtstart),
                tzinfo_of(old_slot),
                tzinfo_of(patch_dtstart),
                fold=0,
            )
            result["dtstart"] = new_dtstart
            for field in ("dtend", "due"):
                end = partial_update.get(field)
                if end is not None and temporal_class(end) == temporal_class(
                    patch_dtstart
                ):
                    result[field] = add_duration(
                        new_dtstart, elapsed_duration(patch_dtstart, end)
                    )
        else:
            old_slot = first_slot
    result.update(shift_end_or_due(store_item, new_dtstart, partial_update))
    if old_slot is not None:
        result.update(
            realign_schedule_for_dtstart(
                old_slot,
                new_dtstart,
                store_item,
                partial_update,
                pending_update,
                shift_same_class=first_instance_rid is not None,
            )
        )
    return result
