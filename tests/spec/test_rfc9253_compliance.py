"""Live RFC 9253 compliance tests for `I-W-021`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VEVENT`, `VTODO`, and `VJOURNAL` for RFC 9253 §4 temporal `RELTYPE`
values, §5 additional `RELTYPE` values, and §9.1 hierarchical `VALUE=UID`
constraints, pairing passing controls with burnable `xfail(strict=True)`
burndowns for documented `partial` gaps in `docs/rfcs/status/rfc9253.yaml`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.journal import Journal
from ical.todo import Todo
from ical.types.relation import RelatedTo, RelationshipType

from .checks.harness import ALL_INVARIANTS
from .checks.registry import run_wire_check
from .checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_RELATED_TO_RELTYPE = _INV_BY_ID["I-W-021"]

_CRLF = EncodeOptions(crlf=True)


def _component_ics(component_kind: str, related_to_line: str) -> str:
    """Build a minimal valid VCALENDAR wrapping a single component with RELATED-TO."""
    if component_kind == "VEVENT":
        body = (
            "BEGIN:VEVENT\r\n"
            "UID:evt-9253-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            "DTSTART:20250501T090000Z\r\n"
            "DTEND:20250501T100000Z\r\n"
            f"{related_to_line}\r\n"
            "END:VEVENT\r\n"
        )
    elif component_kind == "VTODO":
        body = (
            "BEGIN:VTODO\r\n"
            "UID:todo-9253-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            f"{related_to_line}\r\n"
            "END:VTODO\r\n"
        )
    else:
        body = (
            "BEGIN:VJOURNAL\r\n"
            "UID:jour-9253-1\r\n"
            "DTSTAMP:20250501T080000Z\r\n"
            f"{related_to_line}\r\n"
            "END:VJOURNAL\r\n"
        )
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        f"{body}"
        "END:VCALENDAR\r\n"
    )


def _component_related_to(cal: Calendar, component_kind: str) -> list[RelatedTo]:
    """Return the parsed `related_to` list for the single component in `cal`."""
    if component_kind == "VEVENT":
        return cal.events[0].related_to
    if component_kind == "VTODO":
        return cal.todos[0].related_to
    return cal.journal[0].related_to


def _roundtrip(ics: str) -> tuple[Calendar, str]:
    cal = IcsCalendarStream.calendar_from_ics(ics)
    return cal, IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)


@pytest.mark.spec_invariant("I-W-021")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
@pytest.mark.parametrize(
    "reltype",
    [
        pytest.param("FINISHTOSTART", id="finishtostart"),
        pytest.param("FINISHTOFINISH", id="finishtofinish"),
        pytest.param("STARTTOFINISH", id="starttofinish"),
        pytest.param("STARTTOSTART", id="starttostart"),
    ],
)
def test_rfc9253_temporal_reltypes_roundtrip(component_kind: str, reltype: str) -> None:
    """RFC 9253 §4: Temporal RELTYPE values round-trip cleanly across VEVENT, VTODO, and VJOURNAL."""
    ics_before = _component_ics(
        component_kind, f"RELATED-TO;RELTYPE={reltype}:successor-uid-1"
    )
    cal, ics_after = _roundtrip(ics_before)
    rels = _component_related_to(cal, component_kind)
    assert len(rels) == 1
    assert rels[0].uid == "successor-uid-1"
    assert str(rels[0].reltype) == reltype

    errors = run_wire_check(
        _INV_RELATED_TO_RELTYPE, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-021")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
@pytest.mark.parametrize(
    "reltype",
    [
        pytest.param("DEPENDS-ON", id="depends-on"),
        pytest.param("REFID", id="refid"),
        pytest.param("CONCEPT", id="concept"),
        pytest.param("FIRST", id="first"),
        pytest.param("NEXT", id="next"),
        pytest.param("X-CUSTOM-REL", id="x-name"),
    ],
)
def test_rfc9253_additional_reltypes_roundtrip(
    component_kind: str, reltype: str
) -> None:
    """RFC 9253 §5: Additional RELTYPE values round-trip cleanly across VEVENT, VTODO, and VJOURNAL."""
    ics_before = _component_ics(
        component_kind, f"RELATED-TO;RELTYPE={reltype}:target-uid-1"
    )
    cal, ics_after = _roundtrip(ics_before)
    rels = _component_related_to(cal, component_kind)
    assert len(rels) == 1
    assert rels[0].uid == "target-uid-1"
    assert str(rels[0].reltype) == reltype

    errors = run_wire_check(
        _INV_RELATED_TO_RELTYPE, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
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
) -> None:
    """RFC 9253 §9.1: Hierarchical RELTYPEs with default UID value type round-trip cleanly."""
    ics_before = _component_ics(component_kind, related_line)
    cal, ics_after = _roundtrip(ics_before)
    rels = _component_related_to(cal, component_kind)
    assert len(rels) == 1
    assert rels[0].reltype == expected_reltype

    errors = run_wire_check(
        _INV_RELATED_TO_RELTYPE, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-021")
def test_rfc9253_python_constructed_related_to_serializes_valid_wire() -> None:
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
                    RelatedTo(uid="next-1", reltype=RelationshipType("FINISHTOSTART")),
                ],
            )
        ],
        todos=[
            Todo(
                uid="todo-py-1",
                summary="Build",
                related_to=[
                    RelatedTo(uid="dep-1", reltype=RelationshipType("DEPENDS-ON")),
                ],
            )
        ],
        journal=[
            Journal(
                uid="jour-py-1",
                summary="Notes",
                related_to=[
                    RelatedTo(uid="ref-1", reltype=RelationshipType("REFID")),
                ],
            )
        ],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_RELATED_TO_RELTYPE, WirePair(ics_after=ics_after))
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
) -> None:
    """RFC 9253 §9.1: Non-UID value types on PARENT/CHILD/SIBLING violate I-W-021 and are rejected."""
    ics = _component_ics("VTODO", related_line)
    assert run_wire_check(_INV_RELATED_TO_RELTYPE, WirePair(ics_after=ics))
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
@pytest.mark.xfail(
    strict=True,
    reason="REQ-9253-9.1-1: explicit VALUE=UID on RELATED-TO bypasses RelatedTo.__parse_property_value__ and fails validation",
)
def test_rfc9253_hierarchical_reltype_accepts_explicit_value_uid(
    related_line: str,
    expected_reltype: RelationshipType,
) -> None:
    """RFC 9253 §9.1: Explicit VALUE=UID with PARENT/CHILD/SIBLING MUST parse and round-trip."""
    ics_before = _component_ics("VTODO", related_line)
    assert not run_wire_check(_INV_RELATED_TO_RELTYPE, WirePair(ics_after=ics_before))

    cal, ics_after = _roundtrip(ics_before)
    assert len(cal.todos[0].related_to) == 1
    assert cal.todos[0].related_to[0].reltype == expected_reltype

    errors = run_wire_check(
        _INV_RELATED_TO_RELTYPE, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors
