"""Stateful Hypothesis differential tests for `EventStore` and `TodoStore`.

Drives `ReferenceStore(policy=ICAL_POLICY)` and `CheckedStore(IcalStoreBackend)`
in lockstep through random add, edit, split (`THIS_AND_FUTURE`), and delete
sequences across floating, UTC, DST spring-forward/fall-back, all-day,
duration-based, and parent/child `VEVENT` and `VTODO` seeds.

At every step, verifies:
- All `I-C`, `I-K`, and `I-T` invariants hold (including atomicity on failure).
- Oracle and `ical` agree on operation acceptance vs. rejection.
- Expanded `ical` timeline and `.ics` round-trip timeline match the oracle, and
  the round-tripped calendar satisfies all state invariants.
"""

from __future__ import annotations

import datetime
import os
from typing import Any

from hypothesis import HealthCheck, settings, strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
import pytest

from ..checks.harness import ALL_INVARIANTS, CheckedStore, StoreBackend
from ..checks.registry import check_state
from ..ical_bridge import (
    ICAL_ERROR_TYPES,
    ICAL_POLICY,
    IcalStoreBackend,
    expand_ical_timeline,
    make_checked_ical_store,
    roundtrip_ical_calendar,
    serialize_ical_calendar,
)
from ..oracle.policy import StoreError
from ..oracle.store import ReferenceStore
from ..oracle.temporal import format_temporal_like, parse_temporal, shift_wall_clock

_NY = "America/New_York"

