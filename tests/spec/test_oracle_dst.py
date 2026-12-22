"""DST fall-back fold, spring-forward gap, and timezone tests for ReferenceStore."""

from __future__ import annotations

import datetime

import pytest

from .invariant_harness import CheckedStore
from .oracle_policy import (
    TEST_POLICIES,
    PolicyConfig,
    SeriesRescheduleExceptionMode,
    SingleEditExdateMode,
    SplitFutureOverrideMode,
    StoreError,
)
from .oracle_temporal import parse_temporal
from .test_oracle_scenarios import EDIT_EXDATE_POLICIES, assert_rfc_invariants

NY = "America/New_York"
SHIFT_POLICIES = [
    p
    for p in TEST_POLICIES
    if p.series_reschedule_exception_mode
    == SeriesRescheduleExceptionMode.SHIFT_WITH_SERIES
]


def test_dst_fold_and_gap_arithmetic_and_shift_with_series() -> None:
    """Verify fold=1 parsing/duration, nonexistent spring-forward gap handling, and DST wall-clock shift."""
    pt_edt = parse_temporal("2025-11-02T01:30:00-04:00[America/New_York]")
    pt_est = parse_temporal("2025-11-02T01:30:00-05:00[America/New_York]")
    assert isinstance(pt_edt.value, datetime.datetime)
    assert isinstance(pt_est.value, datetime.datetime)
    assert pt_edt.value.utcoffset() != pt_est.value.utcoffset()
    assert (pt_est.dt_utc_or_naive - pt_edt.dt_utc_or_naive).total_seconds() == 3600

    store_fb = CheckedStore()
    store_fb.add(
        {
            "uid": "fb-1",
            "summary": "Overnight Maintenance",
            "dtstart": "2025-11-02T01:30:00-04:00[America/New_York]",
            "dtend": "2025-11-02T01:30:00-05:00[America/New_York]",
            "rrule": "FREQ=DAILY;COUNT=2",
        }
    )
    tl_fb = assert_rfc_invariants(store_fb, "fall_back_physical_duration")
    assert tl_fb[0]["dtend"] == "2025-11-02T01:30:00-05:00[America/New_York]"
    assert tl_fb[1]["dtstart"] == "2025-11-03T01:30:00-05:00[America/New_York]"
    assert tl_fb[1]["dtend"] == "2025-11-03T02:30:00-05:00[America/New_York]"

    with pytest.raises(StoreError, match="offset or nonexistent local time"):
        parse_temporal("2025-03-09T02:30:00-05:00[America/New_York]")

    store_gap = CheckedStore()
    store_gap.add(
        {
            "uid": "gap-1",
            "summary": "2:30 AM Job",
            "dtstart": "2025-03-08T02:30:00-05:00[America/New_York]",
            "dtend": "2025-03-08T03:00:00-05:00[America/New_York]",
            "rrule": "FREQ=DAILY;COUNT=2",
        }
    )
    tl_gap = assert_rfc_invariants(store_gap, "spring_forward_gap_folding")
    assert tl_gap[1]["dtstart"] == "2025-03-09T03:30:00-04:00[America/New_York]"
    assert tl_gap[1]["dtend"] == "2025-03-09T04:00:00-04:00[America/New_York]"

    store_shift = CheckedStore(
        [
            {
                "uid": "dst-shift",
                "summary": "Morning Sync",
                "dtstart": "2025-03-08T09:00:00-05:00[America/New_York]",
                "dtend": "2025-03-08T10:00:00-05:00[America/New_York]",
                "rrule": "FREQ=DAILY;COUNT=3",
                "exdate": ["2025-03-08T09:00:00-05:00[America/New_York]"],
            },
            {
                "uid": "dst-shift",
                "recurrence_id": "TZID=America/New_York:20250309T090000",
                "summary": "Custom",
                "dtstart": "2025-03-09T11:00:00-04:00[America/New_York]",
                "dtend": "2025-03-09T12:00:00-04:00[America/New_York]",
            },
        ],
        policy=PolicyConfig(
            series_reschedule_exception_mode=SeriesRescheduleExceptionMode.SHIFT_WITH_SERIES
        ),
    )
    store_shift.edit(
        "dst-shift",
        {"dtstart": "2025-03-09T09:00:00-04:00[America/New_York]"},
    )
    tl_s = assert_rfc_invariants(store_shift, "dst_wall_clock_shift")
    master_s = next(
        c
        for c in store_shift.components
        if c.get("type") != "VTIMEZONE" and c["recurrence_id"] is None
    )
    ov_s = next(
        c
        for c in store_shift.components
        if c.get("type") != "VTIMEZONE" and c["recurrence_id"] is not None
    )
    assert master_s["exdate"] == ["2025-03-09T09:00:00-04:00[America/New_York]"]
    assert ov_s["recurrence_id"] == "TZID=America/New_York:20250310T090000"
    assert ov_s["dtstart"] == "2025-03-10T11:00:00-04:00[America/New_York]"
    assert len(tl_s) == 2


