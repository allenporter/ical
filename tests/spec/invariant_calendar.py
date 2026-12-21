"""Clean-room CALENDAR-scope invariant predicates (`I-K-###`).

Each predicate takes a full list of calendar components (VEVENT, VTODO and VTIMEZONE)
plus a `CheckContext` and returns a list of violations.
"""

from __future__ import annotations

from collections.abc import Callable

from .invariant_common import (
    CheckContext,
    Component,
    extract_raw_tzid,
    has_recurrence,
    identity_key,
    is_legacy_segment,
    is_override,
    items,
    label,
    main_of,
    try_parse,
)
from .oracle_policy import StoreError
from .oracle_temporal import (
    align_rid_to_master,
    expand_component_candidates,
    format_canonical_rid,
)

CalendarCheck = Callable[[list[Component], CheckContext], list[str]]

_TZ_FIELDS = ("dtstart", "dtend", "due", "recurrence_id")
_TZ_LIST_FIELDS = ("rdate", "exdate")


def unique_identity(components: list[Component], ctx: CheckContext) -> list[str]:
    """(UID, RECURRENCE-ID) is unique across the calendar."""
    del ctx
    seen: set[tuple[str, str]] = set()
    errors: list[str] = []
    for comp in items(components):
        key = identity_key(comp, components)
        if key in seen:
            errors.append(f"duplicate component identity {label(comp)}")
        seen.add(key)
    return errors


def single_main_per_uid(components: list[Component], ctx: CheckContext) -> list[str]:
    """Each UID has at most one main component (no RECURRENCE-ID)."""
    del ctx
    counts: dict[str, int] = {}
    for comp in items(components):
        if comp.get("recurrence_id") is None:
            counts[str(comp.get("uid"))] = counts.get(str(comp.get("uid")), 0) + 1
    return [
        f"uid {uid!r} has {n} main components" for uid, n in counts.items() if n > 1
    ]


def override_has_recurring_main(
    components: list[Component], ctx: CheckContext
) -> list[str]:
    """Every override has a recurring main component of the same type and UID."""
    del ctx
    errors: list[str] = []
    for comp in items(components):
        if not is_override(comp):
            continue
        main = main_of(components, str(comp.get("uid")))
        if main is None:
            errors.append(f"override {label(comp)} has no main component")
        elif not has_recurrence(main):
            errors.append(f"override {label(comp)} has a non-recurring main")
        elif (comp.get("type") or "VEVENT") != (main.get("type") or "VEVENT"):
            errors.append(f"override {label(comp)} component type differs from main")
    return errors


def override_rid_matches_main_form(
    components: list[Component], ctx: CheckContext
) -> list[str]:
    """An override's RECURRENCE-ID has the main DTSTART's value type and floating-ness."""
    del ctx
    errors: list[str] = []
    for comp in items(components):
        main = main_of(components, str(comp.get("uid")))
        if not is_override(comp) or main is None:
            continue
        pt_rid = try_parse(comp["recurrence_id"], "recurrence_id")
        pt_main = try_parse(main.get("dtstart"), "dtstart")
        if pt_rid is None or pt_main is None:
            errors.append(f"override {label(comp)}: unparsable RECURRENCE-ID/DTSTART")
        elif pt_rid.is_date != pt_main.is_date:
            errors.append(f"override {label(comp)}: value type differs from DTSTART")
        elif pt_rid.kind == "OFFSET":
            errors.append(f"override {label(comp)}: fixed-offset RECURRENCE-ID")
        elif (pt_rid.kind == "FLOATING") != (pt_main.kind == "FLOATING"):
            errors.append(
                f"override {label(comp)}: RECURRENCE-ID floating-ness differs from DTSTART"
            )
    return errors


def _candidate_keys(generators: list[Component]) -> set[str]:
    keys: set[str] = set()
    for gen in generators:
        keys.update(
            rid for rid, _, _ in expand_component_candidates(gen, include_exdates=True)
        )
    return keys


def override_rid_is_candidate(
    components: list[Component], ctx: CheckContext
) -> list[str]:
    """Every override's RECURRENCE-ID is a candidate occurrence of its main component."""
    errors: list[str] = []
    for comp in items(components):
        uid = str(comp.get("uid"))
        main = main_of(components, uid)
        if not is_override(comp) or main is None or not has_recurrence(main):
            continue
        gens = [main]
        if ctx.legacy_input:
            gens += [
                c
                for c in items(components)
                if c.get("uid") == uid and is_legacy_segment(c)
            ]
        try:
            pt_main = try_parse(main["dtstart"], "dtstart")
            assert pt_main is not None
            key = format_canonical_rid(
                align_rid_to_master(comp["recurrence_id"], pt_main)
            )
            ok = key in _candidate_keys(gens)
        except (StoreError, ValueError, AssertionError):
            ok = False
        if not ok:
            errors.append(
                f"override {label(comp)} is not a candidate occurrence of its main"
            )
    return errors


def _referenced_tzids(comp: Component) -> set[str]:
    values = [comp.get(k) for k in _TZ_FIELDS]
    for key in _TZ_LIST_FIELDS:
        vals = comp.get(key)
        if isinstance(vals, list):
            values.extend(vals)
    return {tzid for raw in values if (tzid := extract_raw_tzid(raw)) is not None}


