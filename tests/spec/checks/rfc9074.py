"""Clean-room RFC 9074 wire-format invariant predicates (`I-W-027` through `I-W-032`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import datetime
import re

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
_AUDIO_FORBIDDEN_PROPS = ("description", "summary", "attendee")
_DISPLAY_FORBIDDEN_PROPS = ("summary", "attendee", "attach")

_KNOWN_VALARM_PROPS = frozenset(
    {
        "action",
        "trigger",
        "duration",
        "repeat",
        "description",
        "summary",
        "attendee",
        "attach",
        "uid",
        "related-to",
        "acknowledged",
        "proximity",
    }
)


def _is_valid_utc_datetime(raw: str) -> bool:
    """Return True if `raw` is a valid RFC 5545 UTC DATE-TIME (`YYYYMMDDTHHMMSSZ`)."""
    match = _UTC_DATETIME_RE.match(raw)
    if not match:
        return False
    year, month, day, hour, minute, second = (int(part) for part in match.groups())
    try:
        datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.UTC)
    except ValueError:
        return False
    return True


def _collect_valarm_subcomponents(
    ics: str,
) -> Counter[tuple[str, str, tuple[tuple[str, str], ...]]]:
    """Collect `(valarm_path, child_kind, sorted_child_props)` for VALARM subcomponents."""
    counts: Counter[tuple[str, str, tuple[tuple[str, str], ...]]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for child in node.children:
            child_props = tuple(sorted((p.name, p.value) for p in child.props))
            counts[(node.path, child.kind, child_props)] += 1
    return counts


def _collect_valarm_extension_props(ics: str) -> Counter[tuple[str, str, str]]:
    """Collect `(valarm_path, prop_name, value)` for extension properties on VALARM."""
    counts: Counter[tuple[str, str, str]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for prop in node.props:
            if prop.name not in _KNOWN_VALARM_PROPS:
                counts[(node.path, prop.name, prop.value)] += 1
    return counts


def wire_rfc9074_valarm_extensible_syntax(pair: WirePair) -> list[str]:
    """I-W-027: RFC 9074 §3 extensible VALARM syntax, action props, and nested subcomponents."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        props = _props_by_name(node)

        actions = props.get("action", [])
        if len(actions) != 1:
            errors.append(
                f"{node.path}: ACTION is required and must occur once, got {len(actions)}"
            )
        triggers = props.get("trigger", [])
        if len(triggers) != 1:
            errors.append(
                f"{node.path}: TRIGGER is required and must occur once, got {len(triggers)}"
            )

        durations = props.get("duration", [])
        repeats = props.get("repeat", [])
        if len(durations) > 1:
            errors.append(f"{node.path}: DURATION must not occur more than once")
        if len(repeats) > 1:
            errors.append(f"{node.path}: REPEAT must not occur more than once")
        if bool(durations) != bool(repeats):
            errors.append(
                f"{node.path}: DURATION and REPEAT must both occur or both be omitted"
            )

        if len(actions) == 1:
            action_val = actions[0].value.upper()
            if action_val == "AUDIO":
                if len(props.get("attach", [])) > 1:
                    errors.append(
                        f"{node.path}: AUDIO VALARM ATTACH must not occur more than once"
                    )
                errors.extend(
                    f"{node.path}: {prop_name.upper()} is not allowed on AUDIO VALARM"
                    for prop_name in _AUDIO_FORBIDDEN_PROPS
                    if props.get(prop_name)
                )
            elif action_val == "DISPLAY":
                if len(props.get("description", [])) != 1:
                    errors.append(
                        f"{node.path}: DISPLAY VALARM requires exactly one DESCRIPTION"
                    )
                errors.extend(
                    f"{node.path}: {prop_name.upper()} is not allowed on DISPLAY VALARM"
                    for prop_name in _DISPLAY_FORBIDDEN_PROPS
                    if props.get(prop_name)
                )
            elif action_val == "EMAIL":
                if len(props.get("description", [])) != 1:
                    errors.append(
                        f"{node.path}: EMAIL VALARM requires exactly one DESCRIPTION"
                    )
                if len(props.get("summary", [])) != 1:
                    errors.append(
                        f"{node.path}: EMAIL VALARM requires exactly one SUMMARY"
                    )
                if not props.get("attendee"):
                    errors.append(
                        f"{node.path}: EMAIL VALARM requires at least one ATTENDEE"
                    )

    if pair.ics_before is not None:
        before_subs = _collect_valarm_subcomponents(pair.ics_before)
        after_subs = _collect_valarm_subcomponents(pair.ics_after)
        for (valarm_path, child_kind, child_props), count in (
            before_subs - after_subs
        ).items():
            errors.append(
                f"{valarm_path}: lost {count}x nested {child_kind} subcomponent "
                f"(props={list(child_props)!r})"
            )

        before_ext = _collect_valarm_extension_props(pair.ics_before)
        after_ext = _collect_valarm_extension_props(pair.ics_after)
        for (valarm_path, prop_name, value), count in (before_ext - after_ext).items():
            errors.append(
                f"{valarm_path}/{prop_name}: lost {count}x extension property "
                f"value={value!r}"
            )
    return errors


