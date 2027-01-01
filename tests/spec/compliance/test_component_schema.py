"""Deterministic schema-driven structural compliance tests for RFC components.

Loads declarative component schemas from `tests/spec/schemas/components.yaml`
via `checks/component_schema.py` and runs paired positive and negative
structural controls across RFC 5545, RFC 7953, RFC 7986, RFC 9073, RFC 9074,
and RFC 9253:
- Positive controls: valid base templates pass both the clean-room schema oracle
  and `IcsCalendarStream.calendar_from_ics(..., compat=CompatOptions.strict())`.
- Negative controls: every auto-generated structural violation (missing
  required, duplicate max-once, disallowed property, mutually exclusive,
  co-required, prerequisite, and invalid parent nesting) is flagged by both the
  oracle and strict parsing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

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
class ComponentTemplate:
    """Minimal valid ICS fixture template for positive/negative schema checks."""

    kind: str
    default_parent: str | None
    base_props: dict[str, str]
    variant: str | None = None
    sample_props: dict[str, str] = field(default_factory=dict)
    forbidden_probes: tuple[str, ...] = ()
    extra_children: tuple[str, ...] = ()


@dataclass(frozen=True)
class ViolationCase:
    component: str
    rule: str
    ics: str


_DISALLOWED_CHILD_BLOCKS: dict[str, tuple[str, ...]] = {
    "VALARM": (
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "TRIGGER:-PT15M",
        "DESCRIPTION:Disallowed child",
        "END:VALARM",
    ),
    "AVAILABLE": (
        "BEGIN:AVAILABLE",
        "UID:disallowed-child-1",
        "DTSTAMP:20260101T000000Z",
        "DTSTART:20260101T090000Z",
        "END:AVAILABLE",
    ),
}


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
    "tzid": "TZID:X-Test-TZ",
    "tzurl": "TZURL:https://example.com/tz.ics",
    "tzoffsetfrom": "TZOFFSETFROM:-0500",
    "tzoffsetto": "TZOFFSETTO:-0400",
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
    "rrule": "RRULE:FREQ=WEEKLY;BYDAY=MO",
    "prodid": "PRODID:-//SpecSchema//EN",
    "version": "VERSION:2.0",
    "calscale": "CALSCALE:GREGORIAN",
    "method": "METHOD:PUBLISH",
    "refresh-interval": "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
    "source": "SOURCE;VALUE=URI:https://example.com/cal.ics",
}


def _wrap_component(
    kind: str,
    prop_lines: list[str],
    *,
    parent: str | None,
    extra_children: tuple[str, ...] = (),
) -> str:
    body = [f"BEGIN:{kind}", *prop_lines, *extra_children, f"END:{kind}"]
    if parent is None:
        return "\r\n".join(body) + "\r\n"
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
        body = ["BEGIN:VTIMEZONE", "TZID:X-Parent-TZ", *body, "END:VTIMEZONE"]
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SpecSchema//EN",
        *body,
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def _sample(template: ComponentTemplate, prop: str) -> str:
    return template.sample_props.get(
        prop, template.base_props.get(prop, _DEFAULT_SAMPLES[prop])
    )


def _valid_ics(template: ComponentTemplate) -> str:
    return _wrap_component(
        template.kind,
        list(template.base_props.values()),
        parent=template.default_parent,
        extra_children=template.extra_children,
    )


def generate_violations(
    schema: ComponentSchema,
    template: ComponentTemplate,
    *,
    skip_missing: frozenset[str],
    skip_rules: frozenset[str],
) -> list[ViolationCase]:
    effective = schema.resolve_variant(template.variant)
    cases: list[ViolationCase] = []

    for prop in sorted(effective.required_once | effective.required_multi):
        if prop in skip_missing:
            continue
        assert prop in template.base_props, (
            f"{template.kind} template missing required {prop}"
        )
        lines = [v for k, v in template.base_props.items() if k != prop]
        cases.append(
            ViolationCase(
                effective.kind,
                f"missing-{prop}",
                _wrap_component(
                    effective.kind,
                    lines,
                    parent=template.default_parent,
                    extra_children=template.extra_children,
                ),
            )
        )

    for prop in sorted(effective.required_once | effective.optional_once):
        lines = list(template.base_props.values())
        sample = _sample(template, prop)
        if prop not in template.base_props:
            for a, b in effective.mutually_exclusive:
                if prop == a and b in template.base_props:
                    lines = [v for k, v in template.base_props.items() if k != b]
                elif prop == b and a in template.base_props:
                    lines = [v for k, v in template.base_props.items() if k != a]
            for a, b in effective.co_required:
                if prop == a and b not in template.base_props:
                    lines.append(_sample(template, b))
                elif prop == b and a not in template.base_props:
                    lines.append(_sample(template, a))
            for dep, req in effective.requires:
                if prop == dep and req not in template.base_props:
                    lines.append(_sample(template, req))
            lines.append(sample)
        lines.append(sample)
        cases.append(
            ViolationCase(
                effective.kind,
                f"duplicate-{prop}",
                _wrap_component(
                    effective.kind,
                    lines,
                    parent=template.default_parent,
                    extra_children=template.extra_children,
                ),
            )
        )

    for prop in template.forbidden_probes:
        if prop in effective.allowed_props:
            continue
        lines = [*template.base_props.values(), _sample(template, prop)]
        cases.append(
            ViolationCase(
                effective.kind,
                f"forbidden-{prop}",
                _wrap_component(
                    effective.kind,
                    lines,
                    parent=template.default_parent,
                    extra_children=template.extra_children,
                ),
            )
        )

    for a, b in effective.mutually_exclusive:
        lines = list(template.base_props.values())
        if a not in template.base_props:
            lines.append(_sample(template, a))
        if b not in template.base_props:
            lines.append(_sample(template, b))
        cases.append(
            ViolationCase(
                effective.kind,
                f"exclusive-{a}-{b}",
                _wrap_component(
                    effective.kind,
                    lines,
                    parent=template.default_parent,
                    extra_children=template.extra_children,
                ),
            )
        )

    for a, b in effective.co_required:
        for present, missing in ((a, b), (b, a)):
            lines = [v for k, v in template.base_props.items() if k not in {a, b}]
            lines.append(_sample(template, present))
            cases.append(
                ViolationCase(
                    effective.kind,
                    f"corequired-{present}-without-{missing}",
                    _wrap_component(
                        effective.kind,
                        lines,
                        parent=template.default_parent,
                        extra_children=template.extra_children,
                    ),
                )
            )

    for dep, req in effective.requires:
        excluded = {dep, req}
        for a, b in effective.mutually_exclusive:
            if dep == a:
                excluded.add(b)
            elif dep == b:
                excluded.add(a)
        lines = [v for k, v in template.base_props.items() if k not in excluded]
        lines.append(_sample(template, dep))
        cases.append(
            ViolationCase(
                effective.kind,
                f"requires-{dep}-without-{req}",
                _wrap_component(
                    effective.kind,
                    lines,
                    parent=template.default_parent,
                    extra_children=template.extra_children,
                ),
            )
        )

    bad_parent = (
        "VJOURNAL"
        if "VJOURNAL" not in effective.allowed_parents and effective.kind != "VJOURNAL"
        else "VTIMEZONE"
    )
    if effective.allowed_parents and bad_parent not in effective.allowed_parents:
        cases.append(
            ViolationCase(
                effective.kind,
                f"invalid-parent-{bad_parent}",
                _wrap_component(
                    effective.kind,
                    list(template.base_props.values()),
                    parent=bad_parent,
                    extra_children=template.extra_children,
                ),
            )
        )

    bad_child = (
        "VALARM"
        if "VALARM" not in effective.allowed_children and effective.kind != "VALARM"
        else "AVAILABLE"
    )
    if bad_child not in effective.allowed_children:
        cases.append(
            ViolationCase(
                effective.kind,
                f"disallowed-child-{bad_child}",
                _wrap_component(
                    effective.kind,
                    list(template.base_props.values()),
                    parent=template.default_parent,
                    extra_children=(
                        *template.extra_children,
                        *_DISALLOWED_CHILD_BLOCKS[bad_child],
                    ),
                ),
            )
        )

    return [c for c in cases if c.rule not in skip_rules]


def oracle_violations(schema: ComponentSchema, ics: str) -> list[str]:
    """Run the clean-room schema oracle on all matching components inside `ics`."""
    tree = parse_component_tree(ics)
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
# DTSTAMP synthesis on missing DTSTAMP is a documented library-wide default.
_SKIP_DTSTAMP = frozenset({"dtstamp"})
_NO_SKIP: frozenset[str] = frozenset()

COMPONENT_TEMPLATES: dict[str, ComponentTemplate] = {
    "VCALENDAR": ComponentTemplate(
        kind="VCALENDAR",
        default_parent=None,
        base_props={"version": "VERSION:2.0", "prodid": "PRODID:-//SpecSchema//EN"},
        extra_children=(
            "BEGIN:VEVENT",
            "UID:ev-cal-1",
            "DTSTAMP:20260101T000000Z",
            "DTSTART:20260101T090000Z",
            "DTEND:20260101T100000Z",
            "END:VEVENT",
        ),
    ),
    "VEVENT": ComponentTemplate(
        kind="VEVENT",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:ev-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T100000Z",
        },
    ),
    "VTODO": ComponentTemplate(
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
    "VJOURNAL": ComponentTemplate(
        kind="VJOURNAL",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:jr-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "summary": "SUMMARY:Notes",
        },
        sample_props={"status": "STATUS:DRAFT"},
    ),
    "VFREEBUSY": ComponentTemplate(
        kind="VFREEBUSY",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:fb-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T100000Z",
        },
    ),
    "VTIMEZONE": ComponentTemplate(
        kind="VTIMEZONE",
        default_parent="VCALENDAR",
        base_props={"tzid": "TZID:X-Test-TZ"},
        extra_children=(
            "BEGIN:STANDARD",
            "DTSTART:19701101T020000",
            "TZOFFSETFROM:-0400",
            "TZOFFSETTO:-0500",
            "END:STANDARD",
        ),
    ),
    "STANDARD": ComponentTemplate(
        kind="STANDARD",
        default_parent="VTIMEZONE",
        base_props={
            "dtstart": "DTSTART:19701101T020000",
            "tzoffsetfrom": "TZOFFSETFROM:-0400",
            "tzoffsetto": "TZOFFSETTO:-0500",
        },
    ),
    "DAYLIGHT": ComponentTemplate(
        kind="DAYLIGHT",
        default_parent="VTIMEZONE",
        base_props={
            "dtstart": "DTSTART:19700308T020000",
            "tzoffsetfrom": "TZOFFSETFROM:-0500",
            "tzoffsetto": "TZOFFSETTO:-0400",
        },
    ),
    "VALARM-DISPLAY": ComponentTemplate(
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
    "VALARM-AUDIO": ComponentTemplate(
        kind="VALARM",
        default_parent="VEVENT",
        variant="AUDIO",
        base_props={"action": "ACTION:AUDIO", "trigger": "TRIGGER:-PT15M"},
        forbidden_probes=("description", "summary", "attendee"),
    ),
    "VALARM-EMAIL": ComponentTemplate(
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
    "VAVAILABILITY": ComponentTemplate(
        kind="VAVAILABILITY",
        default_parent="VCALENDAR",
        base_props={
            "uid": "UID:av-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T170000Z",
        },
    ),
    "AVAILABLE": ComponentTemplate(
        kind="AVAILABLE",
        default_parent="VAVAILABILITY",
        base_props={
            "uid": "UID:avail-1",
            "dtstamp": "DTSTAMP:20260101T000000Z",
            "dtstart": "DTSTART:20260101T090000Z",
            "dtend": "DTEND:20260101T120000Z",
        },
    ),
    "VLOCATION": ComponentTemplate(
        kind="VLOCATION",
        default_parent="VEVENT",
        base_props={"uid": "UID:loc-1", "name": "NAME:HQ"},
    ),
    "VRESOURCE": ComponentTemplate(
        kind="VRESOURCE",
        default_parent="VEVENT",
        base_props={"uid": "UID:res-1", "name": "NAME:Projector"},
    ),
    "PARTICIPANT": ComponentTemplate(
        kind="PARTICIPANT",
        default_parent="VEVENT",
        base_props={
            "uid": "UID:part-1",
            "participant-type": "PARTICIPANT-TYPE:ACTIVE",
        },
    ),
}


def _params_for(
    template_keys: tuple[str, ...],
    *,
    skip_missing: frozenset[str],
    skip_rules: frozenset[str],
) -> list[Any]:
    params: list[Any] = []
    for key in template_keys:
        template = COMPONENT_TEMPLATES[key]
        schema = _SCHEMAS[template.kind]
        params.extend(
            pytest.param(schema, case, id=f"{key.lower()}-{case.rule}")
            for case in generate_violations(
                schema, template, skip_missing=skip_missing, skip_rules=skip_rules
            )
        )
    return params


# ---------------------------------------------------------------------------
# Paired positive controls: every valid template must pass oracle + strict parse
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant(
    "I-C-003",
    "I-W-005",
    "I-W-007",
    "I-W-009",
    "I-W-010",
    "I-W-012",
    "I-W-027",
    "I-W-033",
    "I-W-044",
    "I-W-045",
)
@pytest.mark.parametrize(
    ("key", "template"),
    [pytest.param(k, t, id=k.lower()) for k, t in COMPONENT_TEMPLATES.items()],
)
def test_component_schema_valid_templates_pass_oracle_and_strict(
    key: str, template: ComponentTemplate
) -> None:
    """Valid base component templates pass both the schema oracle and strict parsing."""
    ics = _valid_ics(template)
    assert oracle_violations(_SCHEMAS[template.kind], ics) == [], key
    with with_compat_options(CompatOptions.strict()):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# Exhaustive negative controls grouped by RFC invariant
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-005")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(
        ("VCALENDAR",),
        # Calendar synthesizes PRODID via prodid_factory() by default.
        skip_missing=frozenset({"prodid"}),
        skip_rules=_NO_SKIP,
    ),
)
def test_vcalendar_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VCALENDAR structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-C-003")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(("VEVENT", "VTODO"), skip_missing=_SKIP_DTSTAMP, skip_rules=_NO_SKIP),
)
def test_vevent_vtodo_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VEVENT and VTODO structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-010")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(("VJOURNAL",), skip_missing=_SKIP_DTSTAMP, skip_rules=_NO_SKIP),
)
def test_vjournal_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VJOURNAL structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-009")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(
        ("VFREEBUSY",),
        skip_missing=_SKIP_DTSTAMP,
        # FreeBusy duplicate CONTACT is tracked as xfail in tests/test_freebusy.py.
        skip_rules=frozenset({"duplicate-contact"}),
    ),
)
def test_vfreebusy_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VFREEBUSY structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-007")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(
        ("VTIMEZONE", "STANDARD", "DAYLIGHT"),
        skip_missing=_NO_SKIP,
        skip_rules=_NO_SKIP,
    ),
)
def test_vtimezone_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VTIMEZONE, STANDARD, and DAYLIGHT structural violations are rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(
        ("VALARM-DISPLAY", "VALARM-AUDIO", "VALARM-EMAIL"),
        skip_missing=_NO_SKIP,
        skip_rules=_NO_SKIP,
    ),
)
def test_valarm_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VALARM (AUDIO/DISPLAY/EMAIL) structural violations are rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-033")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(
        ("VAVAILABILITY", "AVAILABLE"),
        skip_missing=_SKIP_DTSTAMP,
        skip_rules=_NO_SKIP,
    ),
)
def test_vavailability_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VAVAILABILITY and AVAILABLE structural violations are rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-012")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(("VLOCATION",), skip_missing=_NO_SKIP, skip_rules=_NO_SKIP),
)
def test_vlocation_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VLOCATION structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-045")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(("VRESOURCE",), skip_missing=_NO_SKIP, skip_rules=_NO_SKIP),
)
def test_vresource_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """VRESOURCE structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)


@pytest.mark.spec_invariant("I-W-044")
@pytest.mark.parametrize(
    ("schema", "case"),
    _params_for(("PARTICIPANT",), skip_missing=_NO_SKIP, skip_rules=_NO_SKIP),
)
def test_participant_schema_violations_rejected(
    schema: ComponentSchema, case: ViolationCase
) -> None:
    """PARTICIPANT structural violations are flagged by oracle and rejected strictly."""
    assert oracle_violations(schema, case.ics), case.rule
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(case.ics)
