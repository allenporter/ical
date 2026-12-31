"""Clean-room RFC 9073 wire-format invariant predicates (`I-W-040` through `I-W-045`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

import base64
import binascii
from collections import Counter
from collections.abc import Callable
import re

from .abnf import (
    iter_component_nodes,
    parse_component_tree,
    walk_component_properties,
)
from .abnf_values import (
    RFC5545_IANA_TOKEN_RE as _IANA_TOKEN_RE,
    RFC5545_URI_RE as _URI_RE,
)
from .wire import WirePair, _is_valid_geo, single_param_value as _single_param_value

_FMTTYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)
_POSITIVE_INT_RE = re.compile(r"^\+?[0-9]+$")

# Properties that RFC 5545 / 7986 / 9073 restrict to at most one instance per component.
# Note: PARTICIPANT-TYPE is excluded because RFC 9073 §5.1/§6.2 explicitly allow ORDER
# on PARTICIPANT-TYPE; LOCATION is multi-instance inside PARTICIPANT and checked per-node.
_SINGLE_INSTANCE_PROPS = frozenset(
    {
        "calscale",
        "method",
        "prodid",
        "version",
        "uid",
        "dtstamp",
        "dtstart",
        "dtend",
        "duration",
        "due",
        "completed",
        "created",
        "last-modified",
        "sequence",
        "status",
        "priority",
        "summary",
        "geo",
        "class",
        "transp",
        "url",
        "organizer",
        "recurrence-id",
        "percent-complete",
        "color",
        "refresh-interval",
        "source",
        "calendar-address",
        "resource-type",
        "location-type",
        "action",
        "trigger",
        "repeat",
        "tzid",
        "tzoffsetfrom",
        "tzoffsetto",
        "tzurl",
    }
)

_STYLED_DESC_PARENTS = frozenset(
    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "PARTICIPANT", "VALARM"}
)
_PARTICIPANT_PARENTS = frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"})
_PARTICIPANT_CHILDREN = frozenset({"VLOCATION", "VRESOURCE"})
_PARTICIPANT_SINGLE_PROPS = frozenset(
    {
        "calendar-address",
        "created",
        "description",
        "dtstamp",
        "geo",
        "last-modified",
        "priority",
        "sequence",
        "status",
        "summary",
        "url",
    }
)
_VRESOURCE_PARENTS = frozenset(
    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "PARTICIPANT"}
)
_VRESOURCE_SINGLE_PROPS = frozenset({"description", "geo", "name", "resource-type"})


def _collect_order_entries(ics: str) -> Counter[tuple[str, str, int, str]]:
    """Collect `(comp_id, prop_name, order_int, prop_value)` for properties with ORDER."""
    tree = parse_component_tree(ics)
    counts: Counter[tuple[str, str, int, str]] = Counter()
    for node, parent in iter_component_nodes(tree.roots):
        uid = next((p.value for p in node.props if p.name == "uid"), None)
        comp_id = (
            f"{parent.path}/{node.kind}({uid})"
            if node.kind == "PARTICIPANT" and parent is not None and uid is not None
            else node.path
        )
        for prop in node.props:
            raw_order = next(
                (
                    p.values[0]
                    for p in prop.params
                    if p.name.upper() == "ORDER" and p.values
                ),
                None,
            )
            if raw_order is not None and _POSITIVE_INT_RE.match(raw_order):
                counts[(comp_id, prop.name, int(raw_order), prop.value)] += 1
    return counts


def wire_rfc9073_order_param(pair: WirePair) -> list[str]:
    """I-W-040: RFC 9073 §5.1 ORDER >= 1 integer and multi-instance property rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            prop_path = f"{node.path}/{prop.name}"
            raw_order, order_errs = _single_param_value(prop, "ORDER", prop_path)
            errors.extend(order_errs)
            if raw_order is None or order_errs:
                continue
            if not _POSITIVE_INT_RE.match(raw_order) or int(raw_order) < 1:
                errors.append(
                    f"{prop_path}: ORDER must be an integer >= 1, got {raw_order!r}"
                )
            if (
                prop.name in _SINGLE_INSTANCE_PROPS
                or (prop.name == "location" and node.kind != "PARTICIPANT")
                or (
                    prop.name == "description"
                    and node.kind not in ("VJOURNAL", "VCALENDAR")
                )
                or (prop.name == "name" and node.kind in ("VLOCATION", "VRESOURCE"))
            ):
                errors.append(
                    f"{prop_path}: ORDER must not be applied to single-instance property"
                )

    if pair.ics_before is not None and not errors:
        before = _collect_order_entries(pair.ics_before)
        after = _collect_order_entries(pair.ics_after)
        for (comp_path, prop_name, order_val, value), count in (before - after).items():
            errors.append(
                f"{comp_path}/{prop_name}: lost {count}x ORDER={order_val} on {value!r}"
            )
    return errors


