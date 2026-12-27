"""Tests for the PolicyMode decision record registry (`modes/*.json`)."""

from __future__ import annotations

import dataclasses
import enum

import pytest

from ..oracle.policy import PolicyConfig
from ..schema import load_modes, verify_mode

MODES = load_modes()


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
