"""Live RFC 9253 compliance tests for `I-W-021` and `I-W-036`-`I-W-039`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VEVENT`, `VTODO`, and `VJOURNAL` for RFC 9253 §4/§5/§9.1 `RELATED-TO`
extensions (`RELTYPE`, `VALUE=URI`, `GAP`), §8.1 `CONCEPT`, §8.3 `REFID`, and
§1.4/§2/§6.1/§7/§8.2 `LINK`, pairing passing controls with narrow
`xfail(strict=True)` burndowns for documented `not_implemented` gaps in
`docs/rfcs/status/rfc9253.yaml`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.journal import Journal
from ical.todo import Todo
from ical.types.relation import RelatedTo, RelationshipType

from .builders import wrap_component, wrap_vcalendar, wrap_vevent
from .conftest import CRLF_OPTIONS, IcsRoundtripFn, WireCheckFn


def _component_ics(component_kind: str, related_to_line: str) -> str:
    """Build a minimal valid VCALENDAR wrapping a single component with RELATED-TO."""
    if component_kind == "VEVENT":
        return wrap_vevent(
            [related_to_line], uid="evt-9253-1", dtstamp="20250501T080000Z"
        )
    uid = "todo-9253-1" if component_kind == "VTODO" else "jour-9253-1"
    return wrap_component(
        component_kind, [related_to_line], uid=uid, dtstamp="20250501T080000Z"
    )


def _component_related_to(cal: Calendar, component_kind: str) -> list[RelatedTo]:
    """Return the parsed `related_to` list for the single component in `cal`."""
    if component_kind == "VEVENT":
        return cal.events[0].related_to
    if component_kind == "VTODO":
        return cal.todos[0].related_to
    return cal.journal[0].related_to


@pytest.mark.spec_invariant("I-W-021")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
@pytest.mark.parametrize(
    "reltype",
    [
        # RFC 9253 §4 temporal RELTYPEs
        pytest.param("FINISHTOSTART", id="finishtostart"),
        pytest.param("FINISHTOFINISH", id="finishtofinish"),
        pytest.param("STARTTOFINISH", id="starttofinish"),
        pytest.param("STARTTOSTART", id="starttostart"),
        # RFC 9253 §5 additional RELTYPEs
        pytest.param("DEPENDS-ON", id="depends-on"),
        pytest.param("REFID", id="refid"),
        pytest.param("CONCEPT", id="concept"),
        pytest.param("FIRST", id="first"),
        pytest.param("NEXT", id="next"),
        pytest.param("X-CUSTOM-REL", id="x-name"),
    ],
)
def test_rfc9253_reltypes_roundtrip(
    component_kind: str,
    reltype: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §4/§5: Temporal and additional RELTYPE values round-trip cleanly across components."""
    ics_before = _component_ics(
        component_kind, f"RELATED-TO;RELTYPE={reltype}:target-uid-1"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    rels = _component_related_to(cal, component_kind)
    assert len(rels) == 1
    assert rels[0].uid == "target-uid-1"
    assert str(rels[0].reltype) == reltype

    errors = wire_check("I-W-021", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-021")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
@pytest.mark.parametrize(
    ("related_line", "expected_reltype"),
    [
        pytest.param(
            "RELATED-TO:parent-uid-1", RelationshipType.PARENT, id="default-parent"
        ),
        pytest.param(
            "RELATED-TO;RELTYPE=PARENT:parent-uid-1",
            RelationshipType.PARENT,
            id="explicit-parent",
        ),
        pytest.param(
            "RELATED-TO;RELTYPE=CHILD:child-uid-1", RelationshipType.CHILD, id="child"
        ),
        pytest.param(
            "RELATED-TO;RELTYPE=SIBLING:sibling-uid-1",
            RelationshipType.SIBLING,
            id="sibling",
        ),
    ],
)
def test_rfc9253_hierarchical_reltypes_default_uid_roundtrip(
    component_kind: str,
    related_line: str,
    expected_reltype: RelationshipType,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §9.1: Hierarchical RELTYPEs with default UID value type round-trip cleanly."""
    ics_before = _component_ics(component_kind, related_line)
    cal, ics_after = ics_roundtrip(ics_before)
    rels = _component_related_to(cal, component_kind)
    assert len(rels) == 1
    assert rels[0].reltype == expected_reltype

    errors = wire_check("I-W-021", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-021")
def test_rfc9253_python_constructed_related_to_serializes_valid_wire(
    wire_check: WireCheckFn,
) -> None:
    """Passing control: Python-constructed RelatedTo across VEVENT, VTODO, and VJOURNAL satisfies I-W-021."""
    cal = Calendar(
        events=[
            Event(
                uid="evt-py-1",
                summary="Kickoff",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                related_to=[
                    RelatedTo(uid="parent-1", reltype=RelationshipType.PARENT),
                    RelatedTo(uid="next-1", reltype=RelationshipType.FINISHTOSTART),
                ],
            )
        ],
        todos=[
            Todo(
                uid="todo-py-1",
                summary="Build",
                related_to=[
                    RelatedTo(uid="dep-1", reltype=RelationshipType.DEPENDS_ON),
                ],
            )
        ],
        journal=[
            Journal(
                uid="jour-py-1",
                summary="Notes",
                related_to=[
                    RelatedTo(uid="ref-1", reltype=RelationshipType.REFID),
                    RelatedTo(uid="concept-1", reltype=RelationshipType.CONCEPT),
                ],
            )
        ],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-021", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-021")
@pytest.mark.parametrize(
    "related_line",
    [
        pytest.param(
            "RELATED-TO;VALUE=URI;RELTYPE=PARENT:https://example.com/parent.ics",
            id="uri-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=URI;RELTYPE=CHILD:https://example.com/child.ics",
            id="uri-child",
        ),
        pytest.param(
            "RELATED-TO;VALUE=URI;RELTYPE=SIBLING:https://example.com/sibling.ics",
            id="uri-sibling",
        ),
        pytest.param(
            "RELATED-TO;VALUE=URI:https://example.com/default-parent.ics",
            id="uri-default-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=XML-REFERENCE;RELTYPE=PARENT:https://example.com/doc.xml#p",
            id="xml-reference-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=TEXT;RELTYPE=PARENT:parent-uid-1",
            id="text-parent",
        ),
    ],
)
def test_rfc9253_hierarchical_reltype_rejects_non_uid_value_type(
    related_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §9.1: Non-UID value types on PARENT/CHILD/SIBLING violate I-W-021 and are rejected."""
    ics = _component_ics("VTODO", related_line)
    assert wire_check("I-W-021", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-021")
@pytest.mark.parametrize(
    ("related_line", "expected_reltype"),
    [
        pytest.param(
            "RELATED-TO;VALUE=UID;RELTYPE=PARENT:parent-uid-1",
            RelationshipType.PARENT,
            id="value-uid-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=UID;RELTYPE=CHILD:child-uid-1",
            RelationshipType.CHILD,
            id="value-uid-child",
        ),
        pytest.param(
            "RELATED-TO;VALUE=UID;RELTYPE=SIBLING:sibling-uid-1",
            RelationshipType.SIBLING,
            id="value-uid-sibling",
        ),
        pytest.param(
            "RELATED-TO;VALUE=UID:parent-uid-1",
            RelationshipType.PARENT,
            id="value-uid-default-parent",
        ),
    ],
)
def test_rfc9253_hierarchical_reltype_accepts_explicit_value_uid(
    related_line: str,
    expected_reltype: RelationshipType,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §9.1: Explicit VALUE=UID with PARENT/CHILD/SIBLING MUST parse and round-trip."""
    ics_before = _component_ics("VTODO", related_line)
    assert not wire_check("I-W-021", ics_after=ics_before)

    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.todos[0].related_to) == 1
    assert cal.todos[0].related_to[0].reltype == expected_reltype
    errors = wire_check("I-W-021", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-036: RFC 9253 §6.2 & §9.1 (RELATED-TO GAP and VALUE=URI)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-036")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
def test_rfc9253_related_to_without_gap_roundtrip_control(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: temporal RELATED-TO without GAP/URI round-trips cleanly through ical."""
    ics_before = _component_ics(
        component_kind, "RELATED-TO;RELTYPE=FINISHTOSTART:todo-2"
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-036", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-036")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
@pytest.mark.parametrize(
    "gap_line",
    [
        pytest.param("RELATED-TO;RELTYPE=FINISHTOSTART;GAP=P1D:todo-2", id="lag-p1d"),
        pytest.param(
            "RELATED-TO;RELTYPE=FINISHTOSTART;GAP=+P2D:todo-2", id="lag-plus-p2d"
        ),
        pytest.param(
            "RELATED-TO;RELTYPE=STARTTOSTART;GAP=-PT2H:todo-2", id="lead-minus-pt2h"
        ),
    ],
)
def test_rfc9253_related_to_gap_roundtrip(
    component_kind: str,
    gap_line: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §6.2: RELATED-TO GAP duration round-trips cleanly across components."""
    ics_before = _component_ics(component_kind, gap_line)
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-036", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-036")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
def test_rfc9253_related_to_value_uri_roundtrip(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §9.1: Non-hierarchical RELATED-TO with VALUE=URI round-trips cleanly."""
    ics_before = _component_ics(
        component_kind,
        "RELATED-TO;VALUE=URI;RELTYPE=FINISHTOSTART:https://example.com/task-1.ics",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-036", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-036")
def test_rfc9253_related_to_value_uri_and_gap_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §6.2 & §9.1: Combined VALUE=URI and GAP=+P2D round-trips cleanly."""
    ics_before = _component_ics(
        "VEVENT",
        "RELATED-TO;VALUE=URI;RELTYPE=FINISHTOSTART;GAP=+P2D:https://example.com/task-1.ics",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-036", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-036")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param(
            "RELATED-TO;RELTYPE=FINISHTOSTART;GAP=1DAY:todo-2",
            id="malformed-gap",
        ),
        pytest.param(
            "RELATED-TO;RELTYPE=FINISHTOSTART;GAP=P1D;GAP=P2D:todo-2",
            id="duplicate-gap",
        ),
        pytest.param(
            "RELATED-TO;VALUE=URI;RELTYPE=DEPENDS-ON:not-a-uri",
            id="invalid-uri",
        ),
    ],
)
def test_rfc9253_related_to_rejects_invalid_gap_or_uri(
    bad_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §6.2 & §9.1: Invalid GAP or VALUE=URI MUST raise CalendarParseError."""
    bad_ics = _component_ics("VTODO", bad_line)
    assert wire_check("I-W-036", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


# ---------------------------------------------------------------------------
# I-W-037: RFC 9253 §8.1 (CONCEPT Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-037")
@pytest.mark.parametrize(
    ("component_kind", "attr"),
    [("VEVENT", "events"), ("VTODO", "todos"), ("VJOURNAL", "journal")],
)
def test_rfc9253_concept_valid_roundtrip(
    component_kind: str,
    attr: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §8.1: Valid CONCEPT URIs parse into typed fields and round-trip without loss."""
    ics_before = _component_ics(
        component_kind,
        "CONCEPT:https://example.com/event-types/arts/music",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert getattr(cal, attr)[0].concept == [
        "https://example.com/event-types/arts/music"
    ]
    errors = wire_check("I-W-037", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-037")
def test_rfc9253_concept_vcalendar_and_explicit_value_uri_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §8.1: Multiple CONCEPTs on VCALENDAR and explicit VALUE=URI round-trip cleanly."""
    ics_before = wrap_vcalendar(
        [
            "CONCEPT:https://example.com/calendars/work",
            "BEGIN:VTODO",
            "UID:todo-concept-1",
            "DTSTAMP:20250501T080000Z",
            "CONCEPT;VALUE=URI:https://example.com/tasks/ops",
            "CONCEPT;X-SOURCE=taxonomy:urn:example:topic:engineering",
            "END:VTODO",
        ]
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.concept == ["https://example.com/calendars/work"]
    assert cal.todos[0].concept == [
        "https://example.com/tasks/ops",
        "urn:example:topic:engineering",
    ]
    assert "CONCEPT;X-SOURCE=taxonomy:urn:example:topic:engineering" in ics_after
    errors = wire_check("I-W-037", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-037")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param("CONCEPT:not-a-uri", id="non-uri"),
        pytest.param(
            "CONCEPT;VALUE=TEXT:https://example.com/event-types/music",
            id="wrong-value-type",
        ),
    ],
)
def test_rfc9253_concept_rejects_invalid_wire(
    bad_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §8.1: Invalid CONCEPT value or VALUE type MUST raise CalendarParseError."""
    bad_ics = _component_ics("VEVENT", bad_line)
    assert wire_check("I-W-037", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


# ---------------------------------------------------------------------------
# I-W-038: RFC 9253 §8.3 (REFID Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-038")
@pytest.mark.parametrize(
    ("component_kind", "attr"),
    [("VEVENT", "events"), ("VTODO", "todos"), ("VJOURNAL", "journal")],
)
def test_rfc9253_refid_valid_roundtrip(
    component_kind: str,
    attr: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §8.3: Valid REFID values parse into typed fields and round-trip without loss."""
    ics_before = _component_ics(component_kind, "REFID:itinerary-2025-05-01")
    cal, ics_after = ics_roundtrip(ics_before)
    assert getattr(cal, attr)[0].refid == ["itinerary-2025-05-01"]
    errors = wire_check("I-W-038", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-038")
def test_rfc9253_refid_vcalendar_escaped_and_explicit_value_text_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §8.3: Escaped TEXT REFID, VALUE=TEXT, and X-* params round-trip cleanly."""
    ics_before = wrap_vcalendar(
        [
            r"REFID:proj\,alpha\;q2",
            "BEGIN:VTODO",
            "UID:todo-refid-1",
            "DTSTAMP:20250501T080000Z",
            "REFID;VALUE=TEXT:itinerary-2025-05-01",
            "REFID;X-GROUP=travel:trip-2025",
            "END:VTODO",
        ]
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.refid == ["proj,alpha;q2"]
    assert cal.todos[0].refid == ["itinerary-2025-05-01", "trip-2025"]
    assert "REFID;X-GROUP=travel:trip-2025" in ics_after
    errors = wire_check("I-W-038", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-038")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param("REFID:", id="empty-value"),
        pytest.param(
            "REFID;VALUE=URI:https://example.com/itinerary", id="wrong-value-type"
        ),
    ],
)
def test_rfc9253_refid_rejects_invalid_wire(
    bad_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §8.3: Empty REFID or non-TEXT VALUE type MUST raise CalendarParseError."""
    bad_ics = _component_ics("VEVENT", bad_line)
    assert wire_check("I-W-038", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


# ---------------------------------------------------------------------------
# I-W-039: RFC 9253 §1.4, §2, §6.1, §7, §8.2 (LINK Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-039")
@pytest.mark.parametrize(
    ("component_kind", "attr"),
    [("VEVENT", "events"), ("VTODO", "todos"), ("VJOURNAL", "journal")],
)
def test_rfc9253_link_valid_roundtrip(
    component_kind: str,
    attr: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §1.4/§8.2: Valid LINK parses into typed fields and round-trips without becoming ATTACH."""
    ics_before = _component_ics(
        component_kind,
        "LINK;LINKREL=SOURCE;LABEL=Venue;VALUE=URI:https://example.com/events",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    comp = getattr(cal, attr)[0]
    assert len(comp.link) == 1
    assert comp.link[0].value == "https://example.com/events"
    assert comp.link[0].linkrel == "SOURCE"
    assert comp.link[0].label == "Venue"
    assert comp.attach == []
    errors = wire_check("I-W-039", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-039")
def test_rfc9253_link_rich_variants_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §2/§6.1/§7/§8.2: LINK VALUE=UID, XML-REFERENCE, FMTTYPE/LANGUAGE, URI LINKREL, and ATTACH coexistence."""
    ics_before = wrap_vcalendar(
        [],
        extra=(
            "LINK;LINKREL=alternate;VALUE=URI:https://example.com/calendar.html\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:evt-target\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\n"
            "DTEND:20250501T100000Z\r\n"
            "ATTACH:https://example.com/agenda.pdf\r\n"
            "LINK;LINKREL=SOURCE;LABEL=Venue;FMTTYPE=text/html;LANGUAGE=en;VALUE=URI:https://example.com/events\r\n"
            'LINK;LINKREL="https://example.com/linkrel/cost";VALUE=XML-REFERENCE:https://example.com/doc.xml#xpointer(//Cost)\r\n'
            "END:VEVENT\r\n"
            "BEGIN:VTODO\r\n"
            "UID:todo-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            "LINK;LINKREL=related;VALUE=UID:evt-target\r\n"
            "END:VTODO\r\n"
        ),
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.link) == 1
    assert len(cal.events[0].link) == 2
    assert len(cal.events[0].attach) == 1
    assert len(cal.todos[0].link) == 1
    assert cal.todos[0].link[0].value == "evt-target"
    errors = wire_check("I-W-039", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-039")
@pytest.mark.parametrize(
    "bad_link",
    [
        pytest.param(
            "LINK;VALUE=URI:https://example.com/events",
            id="missing-linkrel",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE:https://example.com/events",
            id="missing-value-param",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE;VALUE=TEXT:plain-text",
            id="invalid-value-text",
        ),
        pytest.param(
            'LINK;LINKREL="bad linkrel!";VALUE=URI:https://example.com/events',
            id="invalid-linkrel",
        ),
        pytest.param(
            "LINK;LINKREL=SOURCE;FMTTYPE=not-a-mime;VALUE=URI:https://example.com/events",
            id="invalid-fmttype",
        ),
        pytest.param(
            "LINK;LINKREL=describedby;VALUE=XML-REFERENCE:https://example.com/doc.xml",
            id="xml-reference-missing-fragment",
        ),
        pytest.param(
            "LINK;LINKREL=related;VALUE=UID:nonexistent-uid",
            id="dangling-uid",
        ),
        pytest.param(
            "LINK;LINKREL=related;VALUE=UID:evt-9253-1",
            id="self-uid",
        ),
    ],
)
def test_rfc9253_link_rejects_invalid_wire(
    bad_link: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9253 §2/§6.1/§8.2: Invalid LINK properties MUST raise CalendarParseError."""
    ics = _component_ics("VEVENT", bad_link)
    assert wire_check("I-W-039", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)
