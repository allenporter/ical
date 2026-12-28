"""Clean-room RFC 7953 wire-format and evaluation invariant predicates (`I-W-033` through `I-W-035`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py`, stdlib `datetime`/`zoneinfo`, and
`dateutil.rrule` (zero imports from the implementation package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil import rrule as du_rrule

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
_SENSITIVE_SOURCE_PROPS = frozenset(
    {"summary", "location", "description", "comment", "contact", "categories"}
)
_STRUCTURAL_VFREEBUSY_PROPS = frozenset(
    {"dtstamp", "uid", "dtstart", "dtend", "freebusy"}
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
            tz: datetime.tzinfo = ZoneInfo(tzid)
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


def _validate_non_negative_duration(prop: AbnfProperty, prop_path: str) -> list[str]:
    """Validate that DURATION is a well-formed non-negative RFC 5545 duration."""
    if prop.value.startswith("-") or try_parse_duration(prop.value) is None:
        return [
            f"{prop_path}: DURATION must be a non-negative RFC 5545 duration, "
            f"got {prop.value!r}"
        ]
    return []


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


def _iter_nodes_with_vcal(
    roots: list[ComponentNode],
) -> list[tuple[ComponentNode, ComponentNode | None, ComponentNode | None]]:
    """Yield `(node, parent, enclosing_vcal)` for every node in the tree."""
    result: list[tuple[ComponentNode, ComponentNode | None, ComponentNode | None]] = []

    def _walk(
        node: ComponentNode,
        parent: ComponentNode | None,
        vcal: ComponentNode | None,
    ) -> None:
        current_vcal = node if node.kind == "VCALENDAR" else vcal
        result.append((node, parent, current_vcal))
        for child in node.children:
            _walk(child, node, current_vcal)

    for root in roots:
        _walk(root, None, None)
    return result


def wire_rfc7953_vavailability_syntax(pair: WirePair) -> list[str]:
    """I-W-033: RFC 7953 §3.1/§3.2 VAVAILABILITY, AVAILABLE, and BUSYTYPE wire syntax."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)

    for node, parent, vcal in _iter_nodes_with_vcal(tree.roots):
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
            errors.extend(
                f"{child.path}: {child.kind} is not allowed inside VAVAILABILITY "
                "(only AVAILABLE subcomponents are permitted)"
                for child in node.children
                if child.kind != "AVAILABLE"
            )
            defined_tzids = (
                _defined_vtimezone_tzids(vcal) if vcal is not None else set()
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
            errors.extend(
                f"{node.path}/priority: PRIORITY must be an integer 0..9, "
                f"got {prio.value!r}"
                for prio in props.get("priority", [])
                if not prio.value.isdigit() or not (0 <= int(prio.value) <= 9)
            )

            has_dtstart = bool(props.get("dtstart"))
            has_dtend = bool(props.get("dtend"))
            durations = props.get("duration", [])
            if has_dtend and durations:
                errors.append(
                    f"{node.path}: VAVAILABILITY must not specify both DTEND and DURATION"
                )
            if durations and not has_dtstart:
                errors.append(
                    f"{node.path}: VAVAILABILITY DURATION must not occur without DTSTART"
                )
            for dur_prop in durations:
                errors.extend(
                    _validate_non_negative_duration(dur_prop, f"{node.path}/duration")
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
            errors.extend(
                f"{child.path}: subcomponent {child.kind} is not allowed inside AVAILABLE"
                for child in node.children
            )
            defined_tzids = (
                _defined_vtimezone_tzids(vcal) if vcal is not None else set()
            )
            # RFC 7953 §3.1 ABNF (availableprop) requires DTSTAMP, DTSTART, and UID
            # (even though the RFC's own illustrative examples omit DTSTAMP).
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
            durations = props.get("duration", [])
            if props.get("dtend") and durations:
                errors.append(
                    f"{node.path}: AVAILABLE must not specify both DTEND and DURATION"
                )
            for dur_prop in durations:
                errors.extend(
                    _validate_non_negative_duration(dur_prop, f"{node.path}/duration")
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
    if not prios or not prios[0].value.isdigit():
        return 0
    val = int(prios[0].value)
    return 10 - val if 1 <= val <= 9 else 0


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
        if dur is None or props["duration"][0].value.startswith("-"):
            return None
        end = start + dur.delta
    clipped_start = max(start, query_start)
    clipped_end = min(end, query_end)
    if clipped_end <= clipped_start:
        return None
    return (clipped_start, clipped_end)


def _expand_node_instances(
    node: ComponentNode,
    clip_start: datetime.datetime,
    clip_end: datetime.datetime,
    defined_tzids: set[str],
    overridden_rids: set[datetime.datetime],
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Expand a single AVAILABLE or VEVENT node (including RRULE/RDATE/EXDATE) to UTC windows."""
    props = _props_by_name(node)
    if not props.get("dtstart"):
        return []
    dtstart, errs = _parse_utc_or_tzid_datetime(
        props["dtstart"][0], node.path, defined_tzids
    )
    if errs or dtstart is None:
        return []

    duration = datetime.timedelta(0)
    if props.get("dtend"):
        dtend, end_errs = _parse_utc_or_tzid_datetime(
            props["dtend"][0], node.path, defined_tzids
        )
        if end_errs or dtend is None or dtend <= dtstart:
            return []
        duration = dtend.astimezone(datetime.UTC) - dtstart.astimezone(datetime.UTC)
    elif props.get("duration"):
        dur = try_parse_duration(props["duration"][0].value)
        if dur is None or dur.delta.total_seconds() <= 0:
            return []
        duration = dur.delta
    else:
        return []

    tz = dtstart.tzinfo or datetime.UTC
    starts_utc: set[datetime.datetime] = set()
    rrule_props = props.get("rrule", [])
    if rrule_props:
        rule = du_rrule.rrulestr(
            f"RRULE:{rrule_props[0].value}",
            dtstart=dtstart.replace(tzinfo=None),
        )
        window_start_local = (clip_start - duration).astimezone(tz).replace(tzinfo=None)
        window_end_local = clip_end.astimezone(tz).replace(tzinfo=None)
        for occ_naive in rule.between(window_start_local, window_end_local, inc=True):
            occ_aware = occ_naive.replace(tzinfo=tz)
            starts_utc.add(occ_aware.astimezone(datetime.UTC))
    else:
        starts_utc.add(dtstart.astimezone(datetime.UTC))

    for rdate_prop in props.get("rdate", []):
        for tok in rdate_prop.value.split(","):
            sub = AbnfProperty(name="rdate", value=tok, params=rdate_prop.params)
            rdt, r_errs = _parse_utc_or_tzid_datetime(sub, node.path, defined_tzids)
            if not r_errs and rdt is not None:
                starts_utc.add(rdt.astimezone(datetime.UTC))

    exdates_utc: set[datetime.datetime] = set()
    for ex_prop in props.get("exdate", []):
        for tok in ex_prop.value.split(","):
            sub = AbnfProperty(name="exdate", value=tok, params=ex_prop.params)
            edt, e_errs = _parse_utc_or_tzid_datetime(sub, node.path, defined_tzids)
            if not e_errs and edt is not None:
                exdates_utc.add(edt.astimezone(datetime.UTC))

    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    for st_utc in sorted(starts_utc - exdates_utc - overridden_rids):
        en_utc = st_utc + duration
        c_start = max(st_utc, clip_start)
        c_end = min(en_utc, clip_end)
        if c_end > c_start:
            windows.append((c_start, c_end))
    return windows


def _expand_component_group(
    nodes: list[ComponentNode],
    clip_start: datetime.datetime,
    clip_end: datetime.datetime,
    defined_tzids: set[str],
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Expand a group of AVAILABLE or VEVENT nodes, applying RECURRENCE-ID overrides."""
    overrides_by_uid: dict[str, set[datetime.datetime]] = {}
    for node in nodes:
        props = _props_by_name(node)
        rids = props.get("recurrence-id", [])
        uids = props.get("uid", [])
        if rids and uids:
            rdt, errs = _parse_utc_or_tzid_datetime(
                rids[0], f"{node.path}/recurrence-id", defined_tzids
            )
            if not errs and rdt is not None:
                overrides_by_uid.setdefault(uids[0].value, set()).add(
                    rdt.astimezone(datetime.UTC)
                )

    windows: list[tuple[datetime.datetime, datetime.datetime]] = []
    for node in nodes:
        props = _props_by_name(node)
        uids = props.get("uid", [])
        is_override = bool(props.get("recurrence-id"))
        overridden = (
            set()
            if is_override or not uids
            else overrides_by_uid.get(uids[0].value, set())
        )
        windows.extend(
            _expand_node_instances(
                node, clip_start, clip_end, defined_tzids, overridden
            )
        )
    return windows


def _merge_segments(
    segments: list[tuple[datetime.datetime, datetime.datetime, str]],
) -> list[tuple[datetime.datetime, datetime.datetime, str]]:
    """Merge touching or overlapping segments with identical FBTYPE."""
    if not segments:
        return []
    ordered = sorted(segments, key=lambda s: (s[0], s[1], s[2]))
    merged = [ordered[0]]
    for start, end, fbtype in ordered[1:]:
        prev_start, prev_end, prev_type = merged[-1]
        if prev_type == fbtype and start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end), prev_type)
        else:
            merged.append((start, end, fbtype))
    return merged


def _evaluate_reference_busy(
    ics_before: str,
    query_start: datetime.datetime,
    query_end: datetime.datetime,
) -> list[tuple[datetime.datetime, datetime.datetime, str]]:
    """Clean-room RFC 7953 §4/§5 evaluator including recurring AVAILABLE and overlays."""
    tree = parse_component_tree(ics_before)
    vcal = next((r for r in tree.roots if r.kind == "VCALENDAR"), None)
    if vcal is None:
        return []
    defined_tzids = _defined_vtimezone_tzids(vcal)

    vavails: list[
        tuple[
            int,
            int,
            str,
            datetime.datetime,
            datetime.datetime,
            list[tuple[datetime.datetime, datetime.datetime]],
        ]
    ] = []
    overlay_segments: list[tuple[datetime.datetime, datetime.datetime, str]] = []
    boundaries: set[datetime.datetime] = {query_start, query_end}

    vevent_nodes_by_fbtype: dict[str, list[ComponentNode]] = {}
    for node in vcal.children:
        if node.kind == "VAVAILABILITY":
            win = _component_window(node, query_start, query_end, defined_tzids)
            if win is None:
                continue
            bt_props = _props_by_name(node).get("busytype", [])
            bt = bt_props[0].value.upper() if bt_props else "BUSY-UNAVAILABLE"
            rank = _priority_rank(node)
            bt_prec = _BUSYTYPE_PRECEDENCE.get(bt, 0)
            avail_children = [c for c in node.children if c.kind == "AVAILABLE"]
            avail_windows = _expand_component_group(
                avail_children, win[0], win[1], defined_tzids
            )
            vavails.append((rank, bt_prec, bt, win[0], win[1], avail_windows))
            boundaries.update(win)
            for aw_start, aw_end in avail_windows:
                boundaries.add(aw_start)
                boundaries.add(aw_end)
        elif node.kind == "VEVENT":
            props = _props_by_name(node)
            transp = props.get("transp", [])
            if transp and transp[0].value.upper() == "TRANSPARENT":
                continue
            status = props.get("status", [])
            status_val = status[0].value.upper() if status else "CONFIRMED"
            if status_val == "CANCELLED":
                continue
            fbtype = "BUSY-TENTATIVE" if status_val == "TENTATIVE" else "BUSY"
            vevent_nodes_by_fbtype.setdefault(fbtype, []).append(node)
        elif node.kind == "VFREEBUSY":
            for fb in _props_by_name(node).get("freebusy", []):
                fbtype_raw, _ = _single_param_value(fb, "FBTYPE", node.path)
                fbtype = fbtype_raw.upper() if fbtype_raw is not None else "BUSY"
                if fbtype == "FREE":
                    continue
                for tok in fb.value.split(","):
                    if (period := _parse_period(tok)) is not None:
                        c_start = max(period[0], query_start)
                        c_end = min(period[1], query_end)
                        if c_end > c_start:
                            overlay_segments.append((c_start, c_end, fbtype))
                            boundaries.add(c_start)
                            boundaries.add(c_end)

    for fbtype, ev_nodes in vevent_nodes_by_fbtype.items():
        for ev_start, ev_end in _expand_component_group(
            ev_nodes, query_start, query_end, defined_tzids
        ):
            overlay_segments.append((ev_start, ev_end, fbtype))
            boundaries.add(ev_start)
            boundaries.add(ev_end)

    vavails.sort(key=lambda item: (item[0], item[1]))
    points = sorted(boundaries)
    raw_segments: list[tuple[datetime.datetime, datetime.datetime, str]] = []

    for seg_idx in range(len(points) - 1):
        seg_start, seg_end = points[seg_idx], points[seg_idx + 1]
        if seg_end <= seg_start:
            continue
        state: str | None = None
        for _, _, bt, va_start, va_end, avail_windows in vavails:
            if va_start <= seg_start and seg_end <= va_end:
                state = bt
                for aw_start, aw_end in avail_windows:
                    if aw_start <= seg_start and seg_end <= aw_end:
                        state = None
                        break
        for ov_start, ov_end, ov_type in overlay_segments:
            if ov_start <= seg_start and seg_end <= ov_end:
                cur_prec = _BUSYTYPE_PRECEDENCE.get(state or "", 0)
                if _BUSYTYPE_PRECEDENCE.get(ov_type, 0) >= cur_prec:
                    state = ov_type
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

    # Sweep-line conflict check catches non-adjacent overlapping segments with
    # different FBTYPEs (e.g., [08-18 U, 10-12 U, 13-15 B]).
    actual_segments.sort(key=lambda s: (s[0], s[1], s[2]))
    active_max_end: dict[str, datetime.datetime] = {}
    for start, end, fbtype in actual_segments:
        errors.extend(
            f"{vfb.path}/freebusy: overlapping FREEBUSY periods with conflicting "
            f"FBTYPEs ({other_type} vs {fbtype})"
            for other_type, other_end in active_max_end.items()
            if other_type != fbtype and start < other_end
        )
        prev_end = active_max_end.get(fbtype)
        active_max_end[fbtype] = end if prev_end is None else max(prev_end, end)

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
                if prop.name in _SENSITIVE_SOURCE_PROPS and prop.value:
                    sensitive_values.add(prop.value)
        for vfb in vfreebusys:
            for prop in vfb.props:
                if prop.name in _FORBIDDEN_VFREEBUSY_USER_PROPS:
                    continue
                if prop.name not in _STRUCTURAL_VFREEBUSY_PROPS:
                    errors.extend(
                        f"{vfb.path}/{prop.name}: leaked sensitive source text "
                        f"{secret!r} into VFREEBUSY"
                        for secret in sensitive_values
                        if secret in prop.value
                    )
                for param in prop.params:
                    errors.extend(
                        f"{vfb.path}/{prop.name};{param.name}: leaked sensitive source "
                        f"text {secret!r} into VFREEBUSY parameter"
                        for val in param.values
                        for secret in sensitive_values
                        if secret in val
                    )
    return errors


RFC7953_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc7953_vavailability_syntax": wire_rfc7953_vavailability_syntax,
    "wire_rfc7953_freebusy_evaluation": wire_rfc7953_freebusy_evaluation,
    "wire_rfc7953_vfreebusy_privacy": wire_rfc7953_vfreebusy_privacy,
}
