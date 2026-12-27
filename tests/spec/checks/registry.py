"""Registry and runners for the executable invariant predicates.

Maps each `SpecInvariant.check` key to its predicate and provides helpers that apply a
set of invariants to a calendar state or a transition.
"""

from __future__ import annotations

from collections.abc import Iterable
import functools

from .calendar import CALENDAR_CHECKS
from .common import CheckContext, Component, Transition, items
from .component import COMPONENT_CHECKS
from .duration_dst import DURATION_DST_CHECKS
from .rfc5545_props import RFC5545_PROPS_CHECKS
from .rfc7529 import RFC7529_CHECKS
from .rfc7986 import RFC7986_CHECKS
from .rfc9253 import RFC9253_CHECKS
from .schema import InvariantExample, InvariantScope, SpecInvariant, load_invariants
from .timespan import ALGEBRAIC_CHECKS, ALGEBRAIC_INVARIANTS
from .transition import TRANSITION_CHECKS
from .tzif import TZIF_CHECKS
from .wire import WIRE_CHECKS, WirePair

ALL_WIRE_CHECKS = {
    **WIRE_CHECKS,
    **DURATION_DST_CHECKS,
    **RFC5545_PROPS_CHECKS,
    **RFC7529_CHECKS,
    **RFC7986_CHECKS,
    **RFC9253_CHECKS,
    **TZIF_CHECKS,
}

REGISTRY_SCOPES: dict[str, InvariantScope] = {
    **dict.fromkeys(COMPONENT_CHECKS, InvariantScope.COMPONENT),
    **dict.fromkeys(CALENDAR_CHECKS, InvariantScope.CALENDAR),
    **dict.fromkeys(TRANSITION_CHECKS, InvariantScope.TRANSITION),
    **dict.fromkeys(ALL_WIRE_CHECKS, InvariantScope.WIRE),
    **dict.fromkeys(ALGEBRAIC_CHECKS, InvariantScope.ALGEBRAIC),
}

_STATE_SCOPES = (InvariantScope.COMPONENT, InvariantScope.CALENDAR)

__all__ = [
    "ALGEBRAIC_CHECKS",
    "ALGEBRAIC_INVARIANTS",
    "REGISTRY_SCOPES",
    "check_state",
    "check_transition",
    "get_invariant",
    "run_example",
    "run_state_check",
    "run_transition_check",
    "run_wire_check",
]


@functools.cache
def _invariants_by_id() -> dict[str, SpecInvariant]:
    return {inv.id: inv for inv in (*load_invariants(), *ALGEBRAIC_INVARIANTS)}


def get_invariant(inv_id: str) -> SpecInvariant:
    """Look up a loaded SpecInvariant by its ID (e.g. ``'I-W-002'``)."""
    return _invariants_by_id()[inv_id]


def _resolve_invariant(inv: SpecInvariant | str) -> SpecInvariant:
    return get_invariant(inv) if isinstance(inv, str) else inv


def run_state_check(
    inv: SpecInvariant | str, components: list[Component], ctx: CheckContext
) -> list[str]:
    """Apply one COMPONENT or CALENDAR invariant to a calendar state."""
    resolved = _resolve_invariant(inv)
    if resolved.scope == InvariantScope.COMPONENT:
        check = COMPONENT_CHECKS[resolved.check]
        return [e for comp in items(components) for e in check(comp, ctx)]
    if resolved.scope == InvariantScope.CALENDAR:
        return CALENDAR_CHECKS[resolved.check](components, ctx)
    raise ValueError(
        f"run_state_check requires COMPONENT or CALENDAR scope, "
        f"got {resolved.id} ({resolved.scope.value})"
    )


def run_transition_check(inv: SpecInvariant | str, transition: Transition) -> list[str]:
    """Apply one TRANSITION invariant to a transition."""
    resolved = _resolve_invariant(inv)
    if resolved.scope != InvariantScope.TRANSITION:
        raise ValueError(
            f"run_transition_check requires TRANSITION scope, "
            f"got {resolved.id} ({resolved.scope.value})"
        )
    return TRANSITION_CHECKS[resolved.check](transition)


def run_wire_check(inv: SpecInvariant | str, pair: WirePair) -> list[str]:
    """Apply one WIRE invariant to a raw ICS or TZif wire pair."""
    resolved = _resolve_invariant(inv)
    if resolved.scope != InvariantScope.WIRE:
        raise ValueError(
            f"run_wire_check requires WIRE scope, "
            f"got {resolved.id} ({resolved.scope.value})"
        )
    return ALL_WIRE_CHECKS[resolved.check](pair)


def check_state(
    invariants: Iterable[SpecInvariant],
    components: list[Component],
    ctx: CheckContext | None = None,
    *,
    vector: bool = False,
) -> list[str]:
    """Apply every state invariant; `vector=True` honours `applies_to_scenario_vectors`."""
    eff_ctx = ctx or CheckContext()
    return [
        f"[{inv.id}] {err}"
        for inv in invariants
        if inv.scope in _STATE_SCOPES
        and (not vector or inv.applies_to_scenario_vectors)
        for err in run_state_check(inv, components, eff_ctx)
    ]


def check_transition(
    invariants: Iterable[SpecInvariant], transition: Transition
) -> list[str]:
    """Apply every TRANSITION invariant to one transition."""
    return [
        f"[{inv.id}] {err}"
        for inv in invariants
        if inv.scope == InvariantScope.TRANSITION
        for err in run_transition_check(inv, transition)
    ]


def run_example(inv: SpecInvariant, example: InvariantExample) -> list[str]:
    """Evaluate one positive/negative example of an invariant; returns its violations."""
    if inv.scope == InvariantScope.WIRE:
        return run_wire_check(
            inv,
            WirePair(
                ics_before=example.ics_before,
                ics_after=example.ics_after or "",
            ),
        )
    if inv.scope == InvariantScope.TRANSITION:
        transition = Transition(
            before=example.before or [],
            operation=example.operation or {},
            after=example.after or [],
            failed=example.failed,
            permuted_afters=list(example.permuted_afters),
        )
        return run_transition_check(inv, transition)
    ctx = CheckContext(legacy_input=example.legacy_input)
    return run_state_check(inv, example.components or [], ctx)
