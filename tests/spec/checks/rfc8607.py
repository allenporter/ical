"""Clean-room RFC 8607 wire-format invariant predicates (`I-W-026`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import re

from .abnf import (
    iter_component_nodes,
    parse_component_tree,
)
from .wire import WirePair, single_param_value as _single_param_value

_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")


def _first_param_value(params: tuple, param_name: str) -> str | None:
    """Return the first value for `param_name` (case-insensitive), or None."""
    target = param_name.upper()
    return next(
        (p.values[0] for p in params if p.name.upper() == target and p.values),
        None,
    )


def _collect_attach_entries(
    ics: str,
) -> Counter[tuple[str, str, str | None, str | None, str | None]]:
    """Collect `(comp_path, value, size, filename, managed_id)` for every ATTACH."""
    counts: Counter[tuple[str, str, str | None, str | None, str | None]] = Counter()
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "attach":
                continue
            size = _first_param_value(prop.params, "SIZE")
            filename = _first_param_value(prop.params, "FILENAME")
            managed_id = _first_param_value(prop.params, "MANAGED-ID")
            counts[(node.path, prop.value, size, filename, managed_id)] += 1
    return counts


def wire_rfc8607_attach_params(pair: WirePair) -> list[str]:
    """I-W-026: RFC 8607 §4.1-§4.3 ATTACH SIZE, FILENAME, and MANAGED-ID parameter rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name != "attach":
                continue
            prop_path = f"{node.path}/attach"

            raw_size, size_errs = _single_param_value(prop, "SIZE", prop_path)
            errors.extend(size_errs)
            raw_filename, filename_errs = _single_param_value(
                prop, "FILENAME", prop_path
            )
            errors.extend(filename_errs)
            raw_managed_id, managed_id_errs = _single_param_value(
                prop, "MANAGED-ID", prop_path
            )
            errors.extend(managed_id_errs)

            if raw_size is not None and not _POSITIVE_INT_RE.match(raw_size):
                errors.append(
                    f"{prop_path}: SIZE must be a positive integer, got {raw_size!r}"
                )

            if raw_filename is not None and not raw_filename:
                errors.append(f"{prop_path}: FILENAME must be non-empty")

            if raw_managed_id is not None:
                if not raw_managed_id:
                    errors.append(f"{prop_path}: MANAGED-ID must be non-empty")
                val_type = _first_param_value(prop.params, "VALUE")
                encoding = _first_param_value(prop.params, "ENCODING")
                if (val_type is not None and val_type.upper() == "BINARY") or (
                    encoding is not None and encoding.upper() == "BASE64"
                ):
                    errors.append(
                        f"{prop_path}: MANAGED-ID MUST NOT be present on inline binary ATTACH"
                    )

    if pair.ics_before is not None:
        before_entries = _collect_attach_entries(pair.ics_before)
        after_entries = _collect_attach_entries(pair.ics_after)
        for key, count in (before_entries - after_entries).items():
            comp_path, value, size, filename, managed_id = key
            errors.append(
                f"{comp_path}/attach: lost {count}x "
                f"(SIZE={size!r}, FILENAME={filename!r}, "
                f"MANAGED-ID={managed_id!r}, value={value!r})"
            )
    return errors


RFC8607_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc8607_attach_params": wire_rfc8607_attach_params,
}
