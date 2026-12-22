"""Validation, positive bounds, error atomicity, and monotonicity tests for ReferenceStore."""

from __future__ import annotations

from typing import Any

import pytest

from .invariant_harness import CheckedStore
from .oracle_policy import (
    PolicyConfig,
    SeriesRescheduleExceptionMode,
    SplitFutureOverrideMode,
    StoreError,
)
from .test_oracle_scenarios import assert_rfc_invariants

NY = "America/New_York"


def test_invalid_operations_raise_store_error_without_mutation() -> None:
    """Verify invalid operations (R-L2-007, R-L5-005, R-L5-006, R-L1-006) raise StoreError cleanly."""
    store = CheckedStore(
        [
            {
                "type": "VEVENT",
                "uid": "rrule-err-1",
                "summary": "Weekly Sync",
                "dtstart": "2025-05-05T09:00:00",
                "dtend": "2025-05-05T09:30:00",
                "rrule": "FREQ=WEEKLY;COUNT=3",
            }
        ]
    )
    with pytest.raises(
        StoreError, match="Cannot modify RRULE on a single-instance override"
    ):
        store.edit(
            uid="rrule-err-1",
            recurrence_id="20250512T090000",
            recurrence_range="NONE",
            patch={"rrule": "FREQ=DAILY;COUNT=2"},
        )
    assert len(store.components) == 1

    empty_store = CheckedStore()
    with pytest.raises(StoreError, match="Fixed-offset datetime"):
        empty_store.add(
            {
                "type": "VTODO",
                "uid": "bad-tz-todo",
                "summary": "Bad TZ task",
                "due": "2025-05-01T10:00:00+02:00",
            }
        )
    assert empty_store.components == []

    with pytest.raises(StoreError, match="Fixed-offset datetime"):
        store.edit(
            uid="rrule-err-1",
            patch={"dtstart": "2025-05-05T09:00:00-05:00"},
        )

    with pytest.raises(StoreError, match="Value type mismatch"):
        store.delete(
            uid="rrule-err-1",
            recurrence_id="20250505",
            recurrence_range="NONE",
        )


def test_strict_membership_and_validation_errors() -> None:
    """Verify missing UID, non-recurring rid, bogus/excluded rid, bad range, and duplicate identity raise StoreError."""
    store = CheckedStore(
        [
            {
                "uid": "single-1",
                "summary": "One-off",
                "dtstart": "2025-05-01T09:00:00",
                "dtend": "2025-05-01T10:00:00",
            },
            {
                "uid": "rec-1",
                "summary": "Series",
                "dtstart": "2025-05-01T09:00:00",
                "dtend": "2025-05-01T10:00:00",
                "rrule": "FREQ=DAILY;COUNT=3",
                "exdate": ["2025-05-02T09:00:00"],
            },
        ]
    )
    with pytest.raises(StoreError, match="No component found"):
        store.edit("missing-uid", {"summary": "X"})
    with pytest.raises(StoreError, match="No component found"):
        store.delete("missing-uid")

    for rng in ("NONE", "THIS_AND_FUTURE"):
        with pytest.raises(StoreError):
            store.edit(
                "single-1",
                {"summary": "X"},
                recurrence_id="20250501T090000",
                recurrence_range=rng,
            )
        with pytest.raises(StoreError):
            store.delete(
                "single-1", recurrence_id="20250501T090000", recurrence_range=rng
            )

    with pytest.raises(StoreError, match="No active occurrence"):
        store.edit(
            "rec-1",
            {"summary": "Bogus"},
            recurrence_id="20990101T090000",
            recurrence_range="NONE",
        )
    with pytest.raises(StoreError, match="No active occurrence"):
        store.edit(
            "rec-1",
            {"summary": "Excluded slot"},
            recurrence_id="20250502T090000",
            recurrence_range="NONE",
        )
    with pytest.raises(StoreError, match="No active occurrence"):
        store.delete("rec-1", recurrence_id="20250502T090000", recurrence_range="NONE")
    with pytest.raises(StoreError, match="Unsupported recurrence_range"):
        store.delete(
            "rec-1", recurrence_id="20250501T090000", recurrence_range="THISANDPRIOR"
        )
    with pytest.raises(StoreError, match="Duplicate component identity"):
        store.add(
            {
                "uid": "single-1",
                "summary": "Dup",
                "dtstart": "2025-05-05T09:00:00",
                "dtend": "2025-05-05T10:00:00",
            }
        )
    with pytest.raises(StoreError, match="DTEND must be strictly after DTSTART"):
        store.add(
            {
                "uid": "bad-bounds",
                "summary": "Bad",
                "dtstart": "2025-05-05T10:00:00",
                "dtend": "2025-05-05T09:00:00",
            }
        )


