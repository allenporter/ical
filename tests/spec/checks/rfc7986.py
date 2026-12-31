"""Clean-room RFC 7986 wire-format invariant predicates (`I-W-015` through `I-W-017`, `I-W-051`).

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

from ..oracle.duration import try_parse_duration
from .abnf import (
    AbnfProperty,
    ComponentNode,
    iter_component_nodes,
    parse_component_tree,
    walk_component_properties,
)
from .abnf_values import (
    RFC5545_IANA_TOKEN_RE as _IANA_TOKEN_RE,
    RFC5545_URI_RE as _URI_RE,
)
from .wire import (
    WirePair,
    props_by_name as _props_by_name,
    single_param_value as _single_param_value,
)

_IMAGE_MEDIA_TYPE_RE = re.compile(r"^image/[A-Za-z0-9!#$&^_.+-]+$", re.IGNORECASE)

_CALENDAR_SINGLE_PROPS = (
    "uid",
    "last-modified",
    "url",
    "refresh-interval",
    "source",
    "color",
)
_COLOR_COMPONENTS = frozenset({"VEVENT", "VTODO", "VJOURNAL"})
_UID_COMPONENTS = frozenset({"VCALENDAR", "VEVENT", "VTODO", "VJOURNAL"})
_IMAGE_COMPONENTS = frozenset({"VCALENDAR", "VEVENT", "VTODO", "VJOURNAL"})
_CONFERENCE_COMPONENTS = frozenset({"VEVENT", "VTODO"})


def _multi_value_single_param(
    prop: AbnfProperty, name: str, prop_path: str
) -> tuple[tuple[str, ...] | None, list[str]]:
    """Return values for a single-occurrence parameter that permits comma-separated tokens."""
    target = name.upper()
    matches = [param for param in prop.params if param.name.upper() == target]
    if not matches:
        return None, []
    if len(matches) > 1:
        return None, [f"{prop_path}: parameter {target} must not occur more than once"]
    if not matches[0].values:
        return None, [f"{prop_path}: parameter {target} must have at least one value"]
    return matches[0].values, []


def _check_calendar_localized_text(
    node: ComponentNode, props: list[AbnfProperty], prop_name: str
) -> list[str]:
    """Check RFC 7986 §5.1/§5.2 NAME/DESCRIPTION parameter and distinct-language rules."""
    errors: list[str] = []
    seen_languages: set[str | None] = set()
    prop_path = f"{node.path}/{prop_name}"
    for prop in props:
        _, altrep_errs = _single_param_value(prop, "ALTREP", prop_path)
        errors.extend(altrep_errs)
        lang, lang_errs = _single_param_value(prop, "LANGUAGE", prop_path)
        errors.extend(lang_errs)
        if lang_errs:
            continue
        lang_key = lang.casefold() if lang is not None else None
        if len(props) > 1 and lang_key in seen_languages:
            label = repr(lang) if lang is not None else "<omitted>"
            errors.append(
                f"{prop_path}: multiple {prop_name.upper()} properties must have "
                f"distinct LANGUAGE values (duplicate {label})"
            )
        seen_languages.add(lang_key)
    return errors


def _check_refresh_interval(node: ComponentNode, prop: AbnfProperty) -> list[str]:
    """Check RFC 7986 §5.7 REFRESH-INTERVAL VALUE=DURATION and positive DURATION rules."""
    errors: list[str] = []
    prop_path = f"{node.path}/refresh-interval"
    raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
    errors.extend(val_errs)
    if not val_errs and (raw_val_type is None or raw_val_type.upper() != "DURATION"):
        errors.append(
            f"{prop_path}: REFRESH-INTERVAL requires VALUE=DURATION, "
            f"got {raw_val_type!r}"
        )
    raw_dur = prop.value
    dur = None if raw_dur.startswith("-") else try_parse_duration(raw_dur)
    if dur is None or dur.delta.total_seconds() <= 0:
        errors.append(
            f"{prop_path}: REFRESH-INTERVAL must be a positive DURATION, got {raw_dur!r}"
        )
    return errors


def _check_uid_value(node: ComponentNode, prop: AbnfProperty) -> list[str]:
    """Check RFC 7986 §5.3 UID opacity, <255-octet limit, and iana-token syntax."""
    prop_path = f"{node.path}/uid"
    raw = prop.value
    errors: list[str] = []
    if not raw:
        return [f"{prop_path}: UID must be non-empty"]
    if len(raw.encode("utf-8")) >= 255:
        errors.append(
            f"{prop_path}: UID must be less than 255 octets, got {len(raw.encode('utf-8'))}"
        )
    if not _IANA_TOKEN_RE.match(raw):
        errors.append(
            f"{prop_path}: UID must conform to opaque iana-token/UUID syntax "
            f"(no user/host/domain identifiers), got {raw!r}"
        )
    return errors


def _collect_calendar_text_params(
    ics: str,
) -> Counter[tuple[str, str, str, tuple[str, ...]]]:
    """Collect `(comp_path, prop_name, param_name, values)` for VCALENDAR NAME/DESCRIPTION."""
    counts: Counter[tuple[str, str, str, tuple[str, ...]]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        leaf = comp_path.rsplit("/", 1)[-1].split("[", 1)[0] if comp_path else ""
        if leaf != "VCALENDAR" or prop.name not in ("name", "description"):
            continue
        for param in prop.params:
            pname = param.name.upper()
            if pname in ("ALTREP", "LANGUAGE"):
                counts[(comp_path, prop.name, pname, param.values)] += 1
    return counts


def wire_rfc7986_calendar_metadata_and_refresh(pair: WirePair) -> list[str]:
    """I-W-015: RFC 7986 §4, §5.1-§5.3, §5.7 calendar metadata, UID, and REFRESH-INTERVAL."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        props = _props_by_name(node)
        if node.kind == "VCALENDAR":
            errors.extend(
                f"{node.path}: {key.upper()} must not occur more than once on VCALENDAR"
                for key in _CALENDAR_SINGLE_PROPS
                if len(props.get(key, [])) > 1
            )
            errors.extend(
                _check_calendar_localized_text(node, props.get("name", []), "name")
            )
            errors.extend(
                _check_calendar_localized_text(
                    node, props.get("description", []), "description"
                )
            )
            for refresh in props.get("refresh-interval", []):
                errors.extend(_check_refresh_interval(node, refresh))
        else:
            if node.kind in _COLOR_COMPONENTS and len(props.get("color", [])) > 1:
                errors.append(
                    f"{node.path}: COLOR must not occur more than once on {node.kind}"
                )
            if props.get("refresh-interval"):
                errors.append(
                    f"{node.path}: REFRESH-INTERVAL is only allowed on VCALENDAR"
                )
        if node.kind in _UID_COMPONENTS:
            for uid_prop in props.get("uid", []):
                errors.extend(_check_uid_value(node, uid_prop))

    if pair.ics_before is not None:
        try:
            before_params = _collect_calendar_text_params(pair.ics_before)
            after_params = _collect_calendar_text_params(pair.ics_after)
        except ValueError as err:
            errors.append(f"ABNF parse error: {err}")
        else:
            for key, count in (before_params - after_params).items():
                comp_path, prop_name, param_name, values = key
                errors.append(
                    f"{comp_path}/{prop_name}: lost {count}x {param_name}={values!r}"
                )
    return errors


