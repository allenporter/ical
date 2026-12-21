"""Compliance & Differential Test Bridge Between ical's Store and the Clean-Room Spec.

Provides:
- `ICAL_POLICY`: the locked 5-axis `PolicyConfig` that `ical`'s `EventStore` and
  `TodoStore` target.
- `IcalStoreBackend`: a `StoreBackend` implementation wrapping `ical.Calendar`,
  `EventStore`, and `TodoStore` so `CheckedStore(store_factory=IcalStoreBackend)`
  can verify all 29 `I-*` invariants (component, calendar, transition, atomicity,
  and permutation order-independence) directly against `ical`.
- Scenario execution and differential comparison helpers against
  `ReferenceStore(policy=ICAL_POLICY)` and `.ics` serialization round-trip.
"""

from __future__ import annotations

import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import StoreError as IcalStoreError
from ical.recur_adapter import merge_and_expand_items
from ical.store import EventStore, TodoStore
from ical.timezone import Timezone
from ical.todo import Todo, TodoStatus
from ical.types import Period, Range, Recur, RecurrenceId, RelatedTo, RelationshipType
from ical.types.duration import DurationEncoder

from .invariant_harness import CheckedStore
from .oracle_canonical import DEFAULT_DTSTAMP
from .oracle_duration import parse_rfc5545_duration
from .oracle_policy import (
    ParentDeleteCascadeMode,
    PolicyConfig,
    SeriesEditOverrideMode,
    SeriesRescheduleExceptionMode,
    SingleEditExdateMode,
    SplitFutureOverrideMode,
    StoreError as OracleStoreError,
    is_policy_compatible,
)
from .oracle_temporal import (
    ParsedTemporal,
    format_canonical_rid,
    format_stored_rid,
    parse_temporal,
)
from .reference_oracle import ReferenceStore
from .scenario_runner import (
    _project_components,
    _project_timeline,
    dispatch_scenario_operation,
)
from .schema import (
    RULES_DIR,
    effective_scenario_modes,
    load_all_scenarios,
    load_rules_from_path,
)

# Locked target policy for ical's EventStore / TodoStore.
ICAL_POLICY = PolicyConfig(
    series_edit_override_mode=SeriesEditOverrideMode.MASTER_ONLY,
    single_edit_exdate_mode=SingleEditExdateMode.RFC_OVERRIDE_ONLY,
    series_reschedule_exception_mode=SeriesRescheduleExceptionMode.PRUNE_INVALID,
    split_future_override_mode=SplitFutureOverrideMode.DISCARD,
    parent_delete_cascade_mode=ParentDeleteCascadeMode.CASCADE_DELETE,
)

# Only ical's public StoreError counts as an expected store rejection.
# Never include ValueError here, or bridge-side parsing bugs would be masked.
ICAL_ERROR_TYPES: tuple[type[Exception], ...] = (IcalStoreError,)


def parse_dt_for_ical(
    raw: str | None, field_name: str = ""
) -> datetime.date | datetime.datetime | None:
    """Parse a spec temporal string into a Python date or datetime for ical models."""
    return None if raw is None else parse_temporal(raw, field_name).value


def parse_rid_for_ical(
    raw: str | None,
    recurrence_range: str | None = None,
) -> RecurrenceId | None:
    """Parse a spec recurrence_id string into an ical RecurrenceId preserving TZID and RANGE."""
    if raw is None:
        return None
    pt = parse_temporal(raw, "recurrence_id")
    rid = RecurrenceId.__parse_property_value__(pt.value)
    if recurrence_range is not None:
        return RecurrenceId(
            str(rid),
            tzinfo=rid.tzinfo,
            range=parse_range_for_ical(recurrence_range),
        )
    return rid


def parse_rrule_for_ical(raw: str | None) -> Recur | None:
    """Parse an RRULE string into an ical Recur model."""
    return None if raw is None else Recur.from_rrule(raw)


def parse_range_for_ical(raw_range: str | None) -> Range:
    """Convert a spec range string into an ical Range enum (rejecting unknown values)."""
    if raw_range is None:
        return Range.NONE
    if raw_range in Range.__members__:
        return Range[raw_range]
    return Range(raw_range)


def parse_related_to_for_ical(raw_list: list[dict[str, Any]] | None) -> list[RelatedTo]:
    """Convert spec related_to dicts into ical RelatedTo objects."""
    result: list[RelatedTo] = []
    for rel in raw_list or []:
        reltype_str = rel.get("reltype", "PARENT")
        try:
            reltype: Any = RelationshipType(reltype_str)
        except ValueError:
            reltype = reltype_str
        result.append(RelatedTo(uid=rel["uid"], reltype=reltype))
    return result


def _is_todo_dict(comp: dict[str, Any], default_type: str | None = None) -> bool:
    """Resolve whether a spec component dict represents a VTODO or VEVENT."""
    ctype = comp.get("type") or default_type
    if ctype == "VTODO":
        return True
    if ctype == "VEVENT":
        return False
    if ctype is not None:
        raise ValueError(f"Unsupported component type: {ctype!r}")
    return any(k in comp for k in ("due", "status", "completed"))


def dict_to_ical_component(  # pylint: disable=too-many-branches
    comp: dict[str, Any],
    *,
    is_todo: bool,
    for_patch: bool = False,
) -> Event | Todo:
    """Build an ical Event or Todo from a spec component or edit-patch dictionary."""
    kwargs: dict[str, Any] = {}

    for str_key in ("uid", "summary", "location", "description", "sequence"):
        if str_key in comp and (str_key != "uid" or comp["uid"] is not None):
            kwargs[str_key] = comp[str_key]

    if "recurrence_id" in comp:
        if comp["recurrence_id"] is None and comp.get("recurrence_id_range") not in (
            None,
            "NONE",
        ):
            raise ValueError(
                f"recurrence_id_range {comp['recurrence_id_range']!r} requires recurrence_id"
            )
        kwargs["recurrence_id"] = parse_rid_for_ical(
            comp["recurrence_id"],
            recurrence_range=comp.get("recurrence_id_range"),
        )

    for dt_key in (
        "dtstart",
        "created",
        "last_modified",
        "due" if is_todo else "dtend",
        "completed",
    ):
        if dt_key in comp and (is_todo or dt_key != "completed"):
            kwargs[dt_key] = parse_dt_for_ical(comp[dt_key], dt_key)

    if "duration" in comp:
        raw_dur = comp["duration"]
        kwargs["duration"] = (
            None if raw_dur is None else parse_rfc5545_duration(raw_dur).delta
        )

    if is_todo and "status" in comp:
        kwargs["status"] = (
            None if comp["status"] is None else TodoStatus(comp["status"])
        )

    if "rrule" in comp:
        kwargs["rrule"] = parse_rrule_for_ical(comp["rrule"])

    for list_key in ("rdate", "exdate"):
        if list_key in comp:
            kwargs[list_key] = [
                parse_dt_for_ical(x, list_key) for x in (comp[list_key] or [])
            ]

    if "dtstamp" in comp:
        kwargs["dtstamp"] = parse_dt_for_ical(comp["dtstamp"], "dtstamp")
    elif not for_patch:
        kwargs["dtstamp"] = parse_dt_for_ical(DEFAULT_DTSTAMP, "dtstamp")

    if "related_to" in comp:
        kwargs["related_to"] = parse_related_to_for_ical(comp["related_to"])

    return (Todo if is_todo else Event)(**kwargs)


