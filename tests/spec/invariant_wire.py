"""Clean-room wire-format and ICS round-trip invariant predicates (`I-W-###`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in ``abnf_grammar.py`` (zero imports from the implementation
package).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from .abnf_grammar import (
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

        comp_path = "/".join(path_stack)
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
    before_props = _canonical_property_multiset(pair.ics_before)
    after_props = _canonical_property_multiset(pair.ics_after)
    if before_props == after_props:
        return []
    errors: list[str] = []
    for key, count in (before_props - after_props).items():
        errors.append(f"lost {count}x {_format_prop_key(key)}")
    for key, count in (after_props - before_props).items():
        errors.append(f"added {count}x {_format_prop_key(key)}")
    return errors


WIRE_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_abnf_and_structure": wire_abnf_and_structure,
    "wire_parameters_preserved": wire_parameters_preserved,
    "wire_roundtrip_idempotent": wire_roundtrip_idempotent,
}