def _collect_derived_true_entries(ics: str) -> Counter[tuple[str, str, str]]:
    """Collect `(comp_path, prop_name, prop_value)` for properties marked DERIVED=TRUE."""
    counts: Counter[tuple[str, str, str]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        raw_derived = next(
            (
                p.values[0]
                for p in prop.params
                if p.name.upper() == "DERIVED" and p.values
            ),
            None,
        )
        if raw_derived is not None and raw_derived.upper() == "TRUE":
            counts[(comp_path, prop.name, prop.value)] += 1
    return counts


def wire_rfc9073_derived_param(pair: WirePair) -> list[str]:
    """I-W-041: RFC 9073 §5.3 DERIVED boolean syntax and DERIVED=TRUE round-trip."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            prop_path = f"{node.path}/{prop.name}"
            raw_derived, derived_errs = _single_param_value(prop, "DERIVED", prop_path)
            errors.extend(derived_errs)
            if (
                raw_derived is not None
                and not derived_errs
                and raw_derived.upper() not in ("TRUE", "FALSE")
            ):
                errors.append(
                    f"{prop_path}: DERIVED must be TRUE or FALSE, got {raw_derived!r}"
                )

    if pair.ics_before is not None and not errors:
        before = _collect_derived_true_entries(pair.ics_before)
        after = _collect_derived_true_entries(pair.ics_after)
        for (comp_path, prop_name, value), count in (before - after).items():
            errors.append(
                f"{comp_path}/{prop_name}: lost {count}x DERIVED=TRUE on {value!r}"
            )
    return errors


def _collect_styled_desc_entries(
    ics: str,
) -> Counter[tuple[str, str, str | None, bool, str]]:
    """Collect known URI/TEXT `(comp_path, value_type, fmttype, derived, value)` for STYLED-DESCRIPTION."""
    counts: Counter[tuple[str, str, str | None, bool, str]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        if prop.name != "styled-description":
            continue
        params = {p.name.upper(): p.values[0] for p in prop.params if p.values}
        val_type = params.get("VALUE", "").upper()
        if val_type not in ("URI", "TEXT"):
            continue
        fmttype = params.get("FMTTYPE")
        derived = params.get("DERIVED", "FALSE").upper() == "TRUE"
        counts[
            (
                comp_path,
                val_type,
                fmttype.lower() if fmttype is not None else None,
                derived,
                prop.value,
            )
        ] += 1
    return counts


def wire_rfc9073_styled_description(pair: WirePair) -> list[str]:
    """I-W-042: RFC 9073 §6.5 STYLED-DESCRIPTION nesting, VALUE, and DERIVED cardinality."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        styled_props = [p for p in node.props if p.name == "styled-description"]
        if not styled_props:
            continue
        if node.kind not in _STYLED_DESC_PARENTS:
            errors.append(
                f"{node.path}/styled-description: not allowed in {node.kind.upper()}"
            )
        non_derived_count = 0
        for prop in styled_props:
            prop_path = f"{node.path}/styled-description"
            raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
            errors.extend(val_errs)
            raw_fmttype, fmt_errs = _single_param_value(prop, "FMTTYPE", prop_path)
            errors.extend(fmt_errs)
            raw_derived, drv_errs = _single_param_value(prop, "DERIVED", prop_path)
            errors.extend(drv_errs)
            raw_altrep, alt_errs = _single_param_value(prop, "ALTREP", prop_path)
            errors.extend(alt_errs)
            _, lang_errs = _single_param_value(prop, "LANGUAGE", prop_path)
            errors.extend(lang_errs)

            if raw_val_type is None and not val_errs:
                errors.append(f"{prop_path}: STYLED-DESCRIPTION requires VALUE")
            elif raw_val_type is not None and not val_errs:
                if not _IANA_TOKEN_RE.match(raw_val_type):
                    errors.append(
                        f"{prop_path}: VALUE must be a valid iana-token/x-name, "
                        f"got {raw_val_type!r}"
                    )
                elif raw_val_type.upper() == "URI" and not _URI_RE.match(prop.value):
                    errors.append(
                        f"{prop_path}: VALUE=URI requires a valid URI, got {prop.value!r}"
                    )

            if (
                raw_altrep is not None
                and not alt_errs
                and not _URI_RE.match(raw_altrep)
            ):
                errors.append(
                    f"{prop_path}: ALTREP must be a valid URI, got {raw_altrep!r}"
                )

            if (
                raw_fmttype is not None
                and not fmt_errs
                and not _FMTTYPE_RE.match(raw_fmttype)
            ):
                errors.append(
                    f"{prop_path}: FMTTYPE must be a valid media type, got {raw_fmttype!r}"
                )

            if (
                raw_derived is not None
                and not drv_errs
                and raw_derived.upper() not in ("TRUE", "FALSE")
            ):
                errors.append(
                    f"{prop_path}: DERIVED must be TRUE or FALSE, got {raw_derived!r}"
                )

            if raw_derived is None or raw_derived.upper() != "TRUE":
                non_derived_count += 1

        if len(styled_props) > 1 and non_derived_count != 1:
            errors.append(
                f"{node.path}/styled-description: repeated STYLED-DESCRIPTION must have "
                f"exactly 1 non-derived instance, got {non_derived_count}"
            )

    if pair.ics_before is not None and not errors:
        before = _collect_styled_desc_entries(pair.ics_before)
        after = _collect_styled_desc_entries(pair.ics_after)
        for (comp_path, val_type, _, _, value), count in (before - after).items():
            errors.append(
                f"{comp_path}/styled-description: lost {count}x "
                f"(VALUE={val_type}, value={value!r})"
            )
    return errors


def _collect_structured_data_entries(
    ics: str,
) -> Counter[tuple[str, str, str | None, str | None, str]]:
    """Collect `(comp_path, value_type, fmttype, schema, value)` for STRUCTURED-DATA."""
    counts: Counter[tuple[str, str, str | None, str | None, str]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        if prop.name != "structured-data":
            continue
        params = {p.name.upper(): p.values[0] for p in prop.params if p.values}
        val_type = params.get("VALUE", "").upper()
        fmttype = params.get("FMTTYPE")
        counts[
            (
                comp_path,
                val_type,
                fmttype.lower() if fmttype is not None else None,
                params.get("SCHEMA"),
                prop.value,
            )
        ] += 1
    return counts


def wire_rfc9073_structured_data(pair: WirePair) -> list[str]:
    """I-W-043: RFC 9073 §6.6 STRUCTURED-DATA VALUE, FMTTYPE, SCHEMA, and ENCODING rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "structured-data":
                continue
            prop_path = f"{node.path}/structured-data"
            raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
            errors.extend(val_errs)
            raw_fmttype, fmt_errs = _single_param_value(prop, "FMTTYPE", prop_path)
            errors.extend(fmt_errs)
            raw_schema, sch_errs = _single_param_value(prop, "SCHEMA", prop_path)
            errors.extend(sch_errs)
            raw_encoding, enc_errs = _single_param_value(prop, "ENCODING", prop_path)
            errors.extend(enc_errs)

            if (
                raw_fmttype is not None
                and not fmt_errs
                and not _FMTTYPE_RE.match(raw_fmttype)
            ):
                errors.append(
                    f"{prop_path}: FMTTYPE must be a valid media type, got {raw_fmttype!r}"
                )
            if (
                raw_schema is not None
                and not sch_errs
                and not _URI_RE.match(raw_schema)
            ):
                errors.append(
                    f"{prop_path}: SCHEMA must be a valid URI, got {raw_schema!r}"
                )

            if raw_val_type is None and not val_errs:
                errors.append(f"{prop_path}: STRUCTURED-DATA requires VALUE")
                continue
            if val_errs or raw_val_type is None:
                continue

            val_type = raw_val_type.upper()
            if val_type == "URI":
                if not _URI_RE.match(prop.value):
                    errors.append(
                        f"{prop_path}: VALUE=URI requires a valid URI, got {prop.value!r}"
                    )
                if raw_encoding is not None:
                    errors.append(f"{prop_path}: ENCODING is not allowed on VALUE=URI")
            elif val_type in ("TEXT", "BINARY"):
                if raw_fmttype is None and not fmt_errs:
                    errors.append(
                        f"{prop_path}: VALUE={val_type} requires FMTTYPE parameter"
                    )
                if raw_schema is None and not sch_errs:
                    errors.append(
                        f"{prop_path}: VALUE={val_type} requires SCHEMA parameter"
                    )
                if val_type == "TEXT" and raw_encoding is not None:
                    errors.append(f"{prop_path}: ENCODING is not allowed on VALUE=TEXT")
                if val_type == "BINARY":
                    if raw_encoding is None or raw_encoding.upper() != "BASE64":
                        errors.append(
                            f"{prop_path}: VALUE=BINARY requires ENCODING=BASE64"
                        )
                    else:
                        try:
                            base64.b64decode(prop.value, validate=True)
                        except (binascii.Error, ValueError):
                            errors.append(
                                f"{prop_path}: VALUE=BINARY must contain valid base64"
                            )
            else:
                errors.append(
                    f"{prop_path}: STRUCTURED-DATA VALUE must be TEXT, BINARY, or URI, "
                    f"got {raw_val_type!r}"
                )

    if pair.ics_before is not None and not errors:
        before = _collect_structured_data_entries(pair.ics_before)
        after = _collect_structured_data_entries(pair.ics_after)
        for (comp_path, val_type, _, _, value), count in (before - after).items():
            errors.append(
                f"{comp_path}/structured-data: lost {count}x "
                f"(VALUE={val_type}, value={value!r})"
            )
    return errors


def _collect_component_uids(
    ics: str, comp_name: str, extra_props: tuple[str, ...] = ()
) -> Counter[tuple[str, str | None, tuple[str | None, ...]]]:
    """Collect `(parent_path, uid, extra_prop_values)` for `comp_name` components."""
    tree = parse_component_tree(ics)
    if tree.errors:
        raise ValueError("; ".join(tree.errors))
    counts: Counter[tuple[str, str | None, tuple[str | None, ...]]] = Counter()
    for node, parent in iter_component_nodes(tree.roots):
        if node.kind != comp_name:
            continue
        uid = next((p.value for p in node.props if p.name == "uid"), None)
        extras = tuple(
            next(
                (
                    p.value.upper()
                    if ep in ("resource-type", "participant-type")
                    else p.value
                    for p in node.props
                    if p.name == ep
                ),
                None,
            )
            for ep in extra_props
        )
        counts[(parent.path if parent else "", uid, extras)] += 1
    return counts


def wire_rfc9073_participant(pair: WirePair) -> list[str]:
    """I-W-044: RFC 9073 §6.2 & §7.1 PARTICIPANT nesting, required props, and cardinality."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, parent in iter_component_nodes(tree.roots):
        if node.kind != "PARTICIPANT":
            errors.extend(
                f"{node.path}/{prop.name}: {prop.name.upper()} is only allowed inside PARTICIPANT"
                for prop in node.props
                if prop.name in ("participant-type", "calendar-address")
            )
            continue
        if parent is None or parent.kind not in _PARTICIPANT_PARENTS:
            errors.append(
                f"{node.path}: PARTICIPANT is only allowed inside VEVENT/VTODO/VJOURNAL/VFREEBUSY"
            )
        prop_counts = Counter(p.name for p in node.props)
        errors.extend(
            f"{node.path}: PARTICIPANT must contain {req.upper()} exactly once, "
            f"got {prop_counts[req]}"
            for req in ("uid", "participant-type")
            if prop_counts[req] != 1
        )
        for prop in node.props:
            if prop.name == "uid" and not prop.value.strip():
                errors.append(f"{node.path}/uid: UID must be non-empty")
            elif prop.name == "participant-type" and not _IANA_TOKEN_RE.match(
                prop.value
            ):
                errors.append(
                    f"{node.path}/participant-type: must be a valid iana-token, got {prop.value!r}"
                )
            elif prop.name in ("calendar-address", "url") and not _URI_RE.match(
                prop.value
            ):
                errors.append(
                    f"{node.path}/{prop.name}: must be a valid URI, got {prop.value!r}"
                )
            elif prop.name == "geo" and not _is_valid_geo(prop.value):
                errors.append(f"{node.path}/geo: invalid GEO coordinate {prop.value!r}")
        errors.extend(
            f"{node.path}: PARTICIPANT {single.upper()} must occur at most once, "
            f"got {prop_counts[single]}"
            for single in sorted(_PARTICIPANT_SINGLE_PROPS)
            if prop_counts[single] > 1
        )
        errors.extend(
            f"{child.path}: {child.kind.upper()} is not allowed inside PARTICIPANT"
            for child in node.children
            if child.kind not in _PARTICIPANT_CHILDREN
        )

    if pair.ics_before is not None and not errors:
        before = _collect_component_uids(
            pair.ics_before, "PARTICIPANT", ("participant-type", "calendar-address")
        )
        after = _collect_component_uids(
            pair.ics_after, "PARTICIPANT", ("participant-type", "calendar-address")
        )
        for (parent_path, uid, (ptype, cal_addr)), count in (before - after).items():
            errors.append(
                f"{parent_path}/participant: lost {count}x PARTICIPANT "
                f"(UID={uid!r}, PARTICIPANT-TYPE={ptype!r}, CALENDAR-ADDRESS={cal_addr!r})"
            )
    return errors


def wire_rfc9073_vresource(pair: WirePair) -> list[str]:
    """I-W-045: RFC 9073 §7.3 VRESOURCE nesting, required UID, and cardinality."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, parent in iter_component_nodes(tree.roots):
        if node.kind != "VRESOURCE":
            errors.extend(
                f"{node.path}/resource-type: RESOURCE-TYPE is only allowed inside VRESOURCE"
                for prop in node.props
                if prop.name == "resource-type"
            )
            continue
        if parent is None or parent.kind not in _VRESOURCE_PARENTS:
            errors.append(
                f"{node.path}: VRESOURCE is only allowed inside "
                "VEVENT/VTODO/VJOURNAL/VFREEBUSY/PARTICIPANT"
            )
        prop_counts = Counter(p.name for p in node.props)
        if prop_counts["uid"] != 1:
            errors.append(
                f"{node.path}: VRESOURCE must contain UID exactly once, "
                f"got {prop_counts['uid']}"
            )
        for prop in node.props:
            if prop.name == "uid" and not prop.value.strip():
                errors.append(f"{node.path}/uid: UID must be non-empty")
            elif prop.name == "resource-type" and not _IANA_TOKEN_RE.match(prop.value):
                errors.append(
                    f"{node.path}/resource-type: must be a valid iana-token, got {prop.value!r}"
                )
            elif prop.name == "geo" and not _is_valid_geo(prop.value):
                errors.append(f"{node.path}/geo: invalid GEO coordinate {prop.value!r}")
        errors.extend(
            f"{node.path}: VRESOURCE {single.upper()} must occur at most once, "
            f"got {prop_counts[single]}"
            for single in sorted(_VRESOURCE_SINGLE_PROPS)
            if prop_counts[single] > 1
        )
        errors.extend(
            f"{child.path}: {child.kind.upper()} is not allowed inside VRESOURCE"
            for child in node.children
        )

    if pair.ics_before is not None and not errors:
        before = _collect_component_uids(
            pair.ics_before, "VRESOURCE", ("resource-type",)
        )
        after = _collect_component_uids(pair.ics_after, "VRESOURCE", ("resource-type",))
        for (parent_path, uid, (rtype,)), count in (before - after).items():
            errors.append(
                f"{parent_path}/vresource: lost {count}x VRESOURCE "
                f"(UID={uid!r}, RESOURCE-TYPE={rtype!r})"
            )
    return errors


RFC9073_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc9073_order_param": wire_rfc9073_order_param,
    "wire_rfc9073_derived_param": wire_rfc9073_derived_param,
    "wire_rfc9073_styled_description": wire_rfc9073_styled_description,
    "wire_rfc9073_structured_data": wire_rfc9073_structured_data,
    "wire_rfc9073_participant": wire_rfc9073_participant,
    "wire_rfc9073_vresource": wire_rfc9073_vresource,
}
