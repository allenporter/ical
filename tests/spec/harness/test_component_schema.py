"""Self-tests for the declarative component schema oracle (`checks/component_schema.py`)."""

from __future__ import annotations

from ..checks.abnf import parse_component_tree
from ..checks.component_schema import (
    all_known_standard_props,
    load_component_schemas,
    validate_component_schema,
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
