"""Clean-room wire-format and ICS round-trip invariant predicates (`I-W-###`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
import datetime
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .abnf import (
    AbnfProperty,
    ComponentNode,
    ParameterLossViolation,
    check_property_parameters_preserved,
    iter_component_nodes,
    parse_component_tree,
    parse_ics_abnf,
    validate_ics_wire_format,
    walk_component_properties,
)
from ..oracle.duration import try_parse_duration


@dataclass(frozen=True)
class WirePair:
    """Wire-format input for a `WIRE`-scoped invariant check."""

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


def _format_param_loss_violations(
    violations: list[ParameterLossViolation],
) -> list[str]:
    return [
        (
            f"{v.component_path}/{v.property_name}: missing "
            f"{[(p.name, p.values) for p in v.missing_params]} "
            f"(actual={None if v.actual_params is None else [(p.name, p.values) for p in v.actual_params]})"
        )
        for v in violations
    ]


def wire_parameters_preserved(pair: WirePair) -> list[str]:
    """I-W-002: Every property parameter in the input ICS survives round-trip serialization."""
    if pair.ics_before is None:
        return ["wire_parameters_preserved requires ics_before"]
    return _format_param_loss_violations(
        check_property_parameters_preserved(pair.ics_before, pair.ics_after)
    )


def wire_rfc5545_property_parameters(pair: WirePair) -> list[str]:
    """I-W-049: RFC 5545 §3.2 general, quoted, and X-* property parameter preservation."""
    if pair.ics_before is None:
        return ["wire_rfc5545_property_parameters requires ics_before"]
    after_tree = parse_component_tree(pair.ics_after)
    if after_tree.errors:
        return list(after_tree.errors)
    return _format_param_loss_violations(
        check_property_parameters_preserved(
            pair.ics_before, pair.ics_after, case_insensitive_unquoted=True
        )
    )


def _canonical_property_multiset(
    ics: str,
) -> Counter[tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...], str]]:
    """Return a canonical multiset of `(comp_path, name, sorted_params, value)`."""
    counts: Counter[tuple[str, str, tuple[tuple[str, tuple[str, ...]], ...], str]] = (
        Counter()
    )
    for comp_path, prop in walk_component_properties(ics):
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
    {"summary", "description", "location", "comment", "contact", "name"}
)
_LIST_TEXT_PROPS = frozenset({"categories", "resources", "location-type"})
_DATETIME_PROPS = frozenset(
    {"dtstart", "dtend", "due", "recurrence-id", "exdate", "rdate"}
)
_TOP_LEVEL_CALENDAR_COMPONENTS = frozenset(
    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "VTIMEZONE"}
)
_TZ_OBSERVANCE_COMPONENTS = frozenset({"STANDARD", "DAYLIGHT"})
_NO_EXTENSION_CHILD_PARENTS = frozenset(
    {
        "VTIMEZONE",
        "VJOURNAL",
        "VFREEBUSY",
        "VALARM",
        "VLOCATION",
        "STANDARD",
        "DAYLIGHT",
    }
)


def _unescape_text_value(
    raw: str, *, allow_unescaped_comma: bool
) -> tuple[list[str], list[str]]:
    """Decode an RFC 5545 §3.3.11 TEXT value, returning `(items, syntax_errors)`."""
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


def _collect_text_map(
    ics: str, *, check_syntax: bool
) -> tuple[Counter[tuple[str, str, str]], list[str]]:
    """Collect `(comp_path, prop_name, logical_text)` multiset and optional escaping errors."""
    counts: Counter[tuple[str, str, str]] = Counter()
    errors: list[str] = []
    for comp_path, prop in walk_component_properties(ics):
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
    if child == "VCALENDAR":
        return False
    if child == "VLOCATION":
        return parent in ("VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY")
    if child in _TZ_OBSERVANCE_COMPONENTS:
        return parent == "VTIMEZONE"
    if child == "VALARM":
        return parent in ("VEVENT", "VTODO")
    if child in _TOP_LEVEL_CALENDAR_COMPONENTS:
        return parent == "VCALENDAR"
    return parent not in _NO_EXTENSION_CHILD_PARENTS


def wire_calendar_structure_and_nesting(pair: WirePair) -> list[str]:
    """I-W-005: VCALENDAR has PRODID + VERSION:2.0 and component nesting obeys RFC 5545 §3.4/§3.6."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    if errors and not tree.roots and not tree.stray_properties:
        return errors

    errors.extend(
        f"stray top-level property {prop.name.upper()} outside VCALENDAR"
        for prop in tree.stray_properties
    )

    saw_vcalendar = False
    for node, parent in iter_component_nodes(tree.roots):
        if parent is None:
            if node.kind != "VCALENDAR":
                errors.append(f"top-level component must be VCALENDAR, got {node.kind}")
            else:
                saw_vcalendar = True
                props = props_by_name(node)
                prodids = [p.value for p in props.get("prodid", [])]
                versions = [p.value for p in props.get("version", [])]
                if len(prodids) != 1 or not prodids[0].strip():
                    errors.append(
                        f"VCALENDAR must have exactly one non-empty PRODID, got {prodids!r}"
                    )
                if versions != ["2.0"]:
                    errors.append(
                        f"VCALENDAR must have exactly one VERSION:2.0, got {versions!r}"
                    )
        elif not _is_allowed_child(parent.kind, node.kind):
            errors.append(f"{node.kind} is not allowed inside {parent.kind}")

    if not saw_vcalendar:
        errors.append("ICS stream contains no VCALENDAR component")
    return errors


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
        props = walk_component_properties(pair.ics_after)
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
            match = _FLOATING_DT_RE.match(token)
            if match is None:
                continue
            parts = tuple(int(g) for g in match.groups())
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


