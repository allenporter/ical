"""Clean-room RFC 6638 wire-format invariant predicates (`I-W-052`).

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
from .abnf_values import RFC5545_IANA_TOKEN_RE as _IANA_TOKEN_RE
from .wire import WirePair, single_param_value as _single_param_value

_STATCODE_LIST_RE = re.compile(
    r"^[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:,[0-9]+\.[0-9]+(?:\.[0-9]+)?)*$"
)
_CAL_ADDRESS_PROPS = frozenset({"attendee", "organizer"})


def _first_param_value(params: tuple, param_name: str) -> str | None:
    """Return the first value for `param_name` (case-insensitive), or None."""
    target = param_name.upper()
    return next(
        (p.values[0] for p in params if p.name.upper() == target and p.values),
        None,
    )


def _collect_schedule_entries(
    ics: str,
) -> tuple[
    Counter[tuple[str, str, str, str | None, str | None, str | None]], list[str]
]:
    """Collect `(comp_path, prop_name, value, agent, force_send, status)` for ATTENDEE/ORGANIZER."""
    counts: Counter[tuple[str, str, str, str | None, str | None, str | None]] = (
        Counter()
    )
    tree = parse_component_tree(ics)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name not in _CAL_ADDRESS_PROPS:
                continue
            raw_agent = _first_param_value(prop.params, "SCHEDULE-AGENT")
            raw_force = _first_param_value(prop.params, "SCHEDULE-FORCE-SEND")
            agent = raw_agent.upper() if raw_agent is not None else None
            force_send = raw_force.upper() if raw_force is not None else None
            status = _first_param_value(prop.params, "SCHEDULE-STATUS")
            counts[(node.path, prop.name, prop.value, agent, force_send, status)] += 1
    return counts, list(tree.errors)


def wire_rfc6638_schedule_params(pair: WirePair) -> list[str]:
    """I-W-052: RFC 6638 §7.1-§7.3 SCHEDULE-AGENT, SCHEDULE-FORCE-SEND, and SCHEDULE-STATUS rules."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)
    for node, _ in iter_component_nodes(tree.roots):
        for prop in node.props:
            if prop.name not in _CAL_ADDRESS_PROPS:
                continue
            prop_path = f"{node.path}/{prop.name}"

            raw_agent, agent_errs = _single_param_value(
                prop, "SCHEDULE-AGENT", prop_path
            )
            errors.extend(agent_errs)
            raw_force, force_errs = _single_param_value(
                prop, "SCHEDULE-FORCE-SEND", prop_path
            )
            errors.extend(force_errs)
            raw_status, status_errs = _single_param_value(
                prop, "SCHEDULE-STATUS", prop_path
            )
            errors.extend(status_errs)

            if raw_agent is not None and not _IANA_TOKEN_RE.match(raw_agent):
                errors.append(
                    f"{prop_path}: SCHEDULE-AGENT must be an iana-token/x-name, "
                    f"got {raw_agent!r}"
                )
            if raw_force is not None and not _IANA_TOKEN_RE.match(raw_force):
                errors.append(
                    f"{prop_path}: SCHEDULE-FORCE-SEND must be an iana-token, "
                    f"got {raw_force!r}"
                )
            if raw_status is not None and not _STATCODE_LIST_RE.match(raw_status):
                errors.append(
                    f"{prop_path}: SCHEDULE-STATUS must be a statcode or comma-separated "
                    f"statcode list, got {raw_status!r}"
                )

    if pair.ics_before is not None:
        before_entries, before_errors = _collect_schedule_entries(pair.ics_before)
        errors.extend(before_errors)
        after_entries, _ = _collect_schedule_entries(pair.ics_after)
        for key, count in (before_entries - after_entries).items():
            comp_path, prop_name, value, agent, force_send, status = key
            errors.append(
                f"{comp_path}/{prop_name}: lost {count}x "
                f"(SCHEDULE-AGENT={agent!r}, SCHEDULE-FORCE-SEND={force_send!r}, "
                f"SCHEDULE-STATUS={status!r}, value={value!r})"
            )
    return errors


RFC6638_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc6638_schedule_params": wire_rfc6638_schedule_params,
}
