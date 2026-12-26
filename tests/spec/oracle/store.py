"""Clean-room Reference Store Oracle for RFC 5545/5546/8984/9253 recurring calendar editing.

Implements `add`, `edit` (whole-series, `NONE`, `THIS_AND_FUTURE`), `delete`,
and `expand_timeline` parameterized by `PolicyConfig` using ONLY the Python
standard library and `dateutil.rrule` (zero imports from `ical`).
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
import copy
import datetime
from typing import Any

from .canonical import (
    CORE_COMPONENT_KEYS,
    DEFAULT_DTSTAMP,
    apply_patch_fields_in_place,
    canonical_temporal_str,
    canonical_utc_timestamp,
    canonicalize_component,
    is_parent_relation,
    max_utc_timestamp,
    normalize_range,
    validate_component_state,
    validate_related_to,
)
from .duration import (
    ParsedDuration,
    canonical_duration_str,
    coerce_duration_for_date,
)
from .policy import (
    ParentDeleteCascadeMode,
    PolicyConfig,
    SeriesEditOverrideMode,
    SeriesRescheduleExceptionMode,
    SingleEditExdateMode,
    SplitFutureOverrideMode,
    StoreError,
)
from .schedule import (
    adapted_rrule_for_anchor,
    adjust_first_instance_patch,
    align_rrule_until_on_dtstart_change,
    check_single_edit_recurrence_patch,
    compute_component_duration,
    dedup_temporals,
    filter_valid_exdates,
    partition_future_dates,
    shift_comp_end_or_due,
    shift_override_in_place,
    shift_rrule_until_wall_clock,
    shift_temporal_list_wall_clock,
    truncate_segment_terms,
)
from .temporal import (
    ParsedTemporal,
    _expand_rrule_occurrences,
    add_temporal_duration,
    align_rid_to_master,
    compute_wall_clock_delta,
    expand_component_candidates,
    format_canonical_rid,
    format_stored_rid,
    format_temporal_like,
    future_recurring_cutoff,
    parse_temporal,
    shift_this_and_future_temporal,
    temporal_class,
)

_SCHEDULE_KEYS = frozenset(
    {
        "type",
        "dtstart",
        "dtend",
        "due",
        "duration",
        "rrule",
        "rdate",
        "exdate",
        "recurrence_id",
        "dtstamp",
        "uid",
        "sequence",
        "created",
        "last_modified",
    }
)


def _check_override_pair(
    ov: dict[str, Any], main: dict[str, Any], *, check_candidate: bool
) -> None:
    """Validate I-K-003, I-K-004, I-K-005 (optional), and I-K-007 between ov and main."""
    if not (main.get("rrule") or main.get("rdate")):
        raise StoreError(
            f"Override on uid={ov['uid']!r} requires a recurring main (I-K-003)"
        )
    if ov.get("type") != main.get("type"):
        raise StoreError(
            f"Override type mismatches main on uid={ov['uid']!r} (I-K-003)"
        )
    pt_main = parse_temporal(main["dtstart"], "dtstart")
    pt_rid = parse_temporal(ov["recurrence_id"], "recurrence_id")
    pt_ov_s = parse_temporal(ov["dtstart"], "dtstart")
    if temporal_class(pt_rid) != temporal_class(pt_main):
        raise StoreError(
            f"Override RECURRENCE-ID {ov['recurrence_id']!r} form mismatches main DTSTART (R-L1-007)"
        )
    if temporal_class(pt_ov_s) != temporal_class(pt_main):
        raise StoreError(
            f"Override DTSTART {ov['dtstart']!r} form mismatches main DTSTART (I-K-007)"
        )
    if check_candidate:
        canon_rid = format_canonical_rid(
            align_rid_to_master(ov["recurrence_id"], pt_main)
        )
        cands = {
            rid for rid, _, _ in expand_component_candidates(main, include_exdates=True)
        }
        if canon_rid not in cands:
            raise StoreError(
                f"Override RECURRENCE-ID {ov['recurrence_id']!r} is not a candidate of main (I-K-005)"
            )


def _reltype(rel: dict[str, Any]) -> str:
    return str(rel.get("reltype") or "PARENT").upper()


class ReferenceStore:
    """Clean-room in-memory RFC 5545/5546/8984/9253 calendar store.

    Maintains component order independence (R-L4-002) and whole-series edit
    semantics including metadata/recurrence updates (R-L4-006, R-L4-007).
    """

    def __init__(
        self,
        initial_components: list[dict[str, Any]] | None = None,
        policy: PolicyConfig | None = None,
    ) -> None:
        self.policy = policy or PolicyConfig()
        self.components: list[dict[str, Any]] = []
        for raw_comp in initial_components or ():
            if raw_comp.get("type") == "VTIMEZONE":
                tz_id = raw_comp.get("tz_id")
                if not isinstance(tz_id, str) or not tz_id:
                    raise StoreError("VTIMEZONE missing non-empty string tz_id")
                if not any(
                    c.get("type") == "VTIMEZONE" and c.get("tz_id") == tz_id
                    for c in self.components
                ):
                    self.components.append({"type": "VTIMEZONE", "tz_id": tz_id})
            else:
                canon = canonicalize_component(raw_comp, is_add=False)
                validate_component_state(canon, allow_legacy=True)
                self._validate_uid_override_alignment(canon, require_main=False)
                self._ensure_unique_identity(canon["uid"], canon["recurrence_id"])
                self.components.append(canon)
                self._register_comp_timezones(canon)

    @contextmanager
    def _transaction(self) -> Generator[None]:
        """Snapshot components and roll back automatically on any exception."""
        saved = copy.deepcopy(self.components)
        try:
            yield
        except Exception:
            self.components = saved
            raise

    def _validate_uid_override_alignment(
        self, comp: dict[str, Any], *, require_main: bool = False
    ) -> None:
        """Ensure override RECURRENCE-ID and DTSTART align with main DTSTART (R-L1-007, I-K-003..007)."""
        uid = comp["uid"]
        is_ov = (
            comp.get("recurrence_id") is not None
            and not comp.get("rrule")
            and not comp.get("rdate")
        )
        if is_ov:
            main = next(
                (
                    c
                    for c in self.components
                    if c.get("type") != "VTIMEZONE"
                    and c.get("uid") == uid
                    and c.get("recurrence_id") is None
                ),
                None,
            )
            if main is None:
                if require_main:
                    raise StoreError(
                        f"Override on uid={uid!r} has no main component (I-K-003)"
                    )
                return
            _check_override_pair(comp, main, check_candidate=require_main)
            return
        if comp.get("recurrence_id") is None and comp.get("dtstart"):
            for ov in self.components:
                if (
                    ov is not comp
                    and ov.get("type") != "VTIMEZONE"
                    and ov.get("uid") == uid
                    and ov.get("recurrence_id") is not None
                    and not ov.get("rrule")
                    and not ov.get("rdate")
                ):
                    _check_override_pair(ov, comp, check_candidate=False)

    def _ensure_unique_identity(
        self,
        uid: str,
        canon_rid: str | None,
        ignore_comp: dict[str, Any] | None = None,
    ) -> None:
        """Raise StoreError if another component already has the same (uid, recurrence_id)."""
        main = next(
            (
                c
                for c in self.components
                if c.get("type") != "VTIMEZONE"
                and c.get("uid") == uid
                and c.get("recurrence_id") is None
            ),
            None,
        )
        pt_main = (
            parse_temporal(main["dtstart"], "dtstart")
            if main is not None and main.get("dtstart")
            else None
        )
        norm_new = (
            format_canonical_rid(align_rid_to_master(canon_rid, pt_main))
            if canon_rid is not None and pt_main is not None
            else canon_rid
        )
        for existing in self.components:
            if (
                existing is ignore_comp
                or existing.get("type") == "VTIMEZONE"
                or existing.get("uid") != uid
            ):
                continue
            ex_rid = existing.get("recurrence_id")
            norm_ex = (
                format_canonical_rid(align_rid_to_master(ex_rid, pt_main))
                if ex_rid is not None and pt_main is not None
                else ex_rid
            )
            if ex_rid == canon_rid or norm_ex == norm_new:
                raise StoreError(
                    f"Duplicate component identity (uid={uid!r}, recurrence_id={canon_rid!r})"
                )

    def _register_comp_timezones(self, comp: dict[str, Any]) -> None:
        """Register VTIMEZONE components for TZID-qualified temporal properties (R-L5-005, R-L5-006)."""
        raw_values = [comp.get(f) for f in ("dtstart", "dtend", "due", "recurrence_id")]
        raw_values.extend(comp.get("rdate") or ())
        raw_values.extend(comp.get("exdate") or ())
        for raw_dt in raw_values:
            if not raw_dt:
                continue
            pt = parse_temporal(raw_dt, "temporal")
            if (
                pt.kind == "TZID"
                and pt.tzid
                and not any(
                    c.get("type") == "VTIMEZONE" and c.get("tz_id") == pt.tzid
                    for c in self.components
                )
            ):
                vtz_idx = sum(
                    1 for c in self.components if c.get("type") == "VTIMEZONE"
                )
                self.components.insert(vtz_idx, {"type": "VTIMEZONE", "tz_id": pt.tzid})

    def _partition_uid_components(
        self, uid: str
    ) -> tuple[
        list[dict[str, Any]],
        dict[str, Any] | None,
        list[dict[str, Any]],
        list[dict[str, Any]],
    ]:
        """Return (uid_comps, master_comp, recurring_segments, standalone_overrides)."""
        uid_comps = [
            c
            for c in self.components
            if c.get("type") != "VTIMEZONE" and c.get("uid") == uid
        ]
        master_comp = next(
            (c for c in uid_comps if c.get("recurrence_id") is None), None
        )
        recurring_segments = [
            c
            for c in uid_comps
            if c.get("rrule") or c.get("rdate") or c.get("recurrence_id") is None
        ]
        standalone_overrides = [
            c
            for c in uid_comps
            if c.get("recurrence_id") is not None
            and not c.get("rrule")
            and not c.get("rdate")
        ]
        return uid_comps, master_comp, recurring_segments, standalone_overrides

    @staticmethod
    def _reject_legacy_segments(uid_comps: list[dict[str, Any]]) -> None:
        """Refuse writes on a UID holding legacy shared-UID segments (R-L3-009 open question)."""
        if any(
            c.get("recurrence_id") is not None and (c.get("rrule") or c.get("rdate"))
            for c in uid_comps
        ):
            raise StoreError(
                "Write on a UID with legacy shared-UID segments (RECURRENCE-ID plus "
                "RRULE/RDATE) is unspecified (R-L3-009)"
            )

    @staticmethod
    def _is_first_instance_split(
        recurrence_id: str | None,
        norm_range: str,
        master_comp: dict[str, Any] | None,
    ) -> bool:
        """Return True if a THIS_AND_FUTURE operation targets the earliest candidate occurrence."""
        if (
            recurrence_id is None
            or norm_range != "THIS_AND_FUTURE"
            or master_comp is None
            or not master_comp.get("dtstart")
            or not (master_comp.get("rrule") or master_comp.get("rdate"))
        ):
            return False
        pt_m = parse_temporal(master_comp["dtstart"], "dtstart")
        cands = expand_component_candidates(master_comp, include_exdates=True)
        if not cands:
            return False
        return (
            format_canonical_rid(align_rid_to_master(recurrence_id, pt_m))
            == cands[0][0]
        )

    def _truncate_segment_before(
        self,
        target_seg: dict[str, Any],
        pt_split: ParsedTemporal,
        pt_seg_start: ParsedTemporal,
        split_cmp: datetime.datetime,
        eff_now: str,
        *,
        has_surviving_overrides: bool = False,
    ) -> None:
        """Truncate target_seg strictly before pt_split and bump revision metadata."""
        truncate_segment_terms(
            target_seg,
            pt_split,
            pt_seg_start,
            split_cmp,
            has_surviving_overrides=has_surviving_overrides,
        )
        self._bump_revision_metadata(target_seg, eff_now)

    @staticmethod
    def _bump_revision_metadata(comp: dict[str, Any], eff_now: str) -> None:
        """Increment sequence and monotonically update dtstamp and last_modified (I-T-005, I-T-006)."""
        old_seq = comp.get("sequence") or 0
        comp["sequence"] = old_seq + 1
        mono_now = max_utc_timestamp(
            eff_now, comp.get("dtstamp"), comp.get("last_modified")
        )
        comp["dtstamp"] = mono_now
        comp["last_modified"] = mono_now

    @classmethod
    def _apply_in_place_edit_metadata(cls, comp: dict[str, Any], eff_now: str) -> None:
        """Ensure created is initialized and bump revision metadata on an edited component."""
        comp["created"] = comp.get("created") or comp.get("dtstamp") or eff_now
        cls._bump_revision_metadata(comp, eff_now)

    @staticmethod
    def _update_todo_completed(
        comp: dict[str, Any],
        patch: dict[str, Any],
        old_status: str | None,
        old_completed: str | None,
        eff_now: str,
    ) -> None:
        """Maintain VTODO COMPLETED timestamp transitions (R-L5-004)."""
        if comp.get("type") != "VTODO":
            return
        if "status" in patch and "completed" not in patch:
            new_status = patch["status"]
            if old_status != "COMPLETED" and new_status == "COMPLETED":
                comp["completed"] = eff_now
            elif old_completed is not None and new_status != "COMPLETED":
                comp["completed"] = None
            elif old_status == "COMPLETED" and new_status == "COMPLETED":
                comp["completed"] = old_completed

    @staticmethod
    def _find_segment_for_rid(
        recurring_segments: list[dict[str, Any]],
        recurrence_id: str,
        *,
        include_exdates: bool,
    ) -> dict[str, Any] | None:
        """Return the recurring segment whose candidate/active set contains recurrence_id."""
        true_recurring = [
            s for s in recurring_segments if s.get("rrule") or s.get("rdate")
        ]
        ordered = sorted(
            true_recurring,
            key=lambda s: parse_temporal(s["dtstart"], "dtstart").dt_utc_or_naive,
            reverse=True,
        )
        for seg in ordered:
            pt_s = parse_temporal(seg["dtstart"], "dtstart")
            canon_target = format_canonical_rid(
                align_rid_to_master(recurrence_id, pt_s)
            )
            cand_rids = {
                rid
                for rid, _, _ in expand_component_candidates(
                    seg, include_exdates=include_exdates
                )
            }
            if canon_target in cand_rids:
                return seg
        return None

    @staticmethod
    def _find_override_for_rid(
        standalone_overrides: list[dict[str, Any]],
        recurrence_id: str,
        ref_pt: ParsedTemporal | None,
    ) -> dict[str, Any] | None:
        """Find an existing standalone override matching recurrence_id."""
        pt_target = (
            align_rid_to_master(recurrence_id, ref_pt)
            if ref_pt is not None
            else parse_temporal(recurrence_id, "recurrence_id")
        )
        canon_target = format_canonical_rid(pt_target)
        for ov in standalone_overrides:
            ov_pt = (
                align_rid_to_master(ov["recurrence_id"], ref_pt)
                if ref_pt is not None
                else parse_temporal(ov["recurrence_id"], "recurrence_id")
            )
            if format_canonical_rid(ov_pt) == canon_target:
                return ov
        return None

    def _should_shift_series_exceptions(
        self,
        patch: dict[str, Any],
        pt_old_start: ParsedTemporal | None,
        pt_new_start: ParsedTemporal,
        normalized_from_first_instance: bool,
    ) -> datetime.timedelta:
        """Return wall-clock shift delta when SHIFT_WITH_SERIES applies, else 0."""
        if (
            self.policy.series_reschedule_exception_mode
            == SeriesRescheduleExceptionMode.SHIFT_WITH_SERIES
            and not normalized_from_first_instance
            and "dtstart" in patch
            and "rrule" not in patch
            and pt_old_start is not None
            and temporal_class(pt_old_start) == temporal_class(pt_new_start)
        ):
            return compute_wall_clock_delta(pt_old_start, pt_new_start)
        return datetime.timedelta(0)

    @staticmethod
    def _collect_future_overrides(
        standalone_overrides: list[dict[str, Any]],
        pt_seg_start: ParsedTemporal,
        split_cmp: datetime.datetime,
    ) -> list[tuple[dict[str, Any], ParsedTemporal]]:
        """Overrides whose RECURRENCE-ID (not rescheduled DTSTART) is >= the split (R-L3-006)."""
        matched = [
            (align_rid_to_master(ov["recurrence_id"], pt_seg_start), ov)
            for ov in standalone_overrides
        ]
        matched.sort(
            key=lambda pair: (pair[0].dt_utc_or_naive, format_canonical_rid(pair[0]))
        )
        return [
            (ov, pt_seg_start)
            for pt_rid, ov in matched
            if pt_rid.dt_utc_or_naive >= split_cmp
        ]

    def _resolve_split_schedule(
        self,
        target_seg: dict[str, Any],
        patch: dict[str, Any],
        pt_split: ParsedTemporal,
        pt_seg_start: ParsedTemporal,
        split_cmp: datetime.datetime,
    ) -> tuple[str, ParsedTemporal, str | None, list[str]]:
        """Resolve (future_dtstart, pt_future_start, future_rrule, extra_rdates)."""
        default_dtstart = format_temporal_like(pt_split.value, pt_seg_start)
        if "dtstart" in patch and patch["dtstart"] is None:
            raise StoreError("THIS_AND_FUTURE split requires non-null dtstart")
        raw_dtstart = patch.get("dtstart", default_dtstart)
        future_dtstart = canonical_temporal_str(raw_dtstart, "dtstart")
        assert future_dtstart is not None
        pt_future_start = parse_temporal(future_dtstart, "dtstart")

        if "rrule" in patch:
            r_val = patch["rrule"]
            if r_val is not None and (not isinstance(r_val, str) or not r_val):
                raise StoreError(f"Invalid rrule in patch: {r_val!r}")
            return future_dtstart, pt_future_start, r_val, []

        rrule_str = target_seg.get("rrule")
        if not rrule_str:
            return future_dtstart, pt_future_start, None, []

        rem_pts = [
            pt
            for _, pt, _ in expand_component_candidates(
                {**target_seg, "rdate": []}, include_exdates=True
            )
            if pt.dt_utc_or_naive >= split_cmp
        ]
        if not rem_pts:
            return future_dtstart, pt_future_start, None, []
        if "dtstart" in patch:
            cand_rrule = adapted_rrule_for_anchor(
                rrule_str, len(rem_pts), patch, pt_split, pt_seg_start, pt_future_start
            )
            return future_dtstart, pt_future_start, cand_rrule, []

        is_bounded = "COUNT=" in rrule_str.upper() or "UNTIL=" in rrule_str.upper()
        for idx, pt_cand in enumerate(rem_pts):
            cand_rrule = adapted_rrule_for_anchor(
                rrule_str, len(rem_pts) - idx, patch, pt_split, pt_seg_start, pt_cand
            )
            exp_utcs = sorted(
                p.dt_utc_or_naive
                for p in _expand_rrule_occurrences(cand_rrule, pt_cand).values()
            )
            target_utcs = [p.dt_utc_or_naive for p in rem_pts[idx:]]
            matches = (
                exp_utcs == target_utcs
                if is_bounded
                else exp_utcs[: len(target_utcs)] == target_utcs
            )
            if matches:
                if idx == 0 and pt_split.dt_utc_or_naive == pt_cand.dt_utc_or_naive:
                    return future_dtstart, pt_future_start, cand_rrule, []
                anchor_str = format_temporal_like(pt_cand.value, pt_seg_start)
                pt_anchor = parse_temporal(anchor_str, "dtstart")
                spill = [default_dtstart] + [
                    format_temporal_like(p.value, pt_seg_start) for p in rem_pts[:idx]
                ]
                return anchor_str, pt_anchor, cand_rrule, spill

        spill_all = [default_dtstart] + [
            format_temporal_like(p.value, pt_seg_start) for p in rem_pts
        ]
        return future_dtstart, pt_future_start, None, spill_all

    def _resolve_new_uid(
        self, target_seg: dict[str, Any], canon_split_rid: str, new_uid: str | None
    ) -> str:
        """UID of the new segment: the caller's `new_uid`, else a deterministic one (R-L3-001)."""
        existing = {
            c.get("uid") for c in self.components if c.get("type") != "VTIMEZONE"
        }
        if new_uid is not None:
            if not isinstance(new_uid, str) or not new_uid:
                raise StoreError(
                    f"Invalid new_uid {new_uid!r} for THIS_AND_FUTURE split"
                )
            if new_uid in existing:
                raise StoreError(f"new_uid {new_uid!r} already exists in the calendar")
            return new_uid
        base_uid = f"{target_seg['uid']}-split-{canon_split_rid}"
        future_uid, suffix = base_uid, 2
        while future_uid in existing:
            future_uid = f"{base_uid}-{suffix}"
            suffix += 1
        return future_uid

    @staticmethod
    def _link_split_segments(
        target_seg: dict[str, Any], patch: dict[str, Any], future_uid: str
    ) -> list[dict[str, str]]:
        """Point the original's NEXT at the new segment; return the new segment's links."""
        own = target_seg.get("related_to") or []
        inherited = [
            {"uid": str(r["uid"]), "reltype": str(r.get("reltype") or "PARENT")}
            for r in copy.deepcopy(patch.get("related_to", own))
            if _reltype(r) not in ("NEXT", "FIRST")
        ]
        old_next = [
            {"uid": str(r["uid"]), "reltype": "NEXT"}
            for r in own
            if _reltype(r) == "NEXT"
        ]
        first_uid = next(
            (str(r["uid"]) for r in own if _reltype(r) == "FIRST" and r.get("uid")),
            target_seg["uid"],
        )
        target_seg["related_to"] = [r for r in own if _reltype(r) != "NEXT"] + [
            {"uid": future_uid, "reltype": "NEXT"}
        ]
        return [*inherited, *old_next, {"uid": first_uid, "reltype": "FIRST"}]

    def _future_end_and_duration(
        self,
        target_seg: dict[str, Any],
        patch: dict[str, Any],
        pt_future_start: ParsedTemporal,
    ) -> tuple[str | None, str | None]:
        """Resolve (dtend_or_due, duration) for a forked segment or override (R-L2-003, R-L3-005)."""
        is_todo = target_seg["type"] == "VTODO"
        end_key = "due" if is_todo else "dtend"
        other_end = "dtend" if is_todo else "due"
        if patch.get(other_end) is not None:
            raise StoreError(f"Cannot set {other_end} on {target_seg['type']}")
        if patch.get("duration") is not None and patch.get(end_key) is not None:
            raise StoreError(
                "Cannot specify both dtend/due and duration in patch (I-C-003)"
            )
        if end_key in patch and patch[end_key] is not None:
            return canonical_temporal_str(patch[end_key], end_key), None
        if "duration" in patch:
            return None, canonical_duration_str(patch["duration"], "duration")
        if end_key in patch:
            return None, None
        if target_seg.get("duration") is not None:
            return None, coerce_duration_for_date(
                target_seg["duration"], pt_future_start.is_date
            )
        orig_dur = compute_component_duration(target_seg)
        if target_seg.get(end_key) is not None and orig_dur is not None:
            return (
                format_temporal_like(
                    add_temporal_duration(pt_future_start.value, orig_dur, min_days=1),
                    pt_future_start,
                ),
                None,
            )
        return None, None

    def _build_forked_future_comp(
        self,
        target_seg: dict[str, Any],
        patch: dict[str, Any],
        pt_split: ParsedTemporal,
        pt_seg_start: ParsedTemporal,
        future_uid: str,
        eff_now: str,
    ) -> dict[str, Any]:
        """Build the new recurring segment (new UID, no RECURRENCE-ID) (R-L3-001, R-L5-002)."""
        if "type" in patch and patch["type"] != target_seg["type"]:
            raise StoreError("Cannot change component type during THIS_AND_FUTURE edit")
        split_cmp = pt_split.dt_utc_or_naive
        future_dtstart, pt_future_start, future_rrule, extra_rdates = (
            self._resolve_split_schedule(
                target_seg, patch, pt_split, pt_seg_start, split_cmp
            )
        )
        end_val, dur_val = self._future_end_and_duration(
            target_seg, patch, pt_future_start
        )
        rdate_vals = partition_future_dates(
            [target_seg], patch, "rdate", split_cmp, pt_future_start
        )
        if extra_rdates and "rdate" not in patch:
            rdate_vals = dedup_temporals([*extra_rdates, *rdate_vals], pt_future_start)
        if not future_rrule and not rdate_vals:
            if "rrule" in patch or "rdate" in patch:
                raise StoreError(
                    "THIS_AND_FUTURE split segment must remain recurring (I-T-007)"
                )
            rdate_vals = [future_dtstart]

        is_todo = target_seg["type"] == "VTODO"
        future_comp: dict[str, Any] = {
            "type": target_seg["type"],
            "uid": future_uid,
            "recurrence_id": None,
            "summary": patch.get("summary", target_seg.get("summary")),
            "dtstart": future_dtstart,
            ("due" if is_todo else "dtend"): end_val,
            "duration": dur_val,
            "rrule": future_rrule,
            "rdate": rdate_vals,
            "exdate": partition_future_dates(
                [target_seg], patch, "exdate", split_cmp, pt_future_start
            ),
            "dtstamp": eff_now,
            "created": eff_now,
            "sequence": 0,
            "last_modified": None,
        }
        if is_todo:
            future_comp["status"] = patch.get("status", target_seg.get("status"))
            future_comp["completed"] = canonical_temporal_str(
                patch.get("completed", target_seg.get("completed")), "completed"
            )
            self._update_todo_completed(
                future_comp,
                patch,
                target_seg.get("status"),
                target_seg.get("completed"),
                eff_now,
            )
        future_comp["related_to"] = self._link_split_segments(
            target_seg, patch, future_uid
        )
        for src_d in (target_seg, patch):
            for k, v in src_d.items():
                if k not in CORE_COMPONENT_KEYS:
                    future_comp[k] = copy.deepcopy(v)
        return future_comp

    @staticmethod
    def _rekey_override(
        ov: dict[str, Any],
        pt_owner: ParsedTemporal,
        future_comp: dict[str, Any],
        future_rids: set[str],
    ) -> bool:
        """Re-key an override to the new segment, keeping its RECURRENCE-ID instant (R-L3-006)."""
        pt_future_start = parse_temporal(future_comp["dtstart"], "dtstart")
        if temporal_class(pt_owner) != temporal_class(pt_future_start):
            return False
        if ov.get("dtstart") and temporal_class(
            parse_temporal(ov["dtstart"], "dtstart")
        ) != temporal_class(pt_future_start):
            return False
        try:
            pt_inst = align_rid_to_master(ov["recurrence_id"], pt_owner)
            pt_aligned = align_rid_to_master(pt_inst.raw, pt_future_start)
            canon = format_canonical_rid(pt_aligned)
        except StoreError:
            return False
        if canon not in future_rids:
            return False
        ov["recurrence_id"] = format_stored_rid(pt_aligned)
        ov["uid"] = future_comp["uid"]
        return True

    def _migrate_split_overrides(
        self,
        future_comp: dict[str, Any],
        target_overrides: list[tuple[dict[str, Any], ParsedTemporal]],
        patch: dict[str, Any],
    ) -> None:
        """MIGRATE_TO_FUTURE_SERIES: keep overrides on active candidates of the new segment."""
        ordered_overrides = sorted(
            target_overrides,
            key=lambda item: (
                align_rid_to_master(item[0]["recurrence_id"], item[1]).dt_utc_or_naive,
                format_canonical_rid(
                    align_rid_to_master(item[0]["recurrence_id"], item[1])
                ),
            ),
        )
        pt_future_start = parse_temporal(future_comp["dtstart"], "dtstart")
        future_rids = {
            rid
            for rid, _, _ in expand_component_candidates(
                future_comp, include_exdates=False
            )
        }
        legacy_dual = (
            self.policy.single_edit_exdate_mode
            == SingleEditExdateMode.LEGACY_DUAL_EXDATE
            and "exdate" not in patch
        )
        for ov, pt_owner in ordered_overrides:
            if not self._rekey_override(ov, pt_owner, future_comp, future_rids):
                if ov in self.components:
                    self.components.remove(ov)
                continue
            validate_component_state(ov)
            self._register_comp_timezones(ov)
            cur_ex = {
                format_canonical_rid(align_rid_to_master(x, pt_future_start))
                for x in (future_comp.get("exdate") or [])
            }
            pt_ov_rid = align_rid_to_master(ov["recurrence_id"], pt_future_start)
            if legacy_dual and format_canonical_rid(pt_ov_rid) not in cur_ex:
                future_comp["exdate"].append(
                    format_temporal_like(pt_ov_rid.value, pt_future_start)
                )
        future_comp["exdate"] = filter_valid_exdates(future_comp)

    def _apply_split_override_policy(
        self,
        future_comp: dict[str, Any],
        target_overrides: list[tuple[dict[str, Any], ParsedTemporal]],
        patch: dict[str, Any],
        pt_split: ParsedTemporal,
        pt_seg_start: ParsedTemporal,
    ) -> None:
        """Discard or migrate overrides >= the split and realign EXDATE/RDATE (R-L3-006, R-L3-010)."""
        old_ov_rids = {
            format_canonical_rid(align_rid_to_master(ov["recurrence_id"], pt_owner))
            for ov, pt_owner in target_overrides
        }
        if "exdate" not in patch and old_ov_rids and future_comp.get("dtstart"):
            future_comp["exdate"] = [
                ex
                for ex in (future_comp.get("exdate") or [])
                if format_canonical_rid(
                    align_rid_to_master(ex, pt_seg_start)
                    if temporal_class(parse_temporal(ex, "exdate"))
                    == temporal_class(pt_seg_start)
                    else parse_temporal(ex, "exdate")
                )
                not in old_ov_rids
            ]
        if "dtstart" in patch and "rrule" not in patch and future_comp.get("dtstart"):
            pt_fs = parse_temporal(future_comp["dtstart"], "dtstart")
            if temporal_class(pt_split) == temporal_class(pt_fs):
                wall_delta = compute_wall_clock_delta(pt_split, pt_fs)
                if wall_delta:
                    for list_k in ("exdate", "rdate"):
                        if list_k not in patch and future_comp.get(list_k):
                            future_comp[list_k] = shift_temporal_list_wall_clock(
                                future_comp[list_k],
                                pt_seg_start,
                                pt_fs,
                                wall_delta,
                                list_k,
                            )
        if self.policy.split_future_override_mode != SplitFutureOverrideMode.DISCARD:
            self._migrate_split_overrides(future_comp, target_overrides, patch)
            return
        for ov, _ in target_overrides:
            if ov in self.components:
                self.components.remove(ov)
        future_comp["exdate"] = filter_valid_exdates(future_comp)

    def _edit_this_and_future(
        self,
        recurring_segments: list[dict[str, Any]],
        standalone_overrides: list[dict[str, Any]],
        patch: dict[str, Any],
        recurrence_id: str,
        eff_now: str,
        new_uid: str | None = None,
    ) -> None:
        """Split at a non-first instance: truncate the original, add a new-UID segment (R-L3-001..R-L3-010)."""
        target_seg = self._find_segment_for_rid(
            recurring_segments, recurrence_id, include_exdates=True
        )
        if target_seg is None:
            raise StoreError(
                f"No candidate occurrence matching recurrence_id={recurrence_id!r} for THIS_AND_FUTURE edit"
            )
        pt_seg_start = parse_temporal(target_seg["dtstart"], "dtstart")
        pt_split = align_rid_to_master(recurrence_id, pt_seg_start)
        split_cmp = pt_split.dt_utc_or_naive
        target_overrides = self._collect_future_overrides(
            standalone_overrides, pt_seg_start, split_cmp
        )
        future_obs = {id(ov) for ov, _ in target_overrides}
        has_prior_overrides = any(
            id(ov) not in future_obs for ov in standalone_overrides
        )
        future_uid = self._resolve_new_uid(
            target_seg, format_canonical_rid(pt_split), new_uid
        )
        future_comp = self._build_forked_future_comp(
            target_seg, patch, pt_split, pt_seg_start, future_uid, eff_now
        )
        self._apply_split_override_policy(
            future_comp, target_overrides, patch, pt_split, pt_seg_start
        )
        self._truncate_segment_before(
            target_seg,
            pt_split,
            pt_seg_start,
            split_cmp,
            eff_now,
            has_surviving_overrides=has_prior_overrides,
        )
        validate_component_state(target_seg)
        validate_component_state(future_comp)
        self._register_comp_timezones(future_comp)
        self.components.insert(self.components.index(target_seg), future_comp)

    def _propagate_non_schedule_to_comp(
        self,
        comp: dict[str, Any],
        patch: dict[str, Any],
        non_schedule_keys: set[str],
        eff_now: str,
    ) -> None:
        """Apply non-schedule patch fields to a surviving segment or override and bump revision metadata."""
        if not non_schedule_keys:
            return
        old_s, old_c = comp.get("status"), comp.get("completed")
        sub_patch = {k: patch[k] for k in non_schedule_keys}
        apply_patch_fields_in_place(comp, sub_patch)
        self._update_todo_completed(comp, sub_patch, old_s, old_c, eff_now)
        self._apply_in_place_edit_metadata(comp, eff_now)
        validate_component_state(comp)
        self._register_comp_timezones(comp)

    def _propagate_whole_series_patch(
        self,
        master_comp: dict[str, Any],
        standalone_overrides: list[dict[str, Any]],
        patch: dict[str, Any],
        eff_now: str,
    ) -> None:
        """Prune orphaned overrides and propagate metadata patches (R-L4-003, R-L4-005, R-L4-008)."""
        non_schedule_keys = set(patch) - _SCHEDULE_KEYS
        propagate = (
            self.policy.series_edit_override_mode
            == SeriesEditOverrideMode.PROPAGATE_PATCH
        )
        pt_master = parse_temporal(master_comp["dtstart"], "dtstart")
        master_rids = {
            rid
            for rid, _, _ in expand_component_candidates(
                master_comp, include_exdates=True
            )
        }
        for ov in list(standalone_overrides):
            if ov not in self.components:
                continue
            pt_ov_rid = parse_temporal(ov["recurrence_id"], "recurrence_id")
            ov_start_ok = not ov.get("dtstart") or temporal_class(
                parse_temporal(ov["dtstart"], "dtstart")
            ) == temporal_class(pt_master)
            is_valid = (
                temporal_class(pt_ov_rid) == temporal_class(pt_master)
                and ov_start_ok
                and format_canonical_rid(
                    align_rid_to_master(ov["recurrence_id"], pt_master)
                )
                in master_rids
            )
            if not is_valid:
                self.components.remove(ov)
            elif propagate:
                self._propagate_non_schedule_to_comp(
                    ov, patch, non_schedule_keys, eff_now
                )

    def _shift_overrides_with_series(
        self,
        standalone_overrides: list[dict[str, Any]],
        wall_delta: datetime.timedelta,
        pt_old_start: ParsedTemporal,
        pt_new_start: ParsedTemporal,
        eff_now: str,
    ) -> None:
        """SHIFT_WITH_SERIES: re-key overrides by wall_delta, resolving DST collisions (R-L4-009)."""
        prior_meta: dict[str, tuple[int, str | None, str | None, str | None]] = {}
        pre_keys: list[tuple[str, dict[str, Any]]] = []
        for ov in standalone_overrides:
            canon_old = format_canonical_rid(
                align_rid_to_master(ov["recurrence_id"], pt_old_start)
            )
            prior_meta[canon_old] = (
                ov.get("sequence") or 0,
                ov.get("created"),
                ov.get("dtstamp"),
                ov.get("last_modified"),
            )
            pre_keys.append((canon_old, ov))

        grouped: dict[str, list[tuple[bool, str, dict[str, Any]]]] = {}
        for canon_old, ov in pre_keys:
            was_gap = shift_override_in_place(
                ov, wall_delta, pt_old_start, pt_new_start
            )
            canon_new = format_canonical_rid(
                align_rid_to_master(ov["recurrence_id"], pt_new_start)
            )
            grouped.setdefault(canon_new, []).append((was_gap, canon_old, ov))

        for canon_new, entries in grouped.items():
            entries.sort(key=lambda item: (item[0], item[1]))
            winner = entries[0][2]
            group_max_seq = max((o.get("sequence") or 0) for _, _, o in entries)
            for _, _, loser in entries[1:]:
                if loser in self.components:
                    self.components.remove(loser)
                if loser in standalone_overrides:
                    standalone_overrides.remove(loser)
            p_seq, p_created, p_dtstamp, p_lm = prior_meta.get(
                canon_new, (0, None, None, None)
            )
            winner["sequence"] = max(group_max_seq, p_seq) + 1
            winner["created"] = (
                p_created
                if p_created is not None
                else (winner.get("created") or winner.get("dtstamp") or eff_now)
            )
            mono_ts = max_utc_timestamp(
                eff_now,
                winner.get("dtstamp"),
                winner.get("last_modified"),
                p_dtstamp,
                p_lm,
            )
            winner["dtstamp"] = mono_ts
            winner["last_modified"] = mono_ts

    def _apply_master_dtstart_change(
        self,
        master_comp: dict[str, Any],
        standalone_overrides: list[dict[str, Any]],
        patch: dict[str, Any],
        pt_old_start: ParsedTemporal | None,
        orig_dur: ParsedDuration | datetime.timedelta | None,
        normalized_from_first_instance: bool,
        eff_now: str,
    ) -> None:
        """Update master exdate, rdate, rrule.until, dtend/due, and shifted overrides when dtstart changes."""
        pt_new_start = parse_temporal(master_comp["dtstart"], "dtstart")
        if pt_old_start is not None and temporal_class(pt_old_start) != temporal_class(
            pt_new_start
        ):
            if "exdate" not in patch:
                master_comp["exdate"] = []
            if "rdate" not in patch:
                master_comp["rdate"] = []
        wall_delta = self._should_shift_series_exceptions(
            patch, pt_old_start, pt_new_start, normalized_from_first_instance
        )
        if wall_delta and pt_old_start is not None:
            for list_k in ("exdate", "rdate"):
                if list_k not in patch and master_comp.get(list_k):
                    master_comp[list_k] = shift_temporal_list_wall_clock(
                        master_comp[list_k],
                        pt_old_start,
                        pt_new_start,
                        wall_delta,
                        list_k,
                    )
            self._shift_overrides_with_series(
                standalone_overrides, wall_delta, pt_old_start, pt_new_start, eff_now
            )
        if (
            "rrule" not in patch
            and master_comp.get("rrule")
            and "UNTIL=" in master_comp["rrule"].upper()
        ):
            until_delta = (
                compute_wall_clock_delta(pt_old_start, pt_new_start)
                if (
                    pt_old_start is not None
                    and temporal_class(pt_old_start) == temporal_class(pt_new_start)
                    and (wall_delta or normalized_from_first_instance)
                )
                else datetime.timedelta(0)
            )
            if until_delta and pt_old_start is not None:
                master_comp["rrule"] = shift_rrule_until_wall_clock(
                    master_comp["rrule"], pt_old_start, pt_new_start, until_delta
                )
            else:
                align_rrule_until_on_dtstart_change(
                    master_comp, pt_old_start, pt_new_start
                )
        shift_comp_end_or_due(master_comp, patch, orig_dur)

    def _edit_whole_series(
        self,
        uid: str,
        master_comp: dict[str, Any] | None,
        standalone_overrides: list[dict[str, Any]],
        patch: dict[str, Any],
        normalized_from_first_instance: bool,
        eff_now: str,
    ) -> None:
        """Apply a whole-series edit of exactly one UID (R-L3-002, R-L4-001..R-L4-009)."""
        if master_comp is None:
            raise StoreError(
                f"No master component found for whole-series edit of uid={uid!r}"
            )
        orig_dur = compute_component_duration(master_comp)
        old_s, old_c = master_comp.get("status"), master_comp.get("completed")
        pt_old_start = (
            parse_temporal(master_comp["dtstart"], "dtstart")
            if master_comp.get("dtstart")
            else None
        )
        eff_patch = adjust_first_instance_patch(
            master_comp, patch, pt_old_start, normalized_from_first_instance
        )
        apply_patch_fields_in_place(master_comp, eff_patch)
        if "dtstart" in eff_patch and master_comp.get("dtstart"):
            self._apply_master_dtstart_change(
                master_comp,
                standalone_overrides,
                eff_patch,
                pt_old_start,
                orig_dur,
                normalized_from_first_instance,
                eff_now,
            )
        self._apply_in_place_edit_metadata(master_comp, eff_now)
        self._update_todo_completed(master_comp, eff_patch, old_s, old_c, eff_now)

        if not master_comp.get("rrule") and not master_comp.get("rdate"):
            master_comp["exdate"] = []
            for ov in standalone_overrides:
                if ov in self.components:
                    self.components.remove(ov)
        elif normalized_from_first_instance and pt_old_start is not None:
            self._apply_split_override_policy(
                master_comp,
                [(ov, pt_old_start) for ov in standalone_overrides],
                eff_patch,
                pt_old_start,
                pt_old_start,
            )
            self._propagate_whole_series_patch(
                master_comp, standalone_overrides, eff_patch, eff_now
            )
        else:
            master_comp["exdate"] = filter_valid_exdates(master_comp)
            self._propagate_whole_series_patch(
                master_comp, standalone_overrides, eff_patch, eff_now
            )
        validate_component_state(master_comp)
        self._validate_uid_override_alignment(master_comp)
        self._register_comp_timezones(master_comp)

    def _build_forked_override_comp(
        self,
        target_seg: dict[str, Any],
        patch: dict[str, Any],
        canon_rid: str,
        default_dtstart: str,
        eff_now: str,
    ) -> dict[str, Any]:
        """Build a complete canonical single-instance override component (R-L2-003, R-L2-004)."""
        if "type" in patch and patch["type"] != target_seg["type"]:
            raise StoreError("Cannot change component type on a single-instance edit")
        if "dtstart" in patch and patch["dtstart"] is None:
            raise StoreError("Override component requires DTSTART (I-K-007)")
        new_dtstart = canonical_temporal_str(
            patch.get("dtstart", default_dtstart), "dtstart"
        )
        assert new_dtstart is not None
        pt_new_start = parse_temporal(new_dtstart, "dtstart")
        is_todo = target_seg["type"] == "VTODO"
        end_key = "due" if is_todo else "dtend"
        new_end, new_dur = self._future_end_and_duration(
            target_seg, patch, pt_new_start
        )

        old_seq = target_seg.get("sequence") or 0
        override_comp: dict[str, Any] = {
            "type": target_seg["type"],
            "uid": target_seg["uid"],
            "recurrence_id": canon_rid,
            "summary": patch.get("summary", target_seg.get("summary")),
            "dtstart": new_dtstart,
            end_key: new_end,
            "duration": new_dur,
            "rrule": None,
            "rdate": [],
            "exdate": [],
            "dtstamp": eff_now,
            "created": target_seg.get("created")
            or target_seg.get("dtstamp")
            or eff_now,
            "sequence": old_seq + 1,
            "last_modified": eff_now,
        }
        if is_todo:
            override_comp["status"] = patch.get("status", target_seg.get("status"))
            override_comp["completed"] = canonical_temporal_str(
                patch.get("completed", target_seg.get("completed")), "completed"
            )
            self._update_todo_completed(
                override_comp,
                patch,
                target_seg.get("status"),
                target_seg.get("completed"),
                eff_now,
            )
        if "related_to" in patch:
            validate_related_to(patch)
            override_comp["related_to"] = [
                {"uid": str(r["uid"]), "reltype": str(r.get("reltype") or "PARENT")}
                for r in (patch.get("related_to") or [])
            ]
        else:
            override_comp["related_to"] = copy.deepcopy(
                target_seg.get("related_to") or []
            )
        for src_d in (target_seg, patch):
            for k, v in src_d.items():
                if k not in CORE_COMPONENT_KEYS:
                    override_comp[k] = copy.deepcopy(v)
        return override_comp

    def _update_existing_override_in_place(
        self, existing_ov: dict[str, Any], patch: dict[str, Any], eff_now: str
    ) -> None:
        """Update an already-forked standalone override in place (R-L2-006)."""
        orig_dur = compute_component_duration(existing_ov)
        old_s, old_c = existing_ov.get("status"), existing_ov.get("completed")
        clean_patch = {
            k: v
            for k, v in patch.items()
            if k not in ("rrule", "rdate", "exdate", "recurrence_id")
        }
        apply_patch_fields_in_place(existing_ov, clean_patch)
        existing_ov["rrule"] = None
        existing_ov["rdate"] = []
        existing_ov["exdate"] = []
        shift_comp_end_or_due(existing_ov, clean_patch, orig_dur)
        self._apply_in_place_edit_metadata(existing_ov, eff_now)
        self._update_todo_completed(existing_ov, clean_patch, old_s, old_c, eff_now)
        validate_component_state(existing_ov)
        self._validate_uid_override_alignment(existing_ov, require_main=True)
        self._register_comp_timezones(existing_ov)

    def _edit_single_instance(
        self,
        recurring_segments: list[dict[str, Any]],
        standalone_overrides: list[dict[str, Any]],
        patch: dict[str, Any],
        recurrence_id: str,
        eff_now: str,
    ) -> None:
        """Apply a single-instance edit (Range=NONE) (R-L1-005..R-L1-007, R-L2-003..R-L2-009)."""
        ref_seg = next((s for s in recurring_segments if s.get("dtstart")), None)
        ref_pt = (
            parse_temporal(ref_seg["dtstart"], "dtstart")
            if ref_seg is not None
            else None
        )
        existing_ov = self._find_override_for_rid(
            standalone_overrides, recurrence_id, ref_pt
        )
        target_seg = (
            None
            if existing_ov is not None
            else self._find_segment_for_rid(
                recurring_segments, recurrence_id, include_exdates=False
            )
        )
        if existing_ov is None and target_seg is None:
            raise StoreError(
                f"No active occurrence matching recurrence_id={recurrence_id!r} for single-instance edit"
            )
        check_single_edit_recurrence_patch(patch, existing_ov, target_seg)
        if existing_ov is not None:
            self._update_existing_override_in_place(existing_ov, patch, eff_now)
            return

        assert target_seg is not None
        pt_seg_start = parse_temporal(target_seg["dtstart"], "dtstart")
        pt_rid = align_rid_to_master(recurrence_id, pt_seg_start)
        canon_rid = format_canonical_rid(pt_rid)
        stored_rid = format_stored_rid(pt_rid)
        default_dtstart = format_temporal_like(pt_rid.value, pt_seg_start)
        override_comp = self._build_forked_override_comp(
            target_seg, patch, stored_rid, default_dtstart, eff_now
        )
        validate_component_state(override_comp)
        self._validate_uid_override_alignment(override_comp, require_main=True)
        self._ensure_unique_identity(
            override_comp["uid"], override_comp["recurrence_id"]
        )
        self._register_comp_timezones(override_comp)
        if (
            self.policy.single_edit_exdate_mode
            == SingleEditExdateMode.LEGACY_DUAL_EXDATE
        ):
            ex_list = list(target_seg.get("exdate") or [])
            ex_rids = {
                format_canonical_rid(align_rid_to_master(x, pt_seg_start))
                for x in ex_list
            }
            if canon_rid not in ex_rids:
                ex_list.append(default_dtstart)
                target_seg["exdate"] = ex_list
                self._bump_revision_metadata(target_seg, eff_now)
        self.components.insert(self.components.index(target_seg), override_comp)

    def add(
        self,
        item: dict[str, Any],
        default_type: str | None = None,
        now: str = DEFAULT_DTSTAMP,
    ) -> dict[str, Any]:
        """Add a new VEVENT or VTODO component to the store (R-L5-001, R-L5-004..R-L5-009)."""
        with self._transaction():
            if not isinstance(item, dict):
                raise StoreError(f"Component item must be a dict, got {item!r}")
            eff_now = canonical_utc_timestamp(now, "now")
            assert eff_now is not None
            out_comp = canonicalize_component(
                item, is_add=True, default_type=default_type, now=eff_now
            )
            validate_component_state(out_comp, allow_legacy=False)
            self._validate_uid_override_alignment(out_comp, require_main=True)
            self._ensure_unique_identity(out_comp["uid"], out_comp["recurrence_id"])
            self._register_comp_timezones(out_comp)
            self.components.append(out_comp)
            return out_comp

    def _delete_whole_uid_and_children(self, uid: str, eff_now: str) -> None:
        """Delete one UID plus PARENT-linked children per mode (R-L4-001, R-L5-007, R-L5-008, R-L5-009, R-L5-010, R-L5-011)."""
        delete_uids: set[str] = {uid}
        cascade_mode = self.policy.parent_delete_cascade_mode
        changed = cascade_mode == ParentDeleteCascadeMode.CASCADE_DELETE
        while changed:
            changed = False
            for comp in self.components:
                c_uid = comp.get("uid")
                if comp.get("type") == "VTIMEZONE" or not c_uid or c_uid in delete_uids:
                    continue
                if any(
                    rel.get("uid") in delete_uids and is_parent_relation(rel)
                    for rel in (comp.get("related_to") or ())
                ):
                    delete_uids.add(c_uid)
                    changed = True

        self.components = [
            c
            for c in self.components
            if c.get("type") == "VTIMEZONE" or c.get("uid") not in delete_uids
        ]
        if cascade_mode != ParentDeleteCascadeMode.DETACH_CHILDREN:
            return
        for comp in self.components:
            rels = comp.get("related_to") or []
            kept_rels = [
                r
                for r in rels
                if not (r.get("uid") in delete_uids and is_parent_relation(r))
            ]
            if len(kept_rels) != len(rels):
                comp["related_to"] = kept_rels
                self._bump_revision_metadata(comp, eff_now)

    def _delete_single_instance(
        self,
        recurring_segments: list[dict[str, Any]],
        standalone_overrides: list[dict[str, Any]],
        recurrence_id: str,
        eff_now: str,
    ) -> None:
        """Delete a single occurrence (Range=NONE) (R-L2-001, R-L2-002, R-L5-003)."""
        ref_seg = next((s for s in recurring_segments if s.get("dtstart")), None)
        ref_pt = (
            parse_temporal(ref_seg["dtstart"], "dtstart")
            if ref_seg is not None
            else None
        )
        existing_ov = self._find_override_for_rid(
            standalone_overrides, recurrence_id, ref_pt
        )
        target_seg = self._find_segment_for_rid(
            recurring_segments,
            recurrence_id,
            include_exdates=(existing_ov is not None),
        )
        if existing_ov is None and target_seg is None:
            raise StoreError(
                f"No active occurrence matching recurrence_id={recurrence_id!r} for single-instance delete"
            )
        if existing_ov is not None and existing_ov in self.components:
            self.components.remove(existing_ov)
        if target_seg is None:
            return

        pt_seg_start = parse_temporal(target_seg["dtstart"], "dtstart")
        pt_rid = align_rid_to_master(recurrence_id, pt_seg_start)
        canon_rid = format_canonical_rid(pt_rid)
        exdate_list = list(target_seg.get("exdate") or [])
        existing_ex_rids = {
            format_canonical_rid(align_rid_to_master(x, pt_seg_start))
            for x in exdate_list
        }
        if canon_rid not in existing_ex_rids:
            exdate_list.append(format_temporal_like(pt_rid.value, pt_seg_start))
            target_seg["exdate"] = exdate_list
            self._bump_revision_metadata(target_seg, eff_now)

    def _delete_this_and_future(
        self,
        recurring_segments: list[dict[str, Any]],
        standalone_overrides: list[dict[str, Any]],
        recurrence_id: str,
        eff_now: str,
    ) -> None:
        """Delete THIS_AND_FUTURE after the first occurrence: truncate this UID only (R-L3-003, R-L3-006..R-L3-008)."""
        target_seg = self._find_segment_for_rid(
            recurring_segments, recurrence_id, include_exdates=True
        )
        if target_seg is None:
            raise StoreError(
                f"No candidate occurrence matching recurrence_id={recurrence_id!r} for THIS_AND_FUTURE delete"
            )
        pt_seg_start = parse_temporal(target_seg["dtstart"], "dtstart")
        pt_split = align_rid_to_master(recurrence_id, pt_seg_start)
        split_cmp = pt_split.dt_utc_or_naive
        for ov, _ in self._collect_future_overrides(
            standalone_overrides, pt_seg_start, split_cmp
        ):
            self.components.remove(ov)
        has_prior_overrides = any(ov in self.components for ov in standalone_overrides)
        self._truncate_segment_before(
            target_seg,
            pt_split,
            pt_seg_start,
            split_cmp,
            eff_now,
            has_surviving_overrides=has_prior_overrides,
        )
        validate_component_state(target_seg)

    def delete(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str = "NONE",
        now: str | None = None,
    ) -> None:
        """Delete a whole series, single occurrence, or THIS_AND_FUTURE range."""
        with self._transaction():
            norm_range = normalize_range(recurrence_range)
            eff_now = canonical_utc_timestamp(now or DEFAULT_DTSTAMP, "now")
            assert eff_now is not None
            uid_comps, master_comp, recurring_segments, standalone_overrides = (
                self._partition_uid_components(uid)
            )
            if not uid_comps:
                raise StoreError(f"No component found with uid={uid!r}")
            self._reject_legacy_segments(uid_comps)
            if self._is_first_instance_split(recurrence_id, norm_range, master_comp):
                recurrence_id = None

            if recurrence_id is None:
                self._delete_whole_uid_and_children(uid, eff_now)
            elif norm_range == "NONE":
                self._delete_single_instance(
                    recurring_segments, standalone_overrides, recurrence_id, eff_now
                )
            else:
                self._delete_this_and_future(
                    recurring_segments, standalone_overrides, recurrence_id, eff_now
                )

    def edit(
        self,
        uid: str,
        patch: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str = "NONE",
        now: str | None = None,
        new_uid: str | None = None,
    ) -> None:
        """Edit a whole series, single occurrence, or THIS_AND_FUTURE range."""
        with self._transaction():
            if not isinstance(patch, dict):
                raise StoreError(f"patch must be a dict, got {patch!r}")
            norm_range = normalize_range(recurrence_range)
            validate_related_to(patch)
            for t_field in ("dtstart", "dtend", "due"):
                if patch.get(t_field) is not None:
                    canonical_temporal_str(patch[t_field], t_field)
            for u_field in ("completed", "dtstamp"):
                if patch.get(u_field) is not None:
                    canonical_utc_timestamp(patch[u_field], u_field)
            eff_now = canonical_utc_timestamp(
                patch.get("dtstamp") or now or DEFAULT_DTSTAMP, "dtstamp"
            )
            assert eff_now is not None

            uid_comps, master_comp, recurring_segments, standalone_overrides = (
                self._partition_uid_components(uid)
            )
            if not uid_comps:
                raise StoreError(f"No component found with uid={uid!r}")
            self._reject_legacy_segments(uid_comps)

            normalized_from_first_instance = False
            if self._is_first_instance_split(recurrence_id, norm_range, master_comp):
                recurrence_id = None
                normalized_from_first_instance = True

            if recurrence_id is None:
                self._edit_whole_series(
                    uid,
                    master_comp,
                    standalone_overrides,
                    patch,
                    normalized_from_first_instance,
                    eff_now,
                )
            elif norm_range == "NONE":
                self._edit_single_instance(
                    recurring_segments,
                    standalone_overrides,
                    patch,
                    recurrence_id,
                    eff_now,
                )
            else:
                self._edit_this_and_future(
                    recurring_segments,
                    standalone_overrides,
                    patch,
                    recurrence_id,
                    eff_now,
                    new_uid,
                )

    @staticmethod
    def _build_timeline_entry(
        uid: str,
        rid_key: str,
        pt_occ: ParsedTemporal,
        dur: ParsedDuration | datetime.timedelta | None,
        src_comp: dict[str, Any],
        is_recurring_series: bool,
    ) -> dict[str, Any]:
        """Build a complete canonical timeline occurrence dictionary."""
        is_todo = src_comp["type"] == "VTODO"
        end_key = "due" if is_todo else "dtend"
        end_val: str | None = None
        if (
            src_comp.get(end_key) is not None or src_comp.get("duration") is not None
        ) and dur is not None:
            end_val = format_temporal_like(
                add_temporal_duration(pt_occ.value, dur, min_days=1),
                pt_occ,
                use_ical_prop=None,
            )
        item: dict[str, Any] = {
            "type": src_comp["type"],
            "uid": uid,
            "recurrence_id": rid_key
            if is_recurring_series
            else src_comp.get("recurrence_id"),
            "summary": src_comp.get("summary"),
            "dtstart": format_temporal_like(pt_occ.value, pt_occ, use_ical_prop=None),
            end_key: end_val,
            "duration": src_comp.get("duration"),
            "sequence": src_comp.get("sequence"),
            "dtstamp": src_comp.get("dtstamp"),
            "created": src_comp.get("created"),
            "last_modified": src_comp.get("last_modified"),
        }
        if is_todo:
            item["status"] = src_comp.get("status")
            item["completed"] = src_comp.get("completed")
        item["related_to"] = copy.deepcopy(src_comp.get("related_to") or [])
        for k, v in src_comp.items():
            if k not in CORE_COMPONENT_KEYS:
                item[k] = copy.deepcopy(v)
        return item

    def _expand_uid_occurrences(
        self, u_comps: list[dict[str, Any]]
    ) -> tuple[
        dict[
            str,
            tuple[
                ParsedTemporal,
                ParsedDuration | datetime.timedelta | None,
                dict[str, Any],
            ],
        ],
        bool,
    ]:
        """Expand recurring segments and apply standalone overrides for a single UID."""
        masters = [c for c in u_comps if c.get("recurrence_id") is None]
        future_overrides = [
            c
            for c in u_comps
            if c.get("recurrence_id") is not None
            and c.get("recurrence_id_range") == "THISANDFUTURE"
            and not c.get("rrule")
            and not c.get("rdate")
        ]
        future_recurring = [
            c
            for c in u_comps
            if c.get("recurrence_id") is not None
            and c.get("recurrence_id_range") == "THISANDFUTURE"
            and (c.get("rrule") or c.get("rdate"))
        ]
        ambiguous_rid_rrule = [
            c
            for c in u_comps
            if c.get("recurrence_id") is not None
            and c.get("recurrence_id_range") != "THISANDFUTURE"
            and c.get("rrule")
        ]
        legacy_rdate_segments = [
            c
            for c in u_comps
            if c.get("recurrence_id") is not None
            and c.get("recurrence_id_range") != "THISANDFUTURE"
            and not c.get("rrule")
            and c.get("rdate")
        ]
        standalone_overrides = [
            c
            for c in u_comps
            if c.get("recurrence_id") is not None
            and c.get("recurrence_id_range") != "THISANDFUTURE"
            and not c.get("rrule")
            and not c.get("rdate")
        ]
        is_recurring_series = bool(
            any(c.get("rrule") or c.get("rdate") for c in u_comps)
            or standalone_overrides
            or future_overrides
        )
        expanded_map: dict[
            str,
            tuple[
                ParsedTemporal,
                ParsedDuration | datetime.timedelta | None,
                dict[str, Any],
            ],
        ] = {}
        slot_pts: dict[str, ParsedTemporal] = {}
        seg_candidates: list[tuple[ParsedTemporal, set[str]]] = []
        future_rec_bounds: list[tuple[dict[str, Any], ParsedTemporal]] = [
            (fc, parse_temporal(fc["recurrence_id"], "recurrence_id"))
            for fc in future_recurring
        ]
        master_pts: list[ParsedTemporal] = []

        def _expand_segment(rc: dict[str, Any], *, is_master: bool) -> None:
            if not rc.get("dtstart"):
                return
            pt_rc = parse_temporal(rc["dtstart"], "dtstart")
            rc_cutoff = future_recurring_cutoff(rc, pt_rc, future_rec_bounds)
            cand_rids = {
                rid
                for rid, _, _ in expand_component_candidates(rc, include_exdates=True)
            }
            seg_candidates.append((pt_rc, cand_rids))
            for rid_str, pt_occ, dur in expand_component_candidates(
                rc, include_exdates=False
            ):
                if rc_cutoff is not None and pt_occ.dt_utc_or_naive >= rc_cutoff:
                    continue
                expanded_map[rid_str] = (pt_occ, dur, rc)
                slot_pts[rid_str] = pt_occ
                if is_master:
                    master_pts.append(pt_occ)

        for rc in masters:
            _expand_segment(rc, is_master=True)

        # Disambiguate non-THISANDFUTURE components carrying RECURRENCE-ID + RRULE
        # (R-L3-009): if a master still emits an occurrence at or after RECURRENCE-ID,
        # treat it as a single-instance override with a stray RRULE; otherwise expand
        # it as a legacy shared-UID split segment.
        master_ref = seg_candidates[0][0] if seg_candidates else None
        legacy_segments: list[dict[str, Any]] = list(legacy_rdate_segments)
        for comp in ambiguous_rid_rrule:
            pt_raw = parse_temporal(comp["recurrence_id"], "recurrence_id")
            pt_rid = (
                align_rid_to_master(comp["recurrence_id"], master_ref)
                if master_ref is not None and pt_raw.is_date == master_ref.is_date
                else pt_raw
            )
            if any(
                pt.is_date == pt_rid.is_date
                and pt.dt_utc_or_naive >= pt_rid.dt_utc_or_naive
                for pt in master_pts
            ):
                standalone_overrides.append(comp)
            else:
                legacy_segments.append(comp)

        for rc in (*legacy_segments, *future_recurring):
            _expand_segment(rc, is_master=False)

        recurring_comps = [*masters, *legacy_segments, *future_recurring]

        # Apply RANGE=THISANDFUTURE overrides (R-L3-011) in chronological boundary
        # order (higher sequence / later component wins ties), shifting all subsequent
        # generated occurrences while leaving separate standalone overrides intact.
        if future_overrides:
            ref_pt = seg_candidates[0][0] if seg_candidates else None
            indexed_future: list[
                tuple[datetime.datetime, int, int, ParsedTemporal, dict[str, Any]]
            ] = []
            for idx, ov in enumerate(future_overrides):
                pt_raw = parse_temporal(ov["recurrence_id"], "recurrence_id")
                pt_bound = (
                    align_rid_to_master(ov["recurrence_id"], ref_pt)
                    if ref_pt is not None and pt_raw.is_date == ref_pt.is_date
                    else pt_raw
                )
                indexed_future.append(
                    (
                        pt_bound.dt_utc_or_naive,
                        int(ov.get("sequence") or 0),
                        idx,
                        pt_bound,
                        ov,
                    )
                )
            indexed_future.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
            for bound_instant, _, _, pt_bound, ov in indexed_future:
                pt_ov_start = parse_temporal(ov["dtstart"], "dtstart")
                ov_dur = compute_component_duration(ov)
                matched_any = False
                for rid_str, pt_slot in list(slot_pts.items()):
                    if pt_slot.is_date != pt_bound.is_date:
                        continue
                    if pt_slot.dt_utc_or_naive >= bound_instant:
                        matched_any = True
                        shifted = shift_this_and_future_temporal(
                            pt_slot, pt_bound, pt_ov_start
                        )
                        expanded_map[rid_str] = (shifted, ov_dur, ov)
                if not matched_any and not recurring_comps:
                    expanded_map[format_canonical_rid(pt_bound)] = (
                        pt_ov_start,
                        ov_dur,
                        ov,
                    )

        for ov in standalone_overrides:
            pt_ov_raw = parse_temporal(ov["recurrence_id"], "recurrence_id")
            owner_pt = next(
                (
                    pt_rc
                    for pt_rc, cand_rids in seg_candidates
                    if pt_ov_raw.is_date == pt_rc.is_date
                    and format_canonical_rid(
                        align_rid_to_master(ov["recurrence_id"], pt_rc)
                    )
                    in cand_rids
                ),
                seg_candidates[0][0] if seg_candidates else None,
            )
            pt_rid = (
                align_rid_to_master(ov["recurrence_id"], owner_pt)
                if owner_pt is not None and pt_ov_raw.is_date == owner_pt.is_date
                else pt_ov_raw
            )
            expanded_map[format_canonical_rid(pt_rid)] = (
                parse_temporal(ov["dtstart"], "dtstart"),
                compute_component_duration(ov),
                ov,
            )
        return expanded_map, is_recurring_series

    def expand_timeline(self) -> list[dict[str, Any]]:
        """Expand all stored VEVENT and VTODO components into a chronologically sorted timeline."""
        comps_by_uid: dict[str, list[dict[str, Any]]] = {}
        for comp in self.components:
            if comp.get("type") != "VTIMEZONE" and (uid := comp.get("uid")):
                comps_by_uid.setdefault(uid, []).append(comp)

        all_occurrences: list[tuple[datetime.datetime, int, dict[str, Any]]] = []
        serial_idx = 0
        for uid, u_comps in comps_by_uid.items():
            expanded_map, is_recurring_series = self._expand_uid_occurrences(u_comps)
            for rid_key, (pt_occ, dur, src_comp) in expanded_map.items():
                item = self._build_timeline_entry(
                    uid, rid_key, pt_occ, dur, src_comp, is_recurring_series
                )
                serial_idx += 1
                all_occurrences.append((pt_occ.dt_utc_or_naive, serial_idx, item))

        all_occurrences.sort(
            key=lambda t: (
                t[0],
                t[2].get("uid", ""),
                t[2].get("recurrence_id") or "",
                t[1],
            )
        )
        return [item for _, _, item in all_occurrences]
