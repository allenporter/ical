"""Differential invariant verification of production `EventStore` and `TodoStore`.

Runs every declarative RFC spec scenario (`tests/spec/rules/`) directly against
`ical.store.EventStore` and `ical.store.TodoStore` wrapped in `CheckedStore`,
enforcing all 29 state, calendar, and transition invariants.
"""

from __future__ import annotations

from typing import Any

import pytest

from .ical_store_adapter import ICAL_STORE_ERROR_TYPES, IcalStoreBackend
from .invariant_harness import CheckedStore
from .oracle_policy import policy_from_modes
from .scenario_runner import dispatch_scenario_operation
from .schema import load_all_scenarios

ALL_SCENARIOS = load_all_scenarios()

# Known failing scenarios on EventStore/TodoStore, tracked down to 0 across PRs 2-5.
XFAIL_SCENARIOS: frozenset[str] = frozenset(
    {
    "R-L1-001[0]-delete_rdate_and_first_instance_on_rrule_series",
    "R-L1-001[1]-delete_single_instance_on_rdate_only_component",
    "R-L1-002[0]-count_bounded_before_exdate_on_single_delete",
    "R-L1-003[0]-this_and_future_delete_tzid_series_sets_utc_until",
    "R-L1-004[0]-delete_single_instance_aligns_exdate_to_dtstart_tzinfo",
    "R-L1-005[0]-utc_series_override_replaces_master_instance_on_timeline",
    "R-L1-006[0]-re_edit_existing_tzid_override_with_naive_or_tzid_recurrence_id",
    "R-L1-007[0]-all_day_single_instance_edit_and_delete_preserve_date_value_type",
    "R-L1-007[1]-whole_series_transition_from_date_to_datetime_prunes_date_exdate_and_override",
    "R-L1-007[2]-whole_series_transition_from_floating_to_utc_prunes_floating_exdate_and_override",
    "R-L1-007[3]-whole_series_transition_from_tzid_to_floating_prunes_tzid_exdate_and_override",
    "R-L2-001[0]-delete_single_unedited_instance_adds_exdate",
    "R-L2-002[1]-delete_parsed_override_without_prior_master_exdate",
    "R-L2-003[0]-single_instance_edit_summary_only_shifts_dtstart_and_dtend",
    "R-L2-004[0]-single_instance_override_clears_rrule_rdate_and_exdate",
    "R-L2-005[0]-single_instance_edit_replaces_occurrence_on_timeline",
    "R-L2-006[0]-re_edit_existing_override_updates_in_place",
    "R-L2-006[1]-re_edit_override_dtstart_only_preserves_override_duration",
    "R-L2-008[0]-reschedule_second_occurrence_before_first_occurrence_orders_timeline_by_dtstart_and_anchors_recurrence_id",
    "R-L2-009[0]-single_instance_edit_under_legacy_dual_exdate_writes_override_and_master_exdate",
    "R-L3-001[0]-split_weekly_series_this_and_future_summary_change",
    "R-L3-002[0]-edit_first_instance_this_and_future_tz_aware",
    "R-L3-002[1]-delete_first_instance_this_and_future_tz_aware",
    "R-L3-003[0]-delete_this_and_future_across_spring_forward_dst",
    "R-L3-003[1]-delete_this_and_future_subdaily_hourly",
    "R-L3-004[0]-edit_this_and_future_reschedule_later_time_preserves_count",
    "R-L3-004[1]-edit_this_and_future_with_prior_exdate_and_rdate_counts_rrule_candidates_only",
    "R-L3-004[2]-edit_this_and_future_with_explicit_rrule_count_preserves_new_count",
    "R-L3-005[0]-edit_todo_this_and_future_without_explicit_due_shifts_due",
    "R-L3-005[1]-edit_tz_aware_event_this_and_future_without_explicit_start",
    "R-L3-006[0]-delete_this_and_future_at_previously_overridden_instance",
    "R-L3-006[1]-delete_this_and_future_purges_subsequent_standalone_override",
    "R-L3-006[2]-delete_this_and_future_at_overridden_instance_with_legacy_master_exdate",
    "R-L3-006[3]-edit_this_and_future_migrates_candidate_override_to_new_uid",
    "R-L3-006[4]-edit_this_and_future_discards_future_override_under_discard_mode",
    "R-L3-007[0]-delete_this_and_future_prunes_rdate_occurrences_at_or_after_split",
    "R-L3-008[0]-second_this_and_future_split_creates_three_segment_chain",
    "R-L3-008[1]-resplit_earlier_segment_inserts_into_next_chain_without_losing_later_segment",
    "R-L3-010[0]-edit_this_and_future_start_shift_realigns_until_exdate_and_rdate",
    "R-L3-010[1]-edit_first_instance_this_and_future_start_shift_realigns_until_and_exdate",
    "R-L4-002[0]-whole_series_edit_preserves_override_independently_of_component_order",
    "R-L4-003[0]-edit_entire_series_summary_after_override_preserves_override_component",
    "R-L4-005[0]-move_series_partially_prunes_orphaned_override_and_keeps_valid_override",
    "R-L4-006[0]-whole_series_edit_rrule_and_dtstart_realigns_dtend",
    "R-L4-007[1]-convert_recurring_series_to_single_event_clears_exdate_and_overrides",
    "R-L4-008[0]-whole_series_metadata_edit_master_only_leaves_override_unchanged",
    "R-L4-009[0]-whole_series_dtstart_shift_across_dst_shifts_exdate_and_override_wall_clock",
    "R-L5-002[0]-edit_increments_sequence_and_preserves_created_across_multiple_edits",
    "R-L5-003[0]-partial_delete_updates_dtstamp_and_last_modified",
    "R-L5-003[1]-this_and_future_delete_updates_dtstamp_last_modified_and_sequence",
    "R-L5-004[0]-todo_status_transition_to_completed_sets_completed_timestamp",
    "R-L5-007[1]-delete_split_segment_does_not_cascade_across_next_or_first_links",
    "R-L5-008[0]-edit_parent_and_partial_delete_preserve_related_children",
    "R-L5-009[0]-add_component_with_sibling_and_child_reltypes_is_accepted",
    }
)