def test_utc_exdate_on_tzid_series_and_migrate_with_legacy_dual_exdate() -> None:
    """Verify UTC EXDATE on TZID series survives filtering (M4) and MIGRATE + LEGACY_DUAL_EXDATE re-keys the override with its EXDATE (C5)."""
    store_utc_ex = CheckedStore(
        [
            {
                "uid": "utc-ex-1",
                "summary": "TZ Series",
                "dtstart": "2025-03-10T09:00:00-04:00[America/New_York]",
                "dtend": "2025-03-10T10:00:00-04:00[America/New_York]",
                "rrule": "FREQ=DAILY;COUNT=3",
                "exdate": ["2025-03-11T13:00:00Z"],
            }
        ]
    )
    store_utc_ex.edit("utc-ex-1", {"summary": "Renamed TZ Series"})
    tl_u = assert_rfc_invariants(store_utc_ex, "utc_exdate_on_tzid")
    utc_ev = next(c for c in store_utc_ex.components if c.get("uid") == "utc-ex-1")
    assert utc_ev["exdate"] == ["2025-03-11T13:00:00Z"]
    assert len(tl_u) == 2

    pol = PolicyConfig(
        single_edit_exdate_mode=SingleEditExdateMode.LEGACY_DUAL_EXDATE,
        split_future_override_mode=SplitFutureOverrideMode.MIGRATE_TO_FUTURE_SERIES,
    )
    st_mig = CheckedStore(policy=pol)
    st_mig.add(
        {
            "uid": "mig-dual-1",
            "summary": "Daily",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=5",
        }
    )
    st_mig.edit(
        "mig-dual-1",
        {"summary": "Day 4 Special", "dtstart": "2025-05-04T15:00:00"},
        recurrence_id="20250504T090000",
        recurrence_range="NONE",
    )
    st_mig.edit(
        "mig-dual-1",
        {"summary": "Daily v2"},
        recurrence_id="20250502T090000",
        recurrence_range="THIS_AND_FUTURE",
    )
    tl_m = assert_rfc_invariants(st_mig, "migrate_legacy_dual_new_uid")
    assert len(tl_m) == 5
    future_master = next(
        c for c in st_mig.components if c["uid"] != "mig-dual-1" and c["rrule"]
    )
    migrated_ov = next(c for c in st_mig.components if c["recurrence_id"] is not None)
    assert migrated_ov["uid"] == future_master["uid"]
    assert future_master["exdate"] == ["2025-05-04T09:00:00"]
    assert migrated_ov["recurrence_id"] == "20250504T090000"

    st_mig.delete("mig-dual-1")
    assert {c["uid"] for c in st_mig.components} == {future_master["uid"]}


