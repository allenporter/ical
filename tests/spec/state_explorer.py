"""Shared stateful exploration primitives for spec compliance and invariant tests.

Provides:
- `StoreAction` and `apply_action` for uniform add/edit/delete dispatch across
  `ReferenceStore` and `CheckedStore(IcalStoreBackend)`.
- `state_signature` for canonical hashable BFS deduplication.
- `generate_actions` (deterministic representative alphabet for BFS) and
  `sample_random_action` (seeded random walks).
- `BFS_SEEDS`, `ExploredState`, and `bfs_explore` — a single dual-store BFS
  engine with split-UID map tracking.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
import datetime
import random
from typing import Any, Literal
import zoneinfo

from .checks.harness import CheckedStore, StoreBackend
from .ical_bridge import ICAL_ERROR_TYPES, ICAL_POLICY, make_checked_ical_store
from .oracle.policy import StoreError
from .oracle.store import ReferenceStore
from .oracle.temporal import format_temporal_like, parse_temporal, shift_wall_clock

_NY_TZ = zoneinfo.ZoneInfo("America/New_York")
_NY = "America/New_York"

BFS_SEEDS: dict[str, list[dict[str, Any]]] = {
    "floating_rrule_rdate_exdate": [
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
    ],
    "ny_dst_spring_forward": [
        {
            "type": "VEVENT",
            "uid": "dst1",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "dtend": "2026-03-07T02:30:00-05:00[America/New_York]",
            "summary": "DST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "ny_dst_fall_back": [
        {
            "type": "VEVENT",
            "uid": "dst-fb",
            "dtstart": "2026-10-31T01:30:00-04:00[America/New_York]",
            "dtend": "2026-10-31T02:30:00-04:00[America/New_York]",
            "summary": "FallBack",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-11-01T01:30:00-05:00[America/New_York]"],
            "sequence": 0,
        },
    ],
    "ny_dst_hourly_fallback": [
        {
            "type": "VEVENT",
            "uid": "dst-hr",
            "dtstart": "2026-11-01T00:30:00-04:00[America/New_York]",
            "dtend": "2026-11-01T01:00:00-04:00[America/New_York]",
            "summary": "HourlyFB",
            "rrule": "FREQ=HOURLY;COUNT=4",
            "sequence": 0,
        },
    ],
    "all_day_count": [
        {
            "type": "VEVENT",
            "uid": "ad1",
            "dtstart": "2026-04-01",
            "dtend": "2026-04-02",
            "summary": "AllDay",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "duration_dst_recurring": [
        {
            "type": "VEVENT",
            "uid": "dur1",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "duration": "PT1H",
            "summary": "DurDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_recurring": [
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
    "todo_floating_rrule_rdate_exdate": [
        {
            "type": "VTODO",
            "uid": "t-float",
            "dtstart": "2026-04-01T10:00:00",
            "due": "2026-04-01T11:00:00",
            "summary": "TodoBase",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-04-06T10:00:00"],
            "exdate": ["2026-04-02T10:00:00"],
            "sequence": 0,
        },
    ],
    "todo_dst_spring_forward": [
        {
            "type": "VTODO",
            "uid": "t-dst-sf",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "due": "2026-03-07T02:30:00-05:00[America/New_York]",
            "summary": "TodoDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_dst_fall_back": [
        {
            "type": "VTODO",
            "uid": "t-dst-fb",
            "dtstart": "2026-10-31T01:30:00-04:00[America/New_York]",
            "due": "2026-10-31T02:30:00-04:00[America/New_York]",
            "summary": "TodoFallBack",
            "rrule": "FREQ=DAILY;COUNT=4",
            "rdate": ["2026-11-01T01:30:00-05:00[America/New_York]"],
            "sequence": 0,
        },
    ],
    "todo_dst_hourly_fallback": [
        {
            "type": "VTODO",
            "uid": "t-dst-hr",
            "dtstart": "2026-11-01T00:30:00-04:00[America/New_York]",
            "due": "2026-11-01T01:00:00-04:00[America/New_York]",
            "summary": "TodoHourlyFB",
            "rrule": "FREQ=HOURLY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_all_day": [
        {
            "type": "VTODO",
            "uid": "t-ad",
            "dtstart": "2026-04-01",
            "due": "2026-04-02",
            "summary": "TodoAllDay",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_duration_recurring": [
        {
            "type": "VTODO",
            "uid": "t-dur",
            "dtstart": "2026-03-07T01:30:00-05:00[America/New_York]",
            "duration": "PT1H",
            "summary": "TodoDurDST",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_no_due_recurring": [
        {
            "type": "VTODO",
            "uid": "t-nodue",
            "dtstart": "2026-04-01T09:00:00Z",
            "summary": "TodoNoDue",
            "rrule": "FREQ=DAILY;COUNT=4",
            "sequence": 0,
        },
    ],
    "todo_parent_child": [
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
    "parent_child": [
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
    ],
}

_RANDOM_ADD_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "summary": "Added UTC",
        "dtstart": "2025-05-10T10:00:00Z",
        "duration": "PT1H",
        "rrule": "FREQ=DAILY;COUNT=3",
    },
    {
        "summary": "Added RDATE-only",
        "dtstart": "2025-05-10T09:00:00",
        "dtend": "2025-05-10T09:30:00",
        "rdate": ["2025-05-12T09:00:00", "2025-05-14T09:00:00"],
    },
    {
        "type": "VTODO",
        "summary": "Due-only todo",
        "due": "2025-05-12T17:00:00Z",
        "status": "NEEDS-ACTION",
    },
    {
        "type": "VTODO",
        "summary": "Dateless todo",
        "status": "COMPLETED",
    },
)


@dataclass(frozen=True)
class StoreAction:
    """Single store mutation (add, edit, or delete) for stateful exploration."""

    op: Literal["add", "edit", "delete"]
    uid: str | None = None
    patch: dict[str, Any] | None = None
    rid: str | None = None
    range: str | None = None
    item: dict[str, Any] | None = None
    now: str | None = None


@dataclass(frozen=True)
class ExploredState:
    """Dual-store state reached during BFS exploration."""

    trace: tuple[StoreAction, ...]
    oracle: ReferenceStore
    backend: CheckedStore
    oracle_to_backend_uid: dict[str, str]
    backend_to_oracle_uid: dict[str, str]


def _shift_temporal(raw: str, hours: int) -> str:
    """Shift a canonical temporal string by days (for DATE) or hours in wall-clock time."""
    pt = parse_temporal(raw, "dtstart")
    delta = (
        datetime.timedelta(days=hours)
        if pt.is_date
        else datetime.timedelta(hours=hours)
    )
    return format_temporal_like(shift_wall_clock(pt.value, delta), pt)


def _store_uids(store: StoreBackend | CheckedStore) -> set[str]:
    """Return the set of non-empty component UIDs in a store."""
    return {c["uid"] for c in store.components if c.get("uid")}


def _ny_dt(day: datetime.date, hour: int) -> str:
    dt = datetime.datetime.combine(day, datetime.time(hour, 0), tzinfo=_NY_TZ)
    return f"{dt.isoformat()}[America/New_York]"


def apply_action(
    store: StoreBackend | CheckedStore,
    action: StoreAction,
    *,
    error_types: tuple[type[Exception], ...],
    uid_map: dict[str, str] | None = None,
) -> tuple[bool, str | None]:
    """Apply one StoreAction to a store, catching expected store errors."""
    kwargs: dict[str, Any] = {}
    if action.now is not None:
        kwargs["now"] = action.now
    try:
        if action.op == "add":
            if action.item is None:
                raise ValueError("StoreAction(op='add') requires item")
            store.add(dict(action.item), **kwargs)
        elif action.op == "edit":
            if action.uid is None or action.patch is None:
                raise ValueError("StoreAction(op='edit') requires uid and patch")
            uid = uid_map.get(action.uid, action.uid) if uid_map else action.uid
            if action.rid is not None:
                kwargs["recurrence_id"] = action.rid
            if action.range is not None:
                kwargs["recurrence_range"] = action.range
            store.edit(uid, dict(action.patch), **kwargs)
        elif action.op == "delete":
            if action.uid is None:
                raise ValueError("StoreAction(op='delete') requires uid")
            uid = uid_map.get(action.uid, action.uid) if uid_map else action.uid
            if action.rid is not None:
                kwargs["recurrence_id"] = action.rid
            if action.range is not None:
                kwargs["recurrence_range"] = action.range
            store.delete(uid, **kwargs)
        else:
            raise ValueError(f"Unknown store op: {action.op!r}")
        return True, None
    except error_types as exc:
        return False, f"{type(exc).__name__}: {exc}"


def state_signature(store: StoreBackend | CheckedStore) -> tuple[Any, ...]:
    """Return a canonical hashable component signature for BFS deduplication."""
    return tuple(
        sorted(
            (
                c.get("type", "VEVENT"),
                c.get("uid") or "",
                c.get("recurrence_id") or "",
                c.get("dtstart") or "",
                c.get("dtend") or "",
                c.get("due") or "",
                c.get("duration") or "",
                c.get("summary") or "",
                c.get("status") or "",
                c.get("completed") or "",
                c.get("rrule") or "",
                tuple(c.get("rdate", [])),
                tuple(c.get("exdate", [])),
                tuple(
                    sorted(
                        (r["uid"], r.get("reltype", "PARENT"))
                        for r in c.get("related_to", [])
                    )
                ),
            )
            for c in store.components
            if c.get("type") != "VTIMEZONE"
        )
    )


def _edit(
    uid: str,
    patch: dict[str, Any],
    rid: str | None = None,
    rng: str | None = None,
) -> StoreAction:
    return StoreAction(op="edit", uid=uid, patch=patch, rid=rid, range=rng)


def generate_actions(
    store: StoreBackend | CheckedStore, step: int
) -> list[StoreAction]:
    """Generate a deterministic representative action alphabet for each UID in store."""
    actions: list[StoreAction] = []
    by_uid: dict[str, list[dict[str, Any]]] = {}
    for occ in store.expand_timeline():
        by_uid.setdefault(occ["uid"], []).append(occ)

    for uid, occs in sorted(by_uid.items()):
        picks = occs[:2]
        first = occs[0]
        first_pt = parse_temporal(first["dtstart"], "dtstart")
        first_date = (
            first_pt.value.date()
            if isinstance(first_pt.value, datetime.datetime)
            else first_pt.value
        )
        first_date_str = first_date.isoformat()
        next_date_str = (first_date + datetime.timedelta(days=1)).isoformat()
        is_todo = first.get("type") == "VTODO"
        end_field = "due" if is_todo else "dtend"

        # Shift by +1h so America/New_York 01:30 lands on 02:30, exercising
        # RFC 5545 §3.3.5 spring-forward DST gap resolution (02:30 -> 03:30-04:00).
        actions.append(
            _edit(
                uid,
                {
                    "dtstart": _shift_temporal(first["dtstart"], hours=1),
                    "summary": f"AllShift-{step}",
                },
            )
        )
        dur_edit: dict[str, Any] = {
            "duration": "P2D" if first_pt.is_date else "PT2H",
            "summary": f"Dur-{step}",
        }
        if is_todo:
            # RFC 5545 §3.6.2: VTODO DURATION requires DTSTART on the model.
            dur_edit["dtstart"] = first["dtstart"]
            next_status = (
                "NEEDS-ACTION" if first.get("status") == "COMPLETED" else "COMPLETED"
            )
            actions.append(
                _edit(uid, {"status": next_status, "summary": f"Status-{step}"})
            )
        actions.append(_edit(uid, dur_edit))

        to_date_patch = {
            "dtstart": first_date_str,
            end_field: next_date_str,
            "summary": f"ToDate-{step}",
        }
        if first_pt.is_date or first_pt.kind == "FLOATING":
            actions.append(
                _edit(
                    uid,
                    {
                        "dtstart": _ny_dt(first_date, 10),
                        end_field: _ny_dt(first_date, 11),
                        "summary": f"ToTzid-{step}",
                    },
                )
            )
            if first_pt.kind == "FLOATING":
                actions.append(_edit(uid, to_date_patch))
        if first_pt.kind in ("UTC", "TZID"):
            # Cross-timezone RDATE registration (I-K-006), atomic rejection when
            # IANA dtstart pairs with fixed-offset end (I-T-008), and TZID/UTC
            # transitions to DATE and FLOATING.
            actions.extend(
                [
                    _edit(
                        uid,
                        {
                            "rdate": ["TZID=Europe/London:20260410T150000"],
                            "summary": f"TzRdate-{step}",
                        },
                    ),
                    _edit(
                        uid,
                        {
                            "dtstart": "TZID=Europe/Berlin:20260401T090000",
                            end_field: "2026-04-01T10:00:00+02:00",
                        },
                    ),
                    _edit(uid, to_date_patch),
                    _edit(
                        uid,
                        {
                            "dtstart": f"{first_date_str}T10:00:00",
                            end_field: f"{first_date_str}T11:00:00",
                            "summary": f"ToFloat-{step}",
                        },
                    ),
                ]
            )
        if len(occs) > 1:
            actions.extend(
                [
                    _edit(
                        uid,
                        {
                            "rrule": "FREQ=DAILY;INTERVAL=2;COUNT=3",
                            "summary": f"RRule-{step}",
                        },
                    ),
                    _edit(
                        uid,
                        {"exdate": [occs[1]["dtstart"]], "summary": f"Exdate-{step}"},
                    ),
                ]
            )
        actions.append(StoreAction(op="delete", uid=uid))

        for occ in picks:
            rid = occ.get("recurrence_id") or occ["dtstart"]
            shifted_occ = _shift_temporal(occ["dtstart"], hours=1)
            actions.append(
                _edit(
                    uid,
                    {"dtstart": shifted_occ, "summary": f"OneShift-{step}"},
                    rid,
                    "NONE",
                )
            )
            if is_todo:
                occ_next_status = (
                    "NEEDS-ACTION" if occ.get("status") == "COMPLETED" else "COMPLETED"
                )
                actions.append(
                    _edit(
                        uid,
                        {"status": occ_next_status, "summary": f"OneStatus-{step}"},
                        rid,
                        "NONE",
                    )
                )
            actions.append(
                _edit(
                    uid,
                    {"dtstart": shifted_occ, "summary": f"TafShift-{step}"},
                    rid,
                    "THIS_AND_FUTURE",
                )
            )
            if len(occs) > 1:
                actions.append(
                    _edit(
                        uid,
                        {"rrule": "FREQ=DAILY;COUNT=2", "summary": f"TafRRule-{step}"},
                        rid,
                        "THIS_AND_FUTURE",
                    )
                )
            actions.append(StoreAction(op="delete", uid=uid, rid=rid, range="NONE"))
            actions.append(
                StoreAction(op="delete", uid=uid, rid=rid, range="THIS_AND_FUTURE")
            )

    return actions


def _random_patch(
    rng: random.Random, occ: dict[str, Any], whole_series: bool, *, for_ical: bool
) -> dict[str, Any]:
    """Generate a varied valid (or, for ReferenceStore, invalid I-T-008) patch."""
    roll = rng.random()
    if not for_ical and roll < 0.08:
        return rng.choice(
            (
                {"dtstart": None},
                {"dtend": "2025-05-01T10:00:00", "duration": "PT1H"},
                {"rrule": "FREQ=DAILY;COUNT=0"},
                {"dtstart": "2025-02-30"},
            )
        )
    patch: dict[str, Any] = {"summary": f"S{rng.randint(0, 999)}"}
    if occ.get("type") == "VTODO" and rng.random() < 0.35:
        patch["status"] = rng.choice(("COMPLETED", "NEEDS-ACTION", "IN-PROCESS"))
    if whole_series and occ.get("dtstart") and rng.random() < 0.15:
        patch["dtstart"] = rng.choice(
            ("2025-05-02", "2025-05-02T10:00:00", f"2025-05-02T10:00:00-04:00[{_NY}]")
        )
        patch["duration"] = "P1D" if patch["dtstart"] == "2025-05-02" else "PT1H"
        return patch
    if occ.get("dtstart") and rng.random() < 0.45:
        patch["dtstart"] = _shift_temporal(
            occ["dtstart"], rng.choice((-2, -1, 1, 3, 24))
        )
    if occ.get("dtstart") and rng.random() < 0.2:
        if for_ical and occ.get("type") == "VTODO" and "dtstart" not in patch:
            patch["dtstart"] = occ["dtstart"]
        pt = parse_temporal(patch.get("dtstart") or occ["dtstart"], "dtstart")
        patch["duration"] = "P2D" if pt.is_date else rng.choice(("PT30M", "PT2H"))
    return patch


def _maybe_wire_rid(rng: random.Random, occ: dict[str, Any]) -> str | None:
    """Occasionally express a zoned/UTC recurrence_id in alternate legal UTC wire form."""
    rid = occ.get("recurrence_id")
    if not rid or not occ.get("dtstart") or rng.random() >= 0.25:
        return rid
    pt_s = parse_temporal(occ["dtstart"], "dtstart")
    if pt_s.is_date or pt_s.kind == "FLOATING" or rid.endswith("Z"):
        return rid
    pt_r = parse_temporal(rid, "recurrence_id")
    if isinstance(pt_s.value, datetime.datetime) and pt_s.value.tzinfo is not None:
        assert isinstance(pt_r.value, datetime.datetime)
        zoned = pt_r.value.replace(tzinfo=pt_s.value.tzinfo)
        return zoned.astimezone(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    return rid


def sample_random_action(
    rng: random.Random,
    store: StoreBackend | CheckedStore,
    step: int,
    *,
    for_ical: bool = False,
) -> StoreAction:
    """Sample a random StoreAction against the current store state."""
    skew = rng.choice((0, 0, 0, -5))
    minute = max(0, step + skew)
    now = f"2025-06-01T{minute // 60:02d}:{minute % 60:02d}:00Z"
    timeline = store.expand_timeline()
    if not timeline or rng.random() < 0.12:
        tmpl = dict(rng.choice(_RANDOM_ADD_TEMPLATES))
        tmpl["uid"] = f"new-{step}"
        return StoreAction(op="add", item=tmpl, now=now)
    occ = rng.choice(timeline)
    uid = occ["uid"]
    rid = _maybe_wire_rid(rng, occ)
    kind = rng.choice(
        (
            "edit_none",
            "edit_none",
            "delete_none",
            "edit_taf",
            "edit_taf",
            "delete_taf",
            "edit_all",
            "delete_all",
        )
    )
    scope, _, rng_name = kind.partition("_")
    if rng_name == "all" or rid is None:
        if scope == "delete":
            return StoreAction(op="delete", uid=uid, now=now)
        return StoreAction(
            op="edit",
            uid=uid,
            patch=_random_patch(rng, occ, True, for_ical=for_ical),
            now=now,
        )
    rng_value = "NONE" if rng_name == "none" else "THIS_AND_FUTURE"
    if scope == "delete":
        return StoreAction(op="delete", uid=uid, rid=rid, range=rng_value, now=now)
    return StoreAction(
        op="edit",
        uid=uid,
        patch=_random_patch(rng, occ, False, for_ical=for_ical),
        rid=rid,
        range=rng_value,
        now=now,
    )


def _replay_trace(
    seed: list[dict[str, Any]],
    trace: tuple[StoreAction, ...],
) -> ExploredState | None:
    """Replay trace on ReferenceStore and CheckedStore(IcalStoreBackend), tracking UIDs."""
    oracle = ReferenceStore(seed, policy=ICAL_POLICY)
    backend = make_checked_ical_store(seed, strict=False)
    o_to_b: dict[str, str] = {}
    b_to_o: dict[str, str] = {}

    for step_idx, step_action in enumerate(trace):
        o_uids_before = _store_uids(oracle)
        b_uids_before = _store_uids(backend)
        o_ok, o_err = apply_action(oracle, step_action, error_types=(StoreError,))
        b_ok, b_err = apply_action(
            backend, step_action, error_types=ICAL_ERROR_TYPES, uid_map=o_to_b
        )
        prefix = trace[: step_idx + 1]
        assert not backend.violations, (
            f"step {step_idx + 1} trace={prefix} "
            f"invariant violations: {backend.violations}"
        )
        assert o_ok == b_ok, (
            f"step {step_idx + 1} trace={prefix} "
            f"error mismatch: oracle=({o_ok}, {o_err}) ical=({b_ok}, {b_err})"
        )
        if not o_ok:
            return None

        o_new = _store_uids(oracle) - o_uids_before
        b_new = _store_uids(backend) - b_uids_before
        if len(o_new) == 1 and len(b_new) == 1:
            oracle_uid = next(iter(o_new))
            backend_uid = next(iter(b_new))
            o_to_b[oracle_uid] = backend_uid
            b_to_o[backend_uid] = oracle_uid

    return ExploredState(
        trace=trace,
        oracle=oracle,
        backend=backend,
        oracle_to_backend_uid=o_to_b,
        backend_to_oracle_uid=b_to_o,
    )


def bfs_explore(
    seed: list[dict[str, Any]],
    *,
    max_depth: int,
    max_states: int,
    on_state: Callable[[ExploredState], None],
) -> int:
    """Explore multi-step mutation sequences via BFS across oracle and IcalStoreBackend.

    Replays each queued trace on both `ReferenceStore` and a checked
    `IcalStoreBackend`, asserting invariant compliance and error parity at every
    step while tracking split-generated UID mappings. Invokes `on_state` once
    for each unique visited state (up to `max_states`) and returns the number
    of explored states.
    """
    queue: deque[tuple[StoreAction, ...]] = deque([()])
    visited: set[tuple[Any, ...]] = set()
    states_explored = 0

    while queue and states_explored < max_states:
        trace = queue.popleft()
        state = _replay_trace(seed, trace)
        if state is None:
            continue

        sig = state_signature(state.oracle)
        if sig in visited:
            continue
        visited.add(sig)
        states_explored += 1
        on_state(state)

        if len(trace) < max_depth:
            for action in generate_actions(state.oracle, len(trace) + 1):
                queue.append((*trace, action))

    return states_explored
