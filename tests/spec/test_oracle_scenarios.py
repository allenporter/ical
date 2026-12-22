"""Scenario, citation, and policy-lifecycle tests for the clean-room Reference Store Oracle."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from .invariant_harness import ALL_INVARIANTS, CheckedStore
from .invariant_registry import check_state
from .oracle_policy import (
    ALL_POLICIES,
    TEST_POLICIES,
    ParentDeleteCascadeMode,
    PolicyConfig,
    SeriesEditOverrideMode,
    SeriesRescheduleExceptionMode,
    SingleEditExdateMode,
    SplitFutureOverrideMode,
    is_policy_compatible,
)
from .reference_oracle import ReferenceStore
from .scenario_runner import execute_scenario
from .schema import (
    RULES_DIR,
    SPEC_DIR as SPEC_ENGINE_DIR,
    effective_scenario_modes,
    load_all_scenarios,
    load_rules_from_path,
)

ALL_RULES = load_rules_from_path(RULES_DIR)
ALL_SCENARIOS = load_all_scenarios()
RULES_BY_ID = {r.id: r for r in ALL_RULES}

EDIT_EXDATE_POLICIES = [
    PolicyConfig(
        series_edit_override_mode=s_mode,
        single_edit_exdate_mode=e_mode,
    )
    for s_mode, e_mode in itertools.product(
        SeriesEditOverrideMode,
        SingleEditExdateMode,
    )
]


def assert_rfc_invariants(store: ReferenceStore, label: str) -> list[dict[str, Any]]:
    """Assert all state invariants (`I-C-*`, `I-K-*`) and return the expanded timeline.

    Stores built as `CheckedStore` additionally check every TRANSITION invariant on
    each operation that led here.
    """
    state_errors = check_state(ALL_INVARIANTS, store.components)
    assert not state_errors, f"Invariant violations at {label}: {state_errors}"
    return store.expand_timeline()


def test_scenario_count_and_rule_count() -> None:
    """Ensure all 48 rules and their scenarios are discovered."""
    rule_files = list(RULES_DIR.rglob("*.json"))
    assert len(rule_files) == 48
    assert len(ALL_SCENARIOS) == 78


@pytest.mark.parametrize(
    ("rule_id", "scen_idx", "scen_name", "scenario"),
    ALL_SCENARIOS,
    ids=[f"{r}[{i}]-{n}" for r, i, n, _ in ALL_SCENARIOS],
)
def test_all_rule_scenarios(
    rule_id: str, scen_idx: int, scen_name: str, scenario: dict[str, Any]
) -> None:
    """Execute each MiniScenarioVector under its effective mode policy and compatible variants."""
    actual_components, actual_timeline = execute_scenario(scenario)
    if scenario.get("expected_components") is not None:
        assert actual_components == scenario["expected_components"], (
            f"[{rule_id} #{scen_idx} {scen_name}] actual_components != expected_components"
        )
    assert actual_timeline == scenario["expected_timeline"], (
        f"[{rule_id} #{scen_idx} {scen_name}] actual_timeline != expected_timeline"
    )

    rule = RULES_BY_ID[rule_id]
    eff_modes = effective_scenario_modes(rule, rule.scenarios[scen_idx])
    compatible = [p for p in TEST_POLICIES if is_policy_compatible(p, eff_modes)]
    if not compatible:
        compatible = [
            next(p for p in ALL_POLICIES if is_policy_compatible(p, eff_modes))
        ]
    assert compatible, f"No compatible PolicyConfig for {rule_id}[{scen_idx}]"
    for alt_policy in compatible:
        alt_comps, alt_tl = execute_scenario(scenario, policy=alt_policy)
        assert alt_tl == scenario["expected_timeline"], (
            f"[{rule_id} #{scen_idx}] timeline diverged under compatible policy {alt_policy}"
        )
        if scenario.get("expected_components") is not None:
            assert alt_comps == scenario["expected_components"], (
                f"[{rule_id} #{scen_idx}] components diverged under compatible policy {alt_policy}"
            )


def test_full_rule_citation_coverage() -> None:
    """Verify clean-room oracle modules explicitly cite all spec rules."""
    oracle_files = sorted(
        p
        for p in SPEC_ENGINE_DIR.glob("*.py")
        if p.name.startswith("oracle_")
        or p.name in {"reference_oracle.py", "scenario_runner.py"}
    )
    combined_oracle_text = "".join(p.read_text(encoding="utf-8") for p in oracle_files)
    for rule in ALL_RULES:
        assert rule.id in combined_oracle_text, (
            f"Rule ID {rule.id} must be explicitly cited in the clean-room oracle modules"
        )


@pytest.mark.parametrize(
    "policy", EDIT_EXDATE_POLICIES, ids=[p.id for p in EDIT_EXDATE_POLICIES]
)
def test_multi_step_chain_timed_tzid_across_policy_configs(
    policy: PolicyConfig,
) -> None:
    """Execute a 6-step operation chain on a timezone-aware series across PolicyConfig combinations."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "type": "VEVENT",
            "uid": "tz-chain-1",
            "summary": "Daily Standup",
            "dtstart": "2025-05-01T09:00:00-04:00[America/New_York]",
            "dtend": "2025-05-01T09:30:00-04:00[America/New_York]",
            "rrule": "FREQ=DAILY;COUNT=6",
            "exdate": [],
            "sequence": 0,
        }
    )
    assert len(assert_rfc_invariants(store, "step1_add")) == 6

    store.edit(
        uid="tz-chain-1",
        recurrence_id="20250502T090000",
        recurrence_range="NONE",
        patch={
            "summary": "May 2 Moved Standup",
            "dtstart": "2025-05-02T10:30:00-04:00[America/New_York]",
            "dtend": "2025-05-02T11:00:00-04:00[America/New_York]",
        },
    )
    assert len(assert_rfc_invariants(store, "step2_single_edit")) == 6
    master = next(
        c
        for c in store.components
        if c.get("uid") == "tz-chain-1" and c.get("recurrence_id") is None
    )
    expected_exdate = (
        ["2025-05-02T09:00:00-04:00[America/New_York]"]
        if policy.single_edit_exdate_mode == SingleEditExdateMode.LEGACY_DUAL_EXDATE
        else []
    )
    assert master["exdate"] == expected_exdate

    store.edit(
        uid="tz-chain-1",
        recurrence_id="TZID=America/New_York:20250502T090000",
        recurrence_range="NONE",
        patch={"summary": "May 2 Re-Edited Standup"},
    )
    assert len(assert_rfc_invariants(store, "step3_re_edit_override")) == 6

    store.edit(
        uid="tz-chain-1",
        recurrence_id=None,
        recurrence_range="NONE",
        patch={"summary": "Global Standup Renamed"},
    )
    assert len(assert_rfc_invariants(store, "step4_whole_series_edit")) == 6
    ov_comp = next(
        c
        for c in store.components
        if c.get("uid") == "tz-chain-1"
        and c.get("recurrence_id") == "TZID=America/New_York:20250502T090000"
    )
    expected_ov_sum = (
        "Global Standup Renamed"
        if policy.series_edit_override_mode == SeriesEditOverrideMode.PROPAGATE_PATCH
        else "May 2 Re-Edited Standup"
    )
    assert ov_comp["summary"] == expected_ov_sum

    store.delete(
        uid="tz-chain-1", recurrence_id="20250503T090000", recurrence_range="NONE"
    )
    assert len(assert_rfc_invariants(store, "step5_single_delete")) == 5

    store.edit(
        uid="tz-chain-1",
        recurrence_id="20250505T090000",
        recurrence_range="THIS_AND_FUTURE",
        patch={
            "summary": "Phase 2 Standup",
            "dtstart": "2025-05-05T11:00:00-04:00[America/New_York]",
        },
    )
    assert len(assert_rfc_invariants(store, "step6_this_and_future_split")) == 5
    uids = {c.get("uid") for c in store.components if c.get("type") != "VTIMEZONE"}
    assert uids == {"tz-chain-1", "tz-chain-1-split-20250505T090000"}


