"""Clean-room RFC 7953 wire-format and evaluation invariant predicates (`I-W-033` through `I-W-035`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` and stdlib `datetime`/`zoneinfo` (zero
imports from the implementation package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import datetime
import itertools
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..oracle.duration import try_parse_duration
from .abnf import (
    AbnfProperty,
    ComponentNode,
    iter_component_nodes,
    parse_component_tree,
)
from .wire import (
    WirePair,
    props_by_name as _props_by_name,
    single_param_value as _single_param_value,
)

_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")
_UTC_DATETIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$", re.IGNORECASE
)
_LOCAL_DATETIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$", re.IGNORECASE
)

_VAVAILABILITY_SINGLE_PROPS = (
    "busytype",
    "class",
    "created",
    "description",
    "dtstart",
    "last-modified",
    "location",
    "organizer",
    "priority",
    "sequence",
    "summary",
    "url",
    "dtend",
    "duration",
)
_AVAILABLE_SINGLE_PROPS = (
    "dtend",
    "duration",
    "created",
    "description",
    "last-modified",
    "location",
    "recurrence-id",
    "rrule",
    "summary",
)
_BUSYTYPE_PRECEDENCE = {
    "BUSY": 3,
    "BUSY-UNAVAILABLE": 2,
    "BUSY-TENTATIVE": 1,
}
_FORBIDDEN_VFREEBUSY_USER_PROPS = frozenset(
    {
        "summary",
        "location",
        "description",
        "categories",
        "comment",
        "contact",
        "resources",
        "attach",
        "class",
        "priority",
        "geo",
    }
)


def _parse_utc_or_tzid_datetime(
    prop: AbnfProperty,
    prop_path: str,
    defined_tzids: set[str],
) -> tuple[datetime.datetime | None, list[str]]:
    """Parse an RFC 7953 DTSTART/DTEND requiring UTC or TZID-qualified DATE-TIME."""
    errors: list[str] = []
    raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
    errors.extend(val_errs)
    if (
        not val_errs
        and raw_val_type is not None
        and raw_val_type.upper() != "DATE-TIME"
    ):
        errors.append(
            f"{prop_path}: RFC 7953 requires DATE-TIME value type, got VALUE={raw_val_type!r}"
        )
        return None, errors

    tzid, tzid_errs = _single_param_value(prop, "TZID", prop_path)
    errors.extend(tzid_errs)

    if match := _UTC_DATETIME_RE.match(prop.value):
        if tzid is not None:
            errors.append(
                f"{prop_path}: TZID parameter must not be combined with UTC DATE-TIME"
            )
            return None, errors
        y, m, d, hh, mm, ss = (int(g) for g in match.groups())
        try:
            return datetime.datetime(y, m, d, hh, mm, ss, tzinfo=datetime.UTC), errors
        except ValueError:
            errors.append(f"{prop_path}: invalid UTC DATE-TIME {prop.value!r}")
            return None, errors

    if match := _LOCAL_DATETIME_RE.match(prop.value):
        if tzid is None:
            errors.append(
                f"{prop_path}: floating DATE-TIME is forbidden; use UTC or TZID"
            )
            return None, errors
        if tzid not in defined_tzids:
            errors.append(
                f"{prop_path}: TZID {tzid!r} has no matching VTIMEZONE component"
            )
        y, m, d, hh, mm, ss = (int(g) for g in match.groups())
        try:
            tz = ZoneInfo(tzid)
        except ZoneInfoNotFoundError:
            tz = datetime.UTC
        try:
            return datetime.datetime(y, m, d, hh, mm, ss, tzinfo=tz), errors
        except ValueError:
            errors.append(f"{prop_path}: invalid local DATE-TIME {prop.value!r}")
            return None, errors

    errors.append(
        f"{prop_path}: expected UTC or TZID-qualified DATE-TIME, got {prop.value!r}"
    )
    return None, errors


def _defined_vtimezone_tzids(vcal: ComponentNode) -> set[str]:
    """Return all VTIMEZONE TZID values defined directly under a VCALENDAR."""
    tzids: set[str] = set()
    for child in vcal.children:
        if child.kind != "VTIMEZONE":
            continue
        for prop in _props_by_name(child).get("tzid", []):
            if prop.value:
                tzids.add(prop.value)
    return tzids


def _collect_availability_summary(
    ics: str,
) -> tuple[Counter[tuple[str, str]], Counter[tuple[str, str]]]:
    """Collect `(vavail_uid, busytype_upper)` and `(vavail_uid, avail_uid)` multisets."""
    vavail_counts: Counter[tuple[str, str]] = Counter()
    avail_counts: Counter[tuple[str, str]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VAVAILABILITY":
            continue
        props = _props_by_name(node)
        uid_list = props.get("uid", [])
        uid = uid_list[0].value if uid_list else ""
        bt_list = props.get("busytype", [])
        bt = bt_list[0].value.upper() if bt_list else "BUSY-UNAVAILABLE"
        vavail_counts[(uid, bt)] += 1
        for child in node.children:
            if child.kind != "AVAILABLE":
                continue
            c_uids = _props_by_name(child).get("uid", [])
            avail_counts[(uid, c_uids[0].value if c_uids else "")] += 1
    return vavail_counts, avail_counts


def wire_rfc7953_vavailability_syntax(pair: WirePair) -> list[str]:
    """I-W-033: RFC 7953 §3.1/§3.2 VAVAILABILITY, AVAILABLE, and BUSYTYPE wire syntax."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)

    for node, parent in iter_component_nodes(tree.roots):
        props = _props_by_name(node)
        busytypes = props.get("busytype", [])
        if busytypes and node.kind != "VAVAILABILITY":
            errors.append(
                f"{node.path}/busytype: BUSYTYPE is only allowed on VAVAILABILITY, "
                f"got {node.kind}"
            )

        if node.kind == "VAVAILABILITY":
            if parent is None or parent.kind != "VCALENDAR":
                errors.append(
                    f"{node.path}: VAVAILABILITY must be a direct child of VCALENDAR"
                )
            defined_tzids = (
                _defined_vtimezone_tzids(parent)
                if parent is not None and parent.kind == "VCALENDAR"
                else set()
            )
            errors.extend(
                f"{node.path}: VAVAILABILITY requires exactly one {req.upper()}"
                for req in ("dtstamp", "uid")
                if len(props.get(req, [])) != 1
            )
            errors.extend(
                f"{node.path}: {opt.upper()} must not occur more than once on VAVAILABILITY"
                for opt in _VAVAILABILITY_SINGLE_PROPS
                if len(props.get(opt, [])) > 1
            )
            errors.extend(
                f"{node.path}/busytype: invalid BUSYTYPE {bt.value!r} "
                "(FREE is not allowed)"
                for bt in busytypes
                if not _IANA_TOKEN_RE.match(bt.value) or bt.value.upper() == "FREE"
            )

            has_dtstart = bool(props.get("dtstart"))
            has_dtend = bool(props.get("dtend"))
            has_duration = bool(props.get("duration"))
            if has_dtend and has_duration:
                errors.append(
                    f"{node.path}: VAVAILABILITY must not specify both DTEND and DURATION"
                )
            if has_duration and not has_dtstart:
                errors.append(
                    f"{node.path}: VAVAILABILITY DURATION must not occur without DTSTART"
                )

            dtstart_dt: datetime.datetime | None = None
            dtend_dt: datetime.datetime | None = None
            if len(props.get("dtstart", [])) == 1:
                dtstart_dt, dt_errs = _parse_utc_or_tzid_datetime(
                    props["dtstart"][0], f"{node.path}/dtstart", defined_tzids
                )
                errors.extend(dt_errs)
            if len(props.get("dtend", [])) == 1:
                dtend_dt, dt_errs = _parse_utc_or_tzid_datetime(
                    props["dtend"][0], f"{node.path}/dtend", defined_tzids
                )
                errors.extend(dt_errs)
            if (
                dtstart_dt is not None
                and dtend_dt is not None
                and dtend_dt < dtstart_dt
            ):
                errors.append(
                    f"{node.path}: VAVAILABILITY DTEND must be equal to or after DTSTART"
                )

        elif node.kind == "AVAILABLE":
            if parent is None or parent.kind != "VAVAILABILITY":
                errors.append(
                    f"{node.path}: AVAILABLE must be a direct child of VAVAILABILITY"
                )
            vcal = next(
                (r for r in tree.roots if r.kind == "VCALENDAR"),
                None,
            )
            defined_tzids = (
                _defined_vtimezone_tzids(vcal) if vcal is not None else set()
            )

            errors.extend(
                f"{node.path}: AVAILABLE requires exactly one {req.upper()}"
                for req in ("dtstamp", "dtstart", "uid")
                if len(props.get(req, [])) != 1
            )
            errors.extend(
                f"{node.path}: {opt.upper()} must not occur more than once on AVAILABLE"
                for opt in _AVAILABLE_SINGLE_PROPS
                if len(props.get(opt, [])) > 1
            )
            if props.get("dtend") and props.get("duration"):
                errors.append(
                    f"{node.path}: AVAILABLE must not specify both DTEND and DURATION"
                )

            dtstart_dt = None
            dtend_dt = None
            if len(props.get("dtstart", [])) == 1:
                dtstart_dt, dt_errs = _parse_utc_or_tzid_datetime(
                    props["dtstart"][0], f"{node.path}/dtstart", defined_tzids
                )
                errors.extend(dt_errs)
            if len(props.get("dtend", [])) == 1:
                dtend_dt, dt_errs = _parse_utc_or_tzid_datetime(
                    props["dtend"][0], f"{node.path}/dtend", defined_tzids
                )
                errors.extend(dt_errs)
            if (
                dtstart_dt is not None
                and dtend_dt is not None
                and dtend_dt < dtstart_dt
            ):
                errors.append(
                    f"{node.path}: AVAILABLE DTEND must be equal to or after DTSTART"
                )

    if pair.ics_before is not None:
        before_va, before_av = _collect_availability_summary(pair.ics_before)
        after_va, after_av = _collect_availability_summary(pair.ics_after)
        for (uid, bt), count in (before_va - after_va).items():
            errors.append(
                f"VAVAILABILITY: lost {count}x (UID={uid!r}, BUSYTYPE={bt!r})"
            )
        for (v_uid, a_uid), count in (before_av - after_av).items():
            errors.append(
                f"AVAILABLE: lost {count}x (VAVAILABILITY={v_uid!r}, UID={a_uid!r})"
            )
    return errors