def _pt_from_ical_dt(val: datetime.date | datetime.datetime) -> ParsedTemporal:
    """Convert an ical date/datetime to a canonical ParsedTemporal without fixups."""
    if isinstance(val, datetime.datetime):
        if val.tzinfo is None:
            return ParsedTemporal(val.isoformat(), val, False, "FLOATING")
        if val.tzinfo == datetime.UTC or str(val.tzinfo) == "UTC":
            utc_val = val.astimezone(datetime.UTC)
            return ParsedTemporal(
                utc_val.strftime("%Y-%m-%dT%H:%M:%SZ"), utc_val, False, "UTC"
            )
        if isinstance(val.tzinfo, datetime.timezone):
            return ParsedTemporal(val.isoformat(), val, False, "OFFSET")
        tzid = str(val.tzinfo)
        # Format verbatim (no .astimezone() roundtrip) so non-existent
        # spring-forward DST gap datetimes are never silently masked.
        raw_str = f"{val.isoformat()}[{tzid}]"
        return ParsedTemporal(raw_str, val, False, "TZID", tzid=tzid)
    return ParsedTemporal(val.isoformat(), val, True, "DATE")


def format_ical_dt(val: datetime.date | datetime.datetime | None) -> str | None:
    """Format an ical date/datetime into canonical spec temporal form."""
    if val is None:
        return None
    return _pt_from_ical_dt(val).raw


def format_ical_rid(
    rid: str | None,
    *,
    stored: bool = True,
) -> str | None:
    """Format an ical RecurrenceId into canonical stored or timeline slot string."""
    if rid is None:
        return None
    val = RecurrenceId.to_value(rid)
    pt = _pt_from_ical_dt(val)
    return format_stored_rid(pt) if stored else format_canonical_rid(pt)


def format_ical_rrule(rrule: Recur | None) -> str | None:
    """Format an ical Recur object into an RFC 5545 RRULE string verbatim (no fixups)."""
    if rrule is None:
        return None
    return rrule.as_rrule_str()


def _serialize_related_to(comp: Event | Todo) -> list[dict[str, str]]:
    return [
        {
            "uid": rel.uid,
            "reltype": (
                rel.reltype.value
                if isinstance(rel.reltype, RelationshipType)
                else str(rel.reltype)
            ),
        }
        for rel in (comp.related_to or [])
    ]


def serialize_ical_component(
    comp: Event | Todo,
    *,
    timeline: bool = False,
) -> dict[str, Any]:
    """Serialize an ical Event or Todo into a canonical spec dictionary."""
    if isinstance(comp, Todo):
        end_key = "due"
        if (
            timeline
            and comp.due is None
            and comp.dtstart is not None
            and comp.duration is not None
        ):
            end_val = format_ical_dt(comp.dtstart + comp.duration)
        else:
            end_val = format_ical_dt(comp.due)
    else:
        end_key = "dtend"
        end_val = format_ical_dt(
            comp.end
            if (timeline and comp.dtend is None and comp.duration is not None)
            else comp.dtend
        )
    dur_val = (
        DurationEncoder.__encode_property_json__(comp.duration)
        if comp.duration is not None
        else None
    )
    out: dict[str, Any] = {
        "type": "VTODO" if isinstance(comp, Todo) else "VEVENT",
        "uid": comp.uid,
        "recurrence_id": format_ical_rid(comp.recurrence_id, stored=not timeline),
        "summary": comp.summary,
        "dtstart": format_ical_dt(comp.dtstart),
        end_key: end_val,
        "duration": dur_val,
    }
    if not timeline:
        if comp.recurrence_id is not None and comp.recurrence_id.range != Range.NONE:
            out["recurrence_id_range"] = (
                comp.recurrence_id.range.value
                if isinstance(comp.recurrence_id.range, Range)
                else str(comp.recurrence_id.range)
            )
        out["rrule"] = format_ical_rrule(comp.rrule)
        out["rdate"] = [
            format_ical_dt(it.start if isinstance(it, Period) else it)
            for it in (comp.rdate or [])
        ]
        out["exdate"] = [format_ical_dt(it) for it in (comp.exdate or [])]
    out["sequence"] = comp.sequence
    out["dtstamp"] = format_ical_dt(comp.dtstamp)
    out["created"] = format_ical_dt(comp.created)
    out["last_modified"] = format_ical_dt(comp.last_modified)
    if isinstance(comp, Todo):
        out["status"] = comp.status.value if comp.status is not None else None
        out["completed"] = format_ical_dt(comp.completed)
    out["related_to"] = _serialize_related_to(comp)
    if comp.location is not None:
        out["location"] = comp.location
    if comp.description is not None:
        out["description"] = comp.description
    return out