def _is_valid_base64(raw: str) -> bool:
    if not raw:
        return False
    try:
        base64.b64decode(raw.encode("ascii"), validate=True)
    except (ValueError, binascii.Error):
        return False
    return True


def wire_rfc7986_image_and_display(pair: WirePair) -> list[str]:
    """I-W-016: RFC 7986 §5.10 & §6.1 IMAGE value/encoding/FMTTYPE and DISPLAY parameter."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        props = _props_by_name(node)
        for img in props.get("image", []):
            prop_path = f"{node.path}/image"
            if node.kind not in _IMAGE_COMPONENTS:
                errors.append(f"{prop_path}: IMAGE is not allowed on {node.kind}")

            raw_val_type, val_errs = _single_param_value(img, "VALUE", prop_path)
            errors.extend(val_errs)
            raw_enc, enc_errs = _single_param_value(img, "ENCODING", prop_path)
            errors.extend(enc_errs)
            if not val_errs:
                val_type = raw_val_type.upper() if raw_val_type is not None else None
                if val_type == "URI":
                    if raw_enc is not None:
                        errors.append(
                            f"{prop_path}: ENCODING={raw_enc!r} is forbidden with VALUE=URI"
                        )
                    if not _URI_RE.match(img.value):
                        errors.append(
                            f"{prop_path}: VALUE=URI requires a valid URI, got {img.value!r}"
                        )
                elif val_type == "BINARY":
                    if not enc_errs and (
                        raw_enc is None or raw_enc.upper() != "BASE64"
                    ):
                        errors.append(
                            f"{prop_path}: VALUE=BINARY requires ENCODING=BASE64, "
                            f"got {raw_enc!r}"
                        )
                    if not _is_valid_base64(img.value):
                        errors.append(
                            f"{prop_path}: VALUE=BINARY requires valid base64 data"
                        )
                else:
                    errors.append(
                        f"{prop_path}: IMAGE requires VALUE=URI or VALUE=BINARY, "
                        f"got {raw_val_type!r}"
                    )

            fmttype, fmt_errs = _single_param_value(img, "FMTTYPE", prop_path)
            errors.extend(fmt_errs)
            if fmttype is not None and not _IMAGE_MEDIA_TYPE_RE.match(fmttype):
                errors.append(
                    f"{prop_path}: FMTTYPE must be an image/* media type, got {fmttype!r}"
                )

            _, altrep_errs = _single_param_value(img, "ALTREP", prop_path)
            errors.extend(altrep_errs)

            display_vals, disp_errs = _multi_value_single_param(
                img, "DISPLAY", prop_path
            )
            errors.extend(disp_errs)
            if display_vals is not None:
                errors.extend(
                    f"{prop_path}: invalid DISPLAY token {tok!r}"
                    for tok in display_vals
                    if not _IANA_TOKEN_RE.match(tok)
                )
    return errors


def _collect_label_params(ics: str) -> Counter[tuple[str, str, tuple[str, ...]]]:
    """Collect `(comp_path, prop_name, label_values)` across every property in `ics`."""
    counts: Counter[tuple[str, str, tuple[str, ...]]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        for param in prop.params:
            if param.name.upper() == "LABEL":
                counts[(comp_path, prop.name, param.values)] += 1
    return counts


def wire_rfc7986_conference_and_label(pair: WirePair) -> list[str]:
    """I-W-017: RFC 7986 §5.11 & §6.4 CONFERENCE structure and cross-property LABEL parameter."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        props = _props_by_name(node)
        for conf in props.get("conference", []):
            prop_path = f"{node.path}/conference"
            if node.kind not in _CONFERENCE_COMPONENTS:
                errors.append(
                    f"{prop_path}: CONFERENCE is only allowed on VEVENT or VTODO, "
                    f"got {node.kind}"
                )
            raw_val_type, val_errs = _single_param_value(conf, "VALUE", prop_path)
            errors.extend(val_errs)
            if not val_errs and (raw_val_type is None or raw_val_type.upper() != "URI"):
                errors.append(
                    f"{prop_path}: CONFERENCE requires VALUE=URI, got {raw_val_type!r}"
                )
            if not _URI_RE.match(conf.value):
                errors.append(
                    f"{prop_path}: CONFERENCE requires a valid URI, got {conf.value!r}"
                )
            feature_vals, feat_errs = _multi_value_single_param(
                conf, "FEATURE", prop_path
            )
            errors.extend(feat_errs)
            if feature_vals is not None:
                errors.extend(
                    f"{prop_path}: invalid FEATURE token {tok!r}"
                    for tok in feature_vals
                    if not _IANA_TOKEN_RE.match(tok)
                )
            _, label_errs = _single_param_value(conf, "LABEL", prop_path)
            errors.extend(label_errs)
            _, lang_errs = _single_param_value(conf, "LANGUAGE", prop_path)
            errors.extend(lang_errs)

        for prop in node.props:
            if prop.name == "conference":
                continue
            _, label_errs = _single_param_value(
                prop, "LABEL", f"{node.path}/{prop.name}"
            )
            errors.extend(label_errs)

    if pair.ics_before is not None:
        try:
            before_labels = _collect_label_params(pair.ics_before)
            after_labels = _collect_label_params(pair.ics_after)
        except ValueError as err:
            errors.append(f"ABNF parse error: {err}")
        else:
            for key, count in (before_labels - after_labels).items():
                comp_path, prop_name, values = key
                errors.append(
                    f"{comp_path}/{prop_name}: lost {count}x LABEL={values!r}"
                )
    return errors