def _parse_utc_dt(raw: str) -> datetime.datetime | None:
    """Parse a strict UTC DATE-TIME string, or return None."""
    match = _UTC_DATETIME_RE.match(raw)
    if not match:
        return None
    y, m, d, hh, mm, ss = (int(g) for g in match.groups())
    try:
        return datetime.datetime(y, m, d, hh, mm, ss, tzinfo=datetime.UTC)
    except ValueError:
        return None


def _parse_period(raw: str) -> tuple[datetime.datetime, datetime.datetime] | None:
    """Parse an RFC 5545 UTC period (`start/end` or `start/duration`)."""
    start_s, sep, end_s = raw.partition("/")
    if not sep:
        return None
    start = _parse_utc_dt(start_s)
    if start is None:
        return None
    if (end := _parse_utc_dt(end_s)) is not None:
        return (start, end) if end > start else None
    dur = try_parse_duration(end_s)
    if dur is None or dur.delta.total_seconds() <= 0:
        return None
    return (start, start + dur.delta)


def _priority_rank(node: ComponentNode) -> int:
    """Return RFC 7953 §4 priority rank (0/omitted -> 0 lowest; 9 -> 1 .. 1 -> 9 highest)."""
    prios = _props_by_name(node).get("priority", [])
    if not prios:
        return 0
    try:
        val = int(prios[0].value)
    except ValueError:
        return 0
    if val <= 0 or val > 9:
        return 0
    return 10 - val