def serialize_ical_calendar(cal: Calendar) -> list[dict[str, Any]]:
    """Serialize a Calendar's timezones, events, and todos into canonical spec dicts."""
    result: list[dict[str, Any]] = [
        {"type": "VTIMEZONE", "tz_id": tz.tz_id} for tz in cal.timezones
    ]
    result.extend(serialize_ical_component(ev) for ev in cal.events)
    result.extend(serialize_ical_component(td) for td in cal.todos)
    return result


def expand_ical_timeline(cal: Calendar) -> list[dict[str, Any]]:
    """Expand all Calendar events and todos into canonical spec timeline dicts."""
    occurrences: list[Event | Todo] = []
    if cal.events:
        occurrences.extend(cal.timeline)
    if cal.todos:
        occurrences.extend(
            s.item for s in merge_and_expand_items(cal.todos, ZoneInfo("UTC"))
        )
    entries = [serialize_ical_component(occ, timeline=True) for occ in occurrences]
    if cal.events and cal.todos:
        entries.sort(
            key=lambda item: (
                parse_temporal(item["dtstart"], "dtstart").dt_utc_or_naive
                if item.get("dtstart")
                else datetime.datetime.min,
                item.get("uid") or "",
                item.get("recurrence_id") or "",
            )
        )
    return entries


def roundtrip_ical_calendar(cal: Calendar) -> Calendar:
    """Serialize a Calendar to ICS text and parse it back."""
    ics_text = IcsCalendarStream.calendar_to_ics(cal)
    return IcsCalendarStream.calendar_from_ics(ics_text)


def _register_initial_vtimezones(cal: Calendar, comp: Event | Todo) -> None:
    """Register VTIMEZONEs for TZIDs in initial_components (mirroring ReferenceStore)."""
    seen = {tz.tz_id for tz in cal.timezones}
    candidates: list[Any] = [comp.dtstart]
    if isinstance(comp, Event):
        candidates.append(comp.dtend)
    else:
        candidates.append(comp.due)
    if comp.recurrence_id is not None:
        candidates.append(RecurrenceId.to_value(comp.recurrence_id))
    candidates.extend(comp.rdate or ())
    candidates.extend(comp.exdate or ())
    for val in candidates:
        dt = val.start if isinstance(val, Period) else val
        if (
            isinstance(dt, datetime.datetime)
            and dt.tzinfo is not None
            and not isinstance(dt.tzinfo, datetime.timezone)
        ):
            tzid = str(dt.tzinfo)
            if tzid != "UTC" and tzid not in seen:
                cal.timezones.append(Timezone.from_tzif(tzid))
                seen.add(tzid)


def setup_ical_calendar(initial_components: list[dict[str, Any]]) -> Calendar:
    """Initialize an ical Calendar from spec initial_components."""
    cal = Calendar()
    for comp_dict in initial_components:
        if comp_dict.get("type") == "VTIMEZONE":
            tz_id = comp_dict["tz_id"]
            if not any(tz.tz_id == tz_id for tz in cal.timezones):
                cal.timezones.append(Timezone.from_tzif(tz_id))
            continue
        comp_obj = dict_to_ical_component(comp_dict, is_todo=_is_todo_dict(comp_dict))
        if isinstance(comp_obj, Todo):
            cal.todos.append(comp_obj)
        else:
            cal.events.append(comp_obj)
        _register_initial_vtimezones(cal, comp_obj)
    return cal


def _make_dtstamp_fn(now_str: str | None) -> Any:
    raw = now_str or DEFAULT_DTSTAMP
    dt = parse_dt_for_ical(raw, "dtstamp")
    assert isinstance(dt, datetime.datetime)
    return lambda: dt


