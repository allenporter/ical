"""Self-tests for the declarative component schema oracle (`checks/component_schema.py`)."""

from __future__ import annotations

from dataclasses import replace

from ..checks.abnf import parse_component_tree
from ..checks.component_schema import (
    all_known_standard_props,
    load_component_schemas,
    validate_component_schema,
    validate_property_placement,
)
from ..compliance.test_component_schema import (
    COMPONENT_TEMPLATES,
    generate_violations,
    oracle_violations,
)


def test_component_schemas_parents_children_symmetry() -> None:
    """Every `parents` / `children` edge in `schemas/components.yaml` is symmetric."""
    schemas = load_component_schemas()
    for kind, schema in schemas.items():
        for parent in schema.allowed_parents:
            assert parent in schemas, f"{kind} references unknown parent {parent}"
            assert kind in schemas[parent].allowed_children, (
                f"{kind} lists parent {parent}, but {parent}.children omits {kind}"
            )
        for child in schema.allowed_children:
            assert child in schemas, f"{kind} references unknown child {child}"
            assert kind in schemas[child].allowed_parents, (
                f"{kind} lists child {child}, but {child}.parents omits {kind}"
            )


def test_validate_component_schema_rejects_disallowed_child() -> None:
    """validate_component_schema flags disallowed standard subcomponents (ignoring X-*)."""
    schemas = load_component_schemas()
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:UTC\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:X-CUSTOM\r\n"
        "END:X-CUSTOM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    tree = parse_component_tree(ics)
    vevent = tree.roots[0].children[0]
    errors = validate_component_schema(
        vevent, schemas["VEVENT"], parent_kind="VCALENDAR"
    )
    assert any("VTIMEZONE is not allowed inside VEVENT" in err for err in errors)
    assert not any("X-CUSTOM" in err for err in errors)


def test_validate_valarm_duplicate_and_extension_action_handling() -> None:
    """Duplicate or extension ACTION does not cause order-dependent or false-positive errors."""
    schemas = load_component_schemas()
    known = all_known_standard_props()

    dup_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "ACTION:AUDIO\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Hello\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    alarm = parse_component_tree(dup_ics).roots[0].children[0].children[0]
    errors = validate_component_schema(
        alarm, schemas["VALARM"], parent_kind="VEVENT", known_props=known
    )
    assert any("ACTION must not occur more than once" in err for err in errors)
    assert not any("DESCRIPTION is not allowed" in err for err in errors)

    ext_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:X-CUSTOM\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Hello\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    ext_alarm = parse_component_tree(ext_ics).roots[0].children[0].children[0]
    assert (
        validate_component_schema(
            ext_alarm, schemas["VALARM"], parent_kind="VEVENT", known_props=known
        )
        == []
    )


def test_validate_component_schema_kind_root_and_nested_vcalendar() -> None:
    """validate_component_schema checks node.kind, root-level placement, and nested VCALENDAR."""
    schemas = load_component_schemas()
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    tree = parse_component_tree(ics)
    vcal = tree.roots[0]
    vevent = vcal.children[0]

    kind_errors = validate_component_schema(
        vevent, schemas["VTODO"], parent_kind="VCALENDAR"
    )
    assert any("expected VTODO, got VEVENT" in err for err in kind_errors)

    root_errors = validate_component_schema(vevent, schemas["VEVENT"], parent_kind=None)
    assert any("VEVENT is not allowed at root level" in err for err in root_errors)

    nested_vcal_errors = validate_component_schema(
        vcal, schemas["VCALENDAR"], parent_kind="VEVENT"
    )
    assert any(
        "VCALENDAR is not allowed inside VEVENT" in err for err in nested_vcal_errors
    )


def test_component_schema_templates_cover_all_schemas() -> None:
    """Every schema component and variant in components.yaml has a compliance template."""
    schemas = load_component_schemas()
    template_kinds = {t.kind for t in COMPONENT_TEMPLATES.values()}
    assert template_kinds == set(schemas)

    for kind, schema in schemas.items():
        if not schema.variants:
            continue
        template_variants = {
            t.variant for t in COMPONENT_TEMPLATES.values() if t.kind == kind
        }
        assert template_variants == set(schema.variants), kind


