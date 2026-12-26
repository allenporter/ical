"""Independent occurrence expansion used by TRANSITION invariants.

Expands a calendar state into a map keyed by `(UID, occurrence slot)` where the slot is
the canonical RECURRENCE-ID of the occurrence (for an override: its RECURRENCE-ID; for a
generated instance: its own start). This mirrors RFC 5545 Section 3.8.4.4: an instance
is identified by its original start, never by a rescheduled DTSTART. Uses only the
clean-room temporal primitives (no store write paths).
"""

from __future__ import annotations

import dataclasses
import datetime
from typing import Any

from .common import (
    REVISION_KEYS,
    Component,
    has_recurrence,
    identity_key,
    is_override,
    items,
    main_of,
    try_parse,
)
from ..oracle.duration import ParsedDuration, try_parse_duration
from ..oracle.policy import StoreError
from ..oracle.temporal import (
    ParsedTemporal,
    add_temporal_duration,
    align_rid_to_master,
    compute_temporal_duration,
    expand_component_candidates,
    format_canonical_rid,
    future_recurring_cutoff,
    shift_this_and_future_temporal,
)

_SHAPE_KEYS = frozenset(
    {
        "uid",
        "recurrence_id",
        "recurrence_id_range",
        "dtstart",
        "dtend",
        "due",
        "duration",
        "rrule",
        "rdate",
        "exdate",
    }
)


@dataclasses.dataclass(frozen=True)
class Occurrence:
    """One expanded occurrence: its slot instant, actual start/end, and content."""

    slot: datetime.datetime
    start: datetime.datetime
    end: datetime.datetime | None
    content: tuple[tuple[str, str], ...]

    def comparable(self) -> tuple[Any, ...]:
        """Return everything that defines the occurrence except revision metadata."""
        return (self.start, self.end, self.content)


OccurrenceMap = dict[tuple[str, str], Occurrence]


def _instant(value: datetime.date | datetime.datetime) -> datetime.datetime:
    """Return a naive UTC (or floating) datetime for ordering and equality."""
    if not isinstance(value, datetime.datetime):
        return datetime.datetime(value.year, value.month, value.day)
    if value.tzinfo is not None:
        return value.astimezone(datetime.UTC).replace(tzinfo=None)
    return value


def _duration(comp: Component) -> ParsedDuration | datetime.timedelta | None:
    """Return the component's DTSTART-to-DTEND/DUE or DURATION value (None if absent)."""
    if (dur := try_parse_duration(comp.get("duration"))) is not None:
        return dur
    pt_s = try_parse(comp.get("dtstart"), "dtstart")
    pt_e = try_parse(comp.get("dtend") or comp.get("due"), "end")
    if pt_s is None or pt_e is None or pt_s.is_date != pt_e.is_date:
        return None
    return compute_temporal_duration(pt_s, pt_e)


def _content(comp: Component) -> tuple[tuple[str, str], ...]:
    """Project a component onto its non-schedule, non-revision properties."""
    return tuple(
        sorted(
            (k, repr(v))
            for k, v in comp.items()
            if k not in REVISION_KEYS and k not in _SHAPE_KEYS
        )
    )


def _occurrence(
    comp: Component,
    slot: ParsedTemporal,
    start: ParsedTemporal,
    dur: ParsedDuration | datetime.timedelta | None,
) -> Occurrence:
    end = None
    if dur is not None:
        end = _instant(add_temporal_duration(start.value, dur, min_days=1))
    return Occurrence(
        slot=slot.dt_utc_or_naive,
        start=start.dt_utc_or_naive,
        end=end,
        content=_content(comp),
    )


def _parse_override_temporals(
    ov: Component, ref: ParsedTemporal | None
) -> tuple[ParsedTemporal, ParsedTemporal]:
    """Parse and align an override's RECURRENCE-ID and DTSTART."""
    if not ov.get("dtstart"):
        raise StoreError(f"override {ov.get('recurrence_id')!r} missing dtstart")
    pt_rid = try_parse(ov["recurrence_id"], "recurrence_id")
    pt_start = try_parse(ov["dtstart"], "dtstart")
    if pt_rid is None or pt_start is None:
        raise StoreError(f"unparsable override {ov.get('recurrence_id')!r}")
    if ref is not None and ref.is_date == pt_rid.is_date:
        pt_rid = align_rid_to_master(ov["recurrence_id"], ref)
    return pt_rid, pt_start