def _parse_ical_datetime_parts(
    raw: str, *, require_utc: bool
) -> tuple[int, int, int, int, int, int] | None:
    """Validate and split an RFC 5545 DATE-TIME token (allowing leap second 60)."""
    match = (_UTC_DT_RE if require_utc else _FLOATING_DT_RE).match(raw)
    if not match:
        return None
    y, mo, d, hh, mm, ss = (int(g) for g in match.groups())
    try:
        datetime.date(y, mo, d)
    except ValueError:
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 60):
        return None
    return y, mo, d, hh, mm, ss


def _is_valid_ical_datetime(raw: str, *, require_utc: bool) -> bool:
    """Validate an RFC 5545 DATE-TIME token including real calendar date/time bounds."""
    return _parse_ical_datetime_parts(raw, require_utc=require_utc) is not None


def props_by_name(node: ComponentNode) -> dict[str, list[AbnfProperty]]:
    """Group a component node's properties by lowercased property name."""
    grouped: dict[str, list[AbnfProperty]] = {}
    for prop in node.props:
        grouped.setdefault(prop.name, []).append(prop)
    return grouped


def _has_param(prop: AbnfProperty, name: str) -> bool:
    target = name.upper()
    return any(param.name.upper() == target for param in prop.params)


def single_param_value(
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


def _check_vtimezone_observance(obs: ComponentNode) -> list[str]:
    errors = [
        f"{obs.path}: illegal sub-component {child.kind} inside {obs.kind}"
        for child in obs.children
    ]
    props = props_by_name(obs)

    dtstarts = props.get("dtstart", [])
    if len(dtstarts) != 1:
        errors.append(f"{obs.path}: must have exactly one DTSTART, got {len(dtstarts)}")
    else:
        ds = dtstarts[0]
        if _has_param(ds, "TZID"):
            errors.append(f"{obs.path}/dtstart: must be floating local time (no TZID)")
        raw_val_type, val_errs = single_param_value(ds, "VALUE", f"{obs.path}/dtstart")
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
        raw_val_type, val_errs = single_param_value(rdate, "VALUE", f"{obs.path}/rdate")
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
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    seen_tzids_by_parent: dict[str, set[str]] = {}
    for node, parent in iter_component_nodes(tree.roots):
        if node.kind != "VTIMEZONE":
            continue
        if parent is None or parent.kind != "VCALENDAR":
            parent_kind = parent.kind if parent is not None else "top-level"
            errors.append(
                f"{node.path}: VTIMEZONE must be nested inside VCALENDAR, got {parent_kind}"
            )
        props = props_by_name(node)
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

        errors.extend(
            f"{node.path}: {opt_single.upper()} must not occur more than once"
            for opt_single in ("last-modified", "tzurl")
            if len(props.get(opt_single, [])) > 1
        )

        observances: list[ComponentNode] = []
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
    alarm: ComponentNode,
    trigger: AbnfProperty,
    parent: ComponentNode | None,
) -> list[str]:
    errors: list[str] = []
    trig_path = f"{alarm.path}/trigger"
    if _has_param(trigger, "TZID"):
        errors.append(f"{trig_path}: TZID is forbidden on TRIGGER")

    raw_val_type, val_errs = single_param_value(trigger, "VALUE", trig_path)
    errors.extend(val_errs)
    related, rel_errs = single_param_value(trigger, "RELATED", trig_path)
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
        pprops = props_by_name(parent)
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
    alarm: ComponentNode, props: dict[str, list[AbnfProperty]]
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
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, parent in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        if parent is None or parent.kind not in ("VEVENT", "VTODO"):
            parent_kind = parent.kind if parent is not None else "top-level"
            errors.append(
                f"{node.path}: VALARM must be nested inside VEVENT or VTODO, got {parent_kind}"
            )
        errors.extend(
            f"{node.path}: illegal sub-component {child.kind} inside VALARM"
            for child in node.children
        )
        props = props_by_name(node)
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
                errors.extend(
                    f"{node.path}: ACTION=DISPLAY forbids {forbidden.upper()}"
                    for forbidden in _DISPLAY_FORBIDDEN_PROPS
                    if props.get(forbidden)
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
                errors.extend(
                    f"{node.path}: ACTION=AUDIO forbids {forbidden.upper()}"
                    for forbidden in _AUDIO_FORBIDDEN_PROPS
                    if props.get(forbidden)
                )
    return errors


_JOURNAL_STATUSES = frozenset({"DRAFT", "FINAL", "CANCELLED"})
_JOURNAL_FORBIDDEN_PROPS = ("dtend", "due", "duration")


def _parse_utc_dt_instant(raw: str) -> datetime.datetime | None:
    """Parse a valid RFC 5545 UTC DATE-TIME into a naive UTC datetime for ordering."""
    parts = _parse_ical_datetime_parts(raw, require_utc=True)
    if parts is None:
        return None
    y, mo, d, hh, mm, ss = parts
    return datetime.datetime(y, mo, d, hh, mm, min(ss, 59))


def _check_dtstamp(
    node: ComponentNode, props: dict[str, list[AbnfProperty]]
) -> list[str]:
    """Validate that a component carries exactly one UTC DATE-TIME DTSTAMP without TZID."""
    dtstamps = props.get("dtstamp", [])
    if len(dtstamps) != 1:
        return [f"{node.path}: must have exactly one DTSTAMP, got {len(dtstamps)}"]
    prop = dtstamps[0]
    prop_path = f"{node.path}/dtstamp"
    errors: list[str] = []
    if _has_param(prop, "TZID"):
        errors.append(f"{prop_path}: DTSTAMP must not carry TZID")
    val_type, val_errs = single_param_value(prop, "VALUE", prop_path)
    errors.extend(val_errs)
    if val_type is not None and val_type.upper() != "DATE-TIME":
        errors.append(
            f"{prop_path}: DTSTAMP VALUE parameter must be DATE-TIME, got {val_type!r}"
        )
    if not _is_valid_ical_datetime(prop.value, require_utc=True):
        errors.append(f"{prop_path}: must be UTC DATE-TIME, got {prop.value!r}")
    return errors


def _check_uid_and_dtstamp(
    node: ComponentNode, props: dict[str, list[AbnfProperty]]
) -> list[str]:
    """Validate the required single UID and UTC DTSTAMP on VFREEBUSY/VJOURNAL."""
    errors: list[str] = []
    uids = props.get("uid", [])
    if len(uids) != 1 or not uids[0].value.strip():
        errors.append(
            f"{node.path}: must have exactly one non-empty UID, got {len(uids)}"
        )
    errors.extend(_check_dtstamp(node, props))
    return errors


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
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VFREEBUSY":
            continue
        props = props_by_name(node)
        errors.extend(_check_uid_and_dtstamp(node, props))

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
                raw_val_type, p_errs = single_param_value(prop, "VALUE", prop_path)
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
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VJOURNAL":
            continue
        props = props_by_name(node)
        errors.extend(_check_uid_and_dtstamp(node, props))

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

        errors.extend(
            f"{node.path}: VJOURNAL forbids {forbidden.upper()} (RFC 5545 §3.6.3)"
            for forbidden in _JOURNAL_FORBIDDEN_PROPS
            if props.get(forbidden)
        )
    return errors


_RFC6868_VALID_ESCAPES = frozenset({"n", "^", "'"})
_VLOCATION_ALLOWED_PARENTS = frozenset(
    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "PARTICIPANT"}
)
_VLOCATION_SINGLE_OPTIONAL_PROPS = ("description", "geo", "location-type", "name")


