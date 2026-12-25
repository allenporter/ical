---
trigger: glob
globs: "**/ical/**/*.py"
description: Architectural invariants for Python code in ical covering Pydantic v2 lifecycles, strict-vs-compat sibling parity, temporal/timezone contracts, and caching/hot-path traps.
---

# Python Architecture & Correctness Guardrails

Apply these invariants whenever authoring or modifying modules under `ical/`.

## 1. Pydantic v2 Lifecycle Discipline
- **Preserve live Python types when building model updates**: Do not call `model_dump()` to build partial update dicts for `model_copy` or `copy_and_validate`—`model_dump()` recursively turns nested models (`Recur`, `RelatedTo`, `Period`, etc.) into raw `dict`s. Read explicitly set fields via `item.model_fields_set` (`{f: getattr(item, f) for f in item.model_fields_set - exclude}`) so nested types stay intact.
- **Avoid re-entrant validation in `mode="after"` validators**: `ComponentModel` sets `validate_assignment=True`. Inside `@model_validator(mode="after")`, assign normalized fields with `object.__setattr__(self, name, value)` (or `self.__dict__[name] = value`) instead of `self.name = value` so Pydantic does not recursively re-run validators mid-construction.
- **Reset `PrivateAttr` caches on copy/deepcopy**: Any `PrivateAttr` holding derived iterables or caches bound to `self` (such as `Timezone._observance_timeline`) must be reset to `None` in `__deepcopy__` and `model_copy` so copies never alias the original instance's state.
- **Never attach Pydantic validators to stdlib `@dataclass` types**: Only use `model_validator` / `field_validator` on `BaseModel` subclasses.
- **Type `copy` helpers with `Self`**: Helpers returning a copy of the receiver (e.g., `copy_and_validate`) must be annotated `-> Self` rather than the base class so callers do not need `cast(...)`.

## 2. Strict-by-Default, Compat Parity & Non-Destructive Encoding
- **Gate non-RFC repairs behind `ParseContext.compat` consistently across siblings**: Strict mode must raise explicit errors (`CalendarParseError`, `ValidationError`) rather than silently mutating or dropping fields. When updating validation, repairs, or field contracts in one sibling component or type (`Event`/`Todo`/`Journal`/`FreeBusy`, `Attachment`/`Image`), check all siblings for parity.
- **Keep low-level modules free of ambient `ParseContext`**: Low-level packages (`ical/parsing/`, `ical/tzif/`) must take explicit boolean parameters rather than importing `get_parse_context()` directly.
- **Never mutate caller-owned dicts in encoders**: `__encode_property__` implementations must not `.pop()` or assign into caller-owned `model_data` dicts in place; copy first or read non-destructively.
- **Keep `CompatOptions.merge` field-generic**: Derive merges dynamically from `dataclasses.fields(self)` rather than manually enumerating flags.

## 3. Timezone, DST Fold, and Temporal Invariants
- **Respect Python's `datetime.tzinfo` contract**: `utcoffset(None)` and `dst(None)` must return `None` when the offset depends on the datetime, never `timedelta(0)`.
- **Normalize aware `UNTIL` to UTC before serialization**: RFC 5545 §3.3.10 requires timezone-aware `RRULE` `UNTIL` values to be UTC (`Z`); never interpolate a `{VALUE, TZID}` dict into an RRULE string.
- **Keep `fold=1` text and `tzinfo` in sync**: When an ambiguous `fold=1` datetime is encoded as UTC `"Z"`, update its paired `tzinfo` to `datetime.UTC` in the same helper.
- **Thread viewer `tzinfo` explicitly**: Timeline/list helpers (`list.py`, `timeline.py`, `recur_adapter.py`) must compare and normalize using the caller's `tzinfo` (or pre-normalized `Timespan` keys), never falling back silently to host `local_timezone()`.
- **Centralize temporal alignment and component-role predicates**: Reuse `_store_recur` helpers (`align_recurrence_id_value`, `parse_rid_with_default_tz`, `temporal_class`) and shared role predicates rather than re-implementing `RecurrenceId.to_value` or `THISANDFUTURE` checks inline.

## 4. Import-Time, Caching, and Hot-Path Discipline
- **No heavy I/O or full-dataset parsing at module import time**: Prefer lazy loading or an explicit `preload()` API over import-time loops.
- **Only key global LRU caches on value-hashed, lightweight keys**: Never put identity-hashed object graphs (e.g., `IcsTimezoneInfo` without value `__eq__`/`__hash__`) into process-wide `@lru_cache` keys—it causes 0% cache hits across parses and pins memory indefinitely.
- **Avoid redundant Pydantic copies and re-sorts in iterator hot paths**: On `LazySortableItem`, compare cheap `item.key` (`Timespan`) timestamps instead of evaluating `item.item` (which runs `model_copy()`) inside loops, and do not re-sort already-sorted sequences.
- **Verify fallback exception tuples**: When probing a primary source with a fallback (e.g., `tzdata` → local `TZPATH`), confirm that all "not found" exceptions fall through instead of raising early and stranding the fallback as dead code.