def _collect_email_params(
    ics: str,
) -> tuple[Counter[tuple[str, str, str, str | None]], list[str]]:
    """Collect `(comp_path, prop_name, value, email)` for ATTENDEE and ORGANIZER."""
    counts: Counter[tuple[str, str, str, str | None]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name not in ("attendee", "organizer"):
                continue
            email = next(
                (
                    p.values[0]
                    for p in prop.params
                    if p.name.upper() == "EMAIL" and p.values
                ),
                None,
            )
            counts[(node.path, prop.name, prop.value, email)] += 1
    return counts, list(tree.errors)


def wire_rfc7986_email_param(pair: WirePair) -> list[str]:
    """I-W-051: RFC 7986 §6.2 EMAIL parameter cardinality and round-trip preservation."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name not in ("attendee", "organizer"):
                continue
            _, email_errs = _single_param_value(
                prop, "EMAIL", f"{node.path}/{prop.name}"
            )
            errors.extend(email_errs)

    if pair.ics_before is not None:
        before_entries, before_errors = _collect_email_params(pair.ics_before)
        errors.extend(before_errors)
        after_entries, _ = _collect_email_params(pair.ics_after)
        for key, count in (before_entries - after_entries).items():
            comp_path, prop_name, value, email = key
            errors.append(
                f"{comp_path}/{prop_name}: lost {count}x "
                f"(EMAIL={email!r}, value={value!r})"
            )
    return errors


RFC7986_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc7986_calendar_metadata_and_refresh": wire_rfc7986_calendar_metadata_and_refresh,
    "wire_rfc7986_image_and_display": wire_rfc7986_image_and_display,
    "wire_rfc7986_conference_and_label": wire_rfc7986_conference_and_label,
    "wire_rfc7986_email_param": wire_rfc7986_email_param,
}