def _expand_uid(uid: str, comps: list[Component], out: OccurrenceMap) -> None:
    """Expand one UID's generators, then apply RANGE=THISANDFUTURE and single overrides."""
    masters = [c for c in comps if c.get("recurrence_id") is None and c.get("dtstart")]
    future_rec = [
        c
        for c in comps
        if not is_override(c)
        and c.get("recurrence_id") is not None
        and c.get("recurrence_id_range") == "THISANDFUTURE"
        and c.get("dtstart")
    ]
    ambiguous_rrule = [
        c
        for c in comps
        if not is_override(c)
        and c.get("recurrence_id") is not None
        and c.get("recurrence_id_range") != "THISANDFUTURE"
        and c.get("rrule")
        and c.get("dtstart")
    ]
    legacy_rdate = [
        c
        for c in comps
        if not is_override(c)
        and c.get("recurrence_id") is not None
        and c.get("recurrence_id_range") != "THISANDFUTURE"
        and not c.get("rrule")
        and c.get("rdate")
        and c.get("dtstart")
    ]
    ref = try_parse(masters[0]["dtstart"], "dtstart") if masters else None
    future_rec_bounds: list[tuple[Component, ParsedTemporal]] = [
        (g, pt_fg)
        for g in future_rec
        if (pt_fg := try_parse(g["recurrence_id"], "recurrence_id")) is not None
    ]
    slot_pts: dict[str, ParsedTemporal] = {}
    master_pts: list[ParsedTemporal] = []

    def _expand_gen(gen: Component, *, is_master: bool) -> None:
        dur = _duration(gen)
        pt_gen = try_parse(gen["dtstart"], "dtstart")
        cutoff = (
            future_recurring_cutoff(gen, pt_gen, future_rec_bounds)
            if pt_gen is not None
            else None
        )
        for rid, pt, _ in expand_component_candidates(gen, include_exdates=False):
            if cutoff is not None and pt.dt_utc_or_naive >= cutoff:
                continue
            out[(uid, rid)] = _occurrence(gen, pt, pt, dur)
            slot_pts[rid] = pt
            if is_master:
                master_pts.append(pt)

    for gen in masters:
        _expand_gen(gen, is_master=True)

    stray_rrule_overrides: list[Component] = []
    legacy_segments: list[Component] = list(legacy_rdate)
    for comp in ambiguous_rrule:
        pt_rid, _ = _parse_override_temporals(comp, ref)
        if any(
            pt.is_date == pt_rid.is_date
            and pt.dt_utc_or_naive >= pt_rid.dt_utc_or_naive
            for pt in master_pts
        ):
            stray_rrule_overrides.append(comp)
        else:
            legacy_segments.append(comp)

    for gen in (*legacy_segments, *future_rec):
        _expand_gen(gen, is_master=False)

    generators = [*masters, *legacy_segments, *future_rec]
    if ref is None and generators:
        ref = try_parse(generators[0]["dtstart"], "dtstart")

    future_overrides = [
        c
        for c in comps
        if is_override(c) and c.get("recurrence_id_range") == "THISANDFUTURE"
    ]
    if future_overrides:
        indexed_future: list[
            tuple[
                datetime.datetime, int, int, ParsedTemporal, ParsedTemporal, Component
            ]
        ] = []
        for idx, ov in enumerate(future_overrides):
            pt_rid, pt_start = _parse_override_temporals(ov, ref)
            indexed_future.append(
                (
                    pt_rid.dt_utc_or_naive,
                    int(ov.get("sequence") or 0),
                    idx,
                    pt_rid,
                    pt_start,
                    ov,
                )
            )
        indexed_future.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
        for bound_instant, _, _, pt_bound, pt_start, ov in indexed_future:
            ov_dur = _duration(ov)
            matched_any = False
            for rid, pt_slot in list(slot_pts.items()):
                if pt_slot.is_date != pt_bound.is_date:
                    continue
                if pt_slot.dt_utc_or_naive >= bound_instant:
                    matched_any = True
                    shifted = shift_this_and_future_temporal(
                        pt_slot, pt_bound, pt_start
                    )
                    out[(uid, rid)] = _occurrence(ov, pt_slot, shifted, ov_dur)
            if not matched_any and not generators:
                out[(uid, format_canonical_rid(pt_bound))] = _occurrence(
                    ov, pt_bound, pt_start, ov_dur
                )

    single_overrides = [
        ov
        for ov in comps
        if is_override(ov) and ov.get("recurrence_id_range") != "THISANDFUTURE"
    ]
    for ov in (*single_overrides, *stray_rrule_overrides):
        pt_rid, pt_start = _parse_override_temporals(ov, ref)
        out[(uid, format_canonical_rid(pt_rid))] = _occurrence(
            ov, pt_rid, pt_start, _duration(ov)
        )


def dateless_items(
    components: list[Component],
) -> dict[tuple[str, str], tuple[Any, ...]]:
    """Return non-revision content (including DUE) of dateless components (e.g. VTODOs)."""
    return {
        identity_key(c, components): (c.get("due"), _content(c))
        for c in items(components)
        if not c.get("dtstart") and not is_override(c)
    }


def expand_occurrences(components: list[Component]) -> OccurrenceMap:
    """Expand every VEVENT/VTODO in a state into `{(uid, slot_key): Occurrence}`.

    Raises StoreError if the state cannot be expanded (an invalid state).
    """
    by_uid: dict[str, list[Component]] = {}
    for comp in items(components):
        by_uid.setdefault(str(comp.get("uid")), []).append(comp)
    out: OccurrenceMap = {}
    for uid, comps in by_uid.items():
        _expand_uid(uid, comps, out)
    return out


def slot_instant(
    components: list[Component], uid: str, raw_rid: str
) -> datetime.datetime | None:
    """Resolve an operation's RECURRENCE-ID to an instant against the UID's main DTSTART."""
    main = main_of(components, uid)
    if main is None or not main.get("dtstart"):
        return None
    pt_ref = try_parse(main["dtstart"], "dtstart")
    if pt_ref is None:
        return None
    try:
        return align_rid_to_master(raw_rid, pt_ref).dt_utc_or_naive
    except (StoreError, ValueError):
        return None


def slot_key(components: list[Component], uid: str, raw_rid: str) -> str | None:
    """Return the canonical occurrence key an operation's RECURRENCE-ID addresses."""
    gens = [
        c
        for c in items(components)
        if c.get("uid") == uid and not is_override(c) and c.get("dtstart")
    ]
    gens.sort(key=lambda c: (c.get("recurrence_id") is not None, not has_recurrence(c)))
    pt_rid = try_parse(raw_rid, "recurrence_id")
    if pt_rid is None:
        return None
    pt_ref = try_parse(gens[0]["dtstart"], "dtstart") if gens else None
    if pt_ref is not None and pt_ref.is_date == pt_rid.is_date:
        try:
            return format_canonical_rid(align_rid_to_master(raw_rid, pt_ref))
        except (StoreError, ValueError):
            return None
    return format_canonical_rid(pt_rid)
