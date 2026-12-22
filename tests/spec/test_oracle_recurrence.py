"""Recurrence, RDATE/EXDATE, DURATION, split, and override tests for ReferenceStore."""

from __future__ import annotations

from typing import Any

import pytest

from .invariant_harness import CheckedStore
from .oracle_policy import (
    TEST_POLICIES,
    PolicyConfig,
    SeriesEditOverrideMode,
    SplitFutureOverrideMode,
)
from .reference_oracle import ReferenceStore
from .test_oracle_scenarios import EDIT_EXDATE_POLICIES, assert_rfc_invariants


def _setup_cross_boundary_store(policy: PolicyConfig) -> ReferenceStore:
    """Create a 5-day series with two cross-boundary rescheduled overrides (Thu->Mon, Tue->Fri)."""
    base_init = [
        {
            "type": "VEVENT",
            "uid": "cross-boundary-1",
            "summary": "Daily Sync",
            "dtstart": "2025-05-05T09:00:00",
            "dtend": "2025-05-05T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=5",
            "exdate": [],
        }
    ]
    st = CheckedStore(base_init, policy=policy)
    st.edit(
        uid="cross-boundary-1",
        recurrence_id="20250508T090000",
        recurrence_range="NONE",
        patch={
            "summary": "Thu Moved to Mon Afternoon",
            "dtstart": "2025-05-05T14:00:00",
            "dtend": "2025-05-05T15:00:00",
        },
    )
    st.edit(
        uid="cross-boundary-1",
        recurrence_id="20250506T090000",
        recurrence_range="NONE",
        patch={
            "summary": "Tue Moved to Fri Afternoon",
            "dtstart": "2025-05-09T14:00:00",
            "dtend": "2025-05-09T15:00:00",
        },
    )
    tl_pre = assert_rfc_invariants(st, "redteam_a_pre_split")
    assert [item["dtstart"] for item in tl_pre] == [
        "2025-05-05T09:00:00",
        "2025-05-05T14:00:00",
        "2025-05-07T09:00:00",
        "2025-05-09T09:00:00",
        "2025-05-09T14:00:00",
    ]
    assert [item["recurrence_id"] for item in tl_pre] == [
        "20250505T090000",
        "20250508T090000",
        "20250507T090000",
        "20250509T090000",
        "20250506T090000",
    ]
    return st