def _component_window(
    node: ComponentNode,
    query_start: datetime.datetime,
    query_end: datetime.datetime,
    defined_tzids: set[str],
) -> tuple[datetime.datetime, datetime.datetime] | None:
    """Return `(start_utc, end_utc)` clipped to `[query_start, query_end]`, or None."""
    props = _props_by_name(node)
    start = query_start
    end = query_end
    if props.get("dtstart"):
        dt, errs = _parse_utc_or_tzid_datetime(
            props["dtstart"][0], node.path, defined_tzids
        )
        if errs or dt is None:
            return None
        start = dt.astimezone(datetime.UTC)
    if props.get("dtend"):
        dt, errs = _parse_utc_or_tzid_datetime(
            props["dtend"][0], node.path, defined_tzids
        )
        if errs or dt is None:
            return None
        end = dt.astimezone(datetime.UTC)
    elif props.get("duration"):
        dur = try_parse_duration(props["duration"][0].value)
        if dur is None:
            return None
        end = start + dur.delta
    clipped_start = max(start, query_start)
    clipped_end = min(end, query_end)
    if clipped_end <= clipped_start:
        return None
    return (clipped_start, clipped_end)


def _merge_segments(
    segments: list[tuple[datetime.datetime, datetime.datetime, str]],
) -> list[tuple[datetime.datetime, datetime.datetime, str]]:
    """Merge adjacent/touching segments with identical FBTYPE."""
    if not segments:
        return []
    merged = [segments[0]]
    for start, end, fbtype in segments[1:]:
        prev_start, prev_end, prev_type = merged[-1]
        if prev_type == fbtype and prev_end == start:
            merged[-1] = (prev_start, end, prev_type)
        else:
            merged.append((start, end, fbtype))
    return merged