@pytest.mark.parametrize(
    "policy", EDIT_EXDATE_POLICIES, ids=[p.id for p in EDIT_EXDATE_POLICIES]
)
def test_multi_step_chain_allday_overrides_and_relations_across_policy_configs(
    policy: PolicyConfig,
) -> None:
    """Test all-day series, override purging on split/delete (R-L3-006), and RELATED-TO cascade (R-L5-007/008)."""
    store = CheckedStore(policy=policy)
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
    assert len(assert_rfc_invariants(store, "allday_step1_add")) == 6

    store.edit(
        uid="allday-parent",
        recurrence_id="20250504",
        recurrence_range="NONE",
        patch={"summary": "Special Sprint Day 4"},
    )
    assert len(assert_rfc_invariants(store, "allday_step2_override")) == 6

    store.delete(
        uid="allday-parent",
        recurrence_id="20250503",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl3 = assert_rfc_invariants(store, "allday_step3_taf_delete")
    assert len(tl3) == 3
    assert any(c.get("uid") == "allday-child" for c in store.components)

    store.delete(
        uid="allday-parent",
        recurrence_id="20250501",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl4 = assert_rfc_invariants(store, "allday_step4_full_delete_cascade")
    assert store.components == []
    assert tl4 == []


def test_series_reschedule_shift_with_series_mode() -> None:
    """Test SeriesRescheduleExceptionMode.SHIFT_WITH_SERIES shifts EXDATE, RDATE, and override RECURRENCE-ID."""
    policy = PolicyConfig(
        series_reschedule_exception_mode=SeriesRescheduleExceptionMode.SHIFT_WITH_SERIES
    )
    store = CheckedStore(
        [
            {
                "type": "VEVENT",
                "uid": "shift-1",
                "recurrence_id": None,
                "summary": "Standup",
                "dtstart": "2025-05-01T09:00:00",
                "dtend": "2025-05-01T09:30:00",
                "rrule": "FREQ=DAILY;COUNT=4",
                "rdate": ["2025-05-10T09:00:00"],
                "exdate": ["2025-05-02T09:00:00"],
            },
            {
                "type": "VEVENT",
                "uid": "shift-1",
                "recurrence_id": "20250503T090000",
                "summary": "Custom Day 3",
                "dtstart": "2025-05-03T11:00:00",
                "dtend": "2025-05-03T11:30:00",
                "rrule": None,
            },
        ],
        policy=policy,
    )
    store.edit(
        uid="shift-1", recurrence_id=None, patch={"dtstart": "2025-05-01T10:00:00"}
    )
    tl = assert_rfc_invariants(store, "shift_with_series")
    master = next(c for c in store.components if c.get("recurrence_id") is None)
    ov = next(c for c in store.components if c.get("recurrence_id") is not None)
    assert master["exdate"] == ["2025-05-02T10:00:00"]
    assert master["rdate"] == ["2025-05-10T10:00:00"]
    assert (ov["recurrence_id"], ov["dtstart"]) == (
        "20250503T100000",
        "2025-05-03T12:00:00",
    )
    assert [item["dtstart"] for item in tl] == [
        "2025-05-01T10:00:00",
        "2025-05-03T12:00:00",
        "2025-05-04T10:00:00",
        "2025-05-10T10:00:00",
    ]


def test_split_future_override_migrate_mode() -> None:
    """MIGRATE_TO_FUTURE_SERIES re-keys a candidate override to the new UID, RID unchanged (R-L3-006)."""
    policy = PolicyConfig(
        split_future_override_mode=SplitFutureOverrideMode.MIGRATE_TO_FUTURE_SERIES,
    )
    initial = [
        {
            "type": "VEVENT",
            "uid": "mig-1",
            "recurrence_id": None,
            "summary": "Sync",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=4",
        },
        {
            "type": "VEVENT",
            "uid": "mig-1",
            "recurrence_id": "20250504T090000",
            "summary": "Day 4 Custom",
            "dtstart": "2025-05-04T14:00:00",
            "dtend": "2025-05-04T15:00:00",
            "rrule": None,
        },
    ]
    store = CheckedStore(initial, policy=policy)
    store.edit(
        uid="mig-1",
        recurrence_id="20250502T090000",
        recurrence_range="THIS_AND_FUTURE",
        patch={"summary": "Future"},
        new_uid="mig-2",
    )
    tl = assert_rfc_invariants(store, "migrate_override_kept")
    ov = next(c for c in store.components if c.get("recurrence_id") is not None)
    assert (ov["uid"], ov["recurrence_id"], ov["dtstart"], len(tl)) == (
        "mig-2",
        "20250504T090000",
        "2025-05-04T14:00:00",
        4,
    )

    shifted = CheckedStore(initial, policy=policy)
    shifted.edit(
        uid="mig-1",
        recurrence_id="20250502T090000",
        recurrence_range="THIS_AND_FUTURE",
        patch={"dtstart": "2025-05-02T10:00:00"},
        new_uid="mig-2",
    )
    tl_shift = assert_rfc_invariants(shifted, "migrate_override_discarded")
    assert not any(c.get("recurrence_id") for c in shifted.components)
    assert [item["dtstart"] for item in tl_shift] == [
        "2025-05-01T09:00:00",
        "2025-05-02T10:00:00",
        "2025-05-03T10:00:00",
        "2025-05-04T10:00:00",
    ]


@pytest.mark.parametrize(
    "policy",
    TEST_POLICIES,
    ids=[p.id for p in TEST_POLICIES],
)
def test_full_policy_matrix_lifecycle(policy: PolicyConfig) -> None:
    """Exercise all PolicyConfig axes simultaneously across all combinations."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "uid": "m96-parent",
            "summary": "Series V1",
            "dtstart": "2025-05-01T09:00:00-04:00[America/New_York]",
            "dtend": "2025-05-01T10:00:00-04:00[America/New_York]",
            "rrule": "FREQ=DAILY;COUNT=6",
        },
        now="2025-05-01T00:00:00Z",
    )
    store.add(
        {
            "uid": "m96-child",
            "summary": "Child Task",
            "dtstart": "2025-05-01T12:00:00-04:00[America/New_York]",
            "dtend": "2025-05-01T13:00:00-04:00[America/New_York]",
            "related_to": [{"uid": "m96-parent", "reltype": "PARENT"}],
        },
        now="2025-05-01T00:00:00Z",
    )
    assert any(
        c == {"type": "VTIMEZONE", "tz_id": "America/New_York"}
        for c in store.components
    )

    store.edit(
        "m96-parent",
        {"summary": "Day 2 Ov"},
        recurrence_id="20250502T090000",
        recurrence_range="NONE",
        now="2025-05-01T01:00:00Z",
    )
    store.edit(
        "m96-parent",
        {
            "summary": "Day 5 Ov",
            "dtstart": "2025-05-05T15:00:00-04:00[America/New_York]",
        },
        recurrence_id="20250505T090000",
        recurrence_range="NONE",
        now="2025-05-01T02:00:00Z",
    )
    assert len(assert_rfc_invariants(store, "m96_after_overrides")) == 7

    store.edit(
        "m96-parent",
        {
            "dtstart": "2025-05-01T10:00:00-04:00[America/New_York]",
            "summary": "Series V2",
        },
        recurrence_id=None,
        now="2025-05-01T03:00:00Z",
    )
    tl_resched = assert_rfc_invariants(store, "m96_after_reschedule")
    assert len(tl_resched) == 7

    split_rid = "20250504T100000"
    store.edit(
        "m96-parent",
        {
            "dtstart": "2025-05-04T11:00:00-04:00[America/New_York]",
            "summary": "Future Seg",
        },
        recurrence_id=split_rid,
        recurrence_range="THIS_AND_FUTURE",
        now="2025-05-01T04:00:00Z",
    )
    tl_split = assert_rfc_invariants(store, "m96_after_split")
    assert len(tl_split) == 7

    store.delete("m96-parent", now="2025-05-01T05:00:00Z")
    tl_del = assert_rfc_invariants(store, "m96_after_delete")
    remaining_uids = {
        c["uid"] for c in store.components if c.get("type") != "VTIMEZONE"
    }
    # Whole-series delete addresses one UID; the split segment survives (R-L4-001).
    segment_uid = "m96-parent-split-20250504T100000"
    assert {item["uid"] for item in tl_del} == remaining_uids
    if policy.parent_delete_cascade_mode == ParentDeleteCascadeMode.CASCADE_DELETE:
        assert remaining_uids == {segment_uid}
    else:
        assert remaining_uids == {"m96-child", segment_uid}


def test_parent_delete_cascade_modes_and_reltypes() -> None:
    """Test ParentDeleteCascadeMode (transitive CASCADE_DELETE, DETACH_CHILDREN, LEAVE_DANGLING) and R-L5-009."""
    dt0, dt1 = "2025-05-01T09:00:00", "2025-05-01T10:00:00"
    base_comps = [
        {"uid": "p-1", "summary": "Parent", "dtstart": dt0, "dtend": dt1},
        {
            "uid": "c-omitted",
            "summary": "Omitted",
            "dtstart": dt0,
            "dtend": dt1,
            "related_to": [{"uid": "p-1"}],
        },
        {
            "uid": "gc-1",
            "summary": "Grandchild",
            "dtstart": dt0,
            "dtend": dt1,
            "related_to": [{"uid": "c-omitted", "reltype": "PARENT"}],
        },
        {
            "uid": "c-xname",
            "summary": "X-Name",
            "dtstart": dt0,
            "dtend": dt1,
            "related_to": [{"uid": "p-1", "reltype": "X-DEPENDS-ON"}],
        },
        {
            "uid": "s-peer",
            "summary": "Sibling",
            "dtstart": dt0,
            "dtend": dt1,
            "related_to": [{"uid": "p-1", "reltype": "SIBLING"}],
        },
    ]
    st_cascade = CheckedStore(
        base_comps,
        policy=PolicyConfig(
            parent_delete_cascade_mode=ParentDeleteCascadeMode.CASCADE_DELETE
        ),
    )
    st_cascade.delete("p-1")
    assert [c["uid"] for c in st_cascade.components] == ["s-peer"]

    st_detach = CheckedStore(
        base_comps,
        policy=PolicyConfig(
            parent_delete_cascade_mode=ParentDeleteCascadeMode.DETACH_CHILDREN
        ),
    )
    st_detach.delete("p-1", now="2025-06-01T00:00:00Z")
    assert [c["uid"] for c in st_detach.components] == [
        "c-omitted",
        "gc-1",
        "c-xname",
        "s-peer",
    ]
    assert st_detach.components[0]["related_to"] == []
    assert st_detach.components[0]["sequence"] == 1
    assert st_detach.components[0]["last_modified"] == "2025-06-01T00:00:00Z"
    assert st_detach.components[1]["related_to"] == [
        {"uid": "c-omitted", "reltype": "PARENT"}
    ]
    assert st_detach.components[2]["related_to"] == []
    assert st_detach.components[3]["related_to"] == [
        {"uid": "p-1", "reltype": "SIBLING"}
    ]

    st_dangling = CheckedStore(
        base_comps,
        policy=PolicyConfig(
            parent_delete_cascade_mode=ParentDeleteCascadeMode.LEAVE_DANGLING
        ),
    )
    st_dangling.delete("p-1")
    assert len(st_dangling.components) == 4
    assert st_dangling.components[0]["related_to"] == [
        {"uid": "p-1", "reltype": "PARENT"}
    ]