def test_canonical_completeness_extra_props_and_propagate_metadata() -> None:
    """Verify canonical complete fields, arbitrary extra property preservation, and PROPAGATE_PATCH revision bump."""
    store = CheckedStore()
    added = store.add(
        {
            "uid": "extra-1",
            "summary": "Board Review",
            "dtstart": "2025-05-01T09:00:00",
            "dtend": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=3",
            "categories": ["EXEC", "Q2"],
            "x_room_code": "RM-404",
        },
        now="2025-05-01T08:00:00Z",
    )
    assert added["type"] == "VEVENT"
    assert added["sequence"] == 0
    assert added["created"] == "2025-05-01T08:00:00Z"
    assert added["categories"] == ["EXEC", "Q2"]
    assert added["x_room_code"] == "RM-404"

    store.edit(
        "extra-1",
        {"summary": "Day 2 Special", "x_note": "Bring deck"},
        recurrence_id="20250502T090000",
        recurrence_range="NONE",
        now="2025-05-01T09:00:00Z",
    )
    ov = next(c for c in store.components if c["recurrence_id"] == "20250502T090000")
    assert ov["sequence"] == 1
    assert ov["created"] == "2025-05-01T08:00:00Z"
    assert ov["last_modified"] == "2025-05-01T09:00:00Z"
    assert ov["categories"] == ["EXEC", "Q2"]
    assert ov["x_note"] == "Bring deck"

    store.edit(
        "extra-1",
        {"summary": "Renamed Board Review", "x_room_code": "RM-500"},
        recurrence_id=None,
        now="2025-05-01T10:00:00Z",
    )
    assert ov["summary"] == "Renamed Board Review"
    assert ov["x_room_code"] == "RM-500"
    assert ov["sequence"] == 2
    assert ov["dtstamp"] == "2025-05-01T10:00:00Z"
    assert ov["last_modified"] == "2025-05-01T10:00:00Z"

    tl = assert_rfc_invariants(store, "extra_props_timeline")
    assert all(occ["x_room_code"] == "RM-500" for occ in tl)
    assert tl[1]["x_note"] == "Bring deck"


def test_strict_positive_bounds_and_vtodo_date_clamping() -> None:
    """Zero-duration DTEND==DTSTART, DUE==DTSTART, and PT0S are rejected; VTODO DATE clamps >=1d."""
    store = CheckedStore()
    for bad in (
        {"uid": "z1", "dtstart": "2025-05-01T09:00:00", "dtend": "2025-05-01T09:00:00"},
        {
            "type": "VTODO",
            "uid": "z2",
            "dtstart": "2025-05-01T09:00:00",
            "due": "2025-05-01T09:00:00",
        },
        {"uid": "z3", "dtstart": "2025-05-01T09:00:00", "duration": "PT0S"},
    ):
        with pytest.raises(StoreError):
            store.add(bad)

    store.add(
        {
            "type": "VTODO",
            "uid": "todo-subday",
            "summary": "Task",
            "dtstart": "2025-05-01T09:00:00",
            "due": "2025-05-01T10:00:00",
            "rrule": "FREQ=DAILY;COUNT=2",
        }
    )
    store.edit("todo-subday", {"dtstart": "2025-05-01"})
    tl = store.expand_timeline()
    assert tl[0]["dtstart"] == "2025-05-01"
    assert tl[0]["due"] == "2025-05-02"


