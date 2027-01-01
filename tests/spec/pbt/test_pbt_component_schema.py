"""Schema-driven structural negative tests for RFC 5545/7953/9073/9074 components.

Loads declarative component schemas from `tests/spec/schemas/components.yaml`
via `checks/component_schema.py`, generates structural violation cases from
minimal valid templates, and verifies both:
1. The clean-room `validate_component_schema` oracle flags every violation.
2. `IcsCalendarStream.calendar_from_ics` rejects them under `CompatOptions.strict()`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hypothesis import given, strategies as st
import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.parse_context import CompatOptions, with_compat_options

from ..checks.abnf import ComponentNode, parse_component_tree
from ..checks.component_schema import (
    ComponentSchema,
    all_known_standard_props,
    load_component_schemas,
    validate_component_schema,
)


@dataclass(frozen=True)
class _ComponentTemplate:
    """Minimal valid ICS fixture template for generating structural violations."""

    kind: str
    default_parent: str
    base_props: dict[str, str]
    variant: str | None = None
    sample_props: dict[str, str] = field(default_factory=dict)
    forbidden_probes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ViolationCase:
    component: str
    rule: str
    ics: str


_DEFAULT_SAMPLES: dict[str, str] = {
    "uid": "UID:schema-uid-1",
    "dtstamp": "DTSTAMP:20260101T000000Z",
    "dtstart": "DTSTART:20260101T090000Z",
    "dtend": "DTEND:20260101T100000Z",
    "due": "DUE:20260101T100000Z",
    "duration": "DURATION:PT1H",
    "summary": "SUMMARY:Test summary",
    "description": "DESCRIPTION:Test description",
    "location": "LOCATION:Room 1",
    "organizer": "ORGANIZER:mailto:org@example.com",
    "attendee": "ATTENDEE:mailto:user@example.com",
    "attach": "ATTACH:https://example.com/file.pdf",
    "class": "CLASS:PUBLIC",
    "created": "CREATED:20260101T000000Z",
    "last-modified": "LAST-MODIFIED:20260101T000000Z",
    "sequence": "SEQUENCE:1",
    "status": "STATUS:CONFIRMED",
    "transp": "TRANSP:OPAQUE",
    "url": "URL:https://example.com/event",
    "geo": "GEO:37.386013;-122.082932",
    "priority": "PRIORITY:5",
    "percent-complete": "PERCENT-COMPLETE:50",
    "completed": "COMPLETED:20260101T110000Z",
    "recurrence-id": "RECURRENCE-ID:20260101T090000Z",
    "color": "COLOR:red",
    "busytype": "BUSYTYPE:BUSY",
    "action": "ACTION:DISPLAY",
    "trigger": "TRIGGER:-PT15M",
    "repeat": "REPEAT:2",
    "acknowledged": "ACKNOWLEDGED:20260101T084500Z",
    "proximity": "PROXIMITY:ARRIVE",
    "name": "NAME:Main Hall",
    "location-type": "LOCATION-TYPE:OFFICE",
    "resource-type": "RESOURCE-TYPE:ROOM",
    "participant-type": "PARTICIPANT-TYPE:ACTIVE",
    "calendar-address": "CALENDAR-ADDRESS:mailto:alice@example.com",
    "contact": "CONTACT:Jim Dolittle",
}


def _wrap_component(kind: str, prop_lines: list[str], *, parent: str) -> str:
    body = [f"BEGIN:{kind}", *prop_lines, f"END:{kind}"]
    if parent == "VEVENT":
        body = [
            "BEGIN:VEVENT",
            "UID:parent-ev",
            "DTSTAMP:20260101T000000Z",
            "DTSTART:20260101T090000Z",
            "DTEND:20260101T100000Z",
            *body,
            "END:VEVENT",
        ]
    elif parent == "VJOURNAL":
        body = [
            "BEGIN:VJOURNAL",
            "UID:parent-jr",
            "DTSTAMP:20260101T000000Z",
            *body,
            "END:VJOURNAL",
        ]
    elif parent == "VAVAILABILITY":
        body = [
            "BEGIN:VAVAILABILITY",
            "UID:parent-avail",
            "DTSTAMP:20260101T000000Z",
            "DTSTART:20260101T090000Z",
            *body,
            "END:VAVAILABILITY",
        ]
    elif parent == "VTIMEZONE":
        body = ["BEGIN:VTIMEZONE", "TZID:X-Test-TZ", *body, "END:VTIMEZONE"]
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SpecSchema//EN",
        *body,
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def _sample(template: _ComponentTemplate, prop: str) -> str:
    return template.sample_props.get(
        prop, template.base_props.get(prop, _DEFAULT_SAMPLES[prop])
    )


def _generate_violations(
    schema: ComponentSchema,
    template: _ComponentTemplate,
    *,
    skip_missing: frozenset[str] = frozenset({"dtstamp"}),
) -> list[_ViolationCase]:
    effective = schema.resolve_variant(template.variant)
    cases: list[_ViolationCase] = []

    for prop in sorted(effective.required_once | effective.required_multi):
        if prop in skip_missing or prop not in template.base_props:
            continue
        lines = [v for k, v in template.base_props.items() if k != prop]
        cases.append(
            _ViolationCase(
                effective.kind,
                f"missing-{prop}",
                _wrap_component(effective.kind, lines, parent=template.default_parent),
            )
        )

    for prop in sorted(effective.required_once | effective.optional_once):
        if (
            prop not in _DEFAULT_SAMPLES
            and prop not in template.sample_props
            and prop not in template.base_props
        ):
            continue
        lines = list(template.base_props.values())
        sample = _sample(template, prop)
        if prop not in template.base_props:
            for a, b in effective.mutually_exclusive:
                if prop == a and b in template.base_props:
                    lines = [v for k, v in template.base_props.items() if k != b]
                elif prop == b and a in template.base_props:
                    lines = [v for k, v in template.base_props.items() if k != a]
            lines.append(sample)
        lines.append(sample)
        cases.append(
            _ViolationCase(
                effective.kind,
                f"duplicate-{prop}",
                _wrap_component(effective.kind, lines, parent=template.default_parent),
            )
        )

    for prop in template.forbidden_probes:
        if prop in effective.allowed_props:
            continue
        lines = [*template.base_props.values(), _sample(template, prop)]
        cases.append(
            _ViolationCase(
                effective.kind,
                f"forbidden-{prop}",
                _wrap_component(effective.kind, lines, parent=template.default_parent),
            )
        )

    for a, b in effective.mutually_exclusive:
        lines = list(template.base_props.values())
        if a not in template.base_props:
            lines.append(_sample(template, a))
        if b not in template.base_props:
            lines.append(_sample(template, b))
        cases.append(
            _ViolationCase(
                effective.kind,
                f"exclusive-{a}-{b}",
                _wrap_component(effective.kind, lines, parent=template.default_parent),
            )
        )

    for a, b in effective.co_required:
        for present, missing in ((a, b), (b, a)):
            lines = [v for k, v in template.base_props.items() if k not in {a, b}]
            lines.append(_sample(template, present))
            cases.append(
                _ViolationCase(
                    effective.kind,
                    f"corequired-{present}-without-{missing}",
                    _wrap_component(
                        effective.kind, lines, parent=template.default_parent
                    ),
                )
            )

    for dep, req in effective.requires:
        lines = [v for k, v in template.base_props.items() if k not in {dep, req}]
        lines.append(_sample(template, dep))
        cases.append(
            _ViolationCase(
                effective.kind,
                f"requires-{dep}-without-{req}",
                _wrap_component(effective.kind, lines, parent=template.default_parent),
            )
        )

    bad_parent = (
        "VJOURNAL" if "VJOURNAL" not in effective.allowed_parents else "VTIMEZONE"
    )
    if effective.allowed_parents and bad_parent not in effective.allowed_parents:
        cases.append(
            _ViolationCase(
                effective.kind,
                f"invalid-parent-{bad_parent}",
                _wrap_component(
                    effective.kind,
                    list(template.base_props.values()),
                    parent=bad_parent,
                ),
            )
        )

    return cases


def _oracle_violations(schema: ComponentSchema, case: _ViolationCase) -> list[str]:
    """Run the clean-room schema oracle on all matching components inside `case.ics`."""
    tree = parse_component_tree(case.ics)
    known = all_known_standard_props()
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
                validate_component_schema(
                    node, schema, parent_kind=parent_kind, known_props=known
                )
            )
        stack.extend((child, node.kind) for child in node.children)
    assert found, f"{schema.kind} missing from generated ICS"
    return violations


_SCHEMAS = load_component_schemas()

_VEVENT_CASES = _generate_violations(
    _SCHEMAS["VEVENT"],
    _ComponentTemplate(
        kind="VEVENT",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:ev-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T100000Z",
        },
    ),
)

_VTODO_CASES = _generate_violations(
    _SCHEMAS["VTODO"],
    _ComponentTemplate(
        kind="VTODO",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:td-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "due": "DUE:20260101T100000Z",
        },
        sample_props={"status": "STATUS:NEEDS-ACTION"},
    ),
)

_VFREEBUSY_ALL = _generate_violations(
    _SCHEMAS["VFREEBUSY"],
    _ComponentTemplate(
        kind="VFREEBUSY",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:fb-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T100000Z",
        },
    ),
)
_VFREEBUSY_PASSING = [c for c in _VFREEBUSY_ALL if c.rule != "duplicate-contact"]
_VFREEBUSY_DUP_CONTACT = [c for c in _VFREEBUSY_ALL if c.rule == "duplicate-contact"]

_VALARM_CASES = (
    _generate_violations(
        _SCHEMAS["VALARM"],
        _ComponentTemplate(
            kind="VALARM",
            default_parent="VEVENT",
            variant="DISPLAY",
            base_props={
                "action": "ACTION:DISPLAY",
                "trigger": "TRIGGER:-PT15M",
                "description": "DESCRIPTION:Reminder",
            },
            forbidden_probes=("summary", "attendee", "attach"),
        ),
    )
    + _generate_violations(
        _SCHEMAS["VALARM"],
        _ComponentTemplate(
            kind="VALARM",
            default_parent="VEVENT",
            variant="AUDIO",
            base_props={
                "action": "ACTION:AUDIO",
                "trigger": "TRIGGER:-PT15M",
            },
            forbidden_probes=("description", "summary", "attendee"),
        ),
    )
    + _generate_violations(
        _SCHEMAS["VALARM"],
        _ComponentTemplate(
            kind="VALARM",
            default_parent="VEVENT",
            variant="EMAIL",
            base_props={
                "action": "ACTION:EMAIL",
                "trigger": "TRIGGER:-PT15M",
                "description": "DESCRIPTION:Body",
                "summary": "SUMMARY:Subject",
                "attendee": "ATTENDEE:mailto:user@example.com",
            },
        ),
    )
)

_VAVAILABILITY_CASES = _generate_violations(
    _SCHEMAS["VAVAILABILITY"],
    _ComponentTemplate(
        kind="VAVAILABILITY",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:av-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T170000Z",
        },
    ),
)

_VRESOURCE_CASES = _generate_violations(
    _SCHEMAS["VRESOURCE"],
    _ComponentTemplate(
        kind="VRESOURCE",
        default_parent="VEVENT",
        base_props={"uid": "UID:res-1", "name": "NAME:Projector"},
    ),
)

_PARTICIPANT_CASES = _generate_violations(
    _SCHEMAS["PARTICIPANT"],
    _ComponentTemplate(
        kind="PARTICIPANT",
        default_parent="VEVENT",
        base_props={
            "uid": "UID:part-1",
            "participant-type": "PARTICIPANT-TYPE:ACTIVE",
        },
    ),
)

_VJOURNAL_ALL = _generate_violations(
    _SCHEMAS["VJOURNAL"],
    _ComponentTemplate(
        kind="VJOURNAL",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:jr-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "summary": "SUMMARY:Notes",
        },
        sample_props={"status": "STATUS:DRAFT"},
        forbidden_probes=("dtend", "due", "duration"),
    ),
)
_VJOURNAL_PASSING = [c for c in _VJOURNAL_ALL if not c.rule.startswith("forbidden-")]
_VJOURNAL_FORBIDDEN = [c for c in _VJOURNAL_ALL if c.rule.startswith("forbidden-")]

_AVAILABLE_ALL = _generate_violations(
    _SCHEMAS["AVAILABLE"],
    _ComponentTemplate(
        kind="AVAILABLE",
        default_parent="VAVAILABILITY",
        base_props={
            "uid": "UID:avail-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T120000Z",
        },
    ),
)
_AVAILABLE_PASSING = [c for c in _AVAILABLE_ALL if c.rule != "duplicate-sequence"]
_AVAILABLE_DUP_SEQ = [c for c in _AVAILABLE_ALL if c.rule == "duplicate-sequence"]

_VLOCATION_ALL = _generate_violations(
    _SCHEMAS["VLOCATION"],
    _ComponentTemplate(
        kind="VLOCATION",
        default_parent="VEVENT",
        base_props={"uid": "UID:loc-1", "name": "NAME:HQ"},
    ),
)
_VLOCATION_PASSING = [c for c in _VLOCATION_ALL if c.rule != "duplicate-url"]
_VLOCATION_DUP_URL = [c for c in _VLOCATION_ALL if c.rule == "duplicate-url"]


@pytest.mark.spec_invariant("I-C-003")
@given(case=st.sampled_from(_VEVENT_CASES))
def test_pbt_vevent_schema_violations_rejected(case: _ViolationCase) -> None:
    """VEVENT structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VEVENT"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-C-003")
