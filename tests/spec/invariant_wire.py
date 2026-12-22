"""Clean-room wire-format and ICS round-trip invariant predicates (`I-W-###`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in ``abnf_grammar.py`` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
import datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .abnf_grammar import (
    AbnfProperty,
    check_property_parameters_preserved,
    parse_ics_abnf,
    validate_ics_wire_format,
)
from .oracle_duration import try_parse_duration


@dataclass(frozen=True)
class WirePair:
    """Wire-format input for a ``WIRE``-scoped invariant check."""

    ics_before: str | None = None
    ics_after: str = ""


def wire_abnf_and_structure(pair: WirePair) -> list[str]:
    """I-W-001: Serialized ICS uses CRLF, <=75-octet UTF-8 lines, valid ABNF, balanced BEGIN/END."""
    violations = validate_ics_wire_format(
        pair.ics_after,
        require_crlf=True,
        max_octets=75,
    )
    return [f"line {v.line_number} [{v.kind.value}]: {v.detail}" for v in violations]


def wire_parameters_preserved(pair: WirePair) -> list[str]:
    """I-W-002: Every property parameter in the input ICS survives round-trip serialization."""
    if pair.ics_before is None:
        return ["wire_parameters_preserved requires ics_before"]
    violations = check_property_parameters_preserved(pair.ics_before, pair.ics_after)
    return [
        (
            f"{v.component_path}/{v.property_name}: missing "
            f"{[(p.name, p.values) for p in v.missing_params]} "
            f"(actual={None if v.actual_params is None else [(p.name, p.values) for p in v.actual_params]})"
        )
        for v in violations
    ]


def _canonical_property_multiset(
    ics: str,
) -> Counter[tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...], str]]:
    """Return a canonical multiset of ``(comp_path, name, sorted_params, value)``."""
    counts: Counter[tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...], str]] = (
        Counter()
    )
    for comp_path, prop in _walk_with_paths(ics):
        norm_params = tuple(sorted((p.name.upper(), p.values) for p in prop.params))
        counts[(comp_path, prop.name, norm_params, prop.value)] += 1
    return counts


def _format_prop_key(
    key: tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...], str],
) -> str:
    comp_path, name, params, value = key
    return f"{comp_path}/{name}(params={list(params)}, value={value!r})"


def wire_roundtrip_idempotent(pair: WirePair) -> list[str]:
    """I-W-003: Repeated ICS round-trips produce the same canonical ABNF property multiset."""
    if pair.ics_before is None:
        return ["wire_roundtrip_idempotent requires ics_before"]
    try:
        before_props = _canonical_property_multiset(pair.ics_before)
        after_props = _canonical_property_multiset(pair.ics_after)
    except ValueError as err:
        return [f"ABNF parse error: {err}"]
    if before_props == after_props:
        return []
    errors: list[str] = []
    for key, count in (before_props - after_props).items():
        errors.append(f"lost {count}x {_format_prop_key(key)}")
    for key, count in (after_props - before_props).items():
        errors.append(f"added {count}x {_format_prop_key(key)}")
    return errors


_SCALAR_TEXT_PROPS = frozenset(
    {"summary", "description", "location", "comment", "contact"}
)
_LIST_TEXT_PROPS = frozenset({"categories", "resources"})
_DATETIME_PROPS = frozenset(
    {"dtstart", "dtend", "due", "recurrence-id", "exdate", "rdate"}
)
_TOP_LEVEL_CALENDAR_COMPONENTS = frozenset(
    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "VTIMEZONE"}
)
_TZ_OBSERVANCE_COMPONENTS = frozenset({"STANDARD", "DAYLIGHT"})
_LEAF_COMPONENTS = frozenset(
    {"VJOURNAL", "VFREEBUSY", "VALARM", "STANDARD", "DAYLIGHT"}
)


def _unescape_text_value(
    raw: str, *, allow_unescaped_comma: bool
) -> tuple[list[str], list[str]]:
    """Decode an RFC 5545 §3.3.11 TEXT value, returning ``(items, syntax_errors)``."""
    items: list[str] = []
    buf: list[str] = []
    errors: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\":
            if i + 1 >= n:
                errors.append(f"dangling backslash at end of {raw!r}")
                buf.append(ch)
                i += 1
                continue
            nxt = raw[i + 1]
            if nxt in ("\\", ",", ";"):
                buf.append(nxt)
            elif nxt in ("n", "N"):
                buf.append("\n")
            else:
                errors.append(f"invalid escape '\\{nxt}' in {raw!r}")
                buf.append("\\")
                buf.append(nxt)
            i += 2
        elif ch == ",":
            if allow_unescaped_comma:
                items.append("".join(buf))
                buf = []
            else:
                errors.append(f"unescaped comma in scalar TEXT {raw!r}")
                buf.append(ch)
            i += 1
        elif ch == ";":
            errors.append(f"unescaped semicolon in TEXT {raw!r}")
            buf.append(ch)
            i += 1
        else:
            buf.append(ch)
            i += 1
    items.append("".join(buf))
    return items, errors


def _walk_with_paths(
    ics: str,
) -> list[tuple[str, AbnfProperty]]:
    """Parse ICS via ABNF and return ``(component_path, prop)`` for non-BEGIN/END props."""
    out: list[tuple[str, AbnfProperty]] = []
    path_stack: list[str] = []
    child_counts: list[dict[str, int]] = [{}]
    for prop in parse_ics_abnf(ics, strict_crlf=False, decode_caret_escapes=True):
        if prop.name == "begin":
            comp = prop.value.upper()
            sibling = child_counts[-1]
            idx = sibling.get(comp, 0)
            sibling[comp] = idx + 1
            path_stack.append(f"{comp}[{idx}]")
            child_counts.append({})
            continue
        if prop.name == "end":
            if path_stack:
                path_stack.pop()
                child_counts.pop()
            continue
        out.append(("/".join(path_stack), prop))
    return out


def _collect_text_map(
    ics: str, *, check_syntax: bool
) -> tuple[Counter[tuple[str, str, str]], list[str]]:
    """Collect ``(comp_path, prop_name, logical_text)`` multiset and optional escaping errors."""
    counts: Counter[tuple[str, str, str]] = Counter()
    errors: list[str] = []
    for comp_path, prop in _walk_with_paths(ics):
        if prop.name in _SCALAR_TEXT_PROPS:
            items, syn_errs = _unescape_text_value(
                prop.value, allow_unescaped_comma=False
            )
            if check_syntax:
                errors.extend(f"{comp_path}/{prop.name}: {e}" for e in syn_errs)
            counts[(comp_path, prop.name, items[0])] += 1
        elif prop.name in _LIST_TEXT_PROPS:
            items, syn_errs = _unescape_text_value(
                prop.value, allow_unescaped_comma=True
            )
            if check_syntax:
                errors.extend(f"{comp_path}/{prop.name}: {e}" for e in syn_errs)
            for item in items:
                counts[(comp_path, prop.name, item)] += 1
    return counts, errors


def wire_text_escaping_preserved(pair: WirePair) -> list[str]:
    """I-W-004: RFC 5545 §3.3.11 TEXT escaping is valid and logical text survives round-trip."""
    try:
        after_texts, errors = _collect_text_map(pair.ics_after, check_syntax=True)
        if pair.ics_before is None:
            return errors
        before_texts, _ = _collect_text_map(pair.ics_before, check_syntax=False)
    except ValueError as err:
        return [f"ABNF parse error: {err}"]
    for key, count in (before_texts - after_texts).items():
        comp_path, name, text = key
        errors.append(f"{comp_path}/{name}: lost {count}x logical text {text!r}")
    for key, count in (after_texts - before_texts).items():
        comp_path, name, text = key
        errors.append(f"{comp_path}/{name}: added {count}x logical text {text!r}")
    return errors


def _is_allowed_child(parent: str, child: str) -> bool:
    if child == "VCALENDAR" or parent in _LEAF_COMPONENTS:
        return False
    if child in _TZ_OBSERVANCE_COMPONENTS:
        return parent == "VTIMEZONE"
    if child == "VALARM":
        return parent in ("VEVENT", "VTODO")
    if child in _TOP_LEVEL_CALENDAR_COMPONENTS:
        return parent == "VCALENDAR"
    return parent != "VTIMEZONE"


def wire_calendar_structure_and_nesting(pair: WirePair) -> list[str]:
    """I-W-005: VCALENDAR has PRODID + VERSION:2.0 and component nesting obeys RFC 5545 §3.4/§3.6."""
    errors: list[str] = []
    stack: list[tuple[str, dict[str, list[str]]]] = []
    saw_vcalendar = False

    try:
        parsed = parse_ics_abnf(pair.ics_after, strict_crlf=False)
    except ValueError as err:
        return [f"ABNF parse error: {err}"]

    for prop in parsed:
        if prop.name == "begin":
            comp = prop.value.upper()
            if not stack:
                if comp != "VCALENDAR":
                    errors.append(f"top-level component must be VCALENDAR, got {comp}")
                else:
                    saw_vcalendar = True
            else:
                parent = stack[-1][0]
                if not _is_allowed_child(parent, comp):
                    errors.append(f"{comp} is not allowed inside {parent}")
            stack.append((comp, {}))
            continue
        if prop.name == "end":
            end_comp = prop.value.upper()
            if not stack:
                errors.append(f"unexpected END:{end_comp} with empty stack")
                continue
            comp, props = stack.pop()
            if end_comp != comp:
                errors.append(f"mismatched END:{end_comp} for BEGIN:{comp}")
            if comp == "VCALENDAR":
                prodids = props.get("prodid", [])
                versions = props.get("version", [])
                if len(prodids) != 1 or not prodids[0].strip():
                    errors.append(
                        f"VCALENDAR must have exactly one non-empty PRODID, got {prodids!r}"
                    )
                if versions != ["2.0"]:
                    errors.append(
                        f"VCALENDAR must have exactly one VERSION:2.0, got {versions!r}"
                    )
            continue
        if not stack:
            errors.append(
                f"stray top-level property {prop.name.upper()} outside VCALENDAR"
            )
            continue
        stack[-1][1].setdefault(prop.name, []).append(prop.value)

    for unclosed, _ in reversed(stack):
        errors.append(f"unclosed BEGIN:{unclosed} missing END:{unclosed}")
    if not saw_vcalendar:
        errors.append("ICS stream contains no VCALENDAR component")
    return errors


def _parse_local_ical_dt(token: str) -> tuple[int, int, int, int, int, int] | None:
    upper = token.upper()
    if len(upper) != 15 or upper[8] != "T":
        return None
    if not (upper[:8].isdigit() and upper[9:].isdigit()):
        return None
    return (
        int(upper[0:4]),
        int(upper[4:6]),
        int(upper[6:8]),
        int(upper[9:11]),
        int(upper[11:13]),
        int(upper[13:15]),
    )


def _iter_datetime_tokens(raw_value: str, value_type: str | None) -> list[str]:
    """Expand comma-separated DATE-TIME or PERIOD property values into date-time tokens."""
    tokens: list[str] = []
    for item in raw_value.split(","):
        stripped = item.strip()
        if value_type == "PERIOD" and "/" in stripped:
            start_tok, end_tok = stripped.split("/", 1)
            tokens.append(start_tok)
            if not end_tok.upper().startswith(("P", "+", "-")):
                tokens.append(end_tok)
        else:
            tokens.append(stripped)
    return tokens


def wire_tzid_datetimes_valid_no_dst_gap(pair: WirePair) -> list[str]:
    """I-W-006: Serialized TZID DATE-TIME properties never land in a spring-forward DST gap."""
    errors: list[str] = []
    try:
        props = _walk_with_paths(pair.ics_after)
    except ValueError as err:
        return [f"ABNF parse error: {err}"]
    for comp_path, prop in props:
        leaf = comp_path.rsplit("/", 1)[-1].split("[", 1)[0] if comp_path else ""
        if leaf not in ("VEVENT", "VTODO", "VJOURNAL"):
            continue
        if prop.name not in _DATETIME_PROPS:
            continue
        tzid: str | None = None
        value_type: str | None = None
        for param in prop.params:
            pname = param.name.upper()
            if pname == "TZID" and param.values:
                tzid = param.values[0]
            elif pname == "VALUE" and param.values:
                value_type = param.values[0].upper()
        if not tzid or value_type == "DATE":
            continue
        iana_name = tzid.lstrip("/")
        try:
            tz = ZoneInfo(iana_name)
        except (ZoneInfoNotFoundError, ValueError):
            continue
        for token in _iter_datetime_tokens(prop.value, value_type):
            parts = _parse_local_ical_dt(token)
            if parts is None:
                continue
            try:
                dt = datetime.datetime(*parts, tzinfo=tz)
            except ValueError:
                errors.append(f"{comp_path}/{prop.name}: invalid date-time {token!r}")
                continue
            rt = dt.astimezone(datetime.UTC).astimezone(tz)
            if (rt.year, rt.month, rt.day, rt.hour, rt.minute, rt.second) != parts:
                errors.append(
                    f"{comp_path}/{prop.name}: TZID={tzid}:{token} lands in a "
                    f"non-existent spring-forward DST gap (resolves to {rt.isoformat()})"
                )
    return errors


_FLOATING_DT_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$", re.IGNORECASE
)
_UTC_DT_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$", re.IGNORECASE
)
_UTC_OFFSET_RE = re.compile(r"^([+-])(\d{2})(\d{2})(\d{2})?$")
_AUDIO_FORBIDDEN_PROPS = ("description", "summary", "attendee")
_DISPLAY_FORBIDDEN_PROPS = ("summary", "attendee", "attach")


def _is_valid_ical_datetime(raw: str, *, require_utc: bool) -> bool:
    """Validate an RFC 5545 DATE-TIME token including real calendar date/time bounds."""
    match = (_UTC_DT_RE if require_utc else _FLOATING_DT_RE).match(raw)
    if not match:
        return False
    y, mo, d, hh, mm, ss = (int(g) for g in match.groups())
    try:
        datetime.date(y, mo, d)
    except ValueError:
        return False
    return 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 60


@dataclass
class _ComponentNode:
    kind: str
    path: str
    props: list[AbnfProperty]
    children: list[_ComponentNode]


def _parse_component_tree(ics: str) -> tuple[list[_ComponentNode], list[str]]:
    """Build a component tree from raw ICS and report any ABNF or BEGIN/END errors."""
    try:
        parsed = parse_ics_abnf(ics, strict_crlf=False, decode_caret_escapes=True)
    except ValueError as err:
        return [], [f"ABNF parse error: {err}"]

    roots: list[_ComponentNode] = []
    stack: list[_ComponentNode] = []
    child_counts: list[dict[str, int]] = [{}]
    errors: list[str] = []
    for prop in parsed:
        if prop.name == "begin":
            comp = prop.value.upper()
            sibling = child_counts[-1]
            idx = sibling.get(comp, 0)
            sibling[comp] = idx + 1
            parent_path = stack[-1].path if stack else ""
            path = f"{parent_path}/{comp}[{idx}]" if parent_path else f"{comp}[{idx}]"
            node = _ComponentNode(kind=comp, path=path, props=[], children=[])
            if stack:
                stack[-1].children.append(node)
            else:
                roots.append(node)
            stack.append(node)
            child_counts.append({})
        elif prop.name == "end":
            end_comp = prop.value.upper()
            if not stack:
                errors.append(f"unexpected END:{end_comp} with empty stack")
                continue
            top = stack.pop()
            child_counts.pop()
            if end_comp != top.kind:
                errors.append(f"mismatched END:{end_comp} for BEGIN:{top.kind}")
        elif stack:
            stack[-1].props.append(prop)
    errors.extend(
        f"unclosed BEGIN:{unclosed.kind} missing END:{unclosed.kind}"
        for unclosed in reversed(stack)
    )
    return roots, errors


def _iter_nodes(
    nodes: list[_ComponentNode], parent: _ComponentNode | None = None
) -> list[tuple[_ComponentNode, _ComponentNode | None]]:
    out: list[tuple[_ComponentNode, _ComponentNode | None]] = []
    for node in nodes:
        out.append((node, parent))
        out.extend(_iter_nodes(node.children, node))
    return out


def _props_by_name(node: _ComponentNode) -> dict[str, list[AbnfProperty]]:
    grouped: dict[str, list[AbnfProperty]] = {}
    for prop in node.props:
        grouped.setdefault(prop.name, []).append(prop)
    return grouped


def _has_param(prop: AbnfProperty, name: str) -> bool:
    target = name.upper()
    return any(param.name.upper() == target for param in prop.params)


def _single_param_value(
    prop: AbnfProperty, name: str, prop_path: str
) -> tuple[str | None, list[str]]:
    """Return the single value of a non-repeatable parameter, reporting duplicate occurrences."""
    target = name.upper()
    matches = [param for param in prop.params if param.name.upper() == target]
    if not matches:
        return None, []
    if len(matches) > 1:
        return None, [f"{prop_path}: parameter {target} must not occur more than once"]
    if len(matches[0].values) != 1:
        return None, [
            f"{prop_path}: parameter {target} must have a single value, got {matches[0].values!r}"
        ]
    return matches[0].values[0], []


def _is_valid_utc_offset(raw: str) -> bool:
    match = _UTC_OFFSET_RE.match(raw)
    if not match:
        return False
    sign, hh, mm, ss = match.groups()
    hours, minutes = int(hh), int(mm)
    seconds = int(ss) if ss is not None else 0
    if hours > 23 or minutes > 59 or seconds > 59:
        return False
    return not (sign == "-" and hours == 0 and minutes == 0 and seconds == 0)


def _check_vtimezone_observance(obs: _ComponentNode) -> list[str]:
    errors = [
        f"{obs.path}: illegal sub-component {child.kind} inside {obs.kind}"
        for child in obs.children
    ]
    props = _props_by_name(obs)

    dtstarts = props.get("dtstart", [])
    if len(dtstarts) != 1:
        errors.append(f"{obs.path}: must have exactly one DTSTART, got {len(dtstarts)}")
    else:
        ds = dtstarts[0]
        if _has_param(ds, "TZID"):
            errors.append(f"{obs.path}/dtstart: must be floating local time (no TZID)")
        raw_val_type, val_errs = _single_param_value(ds, "VALUE", f"{obs.path}/dtstart")
        errors.extend(val_errs)
        if not val_errs:
            val_type = (raw_val_type or "DATE-TIME").upper()
            if val_type != "DATE-TIME" or not _is_valid_ical_datetime(
                ds.value, require_utc=False
            ):
                errors.append(
                    f"{obs.path}/dtstart: must be floating DATE-TIME, got {ds.value!r}"
                )

    for key in ("tzoffsetfrom", "tzoffsetto"):
        vals = props.get(key, [])
        if len(vals) != 1:
            errors.append(
                f"{obs.path}: must have exactly one {key.upper()}, got {len(vals)}"
            )
        elif not _is_valid_utc_offset(vals[0].value):
            errors.append(f"{obs.path}/{key}: invalid UTC-OFFSET {vals[0].value!r}")

    for rrule in props.get("rrule", []):
        for part in rrule.value.split(";"):
            if part.upper().startswith("UNTIL="):
                until_val = part.split("=", 1)[1]
                if not _is_valid_ical_datetime(until_val, require_utc=True):
                    errors.append(
                        f"{obs.path}/rrule: UNTIL must be UTC DATE-TIME, got {until_val!r}"
                    )

    for rdate in props.get("rdate", []):
        if _has_param(rdate, "TZID"):
            errors.append(f"{obs.path}/rdate: must be floating local time (no TZID)")
        raw_val_type, val_errs = _single_param_value(
            rdate, "VALUE", f"{obs.path}/rdate"
        )
        errors.extend(val_errs)
        if val_errs:
            continue
        val_type = (raw_val_type or "DATE-TIME").upper()
        if val_type != "DATE-TIME":
            errors.append(
                f"{obs.path}/rdate: must have VALUE=DATE-TIME, got VALUE={val_type!r}"
            )
        else:
            errors.extend(
                f"{obs.path}/rdate: must be floating DATE-TIME, got {token!r}"
                for token in rdate.value.split(",")
                if not _is_valid_ical_datetime(token, require_utc=False)
            )
    return errors


def wire_vtimezone_internal_validity(pair: WirePair) -> list[str]:
    """I-W-007: Every VTIMEZONE has TZID and valid STANDARD/DAYLIGHT observances (RFC 5545 §3.6.5)."""
    roots, errors = _parse_component_tree(pair.ics_after)
    seen_tzids_by_parent: dict[str, set[str]] = {}
    for node, parent in _iter_nodes(roots):
        if node.kind != "VTIMEZONE":
            continue
        if parent is None or parent.kind != "VCALENDAR":
            parent_kind = parent.kind if parent is not None else "top-level"
            errors.append(
                f"{node.path}: VTIMEZONE must be nested inside VCALENDAR, got {parent_kind}"
            )
        props = _props_by_name(node)
        tzids = props.get("tzid", [])
        if len(tzids) != 1:
            errors.append(f"{node.path}: must have exactly one TZID, got {len(tzids)}")
        elif not tzids[0].value.strip():
            errors.append(f"{node.path}/tzid: TZID must be non-empty")
        else:
            parent_key = parent.path if parent is not None else ""
            seen = seen_tzids_by_parent.setdefault(parent_key, set())
            tzid_val = tzids[0].value
            if tzid_val in seen:
                errors.append(f"{node.path}: duplicate VTIMEZONE TZID {tzid_val!r}")
            seen.add(tzid_val)

        for opt_single in ("last-modified", "tzurl"):
            if len(props.get(opt_single, [])) > 1:
                errors.append(
                    f"{node.path}: {opt_single.upper()} must not occur more than once"
                )

        observances: list[_ComponentNode] = []
        for child in node.children:
            if child.kind in ("STANDARD", "DAYLIGHT"):
                observances.append(child)
            else:
                errors.append(
                    f"{node.path}: illegal sub-component {child.kind} inside VTIMEZONE"
                )
        if not observances:
            errors.append(
                f"{node.path}: must contain at least one STANDARD or DAYLIGHT sub-component"
            )
        for obs in observances:
            errors.extend(_check_vtimezone_observance(obs))
    return errors


def _check_valarm_trigger(
    alarm: _ComponentNode,
    trigger: AbnfProperty,
    parent: _ComponentNode | None,
) -> list[str]:
    errors: list[str] = []
    trig_path = f"{alarm.path}/trigger"
    if _has_param(trigger, "TZID"):
        errors.append(f"{trig_path}: TZID is forbidden on TRIGGER")

    raw_val_type, val_errs = _single_param_value(trigger, "VALUE", trig_path)
    errors.extend(val_errs)
    related, rel_errs = _single_param_value(trigger, "RELATED", trig_path)
    errors.extend(rel_errs)
    if val_errs:
        return errors

    val_type = (raw_val_type or "DURATION").upper()
    if val_type == "DATE-TIME":
        if not _is_valid_ical_datetime(trigger.value, require_utc=True):
            errors.append(
                f"{trig_path}: VALUE=DATE-TIME must be UTC, got {trigger.value!r}"
            )
        if related is not None:
            errors.append(
                f"{trig_path}: RELATED={related!r} is forbidden with VALUE=DATE-TIME"
            )
        return errors

    if val_type != "DURATION":
        errors.append(f"{trig_path}: unsupported VALUE={val_type!r}")
        return errors

    raw_trig = trigger.value
    unsigned_trig = raw_trig[1:] if raw_trig.startswith(("-", "+")) else raw_trig
    if (
        not unsigned_trig
        or unsigned_trig.startswith(("-", "+"))
        or try_parse_duration(unsigned_trig) is None
    ):
        errors.append(f"{trig_path}: invalid DURATION {trigger.value!r}")

    if rel_errs:
        return errors

    rel_up = (related or "START").upper()
    if rel_up not in ("START", "END"):
        errors.append(f"{trig_path}: invalid RELATED={related!r}")
    elif parent is not None:
        pprops = _props_by_name(parent)
        if rel_up == "START":
            if parent.kind in ("VEVENT", "VTODO") and "dtstart" not in pprops:
                errors.append(
                    f"{trig_path}: RELATED=START requires parent {parent.kind} DTSTART"
                )
        elif parent.kind == "VEVENT" and not (
            "dtend" in pprops or ("dtstart" in pprops and "duration" in pprops)
        ):
            errors.append(
                f"{trig_path}: RELATED=END requires parent VEVENT DTEND or DTSTART+DURATION"
            )
        elif parent.kind == "VTODO" and not (
            "due" in pprops or ("dtstart" in pprops and "duration" in pprops)
        ):
            errors.append(
                f"{trig_path}: RELATED=END requires parent VTODO DUE or DTSTART+DURATION"
            )
    return errors


def _check_valarm_repeat_duration(
    alarm: _ComponentNode, props: dict[str, list[AbnfProperty]]
) -> list[str]:
    errors: list[str] = []
    repeats = props.get("repeat", [])
    durations = props.get("duration", [])
    if bool(repeats) != bool(durations):
        errors.append(
            f"{alarm.path}: REPEAT and DURATION must both be present or both omitted"
        )
    if len(repeats) > 1:
        errors.append(f"{alarm.path}: REPEAT must not occur more than once")
    elif len(repeats) == 1:
        raw_rep = repeats[0].value
        unsigned_rep = raw_rep[1:] if raw_rep.startswith("+") else raw_rep
        if not (unsigned_rep and unsigned_rep.isascii() and unsigned_rep.isdigit()):
            errors.append(
                f"{alarm.path}/repeat: must be non-negative integer, got {raw_rep!r}"
            )
    if len(durations) > 1:
        errors.append(f"{alarm.path}: DURATION must not occur more than once")
    elif len(durations) == 1:
        raw_dur = durations[0].value
        dur = try_parse_duration(raw_dur)
        if dur is None or dur.delta.total_seconds() <= 0:
            errors.append(
                f"{alarm.path}/duration: must be a positive DURATION, got {raw_dur!r}"
            )
    return errors


def wire_valarm_structural_validity(pair: WirePair) -> list[str]:
    """I-W-008: Every VALARM satisfies RFC 5545 §3.6.6 / §3.8.6.3 structural constraints."""
    roots, errors = _parse_component_tree(pair.ics_after)
    for node, parent in _iter_nodes(roots):
        if node.kind != "VALARM":
            continue
        if parent is None or parent.kind not in ("VEVENT", "VTODO"):
            parent_kind = parent.kind if parent is not None else "top-level"
            errors.append(
                f"{node.path}: VALARM must be nested inside VEVENT or VTODO, got {parent_kind}"
            )
        for child in node.children:
            errors.append(
                f"{node.path}: illegal sub-component {child.kind} inside VALARM"
            )
        props = _props_by_name(node)
        actions = props.get("action", [])
        triggers = props.get("trigger", [])
        if len(actions) != 1:
            errors.append(
                f"{node.path}: must have exactly one ACTION, got {len(actions)}"
            )
        elif not actions[0].value.strip():
            errors.append(f"{node.path}/action: ACTION must be non-empty")
        if len(triggers) != 1:
            errors.append(
                f"{node.path}: must have exactly one TRIGGER, got {len(triggers)}"
            )
        else:
            errors.extend(_check_valarm_trigger(node, triggers[0], parent))

        errors.extend(_check_valarm_repeat_duration(node, props))

        if len(actions) == 1 and actions[0].value.strip():
            action = actions[0].value.upper()
            if action == "DISPLAY":
                if len(props.get("description", [])) != 1:
                    errors.append(
                        f"{node.path}: ACTION=DISPLAY requires exactly one DESCRIPTION"
                    )
                for forbidden in _DISPLAY_FORBIDDEN_PROPS:
                    if props.get(forbidden):
                        errors.append(
                            f"{node.path}: ACTION=DISPLAY forbids {forbidden.upper()}"
                        )
            elif action == "EMAIL":
                if len(props.get("description", [])) != 1:
                    errors.append(
                        f"{node.path}: ACTION=EMAIL requires exactly one DESCRIPTION"
                    )
                if len(props.get("summary", [])) != 1:
                    errors.append(
                        f"{node.path}: ACTION=EMAIL requires exactly one SUMMARY"
                    )
                if not props.get("attendee"):
                    errors.append(
                        f"{node.path}: ACTION=EMAIL requires at least one ATTENDEE"
                    )
            elif action == "AUDIO":
                if len(props.get("attach", [])) > 1:
                    errors.append(
                        f"{node.path}: ACTION=AUDIO allows at most one ATTACH"
                    )
                for forbidden in _AUDIO_FORBIDDEN_PROPS:
                    if props.get(forbidden):
                        errors.append(
                            f"{node.path}: ACTION=AUDIO forbids {forbidden.upper()}"
                        )
    return errors


_JOURNAL_STATUSES = frozenset({"DRAFT", "FINAL", "CANCELLED"})
_JOURNAL_FORBIDDEN_PROPS = ("dtend", "due", "duration")


def _parse_utc_dt_instant(raw: str) -> datetime.datetime | None:
    """Parse a valid RFC 5545 UTC DATE-TIME into a naive UTC datetime for ordering."""
    if not _is_valid_ical_datetime(raw, require_utc=True):
        return None
    y, mo, d = int(raw[0:4]), int(raw[4:6]), int(raw[6:8])
    hh, mm, ss = int(raw[9:11]), int(raw[11:13]), min(int(raw[13:15]), 59)
    return datetime.datetime(y, mo, d, hh, mm, ss)


def _check_vfreebusy_period(path: str, token: str) -> list[str]:
    if "/" not in token:
        return [f"{path}/freebusy: PERIOD missing '/' separator: {token!r}"]
    start_raw, end_raw = token.split("/", 1)
    start_dt = _parse_utc_dt_instant(start_raw)
    if start_dt is None:
        return [
            f"{path}/freebusy: PERIOD start must be UTC DATE-TIME, got {start_raw!r}"
        ]
    if end_raw.startswith(("P", "+P")):
        dur = try_parse_duration(end_raw)
        if dur is None or dur.delta.total_seconds() <= 0:
            return [
                f"{path}/freebusy: PERIOD duration must be positive, got {end_raw!r}"
            ]
        return []
    end_dt = _parse_utc_dt_instant(end_raw)
    if end_dt is None:
        return [
            f"{path}/freebusy: PERIOD end must be UTC DATE-TIME or positive DURATION, got {end_raw!r}"
        ]
    if end_dt <= start_dt:
        return [
            f"{path}/freebusy: PERIOD end {end_raw!r} must be later than start {start_raw!r}"
        ]
    return []


def wire_vfreebusy_structural_validity(pair: WirePair) -> list[str]:
    """I-W-009: Every VFREEBUSY satisfies RFC 5545 §3.6.4 / §3.8.2.6 constraints."""
    roots, errors = _parse_component_tree(pair.ics_after)
    for node, _ in _iter_nodes(roots):
        if node.kind != "VFREEBUSY":
            continue
        props = _props_by_name(node)
        uids = props.get("uid", [])
        if len(uids) != 1 or not uids[0].value.strip():
            errors.append(
                f"{node.path}: must have exactly one non-empty UID, got {len(uids)}"
            )
        dtstamps = props.get("dtstamp", [])
        if len(dtstamps) != 1 or not _is_valid_ical_datetime(
            dtstamps[0].value, require_utc=True
        ):
            errors.append(f"{node.path}: must have exactly one UTC DTSTAMP")

        bounds: dict[str, datetime.datetime] = {}
        for key in ("dtstart", "dtend"):
            vals = props.get(key, [])
            if len(vals) > 1:
                errors.append(
                    f"{node.path}: {key.upper()} must not occur more than once"
                )
            elif len(vals) == 1:
                prop = vals[0]
                prop_path = f"{node.path}/{key}"
                if _has_param(prop, "TZID"):
                    errors.append(
                        f"{prop_path}: TZID is forbidden on VFREEBUSY {key.upper()}"
                    )
                raw_val_type, p_errs = _single_param_value(prop, "VALUE", prop_path)
                errors.extend(p_errs)
                val_type = (raw_val_type or "DATE-TIME").upper()
                parsed = (
                    _parse_utc_dt_instant(prop.value)
                    if val_type == "DATE-TIME"
                    else None
                )
                if parsed is None:
                    errors.append(
                        f"{prop_path}: VFREEBUSY {key.upper()} must be UTC DATE-TIME, got {prop.value!r}"
                    )
                else:
                    bounds[key] = parsed
        if (
            "dtstart" in bounds
            and "dtend" in bounds
            and bounds["dtend"] <= bounds["dtstart"]
        ):
            errors.append(f"{node.path}: DTEND must be strictly later than DTSTART")

        for fb in props.get("freebusy", []):
            if _has_param(fb, "TZID"):
                errors.append(f"{node.path}/freebusy: TZID is forbidden on FREEBUSY")
            for token in fb.value.split(","):
                errors.extend(_check_vfreebusy_period(node.path, token))
    return errors


def wire_vjournal_structural_validity(pair: WirePair) -> list[str]:
    """I-W-010: Every VJOURNAL satisfies RFC 5545 §3.6.3 / §3.8.1.11 constraints."""
    roots, errors = _parse_component_tree(pair.ics_after)
    for node, _ in _iter_nodes(roots):
        if node.kind != "VJOURNAL":
            continue
        props = _props_by_name(node)
        uids = props.get("uid", [])
        if len(uids) != 1 or not uids[0].value.strip():
            errors.append(
                f"{node.path}: must have exactly one non-empty UID, got {len(uids)}"
            )
        dtstamps = props.get("dtstamp", [])
        if len(dtstamps) != 1 or not _is_valid_ical_datetime(
            dtstamps[0].value, require_utc=True
        ):
            errors.append(f"{node.path}: must have exactly one UTC DTSTAMP")

        statuses = props.get("status", [])
        if len(statuses) > 1:
            errors.append(f"{node.path}: STATUS must not occur more than once")
        elif len(statuses) == 1 and statuses[0].value.upper() not in _JOURNAL_STATUSES:
            errors.append(
                f"{node.path}/status: invalid VJOURNAL STATUS {statuses[0].value!r}"
            )

        for key in ("created", "last-modified"):
            vals = props.get(key, [])
            if len(vals) > 1:
                errors.append(
                    f"{node.path}: {key.upper()} must not occur more than once"
                )
            elif len(vals) == 1 and not _is_valid_ical_datetime(
                vals[0].value, require_utc=True
            ):
                errors.append(
                    f"{node.path}/{key}: must be UTC DATE-TIME, got {vals[0].value!r}"
                )

        for forbidden in _JOURNAL_FORBIDDEN_PROPS:
            if props.get(forbidden):
                errors.append(
                    f"{node.path}: VJOURNAL forbids {forbidden.upper()} (RFC 5545 §3.6.3)"
                )
    return errors


WIRE_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_abnf_and_structure": wire_abnf_and_structure,
    "wire_parameters_preserved": wire_parameters_preserved,
    "wire_roundtrip_idempotent": wire_roundtrip_idempotent,
    "wire_text_escaping_preserved": wire_text_escaping_preserved,
    "wire_calendar_structure_and_nesting": wire_calendar_structure_and_nesting,
    "wire_tzid_datetimes_valid_no_dst_gap": wire_tzid_datetimes_valid_no_dst_gap,
    "wire_vtimezone_internal_validity": wire_vtimezone_internal_validity,
    "wire_valarm_structural_validity": wire_valarm_structural_validity,
    "wire_vfreebusy_structural_validity": wire_vfreebusy_structural_validity,
    "wire_vjournal_structural_validity": wire_vjournal_structural_validity,
}
