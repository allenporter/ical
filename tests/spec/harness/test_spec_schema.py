"""Verification tests for RFC citations, scenario vectors, and operation schemas."""

from __future__ import annotations

import ast
from typing import Any

import pytest
from pydantic import ValidationError

from ..operation_schema import scenario_operations, validate_operation_dict
from ..scenario_runner import ScenarioVector, execute_scenario
from ..schema import SPEC_DIR, RfcCitation, verify_citation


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


def test_verify_citation_accepts_grounded_quote() -> None:
    """verify_citation accepts a verbatim quote within the cited RFC line window."""
    citation = RfcCitation(
        doc="rfc5545.txt",
        section="Section 3.6.2",
        line_start=3151,
        line_end=3154,
        verbatim_quote="; The following are REQUIRED, ; but MUST NOT occur more than once. ; dtstamp / uid /",
    )
    assert verify_citation(citation) == []


@pytest.mark.parametrize(
    ("citation_kwargs", "expected_error"),
    [
        pytest.param(
            {
                "doc": "rfc0000.txt",
                "section": "Section 1",
                "line_start": 1,
                "line_end": 5,
                "verbatim_quote": "This quote is long enough to pass length checks.",
            },
            "Unknown doc",
            id="unknown_doc",
        ),
        pytest.param(
            {
                "doc": "rfc5545.txt",
                "section": "Section 1",
                "line_start": 10,
                "line_end": 5,
                "verbatim_quote": "This quote is long enough to pass length checks.",
            },
            "line_start (10) > line_end (5)",
            id="inverted_line_range",
        ),
        pytest.param(
            {
                "doc": "rfc5545.txt",
                "section": "Section 1",
                "line_start": 1,
                "line_end": 999999,
                "verbatim_quote": "This quote is long enough to pass length checks.",
            },
            "out of bounds",
            id="out_of_bounds_line_end",
        ),
        pytest.param(
            {
                "doc": "rfc5545.txt",
                "section": "Section 3.6.2",
                "line_start": 3151,
                "line_end": 3154,
                "verbatim_quote": "dtstamp / uid",
            },
            "too short",
            id="quote_too_short",
        ),
        pytest.param(
            {
                "doc": "rfc5545.txt",
                "section": "Section 3.6.2",
                "line_start": 3151,
                "line_end": 3154,
                "verbatim_quote": "This text does not appear in lines 3151 through 3154.",
            },
            "verbatim_quote not found",
            id="quote_mismatch",
        ),
    ],
)
def test_verify_citation_rejects_invalid_citations(
    citation_kwargs: dict[str, Any], expected_error: str
) -> None:
    """verify_citation flags unknown docs, bad line ranges, short quotes, and mismatches."""
    errors = verify_citation(RfcCitation(**citation_kwargs))
    assert any(expected_error in err for err in errors)


def test_multistep_scenario_executes_sequence_and_per_step_expected_error() -> None:
    """Multi-step scenarios run each step in order and honor per-step expect_error."""
    scenario = ScenarioVector.model_validate(
        {
            "rule_id": "R-TEST-001",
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
    scen_dict = scenario.model_dump(exclude={"rule_id"})
    assert len(scenario_operations(scen_dict)) == 3
    actual_comps, actual_tl = execute_scenario(scen_dict)
    assert actual_comps == scen_dict["expected_components"]
    assert actual_tl == scen_dict["expected_timeline"]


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


def _module_assigns_pytestmark(tree: ast.Module) -> bool:
    return any(
        isinstance(target, ast.Name) and target.id == "pytestmark"
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
    )


def test_compliance_modules_declare_spec_invariant_markers() -> None:
    """Every `test_*` function in `compliance/test_*.py` must carry a per-test `spec_invariant` marker."""
    module_marks: list[str] = []
    untagged: list[str] = []
    for path in sorted((SPEC_DIR / "compliance").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if _module_assigns_pytestmark(tree):
            module_marks.append(path.name)
        untagged.extend(
            f"{path.name}::{node.name}"
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name.startswith("test_")
            and not any(
                "spec_invariant" in ast.unparse(dec) for dec in node.decorator_list
            )
        )
    assert not module_marks, (
        "Do not use module-level `pytestmark` in tests/spec/compliance/ "
        "(decorate each test function directly with @pytest.mark.spec_invariant): "
        f"{module_marks}"
    )
    assert not untagged, (
        "Compliance tests without @pytest.mark.spec_invariant "
        "(tag them or move plain API unit tests to tests/test_*.py): "
        f"{untagged}"
    )


def test_pbt_modules_use_hypothesis() -> None:
    """Every `pbt/test_*.py` module must be named `test_pbt_*.py`, use Hypothesis on every test, and use per-test `spec_invariant` markers."""
    bad_names: list[str] = []
    module_marks: list[str] = []
    missing_hypothesis: list[str] = []
    plain_tests: list[str] = []
    missing_invariant: list[str] = []

    for path in sorted((SPEC_DIR / "pbt").glob("test_*.py")):
        if not path.name.startswith("test_pbt_"):
            bad_names.append(path.name)
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        if _module_assigns_pytestmark(tree):
            module_marks.append(path.name)
        has_state_machine = any(
            isinstance(node, ast.ClassDef)
            and any("RuleBasedStateMachine" in ast.unparse(base) for base in node.bases)
            for node in tree.body
        )
        has_given = False
        has_per_item_invariant = False
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                if any("given" in ast.unparse(dec) for dec in node.decorator_list):
                    has_given = True
                else:
                    plain_tests.append(f"{path.name}::{node.name}")
                if any(
                    "spec_invariant" in ast.unparse(dec) for dec in node.decorator_list
                ):
                    has_per_item_invariant = True
            elif (
                isinstance(node, ast.ClassDef)
                and any(
                    "spec_invariant" in ast.unparse(dec) for dec in node.decorator_list
                )
            ) or (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id.startswith("Test")
                    for t in node.targets
                )
                and "spec_invariant" in ast.unparse(node.value)
            ):
                has_per_item_invariant = True
        if not (has_given or has_state_machine):
            missing_hypothesis.append(path.name)
        if not has_per_item_invariant:
            missing_invariant.append(path.name)

    assert not bad_names, f"PBT modules must be named test_pbt_*.py: {bad_names}"
    assert not module_marks, (
        "Do not use module-level `pytestmark` in tests/spec/pbt/ "
        "(decorate each test function or TestCase class directly with @pytest.mark.spec_invariant): "
        f"{module_marks}"
    )
    assert not missing_hypothesis, (
        f"PBT modules must define at least one @given or RuleBasedStateMachine test: "
        f"{missing_hypothesis}"
    )
    assert not plain_tests, (
        "Non-Hypothesis test functions inside tests/spec/pbt/ "
        "(move compliance controls to compliance/ or unit tests to tests/): "
        f"{plain_tests}"
    )
    assert not missing_invariant, (
        f"PBT modules must declare at least one per-test @pytest.mark.spec_invariant marker: "
        f"{missing_invariant}"
    )


def test_harness_modules_are_meta_tests_only() -> None:
    """`harness/` must not contain standalone `ReferenceStore` behavioral unit test suites."""
    disallowed = [
        path.name
        for path in sorted((SPEC_DIR / "harness").glob("test_oracle_*.py"))
        if path.name != "test_oracle_scenarios.py"
    ]
    assert not disallowed, (
        "Do not add standalone ReferenceStore unit test suites in harness/ "
        "(add shared scenarios in scenarios/ or unit tests in tests/test_store.py): "
        f"{disallowed}"
    )