def test_component_schema_mutation_kills_every_rule() -> None:
    """Mutating any single structural rule in components.yaml causes its negative case to stop failing."""
    schemas = load_component_schemas()
    empty: frozenset[str] = frozenset()

    for key, template in COMPONENT_TEMPLATES.items():
        schema = schemas[template.kind]
        effective = schema.resolve_variant(template.variant)
        cases = {
            c.rule: c
            for c in generate_violations(
                schema, template, skip_missing=empty, skip_rules=empty
            )
        }

        for prop in effective.required_once:
            case = cases[f"missing-{prop}"]
            assert oracle_violations(effective, case.ics), f"{key}:{case.rule}"
            mutated = replace(effective, required_once=effective.required_once - {prop})
            assert oracle_violations(mutated, case.ics) == [], f"{key}:drop req {prop}"

        for prop in effective.required_multi:
            case = cases[f"missing-{prop}"]
            assert oracle_violations(effective, case.ics), f"{key}:{case.rule}"
            mutated = replace(
                effective, required_multi=effective.required_multi - {prop}
            )
            assert oracle_violations(mutated, case.ics) == [], (
                f"{key}:drop req_multi {prop}"
            )

        for prop in effective.optional_once:
            case = cases[f"duplicate-{prop}"]
            assert oracle_violations(effective, case.ics), f"{key}:{case.rule}"
            mutated = replace(
                effective,
                optional_once=effective.optional_once - {prop},
                optional_multi=effective.optional_multi | {prop},
            )
            assert oracle_violations(mutated, case.ics) == [], f"{key}:drop opt1 {prop}"

        for a, b in effective.mutually_exclusive:
            case = cases[f"exclusive-{a}-{b}"]
            assert oracle_violations(effective, case.ics), f"{key}:{case.rule}"
            mutated = replace(
                effective,
                mutually_exclusive=tuple(
                    p for p in effective.mutually_exclusive if p != (a, b)
                ),
            )
            assert oracle_violations(mutated, case.ics) == [], (
                f"{key}:drop excl {a}/{b}"
            )

        for a, b in effective.co_required:
            for present, missing in ((a, b), (b, a)):
                case = cases[f"corequired-{present}-without-{missing}"]
                assert oracle_violations(effective, case.ics), f"{key}:{case.rule}"
                mutated = replace(
                    effective,
                    co_required=tuple(p for p in effective.co_required if p != (a, b)),
                )
                assert oracle_violations(mutated, case.ics) == [], (
                    f"{key}:drop coreq {a}/{b}"
                )

        for dep, req in effective.requires:
            case = cases[f"requires-{dep}-without-{req}"]
            assert oracle_violations(effective, case.ics), f"{key}:{case.rule}"
            mutated = replace(
                effective,
                requires=tuple(p for p in effective.requires if p != (dep, req)),
            )
            assert oracle_violations(mutated, case.ics) == [], (
                f"{key}:drop req {dep}->{req}"
            )

        for rule, case in cases.items():
            if rule.startswith("invalid-parent-"):
                bad_parent = rule.removeprefix("invalid-parent-")
                assert oracle_violations(effective, case.ics), f"{key}:{rule}"
                mutated = replace(
                    effective,
                    allowed_parents=effective.allowed_parents | {bad_parent},
                )
                assert oracle_violations(mutated, case.ics) == [], (
                    f"{key}:allow parent {bad_parent}"
                )
            elif rule.startswith("disallowed-child-"):
                bad_child = rule.removeprefix("disallowed-child-")
                assert oracle_violations(effective, case.ics), f"{key}:{rule}"
                mutated = replace(
                    effective,
                    allowed_children=effective.allowed_children | {bad_child},
                )
                assert oracle_violations(mutated, case.ics) == [], (
                    f"{key}:allow child {bad_child}"
                )


def test_validate_property_placement_unknown_component_and_valarm_variants() -> None:
    """validate_property_placement rejects standard props on X-* components and enforces VALARM variants."""
    schemas = load_component_schemas()
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:X-CUSTOM\r\n"
        "GEO:37.386013;-122.082932\r\n"
        "END:X-CUSTOM\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:X-CUSTOM\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Ext alarm\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:AUDIO\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Dup action\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:AUDIO\r\n"
        "TRIGGER:-PT15M\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT15M\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    tree = parse_component_tree(ics)
    x_custom = tree.roots[0].children[0]
    ext_alarm, dup_alarm, audio_alarm, email_alarm, display_alarm = (
        tree.roots[0].children[1].children
    )

    assert validate_property_placement(x_custom, "geo", 1, schemas)
    assert validate_property_placement(ext_alarm, "description", 1, schemas) == []
    assert validate_property_placement(ext_alarm, "duration", 2, schemas)
    assert validate_property_placement(dup_alarm, "description", 1, schemas) == []
    assert validate_property_placement(audio_alarm, "attach", 1, schemas) == []
    assert validate_property_placement(audio_alarm, "attach", 2, schemas)
    assert validate_property_placement(email_alarm, "attach", 2, schemas) == []
    assert validate_property_placement(display_alarm, "description", 2, schemas)
    assert validate_property_placement(display_alarm, "attach", 1, schemas)
