"""Clean-room RFC 9253 wire-format invariant predicates (`I-W-021`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import re

from .abnf import (
    AbnfProperty,
    iter_component_nodes,
    parse_component_tree,
    walk_component_properties,
)
from .wire import WirePair

_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")
_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$")
_ALLOWED_VALUE_TYPES = frozenset({"UID", "URI", "TEXT"})
_HIERARCHICAL_RELTYPES = frozenset({"PARENT", "CHILD", "SIBLING"})


def _single_param_value(
    prop: AbnfProperty, name: str, prop_path: str
) -> tuple[str | None, list[str]]:
    """Return the single value of a non-repeatable parameter, reporting duplicates."""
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

    if pair.ics_before is not None:
        try:
            before_entries = _collect_related_to_entries(pair.ics_before)
            after_entries = _collect_related_to_entries(pair.ics_after)
        except ValueError as err:
            errors.append(f"ABNF parse error: {err}")
        else:
            for key, count in (before_entries - after_entries).items():
                comp_path, reltype, val_type, value = key
                errors.append(
                    f"{comp_path}/related-to: lost {count}x "
                    f"(RELTYPE={reltype}, VALUE={val_type}, value={value!r})"
                )
    return errors


RFC9253_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc9253_related_to_reltype": wire_rfc9253_related_to_reltype,
}
