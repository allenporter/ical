"""Tests for the PolicyMode registry and scenario mode coverage."""

from __future__ import annotations

import dataclasses
import enum

import pytest

from ..oracle.policy import PolicyConfig, single_axis_policies
from ..scenario_runner import load_scenarios
from ..schema import load_modes, verify_mode

MODES = load_modes()
SCENARIOS = load_scenarios()


@pytest.mark.parametrize("mode_id", sorted(MODES))
def test_mode_definition_is_valid(mode_id: str) -> None:
    """Every mode is well-formed and its citations are grounded in the bundled RFCs."""
    assert not verify_mode(MODES[mode_id])


def test_policy_config_matches_mode_registry() -> None:
    """The oracle's PolicyConfig exposes exactly the registered modes and options."""
    fields = {f.name: f for f in dataclasses.fields(PolicyConfig)}
    assert set(fields) == set(MODES)
    for mode_id, mode in MODES.items():
        field = fields[mode_id]
        enum_cls = type(field.default)
        assert issubclass(enum_cls, enum.Enum)
        assert {m.value for m in enum_cls} == {opt.id for opt in mode.options}


def test_single_axis_policies_cover_every_mode_option() -> None:
    """Single-axis policies cover the base config plus every alternative mode option."""
    policies = single_axis_policies()
    expected_count = 1 + sum(len(mode.options) - 1 for mode in MODES.values())
    assert len(MODES) == 5
    assert len(policies) == expected_count
    for mode_id, mode in MODES.items():
        seen = {getattr(policy, mode_id).value for policy in policies}
        assert seen == {opt.id for opt in mode.options}


def test_every_mode_option_is_exercised_by_a_scenario() -> None:
    """Every option of every recorded PolicyMode is exercised by at least one scenario."""
    coverage: dict[str, dict[str, list[str]]] = {
        mode_id: {opt.id: [] for opt in mode.options} for mode_id, mode in MODES.items()
    }
    for rule_id, _idx, scen_name, scen in SCENARIOS:
        for mode_id, option_id in scen.get("modes", {}).items():
            coverage.get(mode_id, {}).setdefault(option_id, []).append(
                f"{rule_id}::{scen_name}"
            )
    uncovered = [
        f"{mode_id}.{opt_id}"
        for mode_id, options in coverage.items()
        for opt_id, refs in options.items()
        if not refs
    ]
    assert not uncovered, f"Uncovered policy mode options: {uncovered}"