def _check_generated_caret_escapes(raw_val: str) -> list[str]:
    """Validate that every '^' in a generated parameter value is ^n, ^^, or ^'."""
    errors: list[str] = []
    i = 0
    n = len(raw_val)
    while i < n:
        if raw_val[i] != "^":
            i += 1
            continue
        if i + 1 >= n:
            errors.append(
                f"dangling unescaped '^' in generated parameter value {raw_val!r}"
            )
            break
        nxt = raw_val[i + 1]
        if nxt not in _RFC6868_VALID_ESCAPES:
            errors.append(
                f"unrecognized escape '^{nxt}' in generated parameter value {raw_val!r} "
                f"(literal '^' must be encoded as '^^')"
            )
            i += 1
            continue
        i += 2
    return errors


def wire_rfc6868_caret_parameter_escaping(pair: WirePair) -> list[str]:
    """I-W-011: Generated parameter values use valid RFC 6868 caret escaping and preserve logical values."""
    try:
        raw_after_props = parse_ics_abnf(pair.ics_after, decode_caret_escapes=False)
    except ValueError as err:
        return [f"ABNF parse error: {err}"]

    errors: list[str] = []
    for prop in raw_after_props:
        for param in prop.params:
            for raw_val in param.values:
                errors.extend(
                    f"{prop.name}/{param.name}: {err}"
                    for err in _check_generated_caret_escapes(raw_val)
                )

    if pair.ics_before is None:
        return errors

    try:
        param_violations = check_property_parameters_preserved(
            pair.ics_before, pair.ics_after
        )
    except ValueError as err:
        return [*errors, f"ABNF parse error in ics_before: {err}"]

    errors.extend(
        f"{v.component_path}/{v.property_name}: decoded parameter mismatch "
        f"expected={[(p.name, p.values) for p in v.missing_params]} "
        f"actual={None if v.actual_params is None else [(p.name, p.values) for p in v.actual_params]}"
        for v in param_violations
    )
    return errors


