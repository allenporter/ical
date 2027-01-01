"""Clean-room declarative RFC component structural schema oracle (Layer 3a).

Loads `tests/spec/schemas/components.yaml` (zero imports from `ical`) to
validate component-level cardinality, nesting, exclusivity, co-requirement,
and allowed-property rules across RFC 5545, RFC 7953, RFC 7986, RFC 9073,
RFC 9074, and RFC 9253.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from .abnf import ComponentNode

_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "components.yaml"


@dataclass(frozen=True)
class ComponentSchema:
    """Declarative RFC structural rules for one iCalendar component (or variant)."""

    kind: str
    rfc: str
    allowed_parents: frozenset[str] = frozenset()
    allowed_children: frozenset[str] = frozenset()
    required_once: frozenset[str] = frozenset()
    required_multi: frozenset[str] = frozenset()
    optional_once: frozenset[str] = frozenset()
    optional_multi: frozenset[str] = frozenset()
    mutually_exclusive: tuple[tuple[str, str], ...] = ()
    co_required: tuple[tuple[str, str], ...] = ()
    requires: tuple[tuple[str, str], ...] = ()
    variant_prop: str | None = None
    variants: dict[str, ComponentSchema] = field(default_factory=dict)

    @property
    def allowed_props(self) -> frozenset[str]:
        """Return all standard properties permitted on this component."""
        return (
            self.required_once
            | self.required_multi
            | self.optional_once
            | self.optional_multi
        )

    @property
    def all_variant_allowed_props(self) -> frozenset[str]:
        """Return the union of base and all variant allowed properties."""
        props = set(self.allowed_props)
        for variant in self.variants.values():
            props.update(variant.allowed_props)
        return frozenset(props)

    def resolve_variant(self, variant_value: str | None) -> ComponentSchema:
        """Return a merged schema combining base rules with the matching variant."""
        if variant_value is None or variant_value.upper() not in self.variants:
            return self
        var = self.variants[variant_value.upper()]
        return ComponentSchema(
            kind=self.kind,
            rfc=f"{self.rfc}; {var.rfc}",
            allowed_parents=self.allowed_parents,
            allowed_children=self.allowed_children | var.allowed_children,
            required_once=self.required_once | var.required_once,
            required_multi=self.required_multi | var.required_multi,
            optional_once=self.optional_once | var.optional_once,
            optional_multi=self.optional_multi | var.optional_multi,
            mutually_exclusive=self.mutually_exclusive + var.mutually_exclusive,
            co_required=self.co_required + var.co_required,
            requires=self.requires + var.requires,
        )


def _as_pairs(raw: Any) -> tuple[tuple[str, str], ...]:
    return tuple((str(pair[0]).lower(), str(pair[1]).lower()) for pair in (raw or ()))


def _as_lower_set(raw: Any) -> frozenset[str]:
    return frozenset(str(item).lower() for item in (raw or ()))


def _as_upper_set(raw: Any) -> frozenset[str]:
    return frozenset(str(item).upper() for item in (raw or ()))


def _build_schema(kind: str, data: dict[str, Any]) -> ComponentSchema:
    allowed_parents = _as_upper_set(data.get("parents"))
    allowed_children = _as_upper_set(data.get("children"))
    required_once = _as_lower_set(data.get("required_once"))
    required_multi = _as_lower_set(data.get("required_multi"))
    optional_once = _as_lower_set(data.get("optional_once"))
    optional_multi = _as_lower_set(data.get("optional_multi"))
    mutually_exclusive = _as_pairs(data.get("mutually_exclusive"))
    co_required = _as_pairs(data.get("co_required"))
    requires = _as_pairs(data.get("requires"))

    for ext in (data.get("extensions") or {}).values():
        allowed_parents |= _as_upper_set(ext.get("parents"))
        allowed_children |= _as_upper_set(ext.get("children"))
        required_once |= _as_lower_set(ext.get("required_once"))
        required_multi |= _as_lower_set(ext.get("required_multi"))
        optional_once |= _as_lower_set(ext.get("optional_once"))
        optional_multi |= _as_lower_set(ext.get("optional_multi"))
        mutually_exclusive += _as_pairs(ext.get("mutually_exclusive"))
        co_required += _as_pairs(ext.get("co_required"))
        requires += _as_pairs(ext.get("requires"))

    variants = {
        var_name.upper(): _build_schema(f"{kind}[{var_name.upper()}]", var_data)
        for var_name, var_data in (data.get("variants") or {}).items()
    }
    variant_prop = data.get("variant_prop")
    return ComponentSchema(
        kind=kind.upper(),
        rfc=str(data.get("rfc", "")),
        allowed_parents=allowed_parents,
        allowed_children=allowed_children,
        required_once=required_once,
        required_multi=required_multi,
        optional_once=optional_once,
        optional_multi=optional_multi,
        mutually_exclusive=mutually_exclusive,
        co_required=co_required,
        requires=requires,
        variant_prop=str(variant_prop).lower() if variant_prop else None,
        variants=variants,
    )


@cache
def load_component_schemas() -> dict[str, ComponentSchema]:
    """Load and merge all declarative component schemas from `schemas/components.yaml`."""
    raw = yaml.safe_load(_SCHEMA_PATH.read_text(encoding="utf-8"))
    return {
        kind.upper(): _build_schema(kind, data)
        for kind, data in raw["components"].items()
    }


@cache
def all_known_standard_props() -> frozenset[str]:
    """Return the union of all standard RFC property names declared across all schemas."""
    props: set[str] = set()
    for schema in load_component_schemas().values():
        props.update(schema.all_variant_allowed_props)
    return frozenset(props)


def _resolve_node_variant(
    node: ComponentNode, schema: ComponentSchema
) -> tuple[ComponentSchema, str | None]:
    """Resolve `schema` variant only when the discriminant occurs once and matches."""
    if not schema.variant_prop:
        return schema, None
    variant_vals = [
        prop.value for prop in node.props if prop.name.lower() == schema.variant_prop
    ]
    matched_variant = (
        variant_vals[0]
        if len(variant_vals) == 1 and variant_vals[0].upper() in schema.variants
        else None
    )
    return schema.resolve_variant(matched_variant), matched_variant


def validate_component_schema(
    node: ComponentNode,
    schema: ComponentSchema,
    *,
    parent_kind: str | None = None,
    known_props: frozenset[str] | None = None,
) -> list[str]:
    """Validate `node` against `schema`, returning plain-English violation messages."""
    errors: list[str] = []
    node_kind = node.kind.upper()
    if node_kind != schema.kind:
        errors.append(f"{node.path}: expected {schema.kind}, got {node_kind}")

    if parent_kind is None:
        if schema.allowed_parents:
            errors.append(f"{node.path}: {schema.kind} is not allowed at root level")
    elif parent_kind.upper() not in schema.allowed_parents:
        errors.append(
            f"{node.path}: {schema.kind} is not allowed inside {parent_kind.upper()}"
        )

    counts: dict[str, int] = {}
    for prop in node.props:
        prop_name = prop.name.lower()
        counts[prop_name] = counts.get(prop_name, 0) + 1

    # Resolve a variant only when the discriminant occurs exactly once and matches
    # a known variant, avoiding order-dependent last-wins behavior on duplicates.
    effective, matched_variant = _resolve_node_variant(node, schema)

    errors.extend(
        f"{child.path}: {child.kind.upper()} is not allowed inside {effective.kind}"
        for child in node.children
        if not child.kind.upper().startswith("X-")
        and child.kind.upper() not in effective.allowed_children
    )

    for prop_name in sorted(effective.required_once):
        count = counts.get(prop_name, 0)
        if count == 0:
            errors.append(
                f"{node.path}: {effective.kind} missing required {prop_name.upper()}"
            )
        elif count > 1:
            errors.append(
                f"{node.path}: {prop_name.upper()} must not occur more than once on {effective.kind}"
            )

    errors.extend(
        f"{node.path}: {effective.kind} missing required {prop_name.upper()}"
        for prop_name in sorted(effective.required_multi)
        if counts.get(prop_name, 0) == 0
    )

    errors.extend(
        f"{node.path}: {prop_name.upper()} must not occur more than once on {effective.kind}"
        for prop_name in sorted(effective.optional_once)
        if counts.get(prop_name, 0) > 1
    )

    if known_props is not None:
        # If no specific variant matched (missing/duplicate/extension discriminant),
        # allow the union of all variant properties so we don't emit false positives.
        allowed = (
            effective.allowed_props
            if matched_variant is not None or not schema.variants
            else schema.all_variant_allowed_props
        )
        disallowed = known_props - allowed
        errors.extend(
            f"{node.path}: {prop_name.upper()} is not allowed on {effective.kind}"
            for prop_name in sorted(counts)
            if prop_name in disallowed
        )

    errors.extend(
        f"{node.path}: {effective.kind} must not specify both {a.upper()} and {b.upper()}"
        for a, b in effective.mutually_exclusive
        if counts.get(a, 0) > 0 and counts.get(b, 0) > 0
    )

    errors.extend(
        f"{node.path}: {effective.kind} must specify both {a.upper()} and {b.upper()} or neither"
        for a, b in effective.co_required
        if (counts.get(a, 0) > 0) != (counts.get(b, 0) > 0)
    )

    errors.extend(
        f"{node.path}: {effective.kind} {dep.upper()} requires {req.upper()}"
        for dep, req in effective.requires
        if counts.get(dep, 0) > 0 and counts.get(req, 0) == 0
    )

    return errors


def validate_property_placement(
    node: ComponentNode,
    prop_name: str,
    count: int,
    schemas: dict[str, ComponentSchema],
) -> list[str]:
    """Validate that `prop_name` is permitted on `node.kind` and respects single-occurrence rules."""
    if count <= 0:
        return []
    prop_lower = prop_name.lower()
    schema = schemas.get(node.kind.upper())
    if schema is None:
        return [
            f"{node.path}/{prop_lower}: {prop_lower.upper()} is not permitted in {node.kind}"
        ]
    effective, matched_variant = _resolve_node_variant(node, schema)
    allowed = (
        effective.allowed_props
        if matched_variant is not None or not schema.variants
        else schema.all_variant_allowed_props
    )
    if prop_lower not in allowed:
        return [
            f"{node.path}/{prop_lower}: {prop_lower.upper()} is not permitted in {node.kind}"
        ]
    if count > 1 and prop_lower in (effective.required_once | effective.optional_once):
        return [
            f"{node.path}/{prop_lower}: {prop_lower.upper()} must not occur more "
            f"than once in {node.kind} (found {count})"
        ]
    return []
