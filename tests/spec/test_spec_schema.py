"""Verification tests for SpecRule JSON files, RFC citations, and operation schemas."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from .operation_schema import scenario_operations, validate_operation_dict
from .scenario_runner import ScenarioVector, execute_scenario, load_scenarios
from .schema import (
    MiniScenarioVector,
    RULES_DIR,
    SpecRule,
    load_all_scenarios,
    load_modes,
    load_rules_from_path,
    verify_rule,
)

ALL_RULES = load_rules_from_path(RULES_DIR)
ALL_MODES = load_modes()


def test_rule_ids_are_unique() -> None:
    """Verify that rules are discovered and every rule has a unique ID."""
    assert ALL_RULES
    ids = [r.id for r in ALL_RULES]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("rule", ALL_RULES, ids=[r.id for r in ALL_RULES])
def test_spec_rule_citations_and_clean_room(rule: SpecRule) -> None:
    """Verify RFC citation grounding and clean-room independence for each SpecRule."""
    errors = verify_rule(rule, modes=ALL_MODES)
    assert not errors, f"Rule {rule.id} failed verification: {errors}"


@pytest.mark.parametrize(
    "bad_op",
    [
        {"op": "delete", "uid": "u1", "recurrence_range": "NONE"},
        {"op": "edit", "uid": "u1", "patch": {}, "range": "THISANDFUTURE"},
        {"op": "expand", "unexpected": True},
        {
            "op": "delete_then_edit",
            "delete": {"uid": "u1"},
            "edit": {"uid": "u1", "patch": {}},
        },
        {"op": "edit_twice", "uid": "u1", "first_patch": {}, "second_patch": {}},
        {"op": "unknown_op"},
    ],
)
def test_operation_schema_rejects_legacy_aliases_and_unknown_keys(
    bad_op: dict[str, Any],
) -> None:
    """Operation sub-schema forbids non-canonical range keys/spellings and unknown fields."""
    with pytest.raises(ValidationError):
        validate_operation_dict(bad_op)


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="neither_operation_nor_operations"),
        pytest.param(
            {
                "operation": {"op": "delete", "uid": "u1"},
                "operations": [{"op": "delete", "uid": "u1"}],
            },
            id="both_operation_and_operations",
        ),
        pytest.param({"operations": []}, id="empty_operations"),
        pytest.param(
            {
                "operations": [
                    {"op": "expand"},
                    {"op": "delete", "uid": "u1"},
                ]
            },
            id="expand_inside_multistep_operations",
        ),
    ],
)
def test_mini_scenario_vector_rejects_invalid_operation_shapes(
    fields: dict[str, Any],
) -> None:
    """MiniScenarioVector requires exactly one valid operation or non-empty operations list."""
    with pytest.raises(ValidationError):
        MiniScenarioVector.model_validate(
            {
                "name": "bad_shape",
                "description": "Invalid operation shape",
                "initial_components": [],
                "expected_components": [],
                "expected_timeline": [],
                **fields,
            }
        )


def test_multistep_scenario_executes_sequence_and_per_step_expected_error() -> None:
    """Multi-step scenarios run each step in order and honor per-step expect_error."""
    scenario = MiniScenarioVector.model_validate(
        {
            "name": "multistep_edit_error_and_delete",
            "description": "Edit an instance, reject an invalid edit atomically, then delete another.",
            "initial_components": [
                {
                    "type": "VEVENT",
                    "uid": "seq-1",
                    "summary": "Standup",
                    "dtstart": "2025-05-01T09:00:00",
                    "dtend": "2025-05-01T09:30:00",
                    "rrule": "FREQ=DAILY;COUNT=3",
                }
            ],
            "operations": [
                {
                    "op": "edit",
                    "uid": "seq-1",
                    "recurrence_id": "20250502T090000",
                    "range": "NONE",
                    "patch": {"summary": "Edited Day 2"},
                },
                {
                    "op": "edit",
                    "uid": "missing-uid",
                    "patch": {"summary": "Should fail"},
                    "expect_error": True,
                },
                {
                    "op": "delete",
                    "uid": "seq-1",
                    "recurrence_id": "20250503T090000",
                    "range": "NONE",
                },
            ],
            "expected_components": [
                {
                    "uid": "seq-1",
                    "recurrence_id": None,
                    "exdate": ["2025-05-03T09:00:00"],
                },
                {
                    "uid": "seq-1",
                    "recurrence_id": "20250502T090000",
                    "summary": "Edited Day 2",
                },
            ],
            "expected_timeline": [
                {
                    "uid": "seq-1",
                    "summary": "Standup",
                    "dtstart": "2025-05-01T09:00:00",
                },
                {
                    "uid": "seq-1",
                    "summary": "Edited Day 2",
                    "dtstart": "2025-05-02T09:00:00",
                },
            ],
        }
    )
    scen_dict = scenario.model_dump()
    assert len(scenario_operations(scen_dict)) == 3
    actual_comps, actual_tl = execute_scenario(scen_dict)
    assert actual_comps == scen_dict["expected_components"]
    assert actual_tl == scen_dict["expected_timeline"]


def test_extracted_scenarios_match_rule_scenarios() -> None:
    """Extracted scenarios/L1..L5.json preserve exact 81/81 parity with rules/."""
    extracted = load_scenarios()
    from_rules = load_all_scenarios()
    assert len(extracted) == 81
    assert extracted == from_rules


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({}, id="neither_operation_nor_operations"),
        pytest.param(
            {
                "operation": {"op": "delete", "uid": "u1"},
                "operations": [{"op": "delete", "uid": "u1"}],
            },
            id="both_operation_and_operations",
        ),
        pytest.param({"operations": []}, id="empty_operations"),
        pytest.param(
            {
                "operations": [
                    {"op": "expand"},
                    {"op": "delete", "uid": "u1"},
                ]
            },
            id="expand_inside_multistep_operations",
        ),
        pytest.param(
            {"operation": {"op": "delete", "uid": "u1"}, "expected_components": None},
            id="null_expected_components_for_non_expand",
        ),
        pytest.param(
            {
                "operation": {"op": "delete", "uid": "u1"},
                "modes": {"unknown_mode": "X"},
            },
            id="unknown_policy_mode",
        ),
    ],
)
def test_scenario_vector_rejects_invalid_shapes(fields: dict[str, Any]) -> None:
    """ScenarioVector validates operation shape, null expected_components, and modes."""
    payload: dict[str, Any] = {
        "rule_id": "R-TEST-001",
        "name": "bad_shape",
        "description": "Invalid scenario shape",
        "initial_components": [],
        "expected_components": [],
        "expected_timeline": [],
        **fields,
    }
    with pytest.raises(ValidationError):
        ScenarioVector.model_validate(payload)
