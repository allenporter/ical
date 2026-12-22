"""Strict Pydantic discriminated-union schema for declarative scenario operations.

Enforces canonical field names (`range` rather than `recurrence_range`, and
`"NONE" | "THIS_AND_FUTURE"` rather than `"THISANDFUTURE"`) across both rule
`MiniScenarioVector` scenarios and transition `InvariantExample` vectors.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

RecurrenceRange = Literal["NONE", "THIS_AND_FUTURE"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddOperation(_StrictModel):
    """Add a component (`VEVENT` by default, `VTODO` for `add_todo`, or `item['type']`)."""

    op: Literal["add", "add_todo"]
    item: dict[str, Any]
    now: str | None = None
    expect_error: bool | str | None = None


class EditOperation(_StrictModel):
    """Edit a series, single occurrence (`NONE`), or `THIS_AND_FUTURE` range."""

    op: Literal["edit"]
    uid: str
    patch: dict[str, Any]
    recurrence_id: str | None = None
    range: RecurrenceRange = "NONE"
    now: str | None = None
    new_uid: str | None = None
    expect_error: bool | str | None = None


class DeleteOperation(_StrictModel):
    """Delete a whole UID, single occurrence (`NONE`), or `THIS_AND_FUTURE` range."""

    op: Literal["delete"]
    uid: str
    recurrence_id: str | None = None
    range: RecurrenceRange = "NONE"
    now: str | None = None
    expect_error: bool | str | None = None


class ExpandOperation(_StrictModel):
    """Read-only timeline expansion without mutating stored components."""

    op: Literal["expand"]


ScenarioOperation = Annotated[
    AddOperation | EditOperation | DeleteOperation | ExpandOperation,
    Field(discriminator="op"),
]

_OPERATION_ADAPTER: TypeAdapter[ScenarioOperation] = TypeAdapter(ScenarioOperation)


def validate_operation_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate `raw` against `ScenarioOperation` and return the input dict."""
    _OPERATION_ADAPTER.validate_python(raw)
    return raw


def scenario_operations(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize a scenario dict's `operation` or `operations` into an ordered step list."""
    ops = scenario.get("operations")
    if ops is not None:
        return list(ops)
    op = scenario.get("operation")
    return [op] if op is not None else []
