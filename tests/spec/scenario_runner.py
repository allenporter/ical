"""Declarative Scenario Loader, Runner, and Assertion Projection Layer for Spec Vectors.

Loads compact layer-grouped scenarios from `tests/spec/scenarios/L1..L5.json`, executes
their operations against the clean-room `ReferenceStore` (using
`policy_from_modes(scenario.get("modes"))` when `policy` is omitted), and projects
canonical complete store/timeline outputs onto the concise field subsets asserted in
each scenario.
"""

from __future__ import annotations

import pathlib
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from .checks.harness import StoreBackend
from .operation_schema import scenario_operations, validate_operation_dict
from .oracle.canonical import DEFAULT_DTSTAMP
from .oracle.policy import PolicyConfig, StoreError, policy_from_modes
from .oracle.temporal import (
    ParsedTemporal,
    align_rid_to_master,
    format_canonical_rid,
    format_temporal_like,
    parse_temporal,
    temporal_class,
)
from .oracle.store import ReferenceStore

SCENARIOS_DIR = pathlib.Path(__file__).resolve().parent / "scenarios"

_TEMPORAL_SCALAR_KEYS = frozenset(
    {"dtstart", "dtend", "due", "dtstamp", "created", "last_modified", "completed"}
)


class ScenarioVector(BaseModel):
    """Self-contained declarative spec scenario stored in `scenarios/L*.json`."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    name: str
    description: str
    modes: dict[str, str] = Field(default_factory=dict)
    legacy_input: bool = False
    initial_components: list[dict[str, Any]]
    operation: dict[str, Any] | None = None
    operations: list[dict[str, Any]] | None = None
    expected_components: list[dict[str, Any]] | None = None
    expected_timeline: list[dict[str, Any]]

    @field_validator("operation")
    @classmethod
    def _check_operation_schema(
        cls, val: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        return validate_operation_dict(val) if val is not None else None

    @field_validator("operations")
    @classmethod
    def _check_operations_schema(
        cls, val: list[dict[str, Any]] | None
    ) -> list[dict[str, Any]] | None:
        if val is None:
            return None
        if not val:
            raise ValueError("operations must contain at least one step")
        validated = [validate_operation_dict(step) for step in val]
        if len(validated) > 1 and any(step.get("op") == "expand" for step in validated):
            raise ValueError("'expand' is not allowed inside multi-step operations")
        return validated

    @model_validator(mode="after")
    def _check_scenario_contract(self) -> ScenarioVector:
        if (self.operation is None) == (self.operations is None):
            raise ValueError("Specify exactly one of 'operation' or 'operations'")
        ops = self.operations if self.operations is not None else [self.operation]
        if self.expected_components is None and not (
            len(ops) == 1 and ops[0] is not None and ops[0].get("op") == "expand"
        ):
            raise ValueError("expected_components may only be null for op='expand'")
        policy_from_modes(self.modes)
        return self


_SCENARIO_LIST_ADAPTER = TypeAdapter(list[ScenarioVector])


def load_scenarios(
    scenarios_dir: pathlib.Path = SCENARIOS_DIR,
) -> list[tuple[str, int, str, dict[str, Any]]]:
    """Load all `(rule_id, scenario_idx, scenario_name, scenario_dict)` tuples from `scenarios/`."""
    scenarios: list[tuple[str, int, str, dict[str, Any]]] = []
    idx_by_rule: dict[str, int] = {}
    for child in sorted(scenarios_dir.glob("*.json")):
        for scen in _SCENARIO_LIST_ADAPTER.validate_json(
            child.read_text(encoding="utf-8")
        ):
            idx = idx_by_rule.get(scen.rule_id, 0)
            idx_by_rule[scen.rule_id] = idx + 1
            scenarios.append(
                (
                    scen.rule_id,
                    idx,
                    scen.name,
                    scen.model_dump(exclude={"rule_id"}),
                )
            )
    return scenarios


def _dispatch_delete(store: StoreBackend, op: dict[str, Any]) -> None:
    store.delete(
        uid=op["uid"],
        recurrence_id=op.get("recurrence_id"),
        recurrence_range=op.get("range") or "NONE",
        now=op.get("now"),
    )


def _dispatch_edit(store: StoreBackend, op: dict[str, Any]) -> None:
    store.edit(
        uid=op["uid"],
        patch=op.get("patch", {}),
        recurrence_id=op.get("recurrence_id"),
        recurrence_range=op.get("range") or "NONE",
        now=op.get("now"),
        new_uid=op.get("new_uid"),
    )


def dispatch_scenario_operation(store: StoreBackend, op_dict: dict[str, Any]) -> None:
    """Dispatch a single atomic declarative scenario operation to a store."""
    op_type = op_dict.get("op")
    if op_type == "add":
        store.add(
            op_dict["item"],
            default_type=op_dict["item"].get("type"),
            now=op_dict.get("now") or DEFAULT_DTSTAMP,
        )
    elif op_type == "add_todo":
        store.add(
            op_dict["item"],
            default_type="VTODO",
            now=op_dict.get("now") or DEFAULT_DTSTAMP,
        )
    elif op_type == "delete":
        _dispatch_delete(store, op_dict)
    elif op_type == "edit":
        _dispatch_edit(store, op_dict)
    elif op_type == "expand":
        return  # read-only: only the expanded timeline is asserted (R-L3-009)
    else:
        raise StoreError(f"Unsupported operation type: {op_type!r}")


def dispatch_scenario_step(
    store: StoreBackend,
    op_dict: dict[str, Any],
    *,
    error_types: tuple[type[Exception], ...] = (StoreError,),
    check_error_message: bool = True,
    label: str = "store",
) -> None:
    """Dispatch one scenario step, asserting an expected error when requested."""
    expect_error = op_dict.get("expect_error")
    if expect_error:
        try:
            dispatch_scenario_operation(store, op_dict)
        except error_types as exc:
            if (
                check_error_message
                and isinstance(expect_error, str)
                and expect_error not in str(exc)
            ):
                raise AssertionError(
                    f"Expected {label} error containing {expect_error!r}, got {str(exc)!r}"
                ) from exc
            return
        raise AssertionError(
            f"Expected {label} error ({expect_error!r}), but {label} succeeded"
        )
    dispatch_scenario_operation(store, op_dict)


def dispatch_scenario_operations(
    store: StoreBackend,
    scenario: dict[str, Any],
    *,
    error_types: tuple[type[Exception], ...] = (StoreError,),
    check_error_message: bool = True,
    label: str = "store",
) -> None:
    """Dispatch all atomic operations in a scenario dict sequentially."""
    for op_dict in scenario_operations(scenario):
        dispatch_scenario_step(
            store,
            op_dict,
            error_types=error_types,
            check_error_message=check_error_message,
            label=label,
        )


def _format_scalar_like_expected(key: str, actual_val: Any, expected_val: Any) -> Any:
    """Format a canonical TZID scalar as wire `PROP;TZID=...` only when expected uses wire syntax."""
    if (
        key in _TEMPORAL_SCALAR_KEYS
        and isinstance(actual_val, str)
        and isinstance(expected_val, str)
    ):
        pt_act = parse_temporal(actual_val, key)
        pt_exp = parse_temporal(expected_val, key)
        if (
            pt_act.kind == "TZID"
            and pt_exp.kind == "TZID"
            and pt_act.tzid == pt_exp.tzid
            and pt_exp.prop_prefix
        ):
            return format_temporal_like(
                pt_act.value, pt_act, use_ical_prop=pt_exp.prop_prefix
            )
    return actual_val


def _project_dict_like_expected(
    actual: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any]:
    """Project a canonical component or timeline dict onto the keys present in expected."""
    projected: dict[str, Any] = {}
    for key, exp_val in expected.items():
        if key not in actual:
            continue
        act_val = actual[key]
        if (
            key in ("rdate", "exdate")
            and isinstance(act_val, list)
            and isinstance(exp_val, list)
        ):
            projected[key] = [
                _format_scalar_like_expected("dtstart", a_v, exp_val[i])
                if i < len(exp_val)
                else a_v
                for i, a_v in enumerate(act_val)
            ]
        else:
            projected[key] = _format_scalar_like_expected(key, act_val, exp_val)
    return projected


def _main_starts_by_uid(items: list[dict[str, Any]]) -> dict[str, ParsedTemporal]:
    mains: dict[str, ParsedTemporal] = {}
    for comp in items:
        uid = comp.get("uid")
        if uid and comp.get("recurrence_id") is None and comp.get("dtstart"):
            mains[uid] = parse_temporal(comp["dtstart"], "dtstart")
    return mains


def _comp_identity_key(
    comp: dict[str, Any], mains: dict[str, ParsedTemporal]
) -> tuple[str | None, str | None]:
    """Return `(uid, canonical_recurrence_id)` aligned to main DTSTART for bijection matching."""
    uid = comp.get("uid")
    rid_raw = comp.get("recurrence_id")
    if not isinstance(rid_raw, str):
        return uid, None
    pt_rid = parse_temporal(rid_raw, "recurrence_id")
    pt_main = mains.get(uid) if isinstance(uid, str) else None
    if pt_main is not None and temporal_class(pt_rid) == temporal_class(pt_main):
        pt_rid = align_rid_to_master(rid_raw, pt_main)
    return uid, format_canonical_rid(pt_rid)


def _project_components(
    actual_components: list[dict[str, Any]],
    expected_components: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Project canonical store components onto expected_components if provided."""
    if expected_components is None:
        return actual_components
    exp_vtz = [c for c in expected_components if c.get("type") == "VTIMEZONE"]
    exp_items = [c for c in expected_components if c.get("type") != "VTIMEZONE"]
    act_vtz = [c for c in actual_components if c.get("type") == "VTIMEZONE"]
    act_items = [c for c in actual_components if c.get("type") != "VTIMEZONE"]

    out: list[dict[str, Any]] = list(act_vtz) if exp_vtz else []
    if len(act_items) != len(exp_items):
        return [*out, *act_items]

    act_mains = _main_starts_by_uid(act_items)
    exp_mains = _main_starts_by_uid(exp_items)
    act_keys = [_comp_identity_key(c, act_mains) for c in act_items]
    exp_keys = [_comp_identity_key(c, exp_mains) for c in exp_items]
    if (
        act_keys != exp_keys
        and len(set(act_keys)) == len(act_keys)
        and set(act_keys) == set(exp_keys)
    ):
        by_key = dict(zip(act_keys, act_items, strict=True))
        act_items = [by_key[k] for k in exp_keys]

    out.extend(
        _project_dict_like_expected(act_c, exp_c)
        for act_c, exp_c in zip(act_items, exp_items, strict=True)
    )
    return out


def _project_timeline(
    actual_timeline: list[dict[str, Any]],
    expected_timeline: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Project canonical timeline occurrences onto expected_timeline keys in strict order."""
    if expected_timeline is None or len(actual_timeline) != len(expected_timeline):
        return actual_timeline
    return [
        _project_dict_like_expected(act_occ, exp_occ)
        for act_occ, exp_occ in zip(actual_timeline, expected_timeline, strict=True)
    ]


def execute_scenario(
    scenario: dict[str, Any], policy: PolicyConfig | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute a declarative MiniScenarioVector against ReferenceStore."""
    init_comps = scenario.get("initial_components", [])
    eff_policy = (
        policy if policy is not None else policy_from_modes(scenario.get("modes"))
    )
    store = ReferenceStore(init_comps, policy=eff_policy)
    dispatch_scenario_operations(store, scenario, label="oracle")

    projected_comps = _project_components(
        store.components, scenario.get("expected_components")
    )
    projected_tl = _project_timeline(
        store.expand_timeline(), scenario.get("expected_timeline")
    )
    return projected_comps, projected_tl
