"""Verification tests for SpecRule JSON files, RFC citations, and operation schemas."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from .operation_schema import validate_operation_dict
from .schema import (
    RULES_DIR,
    SpecRule,
    load_modes,
    load_rules_from_path,
    verify_path,
    verify_rule,
)

ALL_RULES = load_rules_from_path(RULES_DIR)
ALL_MODES = load_modes()


def test_rule_directory_completeness() -> None:
    """Verify that all 48 rules exist with unique IDs and zero citation/clean-room errors."""
    count, errors = verify_path(RULES_DIR)
    assert count == 48
    assert not errors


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
        {"op": "unknown_op"},
    ],
)
def test_operation_schema_rejects_legacy_aliases_and_unknown_keys(
    bad_op: dict[str, Any],
) -> None:
    """Operation sub-schema forbids non-canonical range keys/spellings and unknown fields."""
    with pytest.raises(ValidationError):
        validate_operation_dict(bad_op)
