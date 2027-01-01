"""Clean-room declarative RFC component structural schema oracle (Layer 3a).

Uses ONLY the Python standard library and `checks/abnf.py` (zero imports from
`ical`) to capture component-level cardinality, nesting, exclusivity, and
co-requirement rules across RFC 5545, RFC 7953, RFC 9073, and RFC 9074.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .abnf import ComponentNode


@dataclass(frozen=True)
class ComponentSchema:
    """Declarative RFC structural rules for one iCalendar component."""

    kind: str
    allowed_parents: frozenset[str] = frozenset()
    required_once: frozenset[str] = frozenset()
    required_multi: frozenset[str] = frozenset()
    optional_once: frozenset[str] = frozenset()
    forbidden: frozenset[str] = frozenset()
    mutually_exclusive: tuple[tuple[str, str], ...] = ()
    co_required: tuple[tuple[str, str], ...] = ()
    requires: tuple[tuple[str, str], ...] = ()
    base_props: dict[str, str] = field(default_factory=dict)
    sample_props: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SchemaViolationCase:
    """A generated structural negative test case for a component schema."""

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
}


def validate_component_schema(
    node: ComponentNode,
    schema: ComponentSchema,
    *,
    parent_kind: str | None = None,
) -> list[str]:
    """Validate `node` against `schema`, returning plain-English violation messages."""
    errors: list[str] = []
    if (
        parent_kind is not None
        and schema.allowed_parents
        and parent_kind not in schema.allowed_parents
    ):
        errors.append(f"{node.path}: {schema.kind} is not allowed inside {parent_kind}")

    counts: dict[str, int] = {}
    for prop in node.props:
        counts[prop.name] = counts.get(prop.name, 0) + 1

    for prop_name in sorted(schema.required_once):
        count = counts.get(prop_name, 0)
        if count == 0:
            errors.append(
                f"{node.path}: {schema.kind} missing required {prop_name.upper()}"
            )
        elif count > 1:
            errors.append(
                f"{node.path}: {prop_name.upper()} must not occur more than once on {schema.kind}"
            )

    errors.extend(
        f"{node.path}: {schema.kind} missing required {prop_name.upper()}"
        for prop_name in sorted(schema.required_multi)
        if counts.get(prop_name, 0) == 0
    )

    errors.extend(
        f"{node.path}: {prop_name.upper()} must not occur more than once on {schema.kind}"
        for prop_name in sorted(schema.optional_once)
        if counts.get(prop_name, 0) > 1
    )

    errors.extend(
        f"{node.path}: {prop_name.upper()} is forbidden on {schema.kind}"
        for prop_name in sorted(schema.forbidden)
        if counts.get(prop_name, 0) > 0
    )

    for a, b in schema.mutually_exclusive:
        if counts.get(a, 0) > 0 and counts.get(b, 0) > 0:
            errors.append(
                f"{node.path}: {schema.kind} must not specify both {a.upper()} and {b.upper()}"
            )

    for a, b in schema.co_required:
        if (counts.get(a, 0) > 0) != (counts.get(b, 0) > 0):
            errors.append(
                f"{node.path}: {schema.kind} must specify both {a.upper()} and {b.upper()} or neither"
            )

    for dep, req in schema.requires:
        if counts.get(dep, 0) > 0 and counts.get(req, 0) == 0:
            errors.append(
                f"{node.path}: {schema.kind} {dep.upper()} requires {req.upper()}"
            )

    return errors


def wrap_schema_component(
    kind: str, prop_lines: list[str], *, parent: str = "VCALENDAR"
) -> str:
    """Wrap component property lines into a valid RFC 5545 VCALENDAR stream."""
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
        body = [
            "BEGIN:VTIMEZONE",
            "TZID:X-Test-TZ",
            *body,
            "END:VTIMEZONE",
        ]
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SpecSchema//EN",
        *body,
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def _sample_line(schema: ComponentSchema, prop: str) -> str:
    return schema.sample_props.get(
        prop, schema.base_props.get(prop, _DEFAULT_SAMPLES[prop])
    )


def generate_schema_violations(
    schema: ComponentSchema,
    *,
    default_parent: str = "VCALENDAR",
    skip_missing: frozenset[str] = frozenset({"dtstamp"}),
) -> list[SchemaViolationCase]:
    """Generate exhaustive structural negative ICS cases from `schema`."""
    cases: list[SchemaViolationCase] = []

    for prop in sorted(schema.required_once | schema.required_multi):
        if prop in skip_missing or prop not in schema.base_props:
            continue
        lines = [v for k, v in schema.base_props.items() if k != prop]
        cases.append(
            SchemaViolationCase(
                component=schema.kind,
                rule=f"missing-{prop}",
                ics=wrap_schema_component(schema.kind, lines, parent=default_parent),
            )
        )

    for prop in sorted(schema.required_once | schema.optional_once):
        if (
            prop not in _DEFAULT_SAMPLES
            and prop not in schema.sample_props
            and prop not in schema.base_props
        ):
            continue
        lines = list(schema.base_props.values())
        sample = _sample_line(schema, prop)
        if prop not in schema.base_props:
            for a, b in schema.mutually_exclusive:
                if prop == a and b in schema.base_props:
                    lines = [v for k, v in schema.base_props.items() if k != b]
                elif prop == b and a in schema.base_props:
                    lines = [v for k, v in schema.base_props.items() if k != a]
            lines.append(sample)
        lines.append(sample)
        cases.append(
            SchemaViolationCase(
                component=schema.kind,
                rule=f"duplicate-{prop}",
                ics=wrap_schema_component(schema.kind, lines, parent=default_parent),
            )
        )

    for prop in sorted(schema.forbidden):
        lines = [*schema.base_props.values(), _sample_line(schema, prop)]
        cases.append(
            SchemaViolationCase(
                component=schema.kind,
                rule=f"forbidden-{prop}",
                ics=wrap_schema_component(schema.kind, lines, parent=default_parent),
            )
        )

    for a, b in schema.mutually_exclusive:
        lines = list(schema.base_props.values())
        if a not in schema.base_props:
            lines.append(_sample_line(schema, a))
        if b not in schema.base_props:
            lines.append(_sample_line(schema, b))
        cases.append(
            SchemaViolationCase(
                component=schema.kind,
                rule=f"exclusive-{a}-{b}",
                ics=wrap_schema_component(schema.kind, lines, parent=default_parent),
            )
        )

    for a, b in schema.co_required:
        for present, missing in ((a, b), (b, a)):
            lines = [v for k, v in schema.base_props.items() if k not in {a, b}]
            lines.append(_sample_line(schema, present))
            cases.append(
                SchemaViolationCase(
                    component=schema.kind,
                    rule=f"corequired-{present}-without-{missing}",
                    ics=wrap_schema_component(
                        schema.kind, lines, parent=default_parent
                    ),
                )
            )

    for dep, req in schema.requires:
        lines = [v for k, v in schema.base_props.items() if k not in {dep, req}]
        lines.append(_sample_line(schema, dep))
        cases.append(
            SchemaViolationCase(
                component=schema.kind,
                rule=f"requires-{dep}-without-{req}",
                ics=wrap_schema_component(schema.kind, lines, parent=default_parent),
            )
        )

    bad_parent = "VJOURNAL" if "VJOURNAL" not in schema.allowed_parents else "VTIMEZONE"
    if schema.allowed_parents and bad_parent not in schema.allowed_parents:
        cases.append(
            SchemaViolationCase(
                component=schema.kind,
                rule=f"invalid-parent-{bad_parent}",
                ics=wrap_schema_component(
                    schema.kind, list(schema.base_props.values()), parent=bad_parent
                ),
            )
        )

    return cases


VEVENT_SCHEMA = ComponentSchema(
    kind="VEVENT",
    allowed_parents=frozenset({"VCALENDAR"}),
    required_once=frozenset({"uid", "dtstamp"}),
    optional_once=frozenset(
        {
            "class",
            "created",
            "description",
            "dtstart",
            "dtend",
            "duration",
            "geo",
            "last-modified",
            "location",
            "organizer",
            "priority",
            "sequence",
            "status",
            "summary",
            "transp",
            "url",
            "recurrence-id",
            "color",
        }
    ),
    mutually_exclusive=(("dtend", "duration"),),
    base_props={
        "uid": "UID:ev-1",
        "dtstamp": "DTSTAMP:20260101T000000Z",
        "dtstart": "DTSTART:20260101T090000Z",
        "dtend": "DTEND:20260101T100000Z",
    },
)

VTODO_SCHEMA = ComponentSchema(
    kind="VTODO",
    allowed_parents=frozenset({"VCALENDAR"}),
    required_once=frozenset({"uid", "dtstamp"}),
    optional_once=frozenset(
        {
            "class",
            "completed",
            "created",
            "description",
            "dtstart",
            "due",
            "duration",
            "geo",
            "last-modified",
            "location",
            "organizer",
            "percent-complete",
            "priority",
            "recurrence-id",
            "sequence",
            "status",
            "summary",
            "url",
            "color",
        }
    ),
    mutually_exclusive=(("due", "duration"),),
    requires=(("duration", "dtstart"),),
    base_props={
        "uid": "UID:td-1",
        "dtstamp": "DTSTAMP:20260101T000000Z",
        "dtstart": "DTSTART:20260101T090000Z",
        "due": "DUE:20260101T100000Z",
    },
    sample_props={"status": "STATUS:NEEDS-ACTION"},
)

VJOURNAL_SCHEMA = ComponentSchema(
    kind="VJOURNAL",
    allowed_parents=frozenset({"VCALENDAR"}),
    required_once=frozenset({"uid", "dtstamp"}),
    optional_once=frozenset(
        {
            "class",
            "created",
            "dtstart",
            "last-modified",
            "organizer",
            "recurrence-id",
            "sequence",
            "status",
            "summary",
            "url",
            "color",
        }
    ),
    forbidden=frozenset({"dtend", "due", "duration"}),
    base_props={
        "uid": "UID:jr-1",
        "dtstamp": "DTSTAMP:20260101T000000Z",
        "summary": "SUMMARY:Notes",
    },
    sample_props={"status": "STATUS:DRAFT"},
)

VFREEBUSY_SCHEMA = ComponentSchema(
    kind="VFREEBUSY",
    allowed_parents=frozenset({"VCALENDAR"}),
    required_once=frozenset({"uid", "dtstamp"}),
    optional_once=frozenset({"dtstart", "dtend", "organizer", "url"}),
    base_props={
        "uid": "UID:fb-1",
        "dtstamp": "DTSTAMP:20260101T000000Z",
        "dtstart": "DTSTART:20260101T090000Z",
        "dtend": "DTEND:20260101T100000Z",
    },
)

VALARM_DISPLAY_SCHEMA = ComponentSchema(
    kind="VALARM",
    allowed_parents=frozenset({"VEVENT", "VTODO"}),
    required_once=frozenset({"action", "trigger", "description"}),
    optional_once=frozenset({"duration", "repeat", "uid", "acknowledged", "proximity"}),
    forbidden=frozenset({"summary", "attendee", "attach"}),
    co_required=(("repeat", "duration"),),
    base_props={
        "action": "ACTION:DISPLAY",
        "trigger": "TRIGGER:-PT15M",
        "description": "DESCRIPTION:Reminder",
    },
)

VAVAILABILITY_SCHEMA = ComponentSchema(
    kind="VAVAILABILITY",
    allowed_parents=frozenset({"VCALENDAR"}),
    required_once=frozenset({"uid", "dtstamp"}),
    optional_once=frozenset(
        {
            "busytype",
            "class",
            "created",
            "description",
            "dtstart",
            "dtend",
            "duration",
            "last-modified",
            "location",
            "organizer",
            "priority",
            "sequence",
            "summary",
            "url",
        }
    ),
    mutually_exclusive=(("dtend", "duration"),),
    requires=(("duration", "dtstart"),),
    base_props={
        "uid": "UID:av-1",
        "dtstamp": "DTSTAMP:20260101T000000Z",
        "dtstart": "DTSTART:20260101T090000Z",
        "dtend": "DTEND:20260101T170000Z",
    },
)

AVAILABLE_SCHEMA = ComponentSchema(
    kind="AVAILABLE",
    allowed_parents=frozenset({"VAVAILABILITY"}),
    required_once=frozenset({"uid", "dtstamp", "dtstart"}),
    optional_once=frozenset(
        {
            "created",
            "description",
            "dtend",
            "duration",
            "last-modified",
            "location",
            "recurrence-id",
            "sequence",
            "summary",
        }
    ),
    mutually_exclusive=(("dtend", "duration"),),
    base_props={
        "uid": "UID:avail-1",
        "dtstamp": "DTSTAMP:20260101T000000Z",
        "dtstart": "DTSTART:20260101T090000Z",
        "dtend": "DTEND:20260101T120000Z",
    },
)

VLOCATION_SCHEMA = ComponentSchema(
    kind="VLOCATION",
    allowed_parents=frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY", "VALARM"}),
    required_once=frozenset({"uid"}),
    optional_once=frozenset({"description", "geo", "name", "location-type", "url"}),
    base_props={"uid": "UID:loc-1", "name": "NAME:HQ"},
)

VRESOURCE_SCHEMA = ComponentSchema(
    kind="VRESOURCE",
    allowed_parents=frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"}),
    required_once=frozenset({"uid"}),
    optional_once=frozenset({"description", "geo", "name", "resource-type"}),
    base_props={"uid": "UID:res-1", "name": "NAME:Projector"},
)

PARTICIPANT_SCHEMA = ComponentSchema(
    kind="PARTICIPANT",
    allowed_parents=frozenset({"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"}),
    required_once=frozenset({"uid", "participant-type"}),
    optional_once=frozenset(
        {
            "calendar-address",
            "created",
            "description",
            "dtstamp",
            "geo",
            "last-modified",
            "priority",
            "sequence",
            "status",
            "summary",
            "url",
        }
    ),
    base_props={
        "uid": "UID:part-1",
        "participant-type": "PARTICIPANT-TYPE:ACTIVE",
    },
)
