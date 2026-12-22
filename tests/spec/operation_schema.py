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


class NestedDeleteStep(_StrictModel):
    """Nested delete step inside a composite scenario operation."""

    uid: str
    recurrence_id: str | None = None
    range: RecurrenceRange = "NONE"
    now: str | None = None


class NestedEditStep(_StrictModel):
    """Nested edit step inside a composite scenario operation."""

    uid: str
    patch: dict[str, Any]
    recurrence_id: str | None = None
    range: RecurrenceRange = "NONE"
    now: str | None = None
    new_uid: str | None = None


class EditOperation(NestedEditStep):
    """Edit a series, single occurrence (`NONE`), or `THIS_AND_FUTURE` range."""

    op: Literal["edit"]
    expect_error: bool | str | None = None


class DeleteOperation(NestedDeleteStep):
    """Delete a whole UID, single occurrence (`NONE`), or `THIS_AND_FUTURE` range."""

    op: Literal["delete"]
    expect_error: bool | str | None = None


class ExpandOperation(_StrictModel):
    """Read-only timeline expansion without mutating stored components."""

    op: Literal["expand"]


class DeleteThenEditOperation(_StrictModel):
    """Composite operation: delete one occurrence then edit another."""

    op: Literal["delete_then_edit"]
    delete: NestedDeleteStep
    edit: NestedEditStep


class EditTwiceOperation(_StrictModel):
    """Composite operation: apply two successive in-place edits on one UID."""

    op: Literal["edit_twice"]
    uid: str
    first_patch: dict[str, Any]
    second_patch: dict[str, Any]


class EditThenPartialDeleteOperation(_StrictModel):
    """Composite operation: edit a series then delete a single occurrence."""

    op: Literal["edit_then_partial_delete"]
    edit: NestedEditStep
    delete: NestedDeleteStep


ScenarioOperation = Annotated[
    AddOperation
    | EditOperation
    | DeleteOperation
    | ExpandOperation
    | DeleteThenEditOperation
    | EditTwiceOperation
    | EditThenPartialDeleteOperation,
    Field(discriminator="op"),
]

_OPERATION_ADAPTER: TypeAdapter[ScenarioOperation] = TypeAdapter(ScenarioOperation)


def validate_operation_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate `raw` against `ScenarioOperation` and return the input dict."""
    _OPERATION_ADAPTER.validate_python(raw)
    return raw
