"""Clean-room RFC 9253 wire-format invariant predicates (`I-W-021`, `I-W-036` through `I-W-039`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import re
from typing import TypeVar

from ..oracle.duration import try_parse_duration
from .abnf import (
    iter_component_nodes,
    parse_component_tree,
    walk_component_properties,
)
from .abnf_values import (
    RFC5545_IANA_TOKEN_RE as _IANA_TOKEN_RE,
    RFC5545_URI_RE as _URI_RE,
)
from .wire import WirePair, single_param_value as _single_param_value

_T = TypeVar("_T")


def _collect_pair(
    collector: Callable[[str], Counter[_T]],
    ics_before: str,
    ics_after: str,
    errors: list[str],
) -> tuple[Counter[_T], Counter[_T]] | None:
    """Run `collector` on before/after ICS strings, recording ABNF ValueError in `errors`."""
    try:
        return collector(ics_before), collector(ics_after)
    except ValueError as err:
        errors.append(f"ABNF parse error: {err}")
        return None


_XML_REF_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s#]+#\S+$")
_FMTTYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)
_ALLOWED_VALUE_TYPES = frozenset({"UID", "URI", "TEXT"})
_LINK_VALUE_TYPES = frozenset({"URI", "UID", "XML-REFERENCE"})
_HIERARCHICAL_RELTYPES = frozenset({"PARENT", "CHILD", "SIBLING"})


def _collect_related_to_entries(
    ics: str,
) -> Counter[tuple[str, str, str, str]]:
    """Collect `(comp_path, effective_reltype, effective_value_type, value)` for RELATED-TO."""
    counts: Counter[tuple[str, str, str, str]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        if prop.name != "related-to":
            continue
        raw_reltype = next(
            (
                p.values[0]
                for p in prop.params
                if p.name.upper() == "RELTYPE" and p.values
            ),
            None,
        )
        raw_val_type = next(
            (
                p.values[0]
                for p in prop.params
                if p.name.upper() == "VALUE" and p.values
            ),
            None,
        )
        eff_reltype = (raw_reltype or "PARENT").upper()
        eff_val_type = (raw_val_type or "UID").upper()
        counts[(comp_path, eff_reltype, eff_val_type, prop.value)] += 1
    return counts


def wire_rfc9253_related_to_reltype(pair: WirePair) -> list[str]:
    """I-W-021: RFC 9253 §4, §5, §9.1 RELATED-TO RELTYPE and hierarchical UID value rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "related-to":
                continue
            prop_path = f"{node.path}/related-to"
            if not prop.value:
                errors.append(f"{prop_path}: RELATED-TO value must be non-empty")

            raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
            errors.extend(val_errs)
            raw_reltype, rel_errs = _single_param_value(prop, "RELTYPE", prop_path)
            errors.extend(rel_errs)
            _, gap_errs = _single_param_value(prop, "GAP", prop_path)
            errors.extend(gap_errs)

            if raw_reltype is not None and not _IANA_TOKEN_RE.match(raw_reltype):
                errors.append(
                    f"{prop_path}: RELTYPE must be a valid iana-token/x-name, "
                    f"got {raw_reltype!r}"
                )

            eff_reltype = (raw_reltype or "PARENT").upper()
            eff_val_type = (raw_val_type or "UID").upper()

            if raw_val_type is not None and not val_errs:
                if eff_val_type not in _ALLOWED_VALUE_TYPES:
                    errors.append(
                        f"{prop_path}: RELATED-TO VALUE must be UID, URI, or TEXT, "
                        f"got {raw_val_type!r}"
                    )
                elif eff_val_type == "URI" and not _URI_RE.match(prop.value):
                    errors.append(
                        f"{prop_path}: VALUE=URI requires a valid URI, got {prop.value!r}"
                    )

            if (
                not val_errs
                and not rel_errs
                and eff_reltype in _HIERARCHICAL_RELTYPES
                and raw_val_type is not None
                and eff_val_type != "UID"
            ):
                errors.append(
                    f"{prop_path}: RELTYPE={eff_reltype} requires VALUE=UID (or default), "
                    f"got VALUE={raw_val_type!r}"
                )

    if pair.ics_before is not None and (
        collected := _collect_pair(
            _collect_related_to_entries, pair.ics_before, pair.ics_after, errors
        )
    ):
        before_entries, after_entries = collected
        for key, count in (before_entries - after_entries).items():
            comp_path, reltype, val_type, value = key
            errors.append(
                f"{comp_path}/related-to: lost {count}x "
                f"(RELTYPE={reltype}, VALUE={val_type}, value={value!r})"
            )
    return errors


