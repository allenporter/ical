"""Compliance, invariant, and differential test suite for ical's EventStore/TodoStore.

Runs all spec scenarios compatible with `ICAL_POLICY` against `IcalStoreBackend`:
1. Rule scenario vector compliance (`expected_components`, `expected_timeline`).
2. All 29 `I-*` state and transition invariants via `CheckedStore(store_factory=IcalStoreBackend)`.
3. Differential timeline & `.ics` round-trip parity against `ReferenceStore(policy=ICAL_POLICY)`.
"""

# pylint: disable=line-too-long
from __future__ import annotations

from typing import Any

import pytest

from .ical_bridge import (
    ICAL_ERROR_TYPES,
    execute_scenario_on_both,
    execute_scenario_on_ical,
    expand_ical_timeline,
    ical_compatible_scenarios,
    make_checked_ical_store,
    serialize_ical_calendar,
)
from .scenario_runner import dispatch_scenario_operation

COMPATIBLE_SCENARIOS = ical_compatible_scenarios()
SCENARIO_PARAMS = [
    pytest.param(rule_id, idx, name, scen, id=f"{rule_id}[{idx}]-{name}")
    for rule_id, idx, name, scen in COMPATIBLE_SCENARIOS
]


def test_ical_compatible_scenarios_discovered() -> None:
    """Ensure ICAL_POLICY selects the expected compatible rule scenarios."""
    assert len(COMPATIBLE_SCENARIOS) == 59


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_rule_scenarios(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Execute each ICAL_POLICY-compatible scenario against IcalStoreBackend."""
    _backend, actual_comps, actual_tl = execute_scenario_on_ical(scenario)
    if scenario.get("expected_components") is not None:
        assert actual_comps == scenario["expected_components"], (
            f"{rule_id}[{idx}] ({name}) component mismatch"
        )
    if scenario.get("expected_timeline") is not None:
        assert actual_tl == scenario["expected_timeline"], (
            f"{rule_id}[{idx}] ({name}) timeline mismatch"
        )


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_invariants_on_scenarios(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Assert all 29 I-* state and transition invariants on live IcalStoreBackend."""
    store = make_checked_ical_store(
        scenario.get("initial_components", []),
        legacy_input=bool(scenario.get("legacy_input")),
        strict=False,
    )
    if scenario["operation"].get("expect_error"):
        with pytest.raises(ICAL_ERROR_TYPES):
            dispatch_scenario_operation(store, scenario["operation"])
    else:
        dispatch_scenario_operation(store, scenario["operation"])
    assert not store.violations, (
        f"{rule_id}[{idx}] ({name}) invariant violations: {store.violations}"
    )


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_differential_timeline_and_roundtrip(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Compare expanded timeline and ICS round-trip parity against ReferenceStore."""
    backend, oracle = execute_scenario_on_both(scenario)
    oracle_tl = oracle.expand_timeline()
    ical_tl = backend.expand_timeline()
    assert ical_tl == oracle_tl, (
        f"{rule_id}[{idx}] ({name}) differential timeline mismatch"
    )
    rt_cal = backend.roundtrip_ics()
    assert serialize_ical_calendar(rt_cal) == backend.components, (
        f"{rule_id}[{idx}] ({name}) ICS round-trip component mismatch"
    )
    rt_tl = expand_ical_timeline(rt_cal)
    assert rt_tl == oracle_tl, (
        f"{rule_id}[{idx}] ({name}) ICS round-trip timeline mismatch"
    )