class IcalStoreBackend:
    """`StoreBackend` adapter wrapping `ical`'s `Calendar` + `EventStore`/`TodoStore`.

    Compatible with `CheckedStore(store_factory=IcalStoreBackend)` and
    `dispatch_scenario_operation(backend, op_dict)`.
    """

    def __init__(self, initial_components: list[dict[str, Any]] | None = None) -> None:
        self.calendar = setup_ical_calendar(initial_components or [])

    @property
    def components(self) -> list[dict[str, Any]]:
        """Return canonical spec component dicts reflecting current Calendar state."""
        return serialize_ical_calendar(self.calendar)

    @components.setter
    def components(self, _value: list[dict[str, Any]]) -> None:
        raise AttributeError("IcalStoreBackend.components is computed from Calendar")

    def _store(self, *, is_todo: bool, now: str | None) -> EventStore | TodoStore:
        dtstamp_fn = _make_dtstamp_fn(now)
        if is_todo:
            return TodoStore(self.calendar, dtstamp_fn=dtstamp_fn)
        return EventStore(self.calendar, dtstamp_fn=dtstamp_fn)

    def _uid_is_todo(self, uid: str) -> bool:
        if any(t.uid == uid for t in self.calendar.todos):
            return True
        if any(e.uid == uid for e in self.calendar.events):
            return False
        return bool(self.calendar.todos and not self.calendar.events)

    def add(
        self,
        item: dict[str, Any],
        default_type: str | None = None,
        now: str = DEFAULT_DTSTAMP,
    ) -> dict[str, Any]:
        """Add a component to EventStore or TodoStore."""
        item_dict = dict(item)
        if default_type and "type" not in item_dict:
            item_dict["type"] = default_type
        is_todo = _is_todo_dict(item_dict, default_type=default_type)
        now_eff = now or item_dict.get("dtstamp") or DEFAULT_DTSTAMP
        if "dtstamp" not in item_dict:
            item_dict["dtstamp"] = now_eff
        comp_obj = dict_to_ical_component(item_dict, is_todo=is_todo)
        input_before = comp_obj.model_dump()
        dtstamp_fn = _make_dtstamp_fn(now_eff)
        try:
            if isinstance(comp_obj, Todo):
                added: Event | Todo = TodoStore(
                    self.calendar, dtstamp_fn=dtstamp_fn
                ).add(comp_obj)
            else:
                added = EventStore(self.calendar, dtstamp_fn=dtstamp_fn).add(comp_obj)
        finally:
            assert comp_obj.model_dump() == input_before, (
                "Store.add mutated caller's input component in place"
            )
        return serialize_ical_component(added)

    def edit(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        uid: str,
        patch: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str = "NONE",
        now: str | None = None,
        new_uid: str | None = None,
    ) -> None:
        """Edit a component or recurrence scope in EventStore or TodoStore."""
        patch_dict = dict(patch or {})
        is_todo = self._uid_is_todo(uid)
        now_eff = now or patch_dict.get("dtstamp") or DEFAULT_DTSTAMP
        if "dtstamp" not in patch_dict:
            patch_dict["dtstamp"] = now_eff
        if new_uid is not None:
            patch_dict["uid"] = new_uid
        patch_obj = dict_to_ical_component(patch_dict, is_todo=is_todo, for_patch=True)
        patch_before = patch_obj.model_dump()
        dtstamp_fn = _make_dtstamp_fn(now_eff)
        rid = parse_rid_for_ical(recurrence_id)
        rec_range = parse_range_for_ical(recurrence_range)
        try:
            if isinstance(patch_obj, Todo):
                TodoStore(self.calendar, dtstamp_fn=dtstamp_fn).edit(
                    uid=uid,
                    item=patch_obj,
                    recurrence_id=rid,
                    recurrence_range=rec_range,
                )
            else:
                EventStore(self.calendar, dtstamp_fn=dtstamp_fn).edit(
                    uid=uid,
                    item=patch_obj,
                    recurrence_id=rid,
                    recurrence_range=rec_range,
                )
        finally:
            assert patch_obj.model_dump() == patch_before, (
                "Store.edit mutated caller's input patch in place"
            )

    def delete(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str = "NONE",
        now: str | None = None,
    ) -> None:
        """Delete a component or recurrence scope in EventStore or TodoStore."""
        is_todo = self._uid_is_todo(uid)
        store = self._store(is_todo=is_todo, now=now)
        rid = parse_rid_for_ical(recurrence_id)
        store.delete(
            uid=uid,
            recurrence_id=rid,
            recurrence_range=parse_range_for_ical(recurrence_range),
        )

    def expand_timeline(self) -> list[dict[str, Any]]:
        """Expand the Calendar timeline into canonical spec occurrence dicts."""
        return expand_ical_timeline(self.calendar)

    def roundtrip_ics(self) -> Calendar:
        """Round-trip the Calendar through ICS serialization and parsing."""
        return roundtrip_ical_calendar(self.calendar)


