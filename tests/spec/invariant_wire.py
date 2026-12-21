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
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .abnf_grammar import (
    AbnfProperty,
    check_property_parameters_preserved,
    parse_ics_abnf,
    validate_ics_wire_format,
)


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


WIRE_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_abnf_and_structure": wire_abnf_and_structure,
    "wire_parameters_preserved": wire_parameters_preserved,
    "wire_roundtrip_idempotent": wire_roundtrip_idempotent,
    "wire_text_escaping_preserved": wire_text_escaping_preserved,
    "wire_calendar_structure_and_nesting": wire_calendar_structure_and_nesting,
    "wire_tzid_datetimes_valid_no_dst_gap": wire_tzid_datetimes_valid_no_dst_gap,
}
