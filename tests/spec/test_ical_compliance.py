"""Compliance, invariant, and differential test suite for ical's EventStore/TodoStore.

Runs all spec scenarios compatible with `ICAL_POLICY` against `IcalStoreBackend`:
1. Rule scenario vector compliance (`expected_components`, `expected_timeline`).
2. All 29 `I-*` state and transition invariants via `CheckedStore(store_factory=IcalStoreBackend)`.
3. Differential timeline & `.ics` round-trip parity against `ReferenceStore(policy=ICAL_POLICY)`.

Known `ical/store.py` gaps are tracked in `KNOWN_FAILURES` with `xfail(strict=True)`.
Whenever a fix lands, pytest fails with `XPASS(strict)` until the entry is removed.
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
_VALID_CHECK_KINDS = frozenset({"rule", "invariants", "diff"})

# Burndown list of known `ical/store.py` compliance gaps.
# Maps scenario_id -> failing check kinds ("rule", "invariants", "diff").
# All entries are marked `xfail(strict=True)`: remove each entry as fixes land.
KNOWN_FAILURES: dict[str, frozenset[str]] = {
    "R-L1-001[0]-delete_rdate_and_first_instance_on_rrule_series": frozenset(
        {"invariants", "diff"}
    ),
    "R-L1-001[1]-delete_single_instance_on_rdate_only_component": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L1-002[0]-count_bounded_before_exdate_on_single_delete": frozenset(
        {"invariants", "diff"}
    ),
    "R-L1-003[0]-this_and_future_delete_tzid_series_sets_utc_until": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L1-004[0]-delete_single_instance_aligns_exdate_to_dtstart_tzinfo": frozenset(
        {"invariants", "diff"}
    ),
    "R-L1-005[0]-utc_series_override_replaces_master_instance_on_timeline": frozenset(
        {"rule", "invariants"}
    ),
    "R-L1-006[0]-re_edit_existing_tzid_override_with_naive_or_tzid_recurrence_id": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L1-007[0]-all_day_single_instance_edit_and_delete_preserve_date_value_type": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L1-007[1]-whole_series_transition_from_date_to_datetime_prunes_date_exdate_and_override": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L1-007[2]-whole_series_transition_from_floating_to_utc_prunes_floating_exdate_and_override": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L1-007[3]-whole_series_transition_from_tzid_to_floating_prunes_tzid_exdate_and_override": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L2-001[0]-delete_single_unedited_instance_adds_exdate": frozenset(
        {"invariants", "diff"}
    ),
    "R-L2-002[1]-delete_parsed_override_without_prior_master_exdate": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L2-003[0]-single_instance_edit_summary_only_shifts_dtstart_and_dtend": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L2-004[0]-single_instance_override_clears_rrule_rdate_and_exdate": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L2-005[0]-single_instance_edit_replaces_occurrence_on_timeline": frozenset(
        {"rule", "invariants"}
    ),
    "R-L2-006[0]-re_edit_existing_override_updates_in_place": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L2-006[1]-re_edit_override_dtstart_only_preserves_override_duration": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L2-008[0]-reschedule_second_occurrence_before_first_occurrence_orders_timeline_by_dtstart_and_anchors_recurrence_id": frozenset(
        {"rule", "invariants"}
    ),
    "R-L3-001[0]-split_weekly_series_this_and_future_summary_change": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-002[0]-edit_first_instance_this_and_future_tz_aware": frozenset(
        {"rule", "invariants"}
    ),
    "R-L3-002[1]-delete_first_instance_this_and_future_tz_aware": frozenset(
        {"rule", "invariants"}
    ),
    "R-L3-003[0]-delete_this_and_future_across_spring_forward_dst": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-003[1]-delete_this_and_future_subdaily_hourly": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-004[0]-edit_this_and_future_reschedule_later_time_preserves_count": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-004[1]-edit_this_and_future_with_prior_exdate_and_rdate_counts_rrule_candidates_only": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-004[2]-edit_this_and_future_with_explicit_rrule_count_preserves_new_count": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-005[0]-edit_todo_this_and_future_without_explicit_due_shifts_due": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-005[1]-edit_tz_aware_event_this_and_future_without_explicit_start": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-006[0]-delete_this_and_future_at_previously_overridden_instance": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-006[1]-delete_this_and_future_purges_subsequent_standalone_override": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-006[2]-delete_this_and_future_at_overridden_instance_with_legacy_master_exdate": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-006[4]-edit_this_and_future_discards_future_override_under_discard_mode": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-007[0]-delete_this_and_future_prunes_rdate_occurrences_at_or_after_split": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-008[0]-second_this_and_future_split_creates_three_segment_chain": frozenset(
        {"rule", "diff"}
    ),
    "R-L3-008[1]-resplit_earlier_segment_inserts_into_next_chain_without_losing_later_segment": frozenset(
        {"rule", "diff"}
    ),
    "R-L3-010[0]-edit_this_and_future_start_shift_realigns_until_exdate_and_rdate": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L3-010[1]-edit_first_instance_this_and_future_start_shift_realigns_until_and_exdate": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L4-006[0]-whole_series_edit_rrule_and_dtstart_realigns_dtend": frozenset(
        {"rule", "diff"}
    ),
    "R-L4-007[1]-convert_recurring_series_to_single_event_clears_exdate_and_overrides": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L4-008[0]-whole_series_metadata_edit_master_only_leaves_override_unchanged": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L5-002[0]-edit_increments_sequence_and_preserves_created_across_multiple_edits": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L5-003[0]-partial_delete_updates_dtstamp_and_last_modified": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L5-003[1]-this_and_future_delete_updates_dtstamp_last_modified_and_sequence": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L5-008[0]-edit_parent_and_partial_delete_preserve_related_children": frozenset(
        {"rule", "invariants", "diff"}
    ),
    "R-L5-009[0]-add_component_with_sibling_and_child_reltypes_is_accepted": frozenset(
        {"rule", "diff"}
    ),
}


def _scenario_params(check_kind: str) -> list[Any]:
    params: list[Any] = []
    for rule_id, idx, name, scen in COMPATIBLE_SCENARIOS:
        sid = f"{rule_id}[{idx}]-{name}"
        marks = (
            [
                pytest.mark.xfail(
                    strict=True,
                    reason=f"Known ical/store.py compliance gap ({check_kind}): {sid}",
                )
            ]
            if check_kind in KNOWN_FAILURES.get(sid, ())
            else []
        )
        params.append(pytest.param(rule_id, idx, name, scen, id=sid, marks=marks))
    return params


def test_ical_compatible_scenarios_discovered() -> None:
    """Ensure ICAL_POLICY selects the expected compatible rule scenarios."""
    assert len(COMPATIBLE_SCENARIOS) == 59


def test_known_failures_has_no_stale_entries() -> None:
    """Ensure every entry in KNOWN_FAILURES references a valid scenario and check kind."""
    valid_ids = {f"{r}[{i}]-{n}" for r, i, n, _ in COMPATIBLE_SCENARIOS}
    stale = set(KNOWN_FAILURES) - valid_ids
    assert not stale, f"Stale KNOWN_FAILURES entries: {sorted(stale)}"
    for sid, kinds in KNOWN_FAILURES.items():
        assert kinds, f"Empty check-kind set in KNOWN_FAILURES for {sid}"
        assert kinds <= _VALID_CHECK_KINDS, f"Invalid check kinds for {sid}: {kinds}"


@pytest.mark.parametrize(
    ("rule_id", "idx", "name", "scenario"), _scenario_params("rule")
)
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


@pytest.mark.parametrize(
    ("rule_id", "idx", "name", "scenario"), _scenario_params("invariants")
)
def test_ical_invariants_on_scenarios(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """Assert all 29 I-* state and transition invariants on live IcalStoreBackend."""
    store = make_checked_ical_store(
        scenario.get("initial_components", []),
        legacy_input=bool(scenario.get("legacy_input")),
        strict=False,
    )
    try:
        dispatch_scenario_operation(store, scenario["operation"])
    except ICAL_ERROR_TYPES:
        pass
    assert not store.violations, (
        f"{rule_id}[{idx}] ({name}) invariant violations: {store.violations}"
    )


@pytest.mark.parametrize(
    ("rule_id", "idx", "name", "scenario"), _scenario_params("diff")
)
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