def make_checked_ical_store(
    initial_components: list[dict[str, Any]] | None = None,
    *,
    legacy_input: bool = False,
    strict: bool = False,
) -> CheckedStore:
    """Create a `CheckedStore` wrapping `IcalStoreBackend` under `ICAL_POLICY`."""
    return CheckedStore(
        initial_components,
        policy=ICAL_POLICY,
        legacy_input=legacy_input,
        strict=strict,
        store_factory=IcalStoreBackend,
        error_types=ICAL_ERROR_TYPES,
    )


def ical_compatible_scenarios() -> list[tuple[str, int, str, dict[str, Any]]]:
    """Return all rule scenarios compatible with `ICAL_POLICY`."""
    rules_by_id = {r.id: r for r in load_rules_from_path(RULES_DIR)}
    result: list[tuple[str, int, str, dict[str, Any]]] = []
    for rule_id, idx, name, scen in load_all_scenarios():
        rule = rules_by_id[rule_id]
        eff_modes = effective_scenario_modes(rule, rule.scenarios[idx])
        if is_policy_compatible(ICAL_POLICY, eff_modes):
            result.append((rule_id, idx, name, scen))
    return result


def execute_scenario_on_ical(
    scenario: dict[str, Any],
) -> tuple[IcalStoreBackend, list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute a declarative scenario on `IcalStoreBackend` and return projected results."""
    init_comps = scenario.get("initial_components", [])
    op_dict = scenario.get("operation", {})
    backend = IcalStoreBackend(init_comps)

    expect_error = op_dict.get("expect_error")
    if expect_error:
        try:
            dispatch_scenario_operation(backend, op_dict)
        except ICAL_ERROR_TYPES:
            pass
        else:
            raise AssertionError(
                f"Expected store error ({expect_error!r}), but ical store succeeded"
            )
    else:
        dispatch_scenario_operation(backend, op_dict)

    projected_comps = _project_components(
        backend.components, scenario.get("expected_components")
    )
    projected_tl = _project_timeline(
        backend.expand_timeline(), scenario.get("expected_timeline")
    )
    return backend, projected_comps, projected_tl


def execute_scenario_on_both(
    scenario: dict[str, Any],
) -> tuple[IcalStoreBackend, ReferenceStore]:
    """Execute a scenario on both `IcalStoreBackend` and `ReferenceStore(policy=ICAL_POLICY)`."""
    init_comps = scenario.get("initial_components", [])
    op_dict = scenario.get("operation", {})
    backend = IcalStoreBackend(init_comps)
    oracle = ReferenceStore(init_comps, policy=ICAL_POLICY)

    expect_error = op_dict.get("expect_error")
    if expect_error:
        try:
            dispatch_scenario_operation(backend, op_dict)
        except ICAL_ERROR_TYPES:
            pass
        else:
            raise AssertionError(
                f"Expected store error ({expect_error!r}), but ical store succeeded"
            )
        try:
            dispatch_scenario_operation(oracle, op_dict)
        except OracleStoreError:
            pass
        else:
            raise AssertionError(
                f"Expected ReferenceStore StoreError ({expect_error!r}), but oracle succeeded"
            )
    else:
        dispatch_scenario_operation(backend, op_dict)
        dispatch_scenario_operation(oracle, op_dict)
    return backend, oracle