@given(case=st.sampled_from(_VTODO_CASES))
def test_pbt_vtodo_schema_violations_rejected(case: _ViolationCase) -> None:
    """VTODO structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VTODO"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-011")
@given(case=st.sampled_from(_VFREEBUSY_PASSING))
def test_pbt_vfreebusy_schema_violations_rejected(case: _ViolationCase) -> None:
    """VFREEBUSY structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VFREEBUSY"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-027")
@given(case=st.sampled_from(_VALARM_CASES))
def test_pbt_valarm_schema_violations_rejected(case: _ViolationCase) -> None:
    """VALARM (AUDIO/DISPLAY/EMAIL) structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VALARM"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-033")
@given(case=st.sampled_from(_VAVAILABILITY_CASES))
def test_pbt_vavailability_schema_violations_rejected(case: _ViolationCase) -> None:
    """VAVAILABILITY structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VAVAILABILITY"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-033")
@given(case=st.sampled_from(_AVAILABLE_PASSING))
def test_pbt_available_schema_violations_rejected(case: _ViolationCase) -> None:
    """AVAILABLE structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["AVAILABLE"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-045")
@given(case=st.sampled_from(_VRESOURCE_CASES))
def test_pbt_vresource_schema_violations_rejected(case: _ViolationCase) -> None:
    """VRESOURCE structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VRESOURCE"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-044")