def _normalize_gap(raw_gap: str | None) -> str | None:
    """Normalize optional leading '+' and case on a GAP dur-value while keeping '-' and units."""
    if raw_gap is None:
        return None
    upper = raw_gap.upper()
    return upper[1:] if upper.startswith("+") else upper


def _collect_related_to_gap_uri_entries(
    ics: str,
) -> Counter[tuple[str, str, str, str | None, str]]:
    """Collect `(comp_path, reltype, value_type, gap, value)` for RELATED-TO."""
    counts: Counter[tuple[str, str, str, str | None, str]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        if prop.name != "related-to":
            continue
        raw_reltype = next(
            (
                p.values[0]
                for p in prop.params
                if p.name.upper() == "RELTYPE" and p.values
            ),
            None,
        )
        raw_val_type = next(
            (
                p.values[0]
                for p in prop.params
                if p.name.upper() == "VALUE" and p.values
            ),
            None,
        )
        raw_gap = next(
            (p.values[0] for p in prop.params if p.name.upper() == "GAP" and p.values),
            None,
        )
        counts[
            (
                comp_path,
                (raw_reltype or "PARENT").upper(),
                (raw_val_type or "UID").upper(),
                _normalize_gap(raw_gap),
                prop.value,
            )
        ] += 1
    return counts


def wire_rfc9253_related_to_gap_and_uri(pair: WirePair) -> list[str]:
    """I-W-036: RFC 9253 §6.2 & §9.1 RELATED-TO GAP duration and VALUE=URI rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "related-to":
                continue
            prop_path = f"{node.path}/related-to"
            raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
            errors.extend(val_errs)
            raw_gap, gap_errs = _single_param_value(prop, "GAP", prop_path)
            errors.extend(gap_errs)

            if raw_gap is not None and not gap_errs:
                unsigned_gap = raw_gap[1:] if raw_gap[:1] in ("+", "-") else raw_gap
                if (
                    not unsigned_gap
                    or unsigned_gap[0] in ("+", "-")
                    or try_parse_duration(unsigned_gap.upper()) is None
                ):
                    errors.append(
                        f"{prop_path}: GAP must be a valid RFC 5545 dur-value, got {raw_gap!r}"
                    )
            if (
                raw_val_type is not None
                and not val_errs
                and raw_val_type.upper() == "URI"
                and not _URI_RE.match(prop.value)
            ):
                errors.append(
                    f"{prop_path}: VALUE=URI requires a valid URI, got {prop.value!r}"
                )

    if (
        pair.ics_before is not None
        and not errors
        and (
            collected := _collect_pair(
                _collect_related_to_gap_uri_entries,
                pair.ics_before,
                pair.ics_after,
                errors,
            )
        )
    ):
        before_entries, after_entries = collected
        for key, count in (before_entries - after_entries).items():
            comp_path, reltype, val_type, gap, value = key
            errors.append(
                f"{comp_path}/related-to: lost {count}x "
                f"(RELTYPE={reltype}, VALUE={val_type}, GAP={gap}, value={value!r})"
            )
    return errors


def _collect_simple_prop(ics: str, prop_name: str) -> Counter[tuple[str, str]]:
    """Collect `(comp_path, value)` for a multi-valued simple property."""
    counts: Counter[tuple[str, str]] = Counter()
    for comp_path, prop in walk_component_properties(ics):
        if prop.name == prop_name:
            counts[(comp_path, prop.value)] += 1
    return counts


def wire_rfc9253_concept(pair: WirePair) -> list[str]:
    """I-W-037: RFC 9253 §8.1 CONCEPT URI syntax and round-trip preservation."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "concept":
                continue
            prop_path = f"{node.path}/concept"
            raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
            errors.extend(val_errs)
            if (
                raw_val_type is not None
                and not val_errs
                and raw_val_type.upper() != "URI"
            ):
                errors.append(
                    f"{prop_path}: CONCEPT VALUE must be URI, got {raw_val_type!r}"
                )
            if not _URI_RE.match(prop.value):
                errors.append(
                    f"{prop_path}: CONCEPT value must be a valid URI, got {prop.value!r}"
                )

    if (
        pair.ics_before is not None
        and not errors
        and (
            collected := _collect_pair(
                lambda ics: _collect_simple_prop(ics, "concept"),
                pair.ics_before,
                pair.ics_after,
                errors,
            )
        )
    ):
        before, after = collected
        for (comp_path, value), count in (before - after).items():
            errors.append(f"{comp_path}/concept: lost {count}x CONCEPT {value!r}")
    return errors


def wire_rfc9253_refid(pair: WirePair) -> list[str]:
    """I-W-038: RFC 9253 §8.3 REFID TEXT syntax and round-trip preservation."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "refid":
                continue
            prop_path = f"{node.path}/refid"
            raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
            errors.extend(val_errs)
            if (
                raw_val_type is not None
                and not val_errs
                and raw_val_type.upper() != "TEXT"
            ):
                errors.append(
                    f"{prop_path}: REFID VALUE must be TEXT, got {raw_val_type!r}"
                )
            if not prop.value:
                errors.append(f"{prop_path}: REFID value must be non-empty")

    if (
        pair.ics_before is not None
        and not errors
        and (
            collected := _collect_pair(
                lambda ics: _collect_simple_prop(ics, "refid"),
                pair.ics_before,
                pair.ics_after,
                errors,
            )
        )
    ):
        before, after = collected
        for (comp_path, value), count in (before - after).items():
            errors.append(f"{comp_path}/refid: lost {count}x REFID {value!r}")
    return errors


def _collect_link_entries(
    ics: str,
) -> Counter[tuple[str, str, str, str | None, str | None, str | None, str]]:
    """Collect `(comp_path, value_type, linkrel, fmttype, label, language, value)` for LINK."""
    counts: Counter[tuple[str, str, str, str | None, str | None, str | None, str]] = (
        Counter()
    )
    for comp_path, prop in walk_component_properties(ics):
        if prop.name != "link":
            continue
        params = {p.name.upper(): p.values[0] for p in prop.params if p.values}
        val_type = params.get("VALUE", "").upper()
        linkrel = params.get("LINKREL", "")
        fmttype = params.get("FMTTYPE")
        language = params.get("LANGUAGE")
        counts[
            (
                comp_path,
                val_type,
                linkrel.lower() if _IANA_TOKEN_RE.match(linkrel) else linkrel,
                fmttype.lower() if fmttype is not None else None,
                params.get("LABEL"),
                language.lower() if language is not None else None,
                prop.value,
            )
        ] += 1
    return counts


def wire_rfc9253_link(pair: WirePair) -> list[str]:
    """I-W-039: RFC 9253 §1.4, §2, §6.1, §7, §8.2 LINK syntax, UID target, and non-ATTACH rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)

    # Validate LINK per VCALENDAR collection so VALUE=UID targets stay within
    # the same collection and cannot self-reference the same component UID.
    for root in tree.roots:
        root_nodes = list(iter_component_nodes([root]))
        vcal_uids: set[str] = set()
        node_uid: dict[int, str | None] = {}
        for node, _ in root_nodes:
            uid = next(
                (p.value for p in node.props if p.name == "uid" and p.value), None
            )
            node_uid[id(node)] = uid
            if uid is not None:
                vcal_uids.add(uid)

        for node, _ in root_nodes:
            own_uid = node_uid[id(node)]
            for prop in node.props:
                if prop.name != "link":
                    continue
                prop_path = f"{node.path}/link"
                raw_val_type, val_errs = _single_param_value(prop, "VALUE", prop_path)
                errors.extend(val_errs)
                raw_linkrel, lr_errs = _single_param_value(prop, "LINKREL", prop_path)
                errors.extend(lr_errs)
                # RFC 9253 §8.2 prose and examples treat FMTTYPE, LABEL, and LANGUAGE
                # as optional single-valued parameters (notwithstanding the 1* ABNF typo).
                raw_fmttype, fmt_errs = _single_param_value(prop, "FMTTYPE", prop_path)
                errors.extend(fmt_errs)
                for opt_param in ("LABEL", "LANGUAGE"):
                    _, opt_errs = _single_param_value(prop, opt_param, prop_path)
                    errors.extend(opt_errs)

                if (
                    raw_fmttype is not None
                    and not fmt_errs
                    and not _FMTTYPE_RE.match(raw_fmttype)
                ):
                    errors.append(
                        f"{prop_path}: FMTTYPE must be a valid media type, got {raw_fmttype!r}"
                    )

                if raw_val_type is None and not val_errs:
                    errors.append(f"{prop_path}: LINK requires VALUE parameter")
                elif raw_val_type is not None and not val_errs:
                    val_type = raw_val_type.upper()
                    if val_type not in _LINK_VALUE_TYPES:
                        errors.append(
                            f"{prop_path}: LINK VALUE must be URI, UID, or XML-REFERENCE, "
                            f"got {raw_val_type!r}"
                        )
                    elif val_type == "URI" and not _URI_RE.match(prop.value):
                        errors.append(
                            f"{prop_path}: LINK VALUE=URI requires a valid URI, got {prop.value!r}"
                        )
                    elif val_type == "XML-REFERENCE" and not _XML_REF_RE.match(
                        prop.value
                    ):
                        errors.append(
                            f"{prop_path}: LINK VALUE=XML-REFERENCE requires a URI with fragment, "
                            f"got {prop.value!r}"
                        )
                    elif val_type == "UID" and (
                        prop.value == own_uid or prop.value not in vcal_uids
                    ):
                        errors.append(
                            f"{prop_path}: LINK VALUE=UID must refer to another component "
                            f"in the same collection, got {prop.value!r}"
                        )

                if raw_linkrel is None and not lr_errs:
                    errors.append(f"{prop_path}: LINK requires LINKREL parameter")
                elif (
                    raw_linkrel is not None
                    and not lr_errs
                    and not (
                        _IANA_TOKEN_RE.match(raw_linkrel) or _URI_RE.match(raw_linkrel)
                    )
                ):
                    errors.append(
                        f"{prop_path}: LINKREL must be an iana-token or URI, "
                        f"got {raw_linkrel!r}"
                    )

    if (
        pair.ics_before is not None
        and not errors
        and (
            links := _collect_pair(
                _collect_link_entries, pair.ics_before, pair.ics_after, errors
            )
        )
        and (
            attaches := _collect_pair(
                lambda ics: _collect_simple_prop(ics, "attach"),
                pair.ics_before,
                pair.ics_after,
                errors,
            )
        )
    ):
        before_links, after_links = links
        before_attach, after_attach = attaches
        for key, count in (before_links - after_links).items():
            comp_path, val_type, linkrel, _, _, _, value = key
            errors.append(
                f"{comp_path}/link: lost {count}x LINK "
                f"(VALUE={val_type}, LINKREL={linkrel}, value={value!r})"
            )
        for (comp_path, value), count in (after_attach - before_attach).items():
            errors.append(
                f"{comp_path}/attach: unexpected {count}x ATTACH {value!r} "
                "(LINK must not be treated as ATTACH)"
            )
    return errors


RFC9253_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc9253_related_to_reltype": wire_rfc9253_related_to_reltype,
    "wire_rfc9253_related_to_gap_and_uri": wire_rfc9253_related_to_gap_and_uri,
    "wire_rfc9253_concept": wire_rfc9253_concept,
    "wire_rfc9253_refid": wire_rfc9253_refid,
    "wire_rfc9253_link": wire_rfc9253_link,
}
