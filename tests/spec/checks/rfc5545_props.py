"""Clean-room RFC 5545 wire-format invariant predicates (`I-W-018`..`I-W-020`, `I-W-046`..`I-W-048`).

Covers RFC 5545 §3.1.1 & §3.1.4 (separators, parameter quoting, UTF-8),
§3.1.2-§3.1.3 & §3.3 (multi-value, inline binary, and value data types),
§3.3.14 (`UTC-OFFSET`), §3.8.1 & §3.8.4 (descriptive and relationship
component properties), §3.8.1.6 (`GEO`), and §3.8.8.3 (`REQUEST-STATUS`). All
predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

import base64
import binascii
from collections import Counter
from collections.abc import Callable
import datetime
import re

from ..oracle.duration import try_parse_duration
from .abnf import (
    AbnfProperty,
    ComponentNode,
    iter_component_nodes,
    parse_component_tree,
    unfold_ics_lines,
)
from .wire import (
    WirePair,
    props_by_name as _props_by_name,
    single_param_value as _single_param_value,
)

_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s\x00-\x1f\x7f]+$")
_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")
_FLOAT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
RFC5545_DURATION_RE = re.compile(
    r"^[+-]?P(?:"
    r"\d+W"
    r"|\d+D(?:T(?:\d+H(?:\d+M(?:\d+S)?)?|\d+M(?:\d+S)?|\d+S))?"
    r"|T(?:\d+H(?:\d+M(?:\d+S)?)?|\d+M(?:\d+S)?|\d+S)"
    r")$"
)
_DATETIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z?)$")
_UTC_OFFSET_RE = re.compile(r"^([+-])([01][0-9]|2[0-3])([0-5][0-9])([0-5][0-9])?$")
_STATCODE_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")

_URI_PARAMS = frozenset(
    {"ALTREP", "DIR", "SENT-BY", "MEMBER", "DELEGATED-FROM", "DELEGATED-TO"}
)
_CAL_ADDRESS_PROPS = frozenset({"attendee", "organizer"})
_URI_PROPS = frozenset({"url", "source", "conference"})
_BINARY_CAPABLE_PROPS = frozenset({"attach", "image"})
_MULTI_VALUE_TEXT_PROPS = frozenset({"categories", "resources"})
_SINGLE_VALUE_PARAMS = frozenset(
    {
        "CN",
        "CUTYPE",
        "ENCODING",
        "FBTYPE",
        "FMTTYPE",
        "LANGUAGE",
        "PARTSTAT",
        "RANGE",
        "RELATED",
        "RELTYPE",
        "ROLE",
        "RSVP",
        "TZID",
        "VALUE",
    }
)

_ATTENDEE_FORBIDDEN_IN_FB_ALARM = frozenset(
    {
        "CN",
        "ROLE",
        "PARTSTAT",
        "RSVP",
        "CUTYPE",
        "MEMBER",
        "DELEGATED-TO",
        "DELEGATED-FROM",
        "SENT-BY",
        "DIR",
    }
)
_ATTENDEE_SINGLE_VALUE_PARAMS = (
    "CUTYPE",
    "ROLE",
    "PARTSTAT",
    "RSVP",
    "SENT-BY",
    "CN",
    "DIR",
    "LANGUAGE",
)
_ATTENDEE_MULTI_VALUE_PARAMS = ("MEMBER", "DELEGATED-TO", "DELEGATED-FROM")
_ORGANIZER_SINGLE_VALUE_PARAMS = ("CN", "DIR", "SENT-BY", "LANGUAGE")

_REQUEST_STATUS_COMPONENTS = frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"})
_GEO_COMPONENTS = frozenset({"VEVENT", "VTODO"})
_GEO_PRECISION_TOLERANCE = 1e-6
_UTC_OFFSET_PROPS = frozenset({"tzoffsetfrom", "tzoffsetto"})
_ROUNDTRIP_TRACKED_PROPS = frozenset(
    {"attach", "class", "url", "organizer", "attendee", "contact"}
)


def _split_unescaped(value: str, sep: str) -> list[str]:
    """Split `value` on unescaped occurrences of `sep` (honoring `\\\\` escapes)."""
    parts: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in value:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            buf.append(ch)
            escaped = True
        elif ch == sep:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _single_occurrence_param(
    prop: AbnfProperty, name: str, prop_path: str
) -> list[str]:
    """Verify a parameter occurs at most once (multiple comma-separated values allowed)."""
    target = name.upper()
    matches = [param for param in prop.params if param.name.upper() == target]
    if len(matches) > 1:
        return [f"{prop_path}: parameter {target} must not occur more than once"]
    return []


def _is_valid_uri(value: str) -> bool:
    return bool(_URI_RE.fullmatch(value))


def _parse_ics_datetime(raw: str) -> tuple[datetime.datetime | None, bool]:
    """Parse an RFC 5545 DATE-TIME string, returning `(dt, is_utc)`."""
    match = _DATETIME_RE.fullmatch(raw)
    if not match:
        return None, False
    year, month, day, hour, minute, second = (int(g) for g in match.groups()[:6])
    is_utc = match.group(7) == "Z"
    try:
        dt = datetime.datetime(
            year,
            month,
            day,
            hour,
            minute,
            second,
            tzinfo=datetime.UTC if is_utc else None,
        )
    except ValueError:
        return None, False
    return dt, is_utc


def _check_raw_uri_param_quoting(ics: str) -> list[str]:
    """Verify RFC 5545 §3.1.1/§3.3.13 quoting on URI-typed property parameters."""
    errors: list[str] = []
    for line_no, line in unfold_ics_lines(ics):
        if not line:
            continue
        # Split the property header (name;params) from value outside quotes.
        in_quotes = False
        colon_idx = -1
        for idx, ch in enumerate(line):
            if ch == '"':
                in_quotes = not in_quotes
            elif ch == ":" and not in_quotes:
                colon_idx = idx
                break
        if colon_idx == -1:
            continue
        header = line[:colon_idx]
        # Split header on unquoted semicolons.
        segments: list[str] = []
        buf: list[str] = []
        in_quotes = False
        for ch in header:
            if ch == '"':
                in_quotes = not in_quotes
                buf.append(ch)
            elif ch == ";" and not in_quotes:
                segments.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        segments.append("".join(buf))
        for raw_param in segments[1:]:
            if "=" not in raw_param:
                continue
            pname, raw_vals = raw_param.split("=", 1)
            pname_upper = pname.strip().upper()
            if pname_upper not in _URI_PARAMS:
                continue
            # Split raw_vals on commas outside quotes.
            val_items: list[str] = []
            vbuf: list[str] = []
            in_q = False
            for ch in raw_vals:
                if ch == '"':
                    in_q = not in_q
                    vbuf.append(ch)
                elif ch == "," and not in_q:
                    val_items.append("".join(vbuf))
                    vbuf = []
                else:
                    vbuf.append(ch)
            val_items.append("".join(vbuf))
            errors.extend(
                f"line {line_no}: URI parameter {pname_upper} value "
                f"{item!r} must be a quoted-string"
                for item in val_items
                if not (len(item) >= 2 and item[0] == '"' and item[-1] == '"')
            )
    return errors


def _check_inline_binary(prop: AbnfProperty, prop_path: str) -> list[str]:
    """Check RFC 5545 §3.1.3 & §3.3.1 inline BINARY/BASE64 rules."""
    errors: list[str] = []
    val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
    enc_type, enc_errs = _single_param_value(prop, "ENCODING", prop_path)
    errors.extend(val_errs)
    errors.extend(enc_errs)
    if val_errs or enc_errs:
        return errors

    is_binary = val_type is not None and val_type.upper() == "BINARY"
    is_base64 = enc_type is not None and enc_type.upper() == "BASE64"
    if enc_type is not None and enc_type.upper() not in {"BASE64", "8BIT"}:
        errors.append(
            f"{prop_path}: invalid ENCODING parameter {enc_type!r} "
            f"(expected BASE64 or 8BIT)"
        )
        return errors
    if is_binary and not is_base64:
        errors.append(
            f"{prop_path}: VALUE=BINARY requires ENCODING=BASE64 (got {enc_type!r})"
        )
    if is_base64 and not is_binary:
        errors.append(
            f"{prop_path}: ENCODING=BASE64 requires VALUE=BINARY (got {val_type!r})"
        )
    if is_binary or is_base64:
        raw = prop.value
        if not raw or len(raw) % 4 != 0:
            errors.append(
                f"{prop_path}: inline BINARY value is not valid BASE64 ({raw!r})"
            )
        else:
            try:
                base64.b64decode(raw, validate=True)
            except (binascii.Error, ValueError):
                errors.append(
                    f"{prop_path}: inline BINARY value failed BASE64 decode ({raw!r})"
                )
    return errors


def _check_period_list(prop: AbnfProperty, prop_path: str) -> list[str]:
    """Check RFC 5545 §3.3.9 PERIOD comma-separated list syntax and start < end / dur > 0."""
    errors: list[str] = []
    if not prop.value:
        return [f"{prop_path}: empty PERIOD value"]
    for item in prop.value.split(","):
        parts = item.split("/")
        if len(parts) != 2:
            errors.append(
                f"{prop_path}: PERIOD {item!r} must have exactly one '/' separator"
            )
            continue
        start_raw, end_or_dur = parts
        start_dt, start_utc = _parse_ics_datetime(start_raw)
        if start_dt is None:
            errors.append(f"{prop_path}: invalid PERIOD start {start_raw!r}")
            continue
        if end_or_dur.startswith(("P", "+P", "-P")):
            if end_or_dur.startswith("-"):
                errors.append(
                    f"{prop_path}: PERIOD duration {end_or_dur!r} must be positive"
                )
                continue
            if not RFC5545_DURATION_RE.fullmatch(end_or_dur):
                errors.append(f"{prop_path}: invalid PERIOD duration {end_or_dur!r}")
                continue
            dur = try_parse_duration(end_or_dur)
            if dur is None or dur.delta.total_seconds() <= 0:
                errors.append(
                    f"{prop_path}: PERIOD duration {end_or_dur!r} must be strictly positive"
                )
        else:
            end_dt, end_utc = _parse_ics_datetime(end_or_dur)
            if end_dt is None:
                errors.append(f"{prop_path}: invalid PERIOD end {end_or_dur!r}")
                continue
            if start_utc != end_utc:
                errors.append(
                    f"{prop_path}: PERIOD start/end must match UTC vs local form "
                    f"({item!r})"
                )
                continue
            if not (start_dt < end_dt):
                errors.append(
                    f"{prop_path}: PERIOD start must be strictly before end ({item!r})"
                )
    return errors


def _parse_utc_offset(raw: str) -> int:
    """Parse an RFC 5545 §3.3.14 UTC-OFFSET into signed seconds, raising `ValueError` if invalid."""
    if raw in {"-0000", "-000000"}:
        raise ValueError(f"UTC-OFFSET value {raw!r} is forbidden by RFC 5545")
    match = _UTC_OFFSET_RE.fullmatch(raw)
    if match is None:
        raise ValueError(
            f"invalid UTC-OFFSET {raw!r} (must be +/-HHMM[SS] with seconds < 60)"
        )
    sign = -1 if match.group(1) == "-" else 1
    hours = int(match.group(2))
    minutes = int(match.group(3))
    seconds = int(match.group(4) or 0)
    return sign * (hours * 3600 + minutes * 60 + seconds)


def wire_rfc5545_utc_offset(pair: WirePair) -> list[str]:
    """I-W-047: RFC 5545 §3.3.14 UTC-OFFSET sign, bounds, forbidden -0000, and round-trip."""
    tree = parse_component_tree(pair.ics_after)
    errors: list[str] = list(tree.errors)
    after_counts: Counter[tuple[str, str, int]] = Counter()

    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name not in _UTC_OFFSET_PROPS:
                continue
            try:
                offset_secs = _parse_utc_offset(prop.value)
            except ValueError as err:
                errors.append(f"{node.path}/{prop.name}: {err}")
            else:
                after_counts[(node.path, prop.name, offset_secs)] += 1

    if pair.ics_before is not None:
        before_tree = parse_component_tree(pair.ics_before)
        errors.extend(before_tree.errors)
        before_counts: Counter[tuple[str, str, int]] = Counter()
        for node, _ in iter_component_nodes(before_tree.roots):
            for prop in node.props:
                if prop.name not in _UTC_OFFSET_PROPS:
                    continue
                try:
                    offset_secs = _parse_utc_offset(prop.value)
                except ValueError:
                    continue
                before_counts[(node.path, prop.name, offset_secs)] += 1
        for (path, pname, secs), missing in (before_counts - after_counts).items():
            errors.append(
                f"{path}/{pname}: lost or altered {missing}x {pname.upper()} "
                f"(expected {secs}s) on round-trip"
            )

    return errors


def _collect_separators_snapshot(
    roots: list[ComponentNode],
) -> tuple[
    Counter[tuple[str, str, str]],
    Counter[tuple[str, str, str, str]],
    Counter[tuple[str, str, str]],
]:
    """Collect comma-list items, delimiter/UTF-8 params, and scalar UTF-8 values."""
    list_items: Counter[tuple[str, str, str]] = Counter()
    tracked_params: Counter[tuple[str, str, str, str]] = Counter()
    utf8_values: Counter[tuple[str, str, str]] = Counter()

    for node, _ in iter_component_nodes(roots):
        for prop in node.props:
            if prop.name in _MULTI_VALUE_TEXT_PROPS:
                for item in _split_unescaped(prop.value, ","):
                    list_items[(node.path, prop.name, item)] += 1
            elif any(ord(ch) > 127 for ch in prop.value):
                utf8_values[(node.path, prop.name, prop.value)] += 1
            for param in prop.params:
                pname = param.name.upper()
                for val in param.values:
                    if any(ch in val for ch in (":", ";", ",")) or any(
                        ord(ch) > 127 for ch in val
                    ):
                        tracked_params[(node.path, prop.name, pname, val)] += 1

    return list_items, tracked_params, utf8_values


def wire_rfc5545_separators_and_utf8(pair: WirePair) -> list[str]:
    """I-W-048: RFC 5545 §3.1.1 & §3.1.4 separators, parameter quoting, and UTF-8."""
    try:
        pair.ics_after.encode("utf-8")
    except UnicodeEncodeError as err:
        return [f"ICS output is not valid UTF-8: {err}"]

    errors = _check_raw_uri_param_quoting(pair.ics_after)
    tree = parse_component_tree(pair.ics_after)
    errors.extend(tree.errors)

    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            prop_path = f"{node.path}/{prop.name}"
            for param in prop.params:
                pname = param.name.upper()
                if pname in _SINGLE_VALUE_PARAMS and len(param.values) > 1:
                    errors.append(
                        f"{prop_path}: {pname} parameter value containing ',' must be quoted"
                    )

    if pair.ics_before is not None:
        before_tree = parse_component_tree(pair.ics_before)
        errors.extend(before_tree.errors)
        before_lists, before_params, before_utf8 = _collect_separators_snapshot(
            before_tree.roots
        )
        after_lists, after_params, after_utf8 = _collect_separators_snapshot(tree.roots)
        for (path, pname, item), missing in (before_lists - after_lists).items():
            errors.append(
                f"{path}/{pname}: lost {missing}x list item {item!r} on round-trip"
            )
        for (path, pname, param_name, val), missing in (
            before_params - after_params
        ).items():
            errors.append(
                f"{path}/{pname}: lost {missing}x quoted {param_name}={val!r} on round-trip"
            )
        for (path, pname, val), missing in (before_utf8 - after_utf8).items():
            errors.append(
                f"{path}/{pname}: lost or corrupted {missing}x UTF-8 value {val!r} on round-trip"
            )

    return errors


def wire_rfc5545_value_types_and_separators(pair: WirePair) -> list[str]:
    """I-W-018: RFC 5545 §3.1.2-§3.1.3 & §3.3 multi-value, inline binary, and value data types."""
    errors = _check_raw_uri_param_quoting(pair.ics_after)
    tree = parse_component_tree(pair.ics_after)
    if tree.errors:
        errors.extend(tree.errors)

    for node, _ in iter_component_nodes(tree.roots):
        multi_val_langs: dict[str, set[str]] = {}
        for prop in node.props:
            prop_path = f"{node.path}/{prop.name}"

            # Check URI-typed parameter values across all properties.
            for param in prop.params:
                if param.name.upper() in _URI_PARAMS:
                    for val in param.values:
                        if not _is_valid_uri(val):
                            errors.append(
                                f"{prop_path}: URI parameter {param.name.upper()} "
                                f"has invalid URI {val!r}"
                            )

            # Inline BINARY / BASE64 checks.
            val_param = next(
                (p for p in prop.params if p.name.upper() == "VALUE"), None
            )
            enc_param = next(
                (p for p in prop.params if p.name.upper() == "ENCODING"), None
            )
            if val_param is not None or enc_param is not None:
                errors.extend(_check_inline_binary(prop, prop_path))

            val_upper = (
                val_param.values[0].upper()
                if val_param is not None and len(val_param.values) == 1
                else None
            )

            # CAL-ADDRESS and URI property values.
            if prop.name in _CAL_ADDRESS_PROPS or prop.name in _URI_PROPS:
                if not _is_valid_uri(prop.value):
                    errors.append(
                        f"{prop_path}: invalid URI/CAL-ADDRESS value {prop.value!r}"
                    )
            elif (
                prop.name in _BINARY_CAPABLE_PROPS
                and val_upper != "BINARY"
                and enc_param is None
                and not _is_valid_uri(prop.value)
            ):
                errors.append(
                    f"{prop_path}: external attachment/image must be a valid URI, "
                    f"got {prop.value!r}"
                )

            # DURATION property values.
            is_duration_prop = prop.name in {"duration", "refresh-interval"} or (
                prop.name == "trigger" and val_upper in {None, "DURATION"}
            )
            if is_duration_prop and not RFC5545_DURATION_RE.fullmatch(prop.value):
                errors.append(f"{prop_path}: invalid RFC 5545 DURATION {prop.value!r}")

            # PERIOD property values.
            if prop.name == "freebusy" or (
                prop.name == "rdate" and val_upper == "PERIOD"
            ):
                errors.extend(_check_period_list(prop, prop_path))

            # Multi-value language rule (§3.1.2): CATEGORIES/RESOURCES MUST NOT
            # encode multiple language variants of the same property.
            if prop.name in _MULTI_VALUE_TEXT_PROPS:
                lang, lang_errs = _single_param_value(prop, "LANGUAGE", prop_path)
                errors.extend(lang_errs)
                if lang is not None:
                    multi_val_langs.setdefault(prop.name, set()).add(lang.casefold())

        for prop_name, langs in multi_val_langs.items():
            if len(langs) > 1:
                errors.append(
                    f"{node.path}/{prop_name}: multi-valued property must not be "
                    f"used to specify multiple language variants ({sorted(langs)})"
                )

    return errors


def _check_single_occurrence(
    node: ComponentNode,
    grouped: dict[str, list[AbnfProperty]],
    prop_name: str,
    allowed_components: frozenset[str],
    *,
    allow_multiple_in: frozenset[str] = frozenset(),
) -> list[str]:
    """Check component placement and single/multi cardinality for one property."""
    props = grouped.get(prop_name, [])
    if not props:
        return []
    errors: list[str] = []
    if node.kind not in allowed_components:
        errors.append(
            f"{node.path}/{prop_name}: {prop_name.upper()} is not permitted "
            f"in {node.kind}"
        )
    elif len(props) > 1 and node.kind not in allow_multiple_in:
        errors.append(
            f"{node.path}/{prop_name}: {prop_name.upper()} must not occur more "
            f"than once in {node.kind} (found {len(props)})"
        )
    return errors


def _parse_geo(
    raw: str, prop_path: str
) -> tuple[tuple[float, float] | None, list[str]]:
    """Parse and validate an RFC 5545 §3.8.1.6 GEO lat;lon float pair."""
    parts = raw.split(";")
    if len(parts) != 2:
        return None, [
            f"{prop_path}: GEO must be two semicolon-separated FLOAT values, "
            f"got {raw!r}"
        ]
    if not _FLOAT_RE.fullmatch(parts[0]) or not _FLOAT_RE.fullmatch(parts[1]):
        return None, [
            f"{prop_path}: GEO coordinates must be valid RFC 5545 FLOAT values, "
            f"got {raw!r}"
        ]
    lat = float(parts[0])
    lon = float(parts[1])
    errors: list[str] = []
    if not (-90.0 <= lat <= 90.0):
        errors.append(f"{prop_path}: GEO latitude {lat} out of range [-90, 90]")
    if not (-180.0 <= lon <= 180.0):
        errors.append(f"{prop_path}: GEO longitude {lon} out of range [-180, 180]")
    if errors:
        return None, errors
    return (lat, lon), []


def wire_rfc5545_geo(pair: WirePair) -> list[str]:
    """I-W-046: RFC 5545 §3.8.1.6 GEO syntax, bounds, placement, and 6-decimal round-trip."""
    tree = parse_component_tree(pair.ics_after)
    errors: list[str] = list(tree.errors)
    after_coords: dict[str, tuple[float, float]] = {}

    for node, _ in iter_component_nodes(tree.roots):
        grouped = _props_by_name(node)
        geo_props = grouped.get("geo", [])
        if not geo_props:
            continue
        errors.extend(_check_single_occurrence(node, grouped, "geo", _GEO_COMPONENTS))
        for prop in geo_props:
            coords, geo_errs = _parse_geo(prop.value, f"{node.path}/geo")
            errors.extend(geo_errs)
            if coords is not None and len(geo_props) == 1:
                after_coords[node.path] = coords

    if pair.ics_before is not None:
        before_tree = parse_component_tree(pair.ics_before)
        errors.extend(before_tree.errors)
        for node, _ in iter_component_nodes(before_tree.roots):
            for prop in _props_by_name(node).get("geo", ()):
                before_coords, _ = _parse_geo(prop.value, f"{node.path}/geo")
                if before_coords is None:
                    continue
                after_coord = after_coords.get(node.path)
                if after_coord is None:
                    errors.append(f"{node.path}/geo: lost GEO property on round-trip")
                    continue
                lat_diff = abs(before_coords[0] - after_coord[0])
                lon_diff = abs(before_coords[1] - after_coord[1])
                if (
                    lat_diff > _GEO_PRECISION_TOLERANCE
                    or lon_diff > _GEO_PRECISION_TOLERANCE
                ):
                    errors.append(
                        f"{node.path}/geo: GEO coordinates drifted on round-trip "
                        f"(before={before_coords}, after={after_coord})"
                    )

    return errors


def _check_attendee_node(
    node: ComponentNode,
    props: list[AbnfProperty],
    *,
    is_publish: bool,
) -> list[str]:
    """Check RFC 5545 §3.8.4.1 ATTENDEE component, method, and parameter restrictions."""
    errors: list[str] = []
    prop_path = f"{node.path}/attendee"
    allowed = frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "VALARM"})
    if node.kind not in allowed:
        errors.append(f"{prop_path}: ATTENDEE is not permitted in {node.kind}")
    if is_publish and node.kind != "VALARM":
        errors.append(
            f"{prop_path}: ATTENDEE must not be specified when METHOD:PUBLISH"
        )
    if node.kind == "VALARM":
        actions = [p.value.upper() for p in node.props if p.name == "action"]
        if actions and actions[0] != "EMAIL":
            errors.append(
                f"{prop_path}: ATTENDEE in VALARM is only permitted for ACTION:EMAIL "
                f"(got {actions[0]!r})"
            )

    for prop in props:
        if not _is_valid_uri(prop.value):
            errors.append(f"{prop_path}: invalid CAL-ADDRESS {prop.value!r}")
        for pname in _ATTENDEE_SINGLE_VALUE_PARAMS:
            _, perrs = _single_param_value(prop, pname, prop_path)
            errors.extend(perrs)
        for pname in _ATTENDEE_MULTI_VALUE_PARAMS:
            errors.extend(_single_occurrence_param(prop, pname, prop_path))
        if node.kind in {"VFREEBUSY", "VALARM"}:
            errors.extend(
                f"{prop_path}: parameter {param.name.upper()} must not be "
                f"specified on ATTENDEE in {node.kind}"
                for param in prop.params
                if param.name.upper() in _ATTENDEE_FORBIDDEN_IN_FB_ALARM
            )
    return errors


def wire_rfc5545_descriptive_and_relationship_props(pair: WirePair) -> list[str]:
    """I-W-019: RFC 5545 §3.8.1 descriptive and §3.8.4 relationship component properties."""
    tree = parse_component_tree(pair.ics_after)
    errors: list[str] = list(tree.errors)
    is_publish = any(
        prop.name == "method" and prop.value.strip().upper() == "PUBLISH"
        for root in tree.roots
        if root.kind == "VCALENDAR"
        for prop in root.props
    )

    for node, _ in iter_component_nodes(tree.roots):
        grouped = _props_by_name(node)

        # ATTACH (§3.8.1.1)
        if attaches := grouped.get("attach"):
            errors.extend(
                _check_single_occurrence(
                    node,
                    grouped,
                    "attach",
                    frozenset({"VEVENT", "VTODO", "VJOURNAL", "VALARM"}),
                    allow_multiple_in=frozenset(
                        {"VEVENT", "VTODO", "VJOURNAL", "VALARM"}
                    ),
                )
            )
            if node.kind == "VALARM":
                actions = [p.value.upper() for p in node.props if p.name == "action"]
                if actions and actions[0] == "AUDIO" and len(attaches) > 1:
                    errors.append(
                        f"{node.path}/attach: AUDIO VALARM allows at most one ATTACH "
                        f"(found {len(attaches)})"
                    )
            for prop in attaches:
                _, fmterrs = _single_param_value(prop, "FMTTYPE", f"{node.path}/attach")
                errors.extend(fmterrs)
                errors.extend(_check_inline_binary(prop, f"{node.path}/attach"))

        # CATEGORIES (§3.8.1.2)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "categories",
                frozenset({"VEVENT", "VTODO", "VJOURNAL", "VCALENDAR"}),
                allow_multiple_in=frozenset(
                    {"VEVENT", "VTODO", "VJOURNAL", "VCALENDAR"}
                ),
            )
        )
        for prop in grouped.get("categories", ()):
            _, perrs = _single_param_value(prop, "LANGUAGE", f"{node.path}/categories")
            errors.extend(perrs)

        # CLASS (§3.8.1.3)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "class",
                frozenset({"VEVENT", "VTODO", "VJOURNAL"}),
            )
        )
        errors.extend(
            f"{node.path}/class: invalid CLASS value {prop.value!r} "
            f"(expected PUBLIC/PRIVATE/CONFIDENTIAL/iana-token/x-name)"
            for prop in grouped.get("class", ())
            if not _IANA_TOKEN_RE.fullmatch(prop.value)
        )

        # COMMENT (§3.8.1.4)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "comment",
                frozenset(
                    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "STANDARD", "DAYLIGHT"}
                ),
                allow_multiple_in=frozenset(
                    {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "STANDARD", "DAYLIGHT"}
                ),
            )
        )
        for prop in grouped.get("comment", ()):
            for pname in ("ALTREP", "LANGUAGE"):
                _, perrs = _single_param_value(prop, pname, f"{node.path}/comment")
                errors.extend(perrs)

        # DESCRIPTION (§3.8.1.5)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "description",
                frozenset({"VEVENT", "VTODO", "VJOURNAL", "VALARM", "VCALENDAR"}),
                allow_multiple_in=frozenset({"VJOURNAL", "VCALENDAR"}),
            )
        )
        for prop in grouped.get("description", ()):
            for pname in ("ALTREP", "LANGUAGE"):
                _, perrs = _single_param_value(prop, pname, f"{node.path}/description")
                errors.extend(perrs)

        # LOCATION (§3.8.1.7)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "location",
                frozenset({"VEVENT", "VTODO"}),
            )
        )
        for prop in grouped.get("location", ()):
            for pname in ("ALTREP", "LANGUAGE"):
                _, perrs = _single_param_value(prop, pname, f"{node.path}/location")
                errors.extend(perrs)

        # RESOURCES (§3.8.1.10)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "resources",
                frozenset({"VEVENT", "VTODO"}),
                allow_multiple_in=frozenset({"VEVENT", "VTODO"}),
            )
        )
        for prop in grouped.get("resources", ()):
            for pname in ("ALTREP", "LANGUAGE"):
                _, perrs = _single_param_value(prop, pname, f"{node.path}/resources")
                errors.extend(perrs)

        # SUMMARY (§3.8.1.12)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "summary",
                frozenset({"VEVENT", "VTODO", "VJOURNAL", "VALARM"}),
            )
        )
        for prop in grouped.get("summary", ()):
            for pname in ("ALTREP", "LANGUAGE"):
                _, perrs = _single_param_value(prop, pname, f"{node.path}/summary")
                errors.extend(perrs)

        # ATTENDEE (§3.8.4.1)
        if attendees := grouped.get("attendee"):
            errors.extend(_check_attendee_node(node, attendees, is_publish=is_publish))

        # CONTACT (§3.8.4.2)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "contact",
                frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"}),
                allow_multiple_in=frozenset({"VEVENT", "VTODO", "VJOURNAL"}),
            )
        )
        for prop in grouped.get("contact", ()):
            for pname in ("ALTREP", "LANGUAGE"):
                _, perrs = _single_param_value(prop, pname, f"{node.path}/contact")
                errors.extend(perrs)

        # ORGANIZER (§3.8.4.3)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "organizer",
                frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"}),
            )
        )
        for prop in grouped.get("organizer", ()):
            if not _is_valid_uri(prop.value):
                errors.append(
                    f"{node.path}/organizer: invalid CAL-ADDRESS {prop.value!r}"
                )
            for pname in _ORGANIZER_SINGLE_VALUE_PARAMS:
                _, perrs = _single_param_value(prop, pname, f"{node.path}/organizer")
                errors.extend(perrs)

        # URL (§3.8.4.6 + RFC 7986 VCALENDAR)
        errors.extend(
            _check_single_occurrence(
                node,
                grouped,
                "url",
                frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "VCALENDAR"}),
            )
        )
        errors.extend(
            f"{node.path}/url: invalid URI {prop.value!r}"
            for prop in grouped.get("url", ())
            if not _is_valid_uri(prop.value)
        )

    if pair.ics_before is not None:
        before_tree = parse_component_tree(pair.ics_before)
        errors.extend(before_tree.errors)
        before_counts: Counter[tuple[str, str]] = Counter(
            (node.path, prop.name)
            for node, _ in iter_component_nodes(before_tree.roots)
            for prop in node.props
            if prop.name in _ROUNDTRIP_TRACKED_PROPS
        )
        after_counts: Counter[tuple[str, str]] = Counter(
            (node.path, prop.name)
            for node, _ in iter_component_nodes(tree.roots)
            for prop in node.props
            if prop.name in _ROUNDTRIP_TRACKED_PROPS
        )
        for (path, pname), missing in (before_counts - after_counts).items():
            errors.append(
                f"{path}/{pname}: lost {missing}x {pname.upper()} property on round-trip"
            )

    return errors


def _extract_request_status_sigs(
    roots: list[ComponentNode],
) -> Counter[tuple[str, str, str | None]]:
    """Extract `(component_path, statcode, normalized_language)` multisets."""
    counts: Counter[tuple[str, str, str | None]] = Counter()
    for node, _ in iter_component_nodes(roots):
        for prop in node.props:
            if prop.name != "request-status":
                continue
            parts = _split_unescaped(prop.value, ";")
            statcode = parts[0] if parts else ""
            lang_param = next(
                (p for p in prop.params if p.name.upper() == "LANGUAGE"), None
            )
            lang = (
                lang_param.values[0].casefold()
                if lang_param is not None and len(lang_param.values) == 1
                else None
            )
            counts[(node.path, statcode, lang)] += 1
    return counts


def wire_rfc5545_request_status(pair: WirePair) -> list[str]:
    """I-W-020: RFC 5545 §3.8.8.3 REQUEST-STATUS structured statcode, statdesc, extdata."""
    tree = parse_component_tree(pair.ics_after)
    errors: list[str] = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "request-status":
                continue
            prop_path = f"{node.path}/request-status"
            if node.kind not in _REQUEST_STATUS_COMPONENTS:
                errors.append(
                    f"{prop_path}: REQUEST-STATUS is not permitted in {node.kind}"
                )
            _, lang_errs = _single_param_value(prop, "LANGUAGE", prop_path)
            errors.extend(lang_errs)

            parts = _split_unescaped(prop.value, ";")
            if len(parts) not in {2, 3}:
                errors.append(
                    f"{prop_path}: REQUEST-STATUS must have 2 or 3 semicolon-separated "
                    f"parts (statcode;statdesc[;extdata]), got {len(parts)} in {prop.value!r}"
                )
                continue
            statcode, statdesc = parts[0], parts[1]
            if not _STATCODE_RE.fullmatch(statcode):
                errors.append(
                    f"{prop_path}: invalid statcode {statcode!r} "
                    f"(expected 2- or 3-level hierarchical numeric code like 2.0 or 2.0.1)"
                )
            if not statdesc.strip():
                errors.append(f"{prop_path}: statdesc must be non-empty")
            if len(parts) == 3 and not parts[2].strip():
                errors.append(
                    f"{prop_path}: optional extdata must be non-empty when present"
                )

    if pair.ics_before is not None:
        before_tree = parse_component_tree(pair.ics_before)
        errors.extend(before_tree.errors)
        before_sigs = _extract_request_status_sigs(before_tree.roots)
        after_sigs = _extract_request_status_sigs(tree.roots)
        for (path, code, lang), missing in (before_sigs - after_sigs).items():
            errors.append(
                f"{path}/request-status: lost {missing}x REQUEST-STATUS "
                f"(statcode={code!r}, language={lang!r}) on round-trip"
            )

    return errors


RFC5545_PROPS_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc5545_value_types_and_separators": wire_rfc5545_value_types_and_separators,
    "wire_rfc5545_separators_and_utf8": wire_rfc5545_separators_and_utf8,
    "wire_rfc5545_utc_offset": wire_rfc5545_utc_offset,
    "wire_rfc5545_descriptive_and_relationship_props": wire_rfc5545_descriptive_and_relationship_props,
    "wire_rfc5545_geo": wire_rfc5545_geo,
    "wire_rfc5545_request_status": wire_rfc5545_request_status,
}