@given(case=st.sampled_from(_PARTICIPANT_CASES))
def test_pbt_participant_schema_violations_rejected(case: _ViolationCase) -> None:
    """PARTICIPANT structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["PARTICIPANT"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-012")
@given(case=st.sampled_from(_VLOCATION_PASSING))
def test_pbt_vlocation_schema_violations_rejected(case: _ViolationCase) -> None:
    """VLOCATION structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VLOCATION"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-011")
@given(case=st.sampled_from(_VJOURNAL_PASSING))
def test_pbt_vjournal_schema_violations_rejected(case: _ViolationCase) -> None:
    """VJOURNAL structural schema violations are rejected under strict mode."""
    assert _oracle_violations(_SCHEMAS["VJOURNAL"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="Journal silently accepts forbidden DTEND, DUE, and DURATION properties into extras (RFC 5545 §3.6.3)",
)
@given(case=st.sampled_from(_VJOURNAL_FORBIDDEN))
def test_pbt_vjournal_rejects_forbidden_temporal_props(case: _ViolationCase) -> None:
    """VJOURNAL must reject forbidden DTEND, DUE, and DURATION properties."""
    assert _oracle_violations(_SCHEMAS["VJOURNAL"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="Available accepts duplicate SEQUENCE properties (RFC 7953 §3.2)",
)
@given(case=st.sampled_from(_AVAILABLE_DUP_SEQ))
def test_pbt_available_rejects_duplicate_sequence(case: _ViolationCase) -> None:
    """AVAILABLE must reject duplicate SEQUENCE properties."""
    assert _oracle_violations(_SCHEMAS["AVAILABLE"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="Location accepts duplicate URL properties (RFC 9073 §7.2)",
)
@given(case=st.sampled_from(_VLOCATION_DUP_URL))
def test_pbt_vlocation_rejects_duplicate_url(case: _ViolationCase) -> None:
    """VLOCATION must reject duplicate URL properties."""
    assert _oracle_violations(_SCHEMAS["VLOCATION"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.xfail(
    strict=True,
    reason="FreeBusy accepts duplicate CONTACT properties (RFC 5545 §3.6.4)",
)
@given(case=st.sampled_from(_VFREEBUSY_DUP_CONTACT))
def test_pbt_vfreebusy_rejects_duplicate_contact(case: _ViolationCase) -> None:
    """VFREEBUSY must reject duplicate CONTACT properties."""
    assert _oracle_violations(_SCHEMAS["VFREEBUSY"], case), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)