@pytest.mark.parametrize(
    "policy", EDIT_EXDATE_POLICIES, ids=[p.id for p in EDIT_EXDATE_POLICIES]
)
def test_cross_boundary_rescheduled_overrides_this_and_future_delete_and_edit(
    policy: PolicyConfig,
) -> None:
    """Red-Team (a): Cross-boundary rescheduled overrides + THIS_AND_FUTURE delete/edit (R-L2-008 + R-L3-006)."""
    store_del = _setup_cross_boundary_store(policy)
    store_del.delete(
        uid="cross-boundary-1",
        recurrence_id="20250507T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl_del = assert_rfc_invariants(store_del, "redteam_a_after_taf_delete")
    assert [
        (item["recurrence_id"], item["dtstart"], item["summary"]) for item in tl_del
    ] == [
        ("20250505T090000", "2025-05-05T09:00:00", "Daily Sync"),
        ("20250506T090000", "2025-05-09T14:00:00", "Tue Moved to Fri Afternoon"),
    ]

    store_edit = _setup_cross_boundary_store(policy)
    store_edit.edit(
        uid="cross-boundary-1",
        recurrence_id="20250507T090000",
        recurrence_range="THIS_AND_FUTURE",
        patch={
            "summary": "Future Sync",
            "dtstart": "2025-05-07T11:00:00",
        },
    )
    tl_edit = assert_rfc_invariants(store_edit, "redteam_a_after_taf_edit")
    assert [
        (item["recurrence_id"], item["dtstart"], item["summary"]) for item in tl_edit
    ] == [
        ("20250505T090000", "2025-05-05T09:00:00", "Daily Sync"),
        ("20250507T110000", "2025-05-07T11:00:00", "Future Sync"),
        ("20250508T110000", "2025-05-08T11:00:00", "Future Sync"),
        ("20250509T110000", "2025-05-09T11:00:00", "Future Sync"),
        ("20250506T090000", "2025-05-09T14:00:00", "Tue Moved to Fri Afternoon"),
    ]


@pytest.mark.parametrize(
    "policy", EDIT_EXDATE_POLICIES, ids=[p.id for p in EDIT_EXDATE_POLICIES]
)
def test_out_of_order_overrides_metadata_edit_and_schedule_shift(
    policy: PolicyConfig,
) -> None:
    """Red-Team (b): Out-of-order [override_2, override_1, master] + metadata edit + schedule shift (R-L4-002..005)."""
    init_out_of_order: list[dict[str, Any]] = [
        {
            "type": "VEVENT",
            "uid": "ooo-series-1",
            "recurrence_id": "20250505T090000",
            "summary": "Override 2 Custom",
            "dtstart": "2025-05-05T15:00:00",
            "dtend": "2025-05-05T16:00:00",
            "rrule": None,
        },
        {
            "type": "VEVENT",
            "uid": "ooo-series-1",
            "recurrence_id": "20250502T090000",
            "summary": "Override 1 Custom",
            "dtstart": "2025-05-02T11:00:00",
            "dtend": "2025-05-02T12:00:00",
            "rrule": None,
        },
        {
            "type": "VEVENT",
            "uid": "ooo-series-1",
            "recurrence_id": None,
            "summary": "Original Master",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=5",
            "exdate": ["2025-05-01T09:00:00", "2025-05-04T09:00:00"],
        },
    ]
    store = CheckedStore(init_out_of_order, policy=policy)
    tl0 = assert_rfc_invariants(store, "redteam_b_init_out_of_order")
    assert [item["recurrence_id"] for item in tl0] == [
        "20250502T090000",
        "20250503T090000",
        "20250505T090000",
    ]

    store.edit(
        uid="ooo-series-1",
        recurrence_id=None,
        patch={"summary": "Renamed Series"},
    )
    tl1 = assert_rfc_invariants(store, "redteam_b_step1_metadata_edit")
    expected_ov1_sum = (
        "Renamed Series"
        if policy.series_edit_override_mode == SeriesEditOverrideMode.PROPAGATE_PATCH
        else "Override 1 Custom"
    )
    expected_ov2_sum = (
        "Renamed Series"
        if policy.series_edit_override_mode == SeriesEditOverrideMode.PROPAGATE_PATCH
        else "Override 2 Custom"
    )
    assert [(item["recurrence_id"], item["summary"]) for item in tl1] == [
        ("20250502T090000", expected_ov1_sum),
        ("20250503T090000", "Renamed Series"),
        ("20250505T090000", expected_ov2_sum),
    ]

    store.edit(
        uid="ooo-series-1",
        recurrence_id=None,
        patch={"dtstart": "2025-05-03T09:00:00"},
    )
    tl2 = assert_rfc_invariants(store, "redteam_b_step2_schedule_shift")
    remaining_rids = [c.get("recurrence_id") for c in store.components]
    assert "20250502T090000" not in remaining_rids
    assert "20250505T090000" in remaining_rids

    master_comp = next(c for c in store.components if c.get("recurrence_id") is None)
    assert master_comp["exdate"] == ["2025-05-04T09:00:00"]
    assert master_comp["dtend"] == "2025-05-03T10:00:00"
    assert [
        (item["recurrence_id"], item["dtstart"], item["summary"]) for item in tl2
    ] == [
        ("20250503T090000", "2025-05-03T09:00:00", "Renamed Series"),
        ("20250505T090000", "2025-05-05T15:00:00", expected_ov2_sum),
        ("20250506T090000", "2025-05-06T09:00:00", "Renamed Series"),
        ("20250507T090000", "2025-05-07T09:00:00", "Renamed Series"),
    ]


@pytest.mark.parametrize(
    "policy", EDIT_EXDATE_POLICIES, ids=[p.id for p in EDIT_EXDATE_POLICIES]
)
def test_rdate_rrule_exdate_combined_series_split(
    policy: PolicyConfig,
) -> None:
    """Red-Team (d): RDATE + RRULE + EXDATE combined series split (R-L1-001 + R-L3-007)."""
    init_combined = [
        {
            "type": "VEVENT",
            "uid": "rdate-rrule-exdate-1",
            "summary": "Hybrid Series",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=WEEKLY;COUNT=4",
            "rdate": ["2025-05-03T14:00:00", "2025-05-20T14:00:00"],
            "exdate": ["2025-05-08T09:00:00"],
        }
    ]
    store_edit = CheckedStore(init_combined, policy=policy)
    tl0 = assert_rfc_invariants(store_edit, "redteam_d_initial")
    assert [item["dtstart"] for item in tl0] == [
        "2025-05-01T09:00:00",
        "2025-05-03T14:00:00",
        "2025-05-15T09:00:00",
        "2025-05-20T14:00:00",
        "2025-05-22T09:00:00",
    ]

    store_edit.edit(
        uid="rdate-rrule-exdate-1",
        recurrence_id="20250515T090000",
        recurrence_range="THIS_AND_FUTURE",
        patch={"summary": "Hybrid Future"},
    )
    tl_edit = assert_rfc_invariants(store_edit, "redteam_d_after_taf_edit")
    prior_seg = next(
        c for c in store_edit.components if c.get("dtstart") == "2025-05-01T09:00:00"
    )
    future_seg = next(
        c for c in store_edit.components if c.get("dtstart") == "2025-05-15T09:00:00"
    )
    assert prior_seg["rrule"] == "FREQ=WEEKLY;UNTIL=20250515T085959"
    assert prior_seg["rdate"] == ["2025-05-03T14:00:00"]
    assert prior_seg["exdate"] == ["2025-05-08T09:00:00"]
    assert future_seg["rrule"] == "FREQ=WEEKLY;COUNT=2"
    assert future_seg["rdate"] == ["2025-05-20T14:00:00"]
    assert future_seg["exdate"] == []
    assert [(item["dtstart"], item["summary"]) for item in tl_edit] == [
        ("2025-05-01T09:00:00", "Hybrid Series"),
        ("2025-05-03T14:00:00", "Hybrid Series"),
        ("2025-05-15T09:00:00", "Hybrid Future"),
        ("2025-05-20T14:00:00", "Hybrid Future"),
        ("2025-05-22T09:00:00", "Hybrid Future"),
    ]

    store_del = CheckedStore(init_combined, policy=policy)
    store_del.delete(
        uid="rdate-rrule-exdate-1",
        recurrence_id="20250515T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl_del = assert_rfc_invariants(store_del, "redteam_d_after_taf_delete")
    assert len(store_del.components) == 1
    rem_master = store_del.components[0]
    assert rem_master["rrule"] == "FREQ=WEEKLY;UNTIL=20250515T085959"
    assert rem_master["rdate"] == ["2025-05-03T14:00:00"]
    assert rem_master["exdate"] == ["2025-05-08T09:00:00"]
    assert [item["dtstart"] for item in tl_del] == [
        "2025-05-01T09:00:00",
        "2025-05-03T14:00:00",
    ]


def test_explicit_split_count_and_earlier_resplit_inserts_segment() -> None:
    """Explicit COUNT in patch is respected, the truncated original bumps SEQUENCE, and an earlier re-split inserts a segment without data loss (R-L3-004, R-L3-008)."""
    store = CheckedStore()
    store.add(
        {
            "uid": "cnt-1",
            "summary": "Workout",
            "dtstart": "2025-05-01T07:00:00",
            "dtend": "2025-05-01T08:00:00",
            "rrule": "FREQ=DAILY;COUNT=6",
        },
        now="2025-05-01T00:00:00Z",
    )
    store.edit(
        "cnt-1",
        {"summary": "Extended Workout", "rrule": "FREQ=DAILY;COUNT=10"},
        recurrence_id="20250503T07:00:00",
        recurrence_range="THIS_AND_FUTURE",
        now="2025-05-01T01:00:00Z",
    )
    tl_explicit = assert_rfc_invariants(store, "explicit_count_split")
    prior = next(c for c in store.components if c["uid"] == "cnt-1")
    future = next(c for c in store.components if c["uid"] != "cnt-1")
    assert future["recurrence_id"] is None
    assert (future["sequence"], future["created"]) == (0, "2025-05-01T01:00:00Z")
    assert prior["sequence"] == 1
    assert prior["last_modified"] == "2025-05-01T01:00:00Z"
    assert future["rrule"] == "FREQ=DAILY;COUNT=10"
    assert len(tl_explicit) == 12

    resplit = CheckedStore()
    resplit.add(
        {
            "uid": "rs-1",
            "summary": "V1",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=6",
        }
    )
    resplit.edit(
        "rs-1",
        {"summary": "V2 from Day 4"},
        recurrence_id="20250504T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    resplit.edit(
        "rs-1",
        {"summary": "V3 from Day 2"},
        recurrence_id="20250502T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl_rs = assert_rfc_invariants(resplit, "earlier_resplit_inserts_segment")
    assert [occ["summary"] for occ in tl_rs] == [
        "V1",
        "V3 from Day 2",
        "V3 from Day 2",
        *(["V2 from Day 4"] * 3),
    ]
    links = {c["uid"]: c["related_to"] for c in resplit.components}
    assert links == {
        "rs-1": [{"uid": "rs-1-split-20250502T090000", "reltype": "NEXT"}],
        "rs-1-split-20250502T090000": [
            {"uid": "rs-1-split-20250504T090000", "reltype": "NEXT"},
            {"uid": "rs-1", "reltype": "FIRST"},
        ],
        "rs-1-split-20250504T090000": [{"uid": "rs-1", "reltype": "FIRST"}],
    }


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_exhausted_rrule_with_later_rdates_split_and_delete(
    policy: PolicyConfig,
) -> None:
    """Splitting or truncating at an RDATE after COUNT ended does not fabricate gap slots."""
    init = [
        {
            "uid": "exh-1",
            "summary": "Sync",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=2",
            "rdate": ["2025-05-10T09:00:00", "2025-05-12T09:00:00"],
        }
    ]
    s_edit = CheckedStore(init, policy=policy)
    s_edit.edit(
        "exh-1",
        {"summary": "Tail"},
        recurrence_id="20250510T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl_edit = s_edit.expand_timeline()
    assert [o["dtstart"] for o in tl_edit] == [
        "2025-05-01T09:00:00",
        "2025-05-02T09:00:00",
        "2025-05-10T09:00:00",
        "2025-05-12T09:00:00",
    ]
    assert [o["summary"] for o in tl_edit] == ["Sync", "Sync", "Tail", "Tail"]

    s_del = CheckedStore(init, policy=policy)
    s_del.delete("exh-1", "20250510T090000", "THIS_AND_FUTURE")
    assert [o["dtstart"] for o in s_del.expand_timeline()] == [
        "2025-05-01T09:00:00",
        "2025-05-02T09:00:00",
    ]


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_split_at_off_pattern_rdate_preserves_rrule_weekday(
    policy: PolicyConfig,
) -> None:
    """Splitting a Monday weekly series at a Wednesday RDATE keeps Mondays on Mondays."""
    init = [
        {
            "uid": "off-rd-1",
            "summary": "Monday Weekly",
            "dtstart": "2025-05-05T09:00:00",
            "dtend": "2025-05-05T10:00:00",
            "rrule": "FREQ=WEEKLY;COUNT=3",
            "rdate": ["2025-05-07T09:00:00"],
        }
    ]
    store = CheckedStore(init, policy=policy)
    store.edit(
        "off-rd-1",
        {"summary": "Renamed"},
        recurrence_id="20250507T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl = store.expand_timeline()
    assert [o["dtstart"] for o in tl] == [
        "2025-05-05T09:00:00",
        "2025-05-07T09:00:00",
        "2025-05-12T09:00:00",
        "2025-05-19T09:00:00",
    ]
    assert [o["summary"] for o in tl] == [
        "Monday Weekly",
        "Renamed",
        "Renamed",
        "Renamed",
    ]


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_early_rdate_before_dtstart_split_and_first_instance(
    policy: PolicyConfig,
) -> None:
    """An RDATE earlier than DTSTART is the true first instance and survives splits at DTSTART."""
    init = [
        {
            "uid": "early-rd-1",
            "summary": "Series",
            "dtstart": "2025-05-05T09:00:00",
            "dtend": "2025-05-05T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=2",
            "rdate": ["2025-05-01T09:00:00"],
        }
    ]
    s_split = CheckedStore(init, policy=policy)
    s_split.edit(
        "early-rd-1",
        {"summary": "From May 5"},
        recurrence_id="20250505T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    assert [o["dtstart"] for o in s_split.expand_timeline()] == [
        "2025-05-01T09:00:00",
        "2025-05-05T09:00:00",
        "2025-05-06T09:00:00",
    ]

    s_del = CheckedStore(init, policy=policy)
    s_del.delete("early-rd-1", "20250505T090000", "THIS_AND_FUTURE")
    assert [o["dtstart"] for o in s_del.expand_timeline()] == ["2025-05-01T09:00:00"]

    s_first = CheckedStore(init, policy=policy)
    s_first.edit(
        "early-rd-1",
        {"dtstart": "2025-05-01T10:00:00"},
        recurrence_id="20250501T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    assert [o["dtstart"] for o in s_first.expand_timeline()] == [
        "2025-05-01T10:00:00",
        "2025-05-05T10:00:00",
        "2025-05-06T10:00:00",
    ]


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_truncate_rdate_only_series_with_surviving_prior_override(
    policy: PolicyConfig,
) -> None:
    """Truncating an RDATE-only series when Day 1 has an override keeps main recurring (I-K-003)."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "uid": "rd-ov-1",
            "summary": "RDATE series",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rdate": ["2025-05-03T09:00:00"],
        }
    )
    store.edit(
        "rd-ov-1",
        {"summary": "Moved Day 1", "dtstart": "2025-05-01T11:00:00"},
        recurrence_id="20250501T090000",
    )
    s_del = CheckedStore(store.components, policy=policy)
    s_del.delete("rd-ov-1", "20250503T090000", "THIS_AND_FUTURE")
    assert [(o["recurrence_id"], o["dtstart"]) for o in s_del.expand_timeline()] == [
        ("20250501T090000", "2025-05-01T11:00:00")
    ]

    store.edit(
        "rd-ov-1",
        {"summary": "Split Day 3"},
        recurrence_id="20250503T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    assert len(store.expand_timeline()) == 2


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_duration_property_across_edit_split_and_date_coercion(
    policy: PolicyConfig,
) -> None:
    """Components using DURATION (without DTEND/DUE) work across all edit/split/shift paths."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "uid": "dur-1",
            "summary": "Dur Event",
            "dtstart": "2025-05-01T09:00:00",
            "duration": "PT1H",
            "rrule": "FREQ=DAILY;COUNT=4",
        }
    )
    assert store.expand_timeline()[0]["dtend"] == "2025-05-01T10:00:00"
    store.edit(
        "dur-1",
        {"dtstart": "2025-05-02T11:00:00"},
        recurrence_id="20250502T090000",
    )
    store.edit(
        "dur-1",
        {"dtend": "2025-05-02T12:30:00"},
        recurrence_id="20250502T090000",
    )
    store.edit(
        "dur-1",
        {"duration": "PT45M"},
        recurrence_id="20250502T090000",
    )
    store.edit("dur-1", {"dtstart": "2025-05-01T10:00:00"})
    store.edit(
        "dur-1",
        {"summary": "Future Dur"},
        recurrence_id="20250503T100000",
        recurrence_range="THIS_AND_FUTURE",
        new_uid="dur-2",
    )
    store.edit("dur-2", {"dtstart": "2025-05-03"})
    seg2 = next(c for c in store.components if c.get("uid") == "dur-2")
    assert seg2["duration"] == "P1D"


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_first_instance_this_and_future_without_dtstart_applies_split_policy(
    policy: PolicyConfig,
) -> None:
    """First-instance THIS_AND_FUTURE metadata edit honors split_future_override_mode (R-L3-002/006)."""
    comp = {
        "uid": "fi-1",
        "summary": "Base",
        "dtstart": "2025-05-01T09:00:00",
        "dtend": "2025-05-01T10:00:00",
        "rrule": "FREQ=DAILY;COUNT=4",
    }
    store = CheckedStore([comp], policy=policy)
    store.edit("fi-1", {"summary": "Custom Day 3"}, recurrence_id="20250503T090000")
    store.edit("fi-1", {"summary": "Renamed"}, "20250501T090000", "THIS_AND_FUTURE")
    overrides = [c for c in store.components if c.get("recurrence_id")]
    if policy.split_future_override_mode == SplitFutureOverrideMode.DISCARD:
        assert overrides == []
        assert [o["summary"] for o in store.expand_timeline()] == ["Renamed"] * 4
    else:
        assert len(overrides) == 1