def _store_scenario_params() -> list[Any]:
    params: list[Any] = []
    for rule_id, idx, name, scen in ALL_SCENARIOS:
        if (scen.get("operation") or {}).get("op") == "expand":
            continue
        sid = f"{rule_id}[{idx}]-{name}"
        marks = (
            [pytest.mark.xfail(reason="Tracked store invariant gap", strict=True)]
            if sid in XFAIL_SCENARIOS
            else []
        )
        params.append(pytest.param(scen, id=sid, marks=marks))
    return params


@pytest.mark.parametrize("scenario", _store_scenario_params())
def test_production_store_satisfies_all_invariants(scenario: dict[str, Any]) -> None:
    """Production EventStore/TodoStore satisfies all 29 invariants on every spec scenario."""
    op = scenario["operation"]
    expect_error = bool(op.get("expect_error"))
    store = CheckedStore(
        scenario["initial_components"],
        policy_from_modes(scenario.get("modes")),
        legacy_input=bool(scenario.get("legacy_input")),
        strict=False,
        store_factory=IcalStoreBackend,
        error_types=ICAL_STORE_ERROR_TYPES,
    )
    raised: Exception | None = None
    try:
        dispatch_scenario_operation(store, op)
    except ICAL_STORE_ERROR_TYPES as exc:
        raised = exc

    if expect_error:
        assert raised is not None, (
            f"Expected error ({op.get('expect_error')!r}) but succeeded"
        )
    else:
        assert raised is None, f"Unexpected store error: {raised}"
    assert not store.violations, store.violations