def _is_valid_geo(raw: str) -> bool:
    """Validate RFC 5545 §3.8.1.6 GEO `lat;lon` coordinates."""
    parts = raw.split(";")
    if len(parts) != 2:
        return False
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except ValueError:
        return False
    return (
        math.isfinite(lat)
        and math.isfinite(lon)
        and -90.0 <= lat <= 90.0
        and -180.0 <= lon <= 180.0
    )


def wire_vlocation_structural_validity(pair: WirePair) -> list[str]:
    """I-W-012: Every VLOCATION satisfies RFC 9073 §7.2 nesting and cardinality constraints."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, parent in iter_component_nodes(tree.roots):
        if node.kind != "VLOCATION":
            continue
        if parent is None or parent.kind not in _VLOCATION_ALLOWED_PARENTS:
            parent_kind = parent.kind if parent is not None else "top-level"
            errors.append(
                f"{node.path}: VLOCATION must be nested inside "
                f"VEVENT, VTODO, VJOURNAL, VFREEBUSY, or PARTICIPANT, got {parent_kind}"
            )
        errors.extend(
            f"{node.path}: illegal sub-component {child.kind} inside VLOCATION"
            for child in node.children
        )

        props = props_by_name(node)
        uids = props.get("uid", [])
        if len(uids) != 1 or not uids[0].value.strip():
            errors.append(
                f"{node.path}: must have exactly one non-empty UID, got {len(uids)}"
            )

        for key in _VLOCATION_SINGLE_OPTIONAL_PROPS:
            vals = props.get(key, [])
            if len(vals) > 1:
                errors.append(
                    f"{node.path}: {key.upper()} must not occur more than once, got {len(vals)}"
                )

        for key in ("name", "description"):
            for prop in props.get(key, []):
                _, syn_errs = _unescape_text_value(
                    prop.value, allow_unescaped_comma=False
                )
                errors.extend(f"{node.path}/{key}: {e}" for e in syn_errs)

        errors.extend(
            f"{node.path}/geo: invalid GEO coordinate {geo_prop.value!r}"
            for geo_prop in props.get("geo", [])
            if not _is_valid_geo(geo_prop.value)
        )

        for loctype_prop in props.get("location-type", []):
            items, syn_errs = _unescape_text_value(
                loctype_prop.value, allow_unescaped_comma=True
            )
            errors.extend(f"{node.path}/location-type: {e}" for e in syn_errs)
            if any(not item.strip() for item in items):
                errors.append(
                    f"{node.path}/location-type: contains empty location type in {loctype_prop.value!r}"
                )
    return errors


def wire_vtodo_required_dtstamp(pair: WirePair) -> list[str]:
    """I-W-050: Every VTODO carries exactly one UTC DTSTAMP without TZID (RFC 5545 §3.6.2)."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind == "VTODO":
            errors.extend(_check_dtstamp(node, props_by_name(node)))
    return errors


WIRE_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_abnf_and_structure": wire_abnf_and_structure,
    "wire_parameters_preserved": wire_parameters_preserved,
    "wire_rfc5545_property_parameters": wire_rfc5545_property_parameters,
    "wire_vtodo_required_dtstamp": wire_vtodo_required_dtstamp,
    "wire_roundtrip_idempotent": wire_roundtrip_idempotent,
    "wire_text_escaping_preserved": wire_text_escaping_preserved,
    "wire_calendar_structure_and_nesting": wire_calendar_structure_and_nesting,
    "wire_tzid_datetimes_valid_no_dst_gap": wire_tzid_datetimes_valid_no_dst_gap,
    "wire_vtimezone_internal_validity": wire_vtimezone_internal_validity,
    "wire_valarm_structural_validity": wire_valarm_structural_validity,
    "wire_vfreebusy_structural_validity": wire_vfreebusy_structural_validity,
    "wire_vjournal_structural_validity": wire_vjournal_structural_validity,
    "wire_rfc6868_caret_parameter_escaping": wire_rfc6868_caret_parameter_escaping,
    "wire_vlocation_structural_validity": wire_vlocation_structural_validity,
}