_SEEDS: tuple[list[dict[str, Any]], ...] = (
    # Floating RRULE + RDATE + EXDATE (VEVENT & VTODO)
    [
        {
            "type": "VEVENT",
            "uid": "e1",
            "dtstart": "2026-04-01T10:00:00",
            "dtend": "2026-04-01T11:00:00",
            "summary": "Base",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-04-06T10:00:00"],
            "exdate": ["2026-04-02T10:00:00"],
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "t1",
            "dtstart": "2026-04-01T09:00:00Z",
            "due": "2026-04-01T10:00:00Z",
            "summary": "Task",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    # NY DST spring-forward (dtend + duration)
    [
        {
            "type": "VEVENT",
            "uid": "dst1",
            "dtstart": f"2026-03-07T01:30:00-05:00[{_NY}]",
            "dtend": f"2026-03-07T02:30:00-05:00[{_NY}]",
            "summary": "DST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "t-dur",
            "dtstart": f"2026-03-07T01:30:00-05:00[{_NY}]",
            "duration": "PT1H",
            "summary": "TodoDurDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    # NY DST fall-back (daily + hourly)
    [
        {
            "type": "VEVENT",
            "uid": "dst-fb",
            "dtstart": f"2026-10-31T01:30:00-04:00[{_NY}]",
            "dtend": f"2026-10-31T02:30:00-04:00[{_NY}]",
            "summary": "FallBack",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": [f"2026-11-01T01:30:00-05:00[{_NY}]"],
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "t-dst-hr",
            "dtstart": f"2026-11-01T00:30:00-04:00[{_NY}]",
            "due": f"2026-11-01T01:00:00-04:00[{_NY}]",
            "summary": "TodoHourlyFB",
            "rrule": "FREQ=HOURLY;COUNT=4",
            "sequence": 0,
        },
    ],
    # All-day DATE (VEVENT & VTODO) + dateless/no-due VTODO
    [
        {
            "type": "VEVENT",
            "uid": "ad1",
            "dtstart": "2026-04-01",
            "dtend": "2026-04-02",
            "summary": "AllDay",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "t-ad",
            "dtstart": "2026-04-01",
            "due": "2026-04-02",
            "summary": "TodoAllDay",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "t-nodue",
            "dtstart": "2026-04-01T09:00:00Z",
            "summary": "TodoNoDue",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    # Parent/child RELATED-TO (VEVENT & VTODO)
    [
        {
            "type": "VEVENT",
            "uid": "p1",
            "dtstart": "2026-04-01T10:00:00Z",
            "dtend": "2026-04-01T11:00:00Z",
            "summary": "Parent",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VEVENT",
            "uid": "c1",
            "dtstart": "2026-04-01T12:00:00Z",
            "dtend": "2026-04-01T13:00:00Z",
            "summary": "Child",
            "related_to": [{"uid": "p1", "reltype": "PARENT"}],
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "tp1",
            "dtstart": "2026-04-01T10:00:00Z",
            "due": "2026-04-01T11:00:00Z",
            "summary": "TodoParent",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
        {
            "type": "VTODO",
            "uid": "tc1",
            "dtstart": "2026-04-01T12:00:00Z",
            "due": "2026-04-01T13:00:00Z",
            "summary": "TodoChild",
            "related_to": [{"uid": "tp1", "reltype": "PARENT"}],
            "sequence": 0,
        },
    ],
)

_ADD_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "type": "VEVENT",
        "summary": "Added UTC",
        "dtstart": "2026-05-10T10:00:00Z",
        "duration": "PT1H",
        "rrule": "FREQ=DAILY;COUNT=3",
    },
    {
        "type": "VEVENT",
        "summary": "Added RDATE-only",
        "dtstart": "2026-05-10T09:00:00",
        "dtend": "2026-05-10T09:30:00",
        "rdate": ["2026-05-12T09:00:00", "2026-05-14T09:00:00"],
    },
    {
        "type": "VTODO",
        "summary": "Dated todo",
        "dtstart": "2026-05-12T09:00:00Z",
        "due": "2026-05-12T17:00:00Z",
        "status": "NEEDS-ACTION",
    },
    {
        "type": "VTODO",
        "summary": "No-due todo",
        "dtstart": "2026-05-12T12:00:00Z",
        "status": "COMPLETED",
    },
)


def _shift_temporal(raw: str, hours: int) -> str:
    pt = parse_temporal(raw, "dtstart")
    delta = (
        datetime.timedelta(days=hours)
        if pt.is_date
        else datetime.timedelta(hours=hours)
    )
    return format_temporal_like(shift_wall_clock(pt.value, delta), pt)


def _temporal_instant_key(raw: str | None) -> str:
    if not raw:
        return ""
    pt = parse_temporal(raw, "temporal")
    if isinstance(pt.value, datetime.datetime) and pt.value.tzinfo is not None:
        return pt.value.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return raw


def _timeline_key(
    entries: list[dict[str, Any]], uid_reverse_map: dict[str, str]
) -> list[tuple[str, str, str, str, str, str, str]]:
    return sorted(
        (
            uid_reverse_map.get(occ["uid"], occ["uid"]),
            _temporal_instant_key(occ["dtstart"]),
            _temporal_instant_key(occ.get("dtend")),
            _temporal_instant_key(occ.get("due")),
            occ.get("summary") or "",
            occ.get("status") or "",
            _temporal_instant_key(occ.get("completed")),
        )
        for occ in entries
    )


def _store_uids(store: StoreBackend | CheckedStore) -> set[str]:
    return {c["uid"] for c in store.components if c.get("uid")}


class StoreComplianceStateMachine(RuleBasedStateMachine):
    """Differential state machine comparing `ReferenceStore` and `IcalStoreBackend`."""

    def __init__(self) -> None:
        super().__init__()
        self.oracle: ReferenceStore = ReferenceStore([], policy=ICAL_POLICY)
        self.backend: CheckedStore = make_checked_ical_store([], strict=False)
        self.o_to_b: dict[str, str] = {}
        self.b_to_o: dict[str, str] = {}
        self.step: int = 0

    @initialize(seed_idx=st.integers(min_value=0, max_value=len(_SEEDS) - 1))
    def init_calendar(self, seed_idx: int) -> None:
        seed = _SEEDS[seed_idx]
        self.oracle = ReferenceStore(seed, policy=ICAL_POLICY)
        self.backend = make_checked_ical_store(seed, strict=False)
        self.o_to_b = {}
        self.b_to_o = {}
        self.step = 0

    def _next_now(self, skew: int = 0) -> str:
        self.step += 1
        minute = max(0, self.step + skew)
        return f"2026-06-01T{minute // 60:02d}:{minute % 60:02d}:00Z"

    def _run_both(
        self,
        op: str,
        *,
        uid: str | None = None,
        patch: dict[str, Any] | None = None,
        item: dict[str, Any] | None = None,
        rid: str | None = None,
        recurrence_range: str | None = None,
        now: str,
    ) -> None:
        o_uids_before = _store_uids(self.oracle)
        b_uids_before = _store_uids(self.backend)

        o_ok, o_err = self._apply(
            self.oracle,
            op,
            uid=uid,
            patch=patch,
            item=item,
            rid=rid,
            recurrence_range=recurrence_range,
            now=now,
            error_types=(StoreError,),
        )
        b_uid = self.o_to_b.get(uid, uid) if uid is not None else None
        b_ok, b_err = self._apply(
            self.backend,
            op,
            uid=b_uid,
            patch=patch,
            item=item,
            rid=rid,
            recurrence_range=recurrence_range,
            now=now,
            error_types=ICAL_ERROR_TYPES,
        )

        assert not self.backend.violations, (
            f"invariant violations on {op}: {self.backend.violations}"
        )
        assert o_ok == b_ok, (
            f"error parity mismatch on {op}: oracle=({o_ok}, {o_err}) "
            f"ical=({b_ok}, {b_err})"
        )
        if o_ok:
            o_new = _store_uids(self.oracle) - o_uids_before
            b_new = _store_uids(self.backend) - b_uids_before
            if len(o_new) == 1 and len(b_new) == 1:
                o_uid = next(iter(o_new))
                new_b_uid = next(iter(b_new))
                self.o_to_b[o_uid] = new_b_uid
                self.b_to_o[new_b_uid] = o_uid

    @staticmethod
    def _apply(
        store: StoreBackend | CheckedStore,
        op: str,
        *,
        uid: str | None,
        patch: dict[str, Any] | None,
        item: dict[str, Any] | None,
        rid: str | None,
        recurrence_range: str | None,
        now: str,
        error_types: tuple[type[Exception], ...],
    ) -> tuple[bool, str | None]:
        kwargs: dict[str, Any] = {"now": now}
        if rid is not None:
            kwargs["recurrence_id"] = rid
        if recurrence_range is not None:
            kwargs["recurrence_range"] = recurrence_range
        try:
            if op == "add":
                assert item is not None
                store.add(dict(item), now=now)
            elif op == "edit":
                assert uid is not None and patch is not None
                store.edit(uid, dict(patch), **kwargs)
            else:
                assert uid is not None
                store.delete(uid, **kwargs)
            return True, None
        except error_types as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def _pick_occ(self, idx: int) -> dict[str, Any] | None:
        timeline = self.oracle.expand_timeline()
        if not timeline:
            return None
        return timeline[idx % len(timeline)]

    def _item_count(self) -> int:
        return sum(1 for c in self.oracle.components if c.get("type") != "VTIMEZONE")

    @precondition(lambda self: self._item_count() < 6)
    @rule(
        tmpl_idx=st.integers(min_value=0, max_value=len(_ADD_TEMPLATES) - 1),
        skew=st.sampled_from((0, 0, -5)),
    )
    def add_item(self, tmpl_idx: int, skew: int) -> None:
        now = self._next_now(skew)
        item = dict(_ADD_TEMPLATES[tmpl_idx])
        item["uid"] = f"added-{self.step}"
        self._run_both("add", item=item, now=now)

    @precondition(lambda self: self._item_count() > 0)
    @rule(
        occ_idx=st.integers(min_value=0, max_value=20),
        mode=st.sampled_from(
            ("shift", "duration", "status", "rrule", "to_date", "to_float", "tz_rdate")
        ),
        shift_hours=st.sampled_from((-1, 1, 2)),
    )
    def edit_series(self, occ_idx: int, mode: str, shift_hours: int) -> None:
        occ = self._pick_occ(occ_idx)
        if occ is None:
            return
        now = self._next_now()
        is_todo = occ.get("type") == "VTODO"
        end_field = "due" if is_todo else "dtend"
        patch: dict[str, Any] = {"summary": f"Series-{self.step}"}

        if mode == "shift":
            patch["dtstart"] = _shift_temporal(occ["dtstart"], shift_hours)
        elif mode == "duration":
            pt = parse_temporal(occ["dtstart"], "dtstart")
            patch["duration"] = "P2D" if pt.is_date else "PT2H"
            if is_todo:
                patch["dtstart"] = occ["dtstart"]
        elif mode == "status" and is_todo:
            patch["status"] = (
                "NEEDS-ACTION" if occ.get("status") == "COMPLETED" else "COMPLETED"
            )
        elif mode == "rrule":
            patch["rrule"] = "FREQ=DAILY;INTERVAL=2;COUNT=3"
        elif mode == "to_date":
            patch["dtstart"] = "2026-04-02"
            patch[end_field] = "2026-04-03"
        elif mode == "to_float":
            patch["dtstart"] = "2026-04-02T10:00:00"
            patch[end_field] = "2026-04-02T11:00:00"
        elif mode == "tz_rdate":
            pt = parse_temporal(occ["dtstart"], "dtstart")
            if pt.kind in ("UTC", "TZID"):
                patch["rdate"] = ["TZID=Europe/London:20260410T150000"]

        self._run_both("edit", uid=occ["uid"], patch=patch, now=now)

    @precondition(lambda self: self._item_count() > 0)
    @rule(
        occ_idx=st.integers(min_value=0, max_value=20),
        recurrence_range=st.sampled_from(("NONE", "THIS_AND_FUTURE")),
        shift_hours=st.sampled_from((-1, 1)),
        change_rrule=st.booleans(),
    )
    def edit_occurrence(
        self,
        occ_idx: int,
        recurrence_range: str,
        shift_hours: int,
        change_rrule: bool,
    ) -> None:
        occ = self._pick_occ(occ_idx)
        if occ is None:
            return
        now = self._next_now()
        rid = occ.get("recurrence_id") or occ["dtstart"]
        patch: dict[str, Any] = {
            "summary": f"Occ-{self.step}",
            "dtstart": _shift_temporal(occ["dtstart"], shift_hours),
        }
        if change_rrule and recurrence_range == "THIS_AND_FUTURE":
            patch["rrule"] = "FREQ=DAILY;COUNT=2"
        self._run_both(
            "edit",
            uid=occ["uid"],
            patch=patch,
            rid=rid,
            recurrence_range=recurrence_range,
            now=now,
        )

    @precondition(lambda self: self._item_count() > 0)
    @rule(
        occ_idx=st.integers(min_value=0, max_value=20),
        recurrence_range=st.sampled_from((None, "NONE", "THIS_AND_FUTURE")),
    )
    def delete_item(self, occ_idx: int, recurrence_range: str | None) -> None:
        occ = self._pick_occ(occ_idx)
        if occ is None:
            return
        now = self._next_now()
        rid = (
            (occ.get("recurrence_id") or occ["dtstart"])
            if recurrence_range is not None
            else None
        )
        self._run_both(
            "delete",
            uid=occ["uid"],
            rid=rid,
            recurrence_range=recurrence_range,
            now=now,
        )

    @invariant()
    def check_timeline_and_roundtrip_parity(self) -> None:
        assert isinstance(self.backend.backend, IcalStoreBackend)
        expected = _timeline_key(self.oracle.expand_timeline(), {})
        ical_tl = expand_ical_timeline(self.backend.backend.calendar)
        assert _timeline_key(ical_tl, self.b_to_o) == expected

        rt_cal = roundtrip_ical_calendar(self.backend.backend.calendar)
        rt_tl = expand_ical_timeline(rt_cal)
        assert _timeline_key(rt_tl, self.b_to_o) == expected
        rt_violations = check_state(ALL_INVARIANTS, serialize_ical_calendar(rt_cal))
        assert not rt_violations, (
            f"ICS round-trip invariant violations: {rt_violations}"
        )


@pytest.mark.spec_invariant("ALL_STATE_TRANSITION")
def test_pbt_store_compliance_state_machine() -> None:
    """Run stateful differential compliance checks against `ical`."""
    run_state_machine_as_test(
        StoreComplianceStateMachine,
        settings=settings(
            max_examples=60 if os.environ.get("ICAL_EXHAUSTIVE_SPEC") == "1" else 30,
            stateful_step_count=12,
            deadline=None,
            derandomize=True,
            suppress_health_check=[HealthCheck.too_slow],
        ),
    )
