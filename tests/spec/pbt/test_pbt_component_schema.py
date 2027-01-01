"""Schema-driven structural negative tests for RFC 5545/7953/9073/9074 components.

Generates structural violation cases (missing required properties, duplicate
single-instance properties, forbidden properties, mutually exclusive pairs,
co-required pairs, prerequisite dependencies, and invalid parent nesting) from
`checks/component_schema.py` and verifies both:
1. The clean-room `validate_component_schema` oracle flags every violation.
2. `IcsCalendarStream.calendar_from_ics` rejects them under `CompatOptions.strict()`.
"""

from __future__ import annotations

from hypothesis import given, strategies as st
import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.parse_context import CompatOptions, with_compat_options

from ..checks.abnf import ComponentNode, parse_component_tree
from ..checks.component_schema import (
    AVAILABLE_SCHEMA,
    PARTICIPANT_SCHEMA,
    VALARM_DISPLAY_SCHEMA,
    VAVAILABILITY_SCHEMA,
    VEVENT_SCHEMA,
    VFREEBUSY_SCHEMA,
    VJOURNAL_SCHEMA,
    VLOCATION_SCHEMA,
    VRESOURCE_SCHEMA,
    VTODO_SCHEMA,
    ComponentSchema,
    SchemaViolationCase,
    generate_schema_violations,
    validate_component_schema,
)


def _oracle_violations(schema: ComponentSchema, case: SchemaViolationCase) -> list[str]:
    """Run the clean-room schema oracle on all matching components inside `case.ics`."""
    tree = parse_component_tree(case.ics)
    stack: list[tuple[ComponentNode, str | None]] = [
        (root, None) for root in tree.roots
    ]
    violations: list[str] = []
    found = False
    while stack:
        node, parent_kind = stack.pop()
        if node.kind == schema.kind:
            found = True
            violations.extend(
                validate_component_schema(node, schema, parent_kind=parent_kind)
            )
        stack.extend((child, node.kind) for child in node.children)
    assert found, f"{schema.kind} missing from generated ICS"
    return violations


_VEVENT_CASES = generate_schema_violations(VEVENT_SCHEMA, default_parent="VCALENDAR")
_VTODO_CASES = generate_schema_violations(VTODO_SCHEMA, default_parent="VCALENDAR")
_VFREEBUSY_CASES = generate_schema_violations(
    VFREEBUSY_SCHEMA, default_parent="VCALENDAR"
)
_VALARM_CASES = generate_schema_violations(
    VALARM_DISPLAY_SCHEMA, default_parent="VEVENT"
)
_VAVAILABILITY_CASES = generate_schema_violations(
    VAVAILABILITY_SCHEMA, default_parent="VCALENDAR"
)
_VRESOURCE_CASES = generate_schema_violations(VRESOURCE_SCHEMA, default_parent="VEVENT")
_PARTICIPANT_CASES = generate_schema_violations(
    PARTICIPANT_SCHEMA, default_parent="VEVENT"
)

_VJOURNAL_ALL = generate_schema_violations(VJOURNAL_SCHEMA, default_parent="VCALENDAR")
_VJOURNAL_PASSING = [c for c in _VJOURNAL_ALL if not c.rule.startswith("forbidden-")]
_VJOURNAL_FORBIDDEN = [c for c in _VJOURNAL_ALL if c.rule.startswith("forbidden-")]

_AVAILABLE_ALL = generate_schema_violations(
    AVAILABLE_SCHEMA, default_parent="VAVAILABILITY"
)
_AVAILABLE_PASSING = [c for c in _AVAILABLE_ALL if c.rule != "duplicate-sequence"]
_AVAILABLE_DUP_SEQ = [c for c in _AVAILABLE_ALL if c.rule == "duplicate-sequence"]

_VLOCATION_ALL = generate_schema_violations(VLOCATION_SCHEMA, default_parent="VEVENT")
_VLOCATION_PASSING = [c for c in _VLOCATION_ALL if c.rule != "duplicate-url"]
_VLOCATION_DUP_URL = [c for c in _VLOCATION_ALL if c.rule == "duplicate-url"]


@pytest.mark.spec_invariant("I-C-003")
@given(case=st.sampled_from(_VEVENT_CASES))
def test_pbt_vevent_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VEVENT structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VEVENT_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-C-003")
@given(case=st.sampled_from(_VTODO_CASES))
def test_pbt_vtodo_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VTODO structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VTODO_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-011")
@given(case=st.sampled_from(_VFREEBUSY_CASES))
def test_pbt_vfreebusy_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VFREEBUSY structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VFREEBUSY_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-027")
@given(case=st.sampled_from(_VALARM_CASES))
def test_pbt_valarm_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VALARM structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VALARM_DISPLAY_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-033")
@given(case=st.sampled_from(_VAVAILABILITY_CASES))
def test_pbt_vavailability_schema_violations_rejected(
    case: SchemaViolationCase,
) -> None:
    """VAVAILABILITY structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VAVAILABILITY_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-033")
@given(case=st.sampled_from(_AVAILABLE_PASSING))
def test_pbt_available_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """AVAILABLE structural schema violations are rejected under strict mode."""
    assert _oracle_violations(AVAILABLE_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-045")
@given(case=st.sampled_from(_VRESOURCE_CASES))
def test_pbt_vresource_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VRESOURCE structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VRESOURCE_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-044")
@given(case=st.sampled_from(_PARTICIPANT_CASES))
def test_pbt_participant_schema_violations_rejected(
    case: SchemaViolationCase,
) -> None:
    """PARTICIPANT structural schema violations are rejected under strict mode."""
    assert _oracle_violations(PARTICIPANT_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-012")
@given(case=st.sampled_from(_VLOCATION_PASSING))
def test_pbt_vlocation_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VLOCATION structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VLOCATION_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-011")
@given(case=st.sampled_from(_VJOURNAL_PASSING))
def test_pbt_vjournal_schema_violations_rejected(case: SchemaViolationCase) -> None:
    """VJOURNAL structural schema violations are rejected under strict mode."""
    assert _oracle_violations(VJOURNAL_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="Journal silently accepts forbidden DTEND, DUE, and DURATION properties into extras (RFC 5545 §3.6.3)",
)
@given(case=st.sampled_from(_VJOURNAL_FORBIDDEN))
def test_pbt_vjournal_rejects_forbidden_temporal_props(
    case: SchemaViolationCase,
) -> None:
    """VJOURNAL must reject forbidden DTEND, DUE, and DURATION properties."""
    assert _oracle_violations(VJOURNAL_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="Available accepts duplicate SEQUENCE properties (RFC 7953 §3.2)",
)
@given(case=st.sampled_from(_AVAILABLE_DUP_SEQ))
def test_pbt_available_rejects_duplicate_sequence(case: SchemaViolationCase) -> None:
    """AVAILABLE must reject duplicate SEQUENCE properties."""
    assert _oracle_violations(AVAILABLE_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="Location accepts duplicate URL properties (RFC 9073 §7.2)",
)
@given(case=st.sampled_from(_VLOCATION_DUP_URL))
def test_pbt_vlocation_rejects_duplicate_url(case: SchemaViolationCase) -> None:
    """VLOCATION must reject duplicate URL properties."""
    assert _oracle_violations(VLOCATION_SCHEMA, case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)