def vtimezone_coverage(components: list[Component], ctx: CheckContext) -> list[str]:
    """A unique, non-empty VTIMEZONE exists for every TZID referenced by a component."""
    del ctx
    defined: set[str] = set()
    errors: list[str] = []
    for comp in components:
        if comp.get("type") != "VTIMEZONE":
            continue
        tz_id = comp.get("tz_id")
        if not isinstance(tz_id, str) or not tz_id:
            errors.append("VTIMEZONE component has missing or empty tz_id")
        elif tz_id in defined:
            errors.append(f"duplicate VTIMEZONE for TZID {tz_id!r}")
        else:
            defined.add(tz_id)
    missing: set[str] = set()
    for comp in items(components):
        missing |= _referenced_tzids(comp) - defined
    errors.extend(
        f"no VTIMEZONE for referenced TZID {tzid!r}" for tzid in sorted(missing)
    )
    return errors


def override_dtstart_matches_main_form(
    components: list[Component], ctx: CheckContext
) -> list[str]:
    """Every override's DTSTART matches its main DTSTART's value type and floating-ness."""
    del ctx
    errors: list[str] = []
    for comp in items(components):
        main = main_of(components, str(comp.get("uid")))
        if not is_override(comp) or main is None:
            continue
        pt_ov = try_parse(comp.get("dtstart"), "dtstart")
        pt_main = try_parse(main.get("dtstart"), "dtstart")
        if pt_ov is None or pt_main is None:
            errors.append(f"override {label(comp)}: missing or unparsable DTSTART")
        elif pt_ov.is_date != pt_main.is_date:
            errors.append(
                f"override {label(comp)}: DTSTART value type differs from main DTSTART"
            )
        elif (pt_ov.kind == "FLOATING") != (pt_main.kind == "FLOATING"):
            errors.append(
                f"override {label(comp)}: DTSTART floating-ness differs from main DTSTART"
            )
    return errors


def _raw_rel_targets(comp: Component, reltype: str) -> tuple[list[str], list[str]]:
    """Return ``(valid_targets, errors)`` for ``related_to`` entries matching ``reltype``."""
    targets: list[str] = []
    errors: list[str] = []
    for entry in comp.get("related_to") or ():
        if isinstance(entry, dict) and str(entry.get("reltype", "")).upper() == reltype:
            raw_uid = entry.get("uid")
            if not isinstance(raw_uid, str) or not raw_uid:
                errors.append(
                    f"{label(comp)}: RELTYPE={reltype} has missing or empty target uid"
                )
            else:
                targets.append(raw_uid)
    return targets, errors


def related_to_split_graph_valid(
    components: list[Component], ctx: CheckContext
) -> list[str]:
    """RELATED-TO NEXT/FIRST split chains are acyclic, non-self-referential, and linear."""
    del ctx
    errors: list[str] = []
    next_edge: dict[str, str] = {}
    first_edge: dict[str, str] = {}
    incoming_next: dict[str, list[str]] = {}

    for comp in items(components):
        nexts, n_errs = _raw_rel_targets(comp, "NEXT")
        firsts, f_errs = _raw_rel_targets(comp, "FIRST")
        errors.extend(n_errs)
        errors.extend(f_errs)
        if comp.get("recurrence_id") is not None:
            continue
        uid = str(comp.get("uid"))
        if len(nexts) > 1:
            errors.append(f"uid {uid!r} has multiple RELTYPE=NEXT links: {nexts}")
        if len(firsts) > 1:
            errors.append(f"uid {uid!r} has multiple RELTYPE=FIRST links: {firsts}")
        if uid in nexts:
            errors.append(f"uid {uid!r} has self-referential RELTYPE=NEXT link")
        if uid in firsts:
            errors.append(f"uid {uid!r} has self-referential RELTYPE=FIRST link")
        if len(nexts) == 1 and nexts[0] != uid:
            next_edge[uid] = nexts[0]
            incoming_next.setdefault(nexts[0], []).append(uid)
        if len(firsts) == 1 and firsts[0] != uid:
            first_edge[uid] = firsts[0]
            if next_edge.get(uid) == firsts[0]:
                errors.append(f"uid {uid!r} links both NEXT and FIRST to {firsts[0]!r}")

    for target, sources in sorted(incoming_next.items()):
        if len(sources) > 1:
            errors.append(
                f"multiple UIDs {sorted(sources)} link RELTYPE=NEXT to {target!r}"
            )

    for uid, first_uid in sorted(first_edge.items()):
        if first_uid in first_edge or first_uid in incoming_next:
            errors.append(
                f"uid {uid!r} RELTYPE=FIRST points to non-head segment {first_uid!r}"
            )

    visited: set[str] = set()
    for start in sorted(next_edge):
        if start in visited:
            continue
        path: set[str] = set()
        curr: str | None = start
        while curr is not None and curr in next_edge:
            if curr in path:
                errors.append(
                    f"cycle detected in RELTYPE=NEXT chain involving {curr!r}"
                )
                break
            if curr in visited:
                break
            path.add(curr)
            visited.add(curr)
            curr = next_edge[curr]
    return errors


CALENDAR_CHECKS: dict[str, CalendarCheck] = {
    "unique_identity": unique_identity,
    "single_main_per_uid": single_main_per_uid,
    "override_has_recurring_main": override_has_recurring_main,
    "override_rid_matches_main_form": override_rid_matches_main_form,
    "override_rid_is_candidate": override_rid_is_candidate,
    "vtimezone_coverage": vtimezone_coverage,
    "override_dtstart_matches_main_form": override_dtstart_matches_main_form,
    "related_to_split_graph_valid": related_to_split_graph_valid,
}