def test_validation_and_error_atomicity() -> None:
    """Invalid add/edit/re-edit payloads raise StoreError with full error atomicity (I-T-008)."""
    store = CheckedStore()
    store.add(
        {
            "uid": "val-1",
            "summary": "Base",
            "dtstart": "2025-05-01T09:00:00Z",
            "dtend": "2025-05-01T10:00:00Z",
            "rrule": "FREQ=DAILY;UNTIL=20250505T090000Z",
        }
    )
    store.edit("val-1", {"summary": "Ov2"}, recurrence_id="20250502T090000Z")
    bad_edits: list[tuple[dict[str, Any], dict[str, Any]]] = [
        ({"dtstart": None}, {"recurrence_id": "20250502T090000Z"}),
        ({"dtstart": "2025-05-02"}, {"recurrence_id": "20250502T090000Z"}),
        (
            {"dtstart": None},
            {
                "recurrence_id": "20250504T090000Z",
                "recurrence_range": "THIS_AND_FUTURE",
            },
        ),
        (
            {"rrule": None},
            {
                "recurrence_id": "20250504T090000Z",
                "recurrence_range": "THIS_AND_FUTURE",
            },
        ),
        ({"dtend": "2025-05-01T11:00:00Z", "duration": "PT2H"}, {}),
        ({"dtstart": "2025-02-30T09:00:00Z"}, {}),
        ({"summary": "Bad now"}, {"now": "2025-05-15T00:00:00"}),
    ]
    for patch, kwargs in bad_edits:
        with pytest.raises(StoreError):
            store.edit("val-1", patch, **kwargs)

    for bad_item in (
        {
            "uid": "b1",
            "dtstart": "2025-05-01",
            "duration": "P1D",
            "rrule": "FREQ=DAILY;BYHOUR=9",
        },
        {
            "uid": "b2",
            "dtstart": "2025-05-01",
            "duration": "P1D",
            "rrule": "FREQ=DAILY;COUNT=0",
        },
        {
            "uid": "val-1",
            "recurrence_id": "20250520T090000Z",
            "dtstart": "2025-05-20T10:00:00Z",
            "dtend": "2025-05-20T11:00:00Z",
        },
    ):
        with pytest.raises(StoreError):
            store.add(bad_item)


def test_monotonicity_shift_meta_and_migration() -> None:
    """Clock-skew monotonicity, persisting key-collision meta, UTC->TZID, and EXDATE migration."""
    shift_pol = PolicyConfig(
        series_reschedule_exception_mode=SeriesRescheduleExceptionMode.SHIFT_WITH_SERIES,
        split_future_override_mode=SplitFutureOverrideMode.MIGRATE_TO_FUTURE_SERIES,
    )
    store = CheckedStore(policy=shift_pol)
    store.add(
        {
            "uid": "val-1",
            "summary": "Base",
            "dtstart": "2025-05-01T09:00:00Z",
            "dtend": "2025-05-01T10:00:00Z",
            "rrule": "FREQ=DAILY;UNTIL=20250505T090000Z",
        },
        now="2025-05-10T00:00:00Z",
    )
    store.edit(
        "val-1",
        {"summary": "Ov2"},
        recurrence_id="20250502T090000Z",
        now="2025-05-11T00:00:00Z",
    )
    store.edit(
        "val-1",
        {"summary": "Ov3"},
        recurrence_id="20250503T090000Z",
        now="2025-05-12T00:00:00Z",
    )
    store.edit("val-1", {"dtstart": "2025-05-02T09:00:00Z"}, now="2025-05-01T00:00:00Z")
    store.edit(
        "val-1",
        {
            "dtstart": f"2025-05-02T09:00:00-04:00[{NY}]",
            "dtend": f"2025-05-02T10:00:00-04:00[{NY}]",
        },
        now="2025-05-15T00:00:00Z",
    )
    assert len(store.expand_timeline()) == 5

    s_mig = CheckedStore(policy=shift_pol)
    s_mig.add(
        {
            "uid": "mig-ex",
            "summary": "Base",
            "dtstart": "2025-05-01T09:00:00",
            "duration": "PT1H",
            "rrule": "FREQ=DAILY;COUNT=5",
        }
    )
    s_mig.delete("mig-ex", "20250503T090000", "NONE")
    s_mig.edit("mig-ex", {"summary": "Ov4"}, recurrence_id="20250504T090000")
    s_mig.edit(
        "mig-ex",
        {"dtstart": "2025-05-03T09:00:00"},
        recurrence_id="20250502T090000",
        recurrence_range="THIS_AND_FUTURE",
        new_uid="mig-ex-2",
    )
    assert all(
        not (c.get("uid") == "mig-ex-2" and c.get("recurrence_id") == "20250504T090000")
        for c in s_mig.components
    )