@pytest.mark.parametrize(
    "policy", EDIT_EXDATE_POLICIES, ids=[p.id for p in EDIT_EXDATE_POLICIES]
)
def test_dst_spring_forward_multi_split(policy: PolicyConfig) -> None:
    """Red-Team (c): DST Spring-Forward (America/New_York 2025-03-08..2025-03-12) Multi-Split (R-L3-003 + R-L3-008)."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "type": "VEVENT",
            "uid": "dst-multi-1",
            "summary": "Pre-DST Series",
            "dtstart": "2025-03-08T09:00:00-05:00[America/New_York]",
            "dtend": "2025-03-08T10:00:00-05:00[America/New_York]",
            "rrule": "FREQ=DAILY;COUNT=5",
            "exdate": [],
        }
    )
    assert len(assert_rfc_invariants(store, "redteam_c_step0_initial")) == 5

    store.edit(
        uid="dst-multi-1",
        recurrence_id="20250309T090000",
        recurrence_range="THIS_AND_FUTURE",
        patch={
            "summary": "Split 1 (DST Day)",
            "dtstart": "2025-03-09T10:00:00-04:00[America/New_York]",
        },
    )
    assert len(assert_rfc_invariants(store, "redteam_c_step1_first_split")) == 5

    seg1 = next(
        c
        for c in store.components
        if c.get("type") == "VEVENT" and c.get("dtstart", "").startswith("2025-03-08")
    )
    assert seg1["rrule"] == "FREQ=DAILY;UNTIL=20250309T125959Z"

    seg2 = next(
        c
        for c in store.components
        if c.get("type") == "VEVENT" and c.get("dtstart", "").startswith("2025-03-09")
    )
    assert seg2["rrule"] == "FREQ=DAILY;COUNT=4"
    seg2_uid = seg2["uid"]

    store.edit(
        uid=seg2_uid,
        recurrence_id="20250311T100000",
        recurrence_range="THIS_AND_FUTURE",
        patch={
            "summary": "Split 2 (Post-DST)",
            "dtstart": "2025-03-11T14:00:00-04:00[America/New_York]",
        },
    )
    tl2 = assert_rfc_invariants(store, "redteam_c_step2_second_split")
    assert len(tl2) == 5
    assert seg2["rrule"] == "FREQ=DAILY;UNTIL=20250311T135959Z"
    seg3 = next(
        c
        for c in store.components
        if c.get("type") == "VEVENT" and c.get("dtstart", "").startswith("2025-03-11")
    )
    assert seg3["rrule"] == "FREQ=DAILY;COUNT=2"
    assert seg1["related_to"] == [{"uid": seg2["uid"], "reltype": "NEXT"}]
    assert seg2["related_to"] == [
        {"uid": "dst-multi-1", "reltype": "FIRST"},
        {"uid": seg3["uid"], "reltype": "NEXT"},
    ]
    assert seg3["related_to"] == [{"uid": "dst-multi-1", "reltype": "FIRST"}]
    assert [(item["dtstart"], item["summary"]) for item in tl2] == [
        ("2025-03-08T09:00:00-05:00[America/New_York]", "Pre-DST Series"),
        ("2025-03-09T10:00:00-04:00[America/New_York]", "Split 1 (DST Day)"),
        ("2025-03-10T10:00:00-04:00[America/New_York]", "Split 1 (DST Day)"),
        ("2025-03-11T14:00:00-04:00[America/New_York]", "Split 2 (Post-DST)"),
        ("2025-03-12T14:00:00-04:00[America/New_York]", "Split 2 (Post-DST)"),
    ]


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_taf_dst_shift_until_exdate_rdate(policy: PolicyConfig) -> None:
    """Red-Team (e): DST THIS_AND_FUTURE shift realigns UNTIL, EXDATE, RDATE and strips dual-override EXDATE across all policies (R-L3-010)."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "uid": "dst-taf-1",
            "summary": "Sync",
            "dtstart": "2025-03-08T09:00:00-05:00[America/New_York]",
            "dtend": "2025-03-08T09:30:00-05:00[America/New_York]",
            "rrule": "FREQ=DAILY;UNTIL=20250312T130000Z",
            "rdate": ["2025-03-15T09:00:00-04:00[America/New_York]"],
        }
    )
    store.delete("dst-taf-1", "20250311T090000", "NONE")
    store.edit(
        "dst-taf-1",
        {
            "summary": "Custom Mon",
            "dtstart": "2025-03-10T14:00:00-04:00[America/New_York]",
        },
        recurrence_id="20250310T090000",
    )
    store.edit(
        "dst-taf-1",
        {
            "summary": "Late Sync",
            "dtstart": "2025-03-09T11:00:00-04:00[America/New_York]",
        },
        recurrence_id="20250309T090000",
        recurrence_range="THIS_AND_FUTURE",
        new_uid="dst-taf-2",
    )
    tl = assert_rfc_invariants(store, "redteam_e_dst_taf_shift")
    assert [o["dtstart"] for o in tl] == [
        "2025-03-08T09:00:00-05:00[America/New_York]",
        "2025-03-09T11:00:00-04:00[America/New_York]",
        "2025-03-10T11:00:00-04:00[America/New_York]",
        "2025-03-12T11:00:00-04:00[America/New_York]",
        "2025-03-15T11:00:00-04:00[America/New_York]",
    ]