def _evaluate_reference_busy(
    ics_before: str,
    query_start: datetime.datetime,
    query_end: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.datetime, str]]:
    """Clean-room RFC 7953 §4/§5 evaluator for non-recurring VAVAILABILITY + VEVENTs."""
    tree = parse_component_tree(ics_before)
    vcal = next((r for r in tree.roots if r.kind == "VCALENDAR"), None)
    if vcal is None:
        return []
    defined_tzids = _defined_vtimezone_tzids(vcal)

    vavails: list[
        tuple[int, int, str, ComponentNode, datetime.datetime, datetime.datetime]
    ] = []
    vevents: list[tuple[datetime.datetime, datetime.datetime]] = []
    boundaries: set[datetime.datetime] = {query_start, query_end}

    for node in vcal.children:
        if node.kind == "VAVAILABILITY":
            win = _component_window(node, query_start, query_end, defined_tzids)
            if win is None:
                continue
            bt_props = _props_by_name(node).get("busytype", [])
            bt = bt_props[0].value.upper() if bt_props else "BUSY-UNAVAILABLE"
            rank = _priority_rank(node)
            bt_prec = _BUSYTYPE_PRECEDENCE.get(bt, 0)
            vavails.append((rank, bt_prec, bt, node, win[0], win[1]))
            boundaries.update(win)
            for child in node.children:
                if child.kind == "AVAILABLE":
                    c_win = _component_window(child, win[0], win[1], defined_tzids)
                    if c_win is not None:
                        boundaries.update(c_win)
        elif node.kind == "VEVENT":
            win = _component_window(node, query_start, query_end, defined_tzids)
            if win is not None:
                vevents.append(win)
                boundaries.update(win)

    # Order lowest to highest priority, then lowest to highest busytype precedence
    # so higher precedence overwrites lower on ties (BUSY > BUSY-UNAVAILABLE > BUSY-TENTATIVE).
    vavails.sort(key=lambda item: (item[0], item[1]))
    points = sorted(boundaries)
    raw_segments: list[tuple[datetime.datetime, datetime.datetime, str]] = []

    for seg_start, seg_end in itertools.pairwise(points):
        if seg_end <= seg_start:
            continue
        state: str | None = None
        for _, _, bt, node, va_start, va_end in vavails:
            if va_start <= seg_start and seg_end <= va_end:
                state = bt
                for child in node.children:
                    if child.kind != "AVAILABLE":
                        continue
                    c_win = _component_window(child, va_start, va_end, defined_tzids)
                    if (
                        c_win is not None
                        and c_win[0] <= seg_start
                        and seg_end <= c_win[1]
                    ):
                        state = None
                        break
        for ev_start, ev_end in vevents:
            if ev_start <= seg_start and seg_end <= ev_end:
                state = "BUSY"
        if state is not None:
            raw_segments.append((seg_start, seg_end, state))
    return _merge_segments(raw_segments)


