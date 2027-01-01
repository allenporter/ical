"""Scenario and multi-step lifecycle tests for the clean-room Reference Store Oracle."""

from __future__ import annotations

from typing import Any

import pytest

from ..checks.harness import CheckedStore
from ..ical_bridge import ICAL_POLICY, ical_compatible_scenarios
from ..oracle.policy import PolicyConfig, SeriesEditOverrideMode, StoreError
from ..oracle.store import ReferenceStore
from ..scenario_runner import SCENARIOS_DIR, execute_scenario, load_scenarios

ALL_SCENARIOS = load_scenarios()
ICAL_SCENARIOS = ical_compatible_scenarios()


def test_scenario_count() -> None:
    """Ensure all layer scenario files and ICAL_POLICY-executable scenarios are discovered."""
    scenario_files = sorted(SCENARIOS_DIR.glob("*.json"))
    assert [p.stem for p in scenario_files] == ["L1", "L2", "L3", "L4", "L5"]
    assert ALL_SCENARIOS
    assert ICAL_SCENARIOS
    assert len(ICAL_SCENARIOS) < len(ALL_SCENARIOS)


def test_reference_store_rejects_unsupported_policy() -> None:
    """ReferenceStore executes only ICAL_POLICY and rejects unsupported policy axes."""
    unsupported = PolicyConfig(
        series_edit_override_mode=SeriesEditOverrideMode.PROPAGATE_PATCH
    )
    with pytest.raises(StoreError, match="default ical policy"):
        ReferenceStore(policy=unsupported)


@pytest.mark.parametrize(
    ("rule_id", "scen_idx", "scen_name", "scenario"),
    ICAL_SCENARIOS,
    ids=[f"{r}[{i}]-{n}" for r, i, n, _ in ICAL_SCENARIOS],
)
def test_all_rule_scenarios(
    rule_id: str, scen_idx: int, scen_name: str, scenario: dict[str, Any]
) -> None:
    """Execute each ScenarioVector under ICAL_POLICY."""
    actual_components, actual_timeline = execute_scenario(scenario)
    if scenario.get("expected_components") is not None:
        assert actual_components == scenario["expected_components"], (
            f"[{rule_id} #{scen_idx} {scen_name}] actual_components != expected_components"
        )
    assert actual_timeline == scenario["expected_timeline"], (
        f"[{rule_id} #{scen_idx} {scen_name}] actual_timeline != expected_timeline"
    )


def test_multi_step_chain_allday_overrides_and_relations() -> None:
    """Test all-day series, override purging on split/delete (R-L3-006), and RELATED-TO cascade (R-L5-007/008)."""
    store = CheckedStore(policy=ICAL_POLICY)
    store.add(
        {
            "type": "VEVENT",
            "uid": "allday-parent",
            "summary": "Sprint Day",
            "dtstart": "2025-05-01",
            "dtend": "2025-05-02",
            "rrule": "FREQ=DAILY;COUNT=5",
            "exdate": [],
            "sequence": 0,
        }
    )
    store.add(
        {
            "type": "VEVENT",
            "uid": "allday-child",
            "summary": "Sprint Retro Prep",
            "dtstart": "2025-05-01",
            "dtend": "2025-05-02",
            "related_to": [{"uid": "allday-parent", "reltype": "PARENT"}],
            "sequence": 0,
        }
    )
    assert len(store.expand_timeline()) == 6

    store.edit(
        uid="allday-parent",
        recurrence_id="20250504",
        recurrence_range="NONE",
        patch={"summary": "Special Sprint Day 4"},
    )
    assert len(store.expand_timeline()) == 6

    store.delete(
        uid="allday-parent",
        recurrence_id="20250503",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl3 = store.expand_timeline()
    assert len(tl3) == 3
    assert any(c.get("uid") == "allday-child" for c in store.components)

    store.delete(
        uid="allday-parent",
        recurrence_id="20250501",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl4 = store.expand_timeline()
    assert store.components == []
    assert tl4 == []