@pytest.mark.parametrize("policy", TEST_POLICIES, ids=[p.id for p in TEST_POLICIES])
def test_dst_fall_back_fold_and_spring_forward_gap(policy: PolicyConfig) -> None:
    """Fall-back folds stay distinct and spring-forward gap splits/shifts preserve invariants."""
    s_fold = CheckedStore(policy=policy)
    s_fold.add(
        {
            "uid": "ny-hourly",
            "summary": "Night shift",
            "dtstart": f"2025-11-02T00:30:00-04:00[{NY}]",
            "duration": "PT30M",
            "rrule": "FREQ=HOURLY;COUNT=4",
        }
    )
    tl = s_fold.expand_timeline()
    assert len(tl) == 4
    assert [o["recurrence_id"] for o in tl] == [
        "20251102T003000",
        "20251102T013000",
        "20251102T063000Z",
        "20251102T023000",
    ]
    s_fold.edit(
        "ny-hourly", {"summary": "Fold-1 Only"}, recurrence_id="20251102T063000Z"
    )
    assert [o["summary"] for o in s_fold.expand_timeline()] == [
        "Night shift",
        "Night shift",
        "Fold-1 Only",
        "Night shift",
    ]

    s_gap = CheckedStore(policy=policy)
    s_gap.add(
        {
            "uid": "ny-gap",
            "summary": "Gap daily",
            "dtstart": f"2025-03-08T02:30:00-05:00[{NY}]",
            "duration": "PT30M",
            "rrule": "FREQ=DAILY;COUNT=3",
        }
    )
    s_gap.edit(
        "ny-gap",
        {"summary": "After gap"},
        recurrence_id="20250309T033000",
        recurrence_range="THIS_AND_FUTURE",
    )
    assert [o["dtstart"] for o in s_gap.expand_timeline()] == [
        f"2025-03-08T02:30:00-05:00[{NY}]",
        f"2025-03-09T03:30:00-04:00[{NY}]",
        f"2025-03-10T02:30:00-04:00[{NY}]",
    ]


@pytest.mark.parametrize("policy", SHIFT_POLICIES, ids=[p.id for p in SHIFT_POLICIES])
def test_shift_with_series_dst_gap_override_collision_dedup(
    policy: PolicyConfig,
) -> None:
    """SHIFT_WITH_SERIES deduplicates 02:30 (gap-folded) vs 03:30 overrides deterministically."""
    store = CheckedStore(policy=policy)
    store.add(
        {
            "uid": "gap-coll",
            "summary": "Hourly",
            "dtstart": f"2025-03-08T01:30:00-05:00[{NY}]",
            "duration": "PT30M",
            "rrule": "FREQ=HOURLY;COUNT=4",
        }
    )
    store.edit("gap-coll", {"summary": "Ov-0230"}, recurrence_id="20250308T023000")
    store.edit("gap-coll", {"summary": "Ov-0330"}, recurrence_id="20250308T033000")
    store.edit("gap-coll", {"dtstart": f"2025-03-09T01:30:00-05:00[{NY}]"})
    ovs = [
        c
        for c in store.components
        if c.get("uid") == "gap-coll" and c.get("recurrence_id") is not None
    ]
    assert len(ovs) == 1
    assert ovs[0]["summary"] == "Ov-0330"