def wire_rfc7953_freebusy_evaluation(pair: WirePair) -> list[str]:
    """I-W-034: RFC 7953 §4/§5 VAVAILABILITY combination and VFREEBUSY evaluation."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    vfreebusys = [
        node for node, _ in iter_component_nodes(tree.roots) if node.kind == "VFREEBUSY"
    ]
    if not vfreebusys:
        return [*errors, "Expected at least one VFREEBUSY component in output"]

    vfb = vfreebusys[0]
    props = _props_by_name(vfb)
    dtstarts = props.get("dtstart", [])
    dtends = props.get("dtend", [])
    query_start = _parse_utc_dt(dtstarts[0].value) if len(dtstarts) == 1 else None
    query_end = _parse_utc_dt(dtends[0].value) if len(dtends) == 1 else None
    if query_start is None or query_end is None or query_end <= query_start:
        return [
            *errors,
            f"{vfb.path}: VFREEBUSY requires valid UTC DTSTART < DTEND query window",
        ]

    actual_segments: list[tuple[datetime.datetime, datetime.datetime, str]] = []
    for fb in props.get("freebusy", []):
        fbtype_raw, fb_errs = _single_param_value(fb, "FBTYPE", f"{vfb.path}/freebusy")
        errors.extend(fb_errs)
        fbtype = fbtype_raw.upper() if fbtype_raw is not None else "BUSY"
        for token in fb.value.split(","):
            period = _parse_period(token)
            if period is None:
                errors.append(
                    f"{vfb.path}/freebusy: invalid UTC FREEBUSY period {token!r}"
                )
                continue
            p_start, p_end = period
            if p_start < query_start or p_end > query_end:
                errors.append(
                    f"{vfb.path}/freebusy: period {token!r} falls outside "
                    f"[{query_start.isoformat()}, {query_end.isoformat()}]"
                )
            actual_segments.append((p_start, p_end, fbtype))

    actual_segments.sort(key=lambda s: (s[0], s[1], s[2]))
    errors.extend(
        f"{vfb.path}/freebusy: overlapping FREEBUSY periods with conflicting "
        f"FBTYPEs ({t1} vs {t2})"
        for (_s1, e1, t1), (s2, _e2, t2) in itertools.pairwise(actual_segments)
        if s2 < e1 and t1 != t2
    )

    if pair.ics_before is not None and not errors:
        expected = _evaluate_reference_busy(pair.ics_before, query_start, query_end)
        actual_merged = _merge_segments(
            [seg for seg in actual_segments if seg[2] != "FREE"]
        )
        if actual_merged != expected:
            errors.append(
                f"{vfb.path}: evaluated FREEBUSY segments {actual_merged!r} "
                f"do not match RFC 7953 §4/§5 expected {expected!r}"
            )
    return errors


def wire_rfc7953_vfreebusy_privacy(pair: WirePair) -> list[str]:
    """I-W-035: RFC 7953 §9 privacy-safe VFREEBUSY generation from VAVAILABILITY."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    vfreebusys = [
        node for node, _ in iter_component_nodes(tree.roots) if node.kind == "VFREEBUSY"
    ]
    if not vfreebusys:
        return [*errors, "Expected at least one VFREEBUSY component in output"]

    for vfb in vfreebusys:
        errors.extend(
            f"{vfb.path}/{prop.name}: VFREEBUSY generated from VAVAILABILITY "
            f"MUST NOT include user property {prop.name.upper()}"
            for prop in vfb.props
            if prop.name in _FORBIDDEN_VFREEBUSY_USER_PROPS
        )

    if pair.ics_before is not None:
        before_tree = parse_component_tree(pair.ics_before)
        sensitive_values: set[str] = set()
        for node, _ in iter_component_nodes(before_tree.roots):
            if node.kind not in ("VAVAILABILITY", "AVAILABLE", "VEVENT"):
                continue
            for prop in node.props:
                if prop.name in ("summary", "location", "description") and prop.value:
                    sensitive_values.add(prop.value)
        for vfb in vfreebusys:
            for prop in vfb.props:
                if prop.name in _FORBIDDEN_VFREEBUSY_USER_PROPS:
                    continue
                errors.extend(
                    f"{vfb.path}/{prop.name}: leaked sensitive source text "
                    f"{secret!r} into VFREEBUSY"
                    for secret in sensitive_values
                    if secret in prop.value
                )
    return errors


RFC7953_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc7953_vavailability_syntax": wire_rfc7953_vavailability_syntax,
    "wire_rfc7953_freebusy_evaluation": wire_rfc7953_freebusy_evaluation,
    "wire_rfc7953_vfreebusy_privacy": wire_rfc7953_vfreebusy_privacy,
}