def _collect_valarm_uids(ics: str) -> Counter[tuple[str, str]]:
    """Collect `(valarm_path, uid_value)` for every UID on a VALARM."""
    counts: Counter[tuple[str, str]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for prop in node.props:
            if prop.name == "uid":
                counts[(node.path, prop.value)] += 1
    return counts


def wire_rfc9074_valarm_uid(pair: WirePair) -> list[str]:
    """I-W-028: RFC 9074 §4 optional single-occurrence privacy-safe UID on VALARM."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        seen_sibling_uids: set[str] = set()
        for child in node.children:
            if child.kind != "VALARM":
                continue
            for uid_prop in _props_by_name(child).get("uid", []):
                if uid_prop.value in seen_sibling_uids:
                    errors.append(
                        f"{child.path}/uid: duplicate sibling VALARM UID {uid_prop.value!r} "
                        f"within {node.path}"
                    )
                seen_sibling_uids.add(uid_prop.value)
        if node.kind != "VALARM":
            continue
        uids = _props_by_name(node).get("uid", [])
        if len(uids) > 1:
            errors.append(f"{node.path}: UID must not occur more than once on VALARM")
        for uid_prop in uids:
            prop_path = f"{node.path}/uid"
            raw = uid_prop.value
            if not raw:
                errors.append(f"{prop_path}: UID must be non-empty")
                continue
            if len(raw.encode("utf-8")) >= 255:
                errors.append(
                    f"{prop_path}: UID must be less than 255 octets, "
                    f"got {len(raw.encode('utf-8'))}"
                )
            if not _IANA_TOKEN_RE.match(raw):
                errors.append(
                    f"{prop_path}: UID must conform to opaque iana-token/UUID syntax "
                    f"(no user/host/domain identifiers), got {raw!r}"
                )

    if pair.ics_before is not None:
        before_uids = _collect_valarm_uids(pair.ics_before)
        after_uids = _collect_valarm_uids(pair.ics_after)
        for (valarm_path, uid_val), count in (before_uids - after_uids).items():
            errors.append(f"{valarm_path}/uid: lost {count}x UID={uid_val!r}")
    return errors


def _reltype_or_default(prop: AbnfProperty) -> str:
    """Return upper-cased first RELTYPE parameter value, defaulting to 'PARENT'."""
    for param in prop.params:
        if param.name.upper() == "RELTYPE" and param.values:
            return param.values[0].upper()
    return "PARENT"


def _collect_valarm_related_to(ics: str) -> Counter[tuple[str, str, str]]:
    """Collect `(valarm_path, value, reltype_upper)` for RELATED-TO on VALARM."""
    counts: Counter[tuple[str, str, str]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for prop in node.props:
            if prop.name == "related-to":
                counts[(node.path, prop.value, _reltype_or_default(prop))] += 1
    return counts


def wire_rfc9074_valarm_related_to(pair: WirePair) -> list[str]:
    """I-W-029: RFC 9074 §5 optional multi-valued RELATED-TO with RELTYPE on VALARM."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for prop in _props_by_name(node).get("related-to", []):
            prop_path = f"{node.path}/related-to"
            if not prop.value:
                errors.append(f"{prop_path}: RELATED-TO must be non-empty")
            reltype, rel_errs = _single_param_value(prop, "RELTYPE", prop_path)
            errors.extend(rel_errs)
            if reltype is not None and not _IANA_TOKEN_RE.match(reltype):
                errors.append(
                    f"{prop_path}: RELTYPE must be a valid iana-token/x-name, "
                    f"got {reltype!r}"
                )

    if pair.ics_before is not None:
        before_rel = _collect_valarm_related_to(pair.ics_before)
        after_rel = _collect_valarm_related_to(pair.ics_after)
        for (valarm_path, value, reltype), count in (before_rel - after_rel).items():
            errors.append(
                f"{valarm_path}/related-to: lost {count}x "
                f"(RELTYPE={reltype!r}, value={value!r})"
            )
    return errors


def _collect_valarm_acknowledged(ics: str) -> Counter[tuple[str, str]]:
    """Collect `(valarm_path, acknowledged_value)` for ACKNOWLEDGED on VALARM."""
    counts: Counter[tuple[str, str]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for prop in node.props:
            if prop.name == "acknowledged":
                counts[(node.path, prop.value.upper())] += 1
    return counts


def wire_rfc9074_valarm_acknowledged(pair: WirePair) -> list[str]:
    """I-W-030: RFC 9074 §6/§6.1 optional single-occurrence UTC DATE-TIME ACKNOWLEDGED."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        acks = _props_by_name(node).get("acknowledged", [])
        if not acks:
            continue
        if node.kind != "VALARM":
            errors.append(
                f"{node.path}/acknowledged: ACKNOWLEDGED is only allowed on VALARM, "
                f"got {node.kind}"
            )
            continue
        if len(acks) > 1:
            errors.append(
                f"{node.path}: ACKNOWLEDGED must not occur more than once on VALARM"
            )
        for ack in acks:
            prop_path = f"{node.path}/acknowledged"
            if any(param.name.upper() == "TZID" for param in ack.params):
                errors.append(
                    f"{prop_path}: TZID parameter is forbidden on UTC ACKNOWLEDGED"
                )
            raw_val_type, val_errs = _single_param_value(ack, "VALUE", prop_path)
            errors.extend(val_errs)
            if (
                not val_errs
                and raw_val_type is not None
                and raw_val_type.upper() != "DATE-TIME"
            ):
                errors.append(
                    f"{prop_path}: ACKNOWLEDGED VALUE must be DATE-TIME, "
                    f"got {raw_val_type!r}"
                )
            if not _is_valid_utc_datetime(ack.value):
                errors.append(
                    f"{prop_path}: ACKNOWLEDGED must be a valid UTC DATE-TIME "
                    f"(YYYYMMDDTHHMMSSZ), got {ack.value!r}"
                )

    if pair.ics_before is not None:
        before_acks = _collect_valarm_acknowledged(pair.ics_before)
        after_acks = _collect_valarm_acknowledged(pair.ics_after)
        for (valarm_path, ack_val), count in (before_acks - after_acks).items():
            errors.append(
                f"{valarm_path}/acknowledged: lost {count}x ACKNOWLEDGED={ack_val!r}"
            )
    return errors


def _collect_valarm_proximity(
    ics: str,
) -> tuple[Counter[tuple[str, str]], Counter[tuple[str, tuple[tuple[str, str], ...]]]]:
    """Collect VALARM PROXIMITY values and nested VLOCATION subcomponents."""
    prox_counts: Counter[tuple[str, str]] = Counter()
    vloc_counts: Counter[tuple[str, tuple[tuple[str, str], ...]]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind != "VALARM":
            continue
        for prop in node.props:
            if prop.name == "proximity":
                prox_counts[(node.path, prop.value.upper())] += 1
        for child in node.children:
            if child.kind == "VLOCATION":
                child_props = tuple(sorted((p.name, p.value) for p in child.props))
                vloc_counts[(node.path, child_props)] += 1
    return prox_counts, vloc_counts


def wire_rfc9074_valarm_proximity(pair: WirePair) -> list[str]:
    """I-W-031: RFC 9074 §8/§8.1 PROXIMITY property and nested VLOCATION rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        props = _props_by_name(node)
        proximities = props.get("proximity", [])
        if node.kind != "VALARM":
            if proximities:
                errors.append(
                    f"{node.path}/proximity: PROXIMITY is only allowed on VALARM, "
                    f"got {node.kind}"
                )
            continue

        if len(proximities) > 1:
            errors.append(
                f"{node.path}: PROXIMITY must not occur more than once on VALARM"
            )

        vlocations = [c for c in node.children if c.kind == "VLOCATION"]
        if vlocations and not proximities:
            errors.append(
                f"{node.path}: nested VLOCATION is only allowed when PROXIMITY is present"
            )

        for prox in proximities:
            prop_path = f"{node.path}/proximity"
            if not _IANA_TOKEN_RE.match(prox.value):
                errors.append(
                    f"{prop_path}: PROXIMITY must be ARRIVE/DEPART/CONNECT/DISCONNECT/"
                    f"iana-token/x-name, got {prox.value!r}"
                )
            elif prox.value.upper() in ("ARRIVE", "DEPART") and not vlocations:
                errors.append(
                    f"{prop_path}: PROXIMITY:{prox.value.upper()} requires at least one "
                    f"nested VLOCATION component"
                )

    if pair.ics_before is not None:
        before_prox, before_vloc = _collect_valarm_proximity(pair.ics_before)
        after_prox, after_vloc = _collect_valarm_proximity(pair.ics_after)
        for (valarm_path, prox_val), count in (before_prox - after_prox).items():
            errors.append(
                f"{valarm_path}/proximity: lost {count}x PROXIMITY={prox_val!r}"
            )
        for (valarm_path, vloc_props), count in (before_vloc - after_vloc).items():
            errors.append(
                f"{valarm_path}: lost {count}x nested VLOCATION "
                f"(props={list(vloc_props)!r})"
            )
    return errors


def _snooze_targets(valarm: ComponentNode) -> list[str]:
    """Return all RELATED-TO target UIDs on `valarm` with RELTYPE=SNOOZE."""
    return [
        prop.value
        for prop in valarm.props
        if prop.name == "related-to" and _reltype_or_default(prop) == "SNOOZE"
    ]


def _collect_snooze_links(ics: str) -> Counter[tuple[str, str]]:
    """Collect `(parent_path, target_uid)` for every RELTYPE=SNOOZE link."""
    counts: Counter[tuple[str, str]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        for child in node.children:
            if child.kind != "VALARM":
                continue
            for target in _snooze_targets(child):
                counts[(node.path, target)] += 1
    return counts


def wire_rfc9074_valarm_snooze_wire(pair: WirePair) -> list[str]:
    """I-W-032: RFC 9074 §7/§7.1 snooze VALARM sibling linkage and RELTYPE=SNOOZE."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for parent, _ in iter_component_nodes(tree.roots):
        alarms = [c for c in parent.children if c.kind == "VALARM"]
        if not alarms:
            continue
        by_uid: dict[str, list[ComponentNode]] = {}
        for alarm in alarms:
            for uid_prop in _props_by_name(alarm).get("uid", []):
                by_uid.setdefault(uid_prop.value, []).append(alarm)

        for alarm in alarms:
            own_uids = {p.value for p in _props_by_name(alarm).get("uid", [])}
            for target_uid in _snooze_targets(alarm):
                prop_path = f"{alarm.path}/related-to"
                if target_uid in own_uids:
                    errors.append(
                        f"{prop_path}: RELTYPE=SNOOZE must reference a sibling VALARM, "
                        f"not its own UID {target_uid!r}"
                    )
                    continue
                targets = [a for a in by_uid.get(target_uid, []) if a is not alarm]
                if not targets:
                    errors.append(
                        f"{prop_path}: RELTYPE=SNOOZE target UID {target_uid!r} not found "
                        f"on any sibling VALARM in {parent.path}"
                    )
                    continue
                if not any(_props_by_name(t).get("acknowledged") for t in targets):
                    errors.append(
                        f"{prop_path}: original VALARM {target_uid!r} referenced by "
                        f"RELTYPE=SNOOZE must have ACKNOWLEDGED set"
                    )

    if pair.ics_before is not None:
        before_links = _collect_snooze_links(pair.ics_before)
        after_links = _collect_snooze_links(pair.ics_after)
        for (parent_path, target_uid), count in (before_links - after_links).items():
            errors.append(
                f"{parent_path}: lost {count}x VALARM RELTYPE=SNOOZE -> {target_uid!r}"
            )
    return errors


RFC9074_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc9074_valarm_extensible_syntax": wire_rfc9074_valarm_extensible_syntax,
    "wire_rfc9074_valarm_uid": wire_rfc9074_valarm_uid,
    "wire_rfc9074_valarm_related_to": wire_rfc9074_valarm_related_to,
    "wire_rfc9074_valarm_acknowledged": wire_rfc9074_valarm_acknowledged,
    "wire_rfc9074_valarm_proximity": wire_rfc9074_valarm_proximity,
    "wire_rfc9074_valarm_snooze_wire": wire_rfc9074_valarm_snooze_wire,
}
