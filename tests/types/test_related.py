"""Tests for RELATED-TO data types."""

import datetime

import pytest
from ical.exceptions import CalendarParseError

from ical.calendar_stream import IcsCalendarStream
from ical.component import ComponentModel
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import Duration, RelatedTo, RelatedValueType, RelationshipType


class FakeModel(ComponentModel):
    """Model under test."""

    example: RelatedTo


def test_default_reltype() -> None:
    """Test for no explicit reltype specified."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example",
                    value="example-uid@example.com",
                    params=[ParsedPropertyParameter(name="RELTYPE", values=["PARENT"])],
                )
            ]
        },
    )
    assert model.example
    assert model.example.uid == "example-uid@example.com"
    assert model.example.reltype == "PARENT"


@pytest.mark.parametrize(
    ("reltype", "expected"),
    [
        ("PARENT", RelationshipType.PARENT),
        ("parent", RelationshipType.PARENT),
        ("CHILD", RelationshipType.CHILD),
        ("Child", RelationshipType.CHILD),
        ("SIBLING", RelationshipType.SIBLING),
        ("sibling", RelationshipType.SIBLING),
        ("SIBBLING", RelationshipType.SIBBLING),
        ("FIRST", RelationshipType.FIRST),
        ("first", RelationshipType.FIRST),
        ("NEXT", RelationshipType.NEXT),
        ("next", RelationshipType.NEXT),
        ("FINISHTOSTART", RelationshipType.FINISHTOSTART),
        ("finishtostart", RelationshipType.FINISHTOSTART),
        ("FINISHTOFINISH", RelationshipType.FINISHTOFINISH),
        ("STARTTOFINISH", RelationshipType.STARTTOFINISH),
        ("STARTTOSTART", RelationshipType.STARTTOSTART),
        ("DEPENDS-ON", RelationshipType.DEPENDS_ON),
        ("depends-on", RelationshipType.DEPENDS_ON),
        ("REFID", RelationshipType.REFID),
        ("CONCEPT", RelationshipType.CONCEPT),
    ],
)
def test_reltype(reltype: str, expected: RelationshipType) -> None:
    """Test explicit reltype specified with both lowercase and uppercase parameter name."""

    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example",
                    value="example-uid@example.com",
                    params=[ParsedPropertyParameter(name="RELTYPE", values=[reltype])],
                )
            ]
        },
    )
    assert model.example
    assert model.example.uid == "example-uid@example.com"
    assert model.example.reltype == expected


@pytest.mark.parametrize(
    "reltype",
    [
        "SNOOZE",
        "DEPENDS-ON",
        "FINISHTOSTART",
        "CONCEPT",
        "REFID",
        "X-CUSTOM",
        "x-custom",
    ],
)
def test_extensible_reltype(reltype: str) -> None:
    """RFC 5545/9074/9253 and X-* RELTYPE values parse as RelationshipType preserving case."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example",
                    value="example-uid@example.com",
                    params=[ParsedPropertyParameter(name="reltype", values=[reltype])],
                )
            ]
        },
    )
    assert model.example.uid == "example-uid@example.com"
    assert isinstance(model.example.reltype, RelationshipType)
    assert model.example.reltype == reltype
    assert model.example.reltype.value == reltype


@pytest.mark.parametrize("param", ["RELTYPE=", 'RELTYPE=""'])
def test_empty_reltype_rejected(param: str) -> None:
    """Empty RELTYPE values are rejected rather than round-tripping as PARENT."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20250101T100000Z\r\n"
        f"RELATED-TO;{param}:parent-uid\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    ("component", "attr", "reltype"),
    [
        ("VEVENT", "events", "SNOOZE"),
        ("VTODO", "todos", "DEPENDS-ON"),
        ("VJOURNAL", "journal", "x-custom"),
    ],
)
def test_extensible_reltype_roundtrip(component: str, attr: str, reltype: str) -> None:
    """Extensible RELTYPE values parse and serialize cleanly across components."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        f"BEGIN:{component}\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20250101T100000Z\r\n"
        f"RELATED-TO;RELTYPE={reltype}:parent-uid\r\n"
        f"END:{component}\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    items = getattr(calendar, attr)
    assert len(items) == 1
    assert items[0].related_to == [
        RelatedTo(uid="parent-uid", reltype=RelationshipType(reltype))
    ]
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    assert f"RELATED-TO;RELTYPE={reltype}:parent-uid" in serialized


def test_too_many_reltype_values() -> None:
    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {
                "example": [
                    ParsedProperty(
                        name="example",
                        value="example-uid@example.com",
                        params=[
                            ParsedPropertyParameter(
                                name="reltype", values=["PARENT", "SIBBLING"]
                            )
                        ],
                    )
                ]
            },
        )


def test_encode_default_reltype() -> None:
    """Test encoded period."""

    model = FakeModel(example=RelatedTo(uid="example-uid@example.com"))
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="example-uid@example.com",
                params=[ParsedPropertyParameter(name="RELTYPE", values=["PARENT"])],
            ),
        ],
    )


def test_encode_reltype() -> None:
    """Test encoded period."""

    model = FakeModel(
        example=RelatedTo(uid="example-uid@example.com", reltype=RelationshipType.CHILD)
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="example-uid@example.com",
                params=[ParsedPropertyParameter(name="RELTYPE", values=["CHILD"])],
            ),
        ],
    )

    data = RelatedTo(uid="example-uid@example.com", reltype=RelationshipType.SIBLING)
    prop = RelatedTo.__encode_property__(data)
    assert data == RelatedTo(
        uid="example-uid@example.com", reltype=RelationshipType.SIBLING
    )
    assert prop == ParsedProperty(
        name="",
        value="example-uid@example.com",
        params=[ParsedPropertyParameter(name="RELTYPE", values=["SIBLING"])],
    )


def test_related_to_text_escaping_roundtrip() -> None:
    """RELATED-TO uses TEXT escaping for newlines and special characters."""
    model = FakeModel(example=RelatedTo(uid="uid-1\nuid-2;a,b\\c"))
    encoded = model.__encode_component_root__()
    assert encoded.properties[0].value == r"uid-1\nuid-2\;a\,b\\c"
    decoded = FakeModel.model_validate({"example": encoded.properties})
    assert decoded.example.uid == "uid-1\nuid-2;a,b\\c"


def test_unknown_params_parameter_ignored() -> None:
    """An unknown PARAMS parameter on RELATED-TO is ignored like other unknown parameters."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20250101T100000Z\r\n"
        "RELATED-TO;PARAMS=value:parent-uid\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert len(calendar.events) == 1
    assert calendar.events[0].related_to == [
        RelatedTo(uid="parent-uid", reltype=RelationshipType.PARENT)
    ]


@pytest.mark.parametrize(
    ("related_line", "expected_uid", "expected_reltype", "expected_wire_value"),
    [
        pytest.param(
            "RELATED-TO;VALUE=UID:parent-uid",
            "parent-uid",
            RelationshipType.PARENT,
            "parent-uid",
            id="default-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=UID;RELTYPE=PARENT:parent-uid",
            "parent-uid",
            RelationshipType.PARENT,
            "parent-uid",
            id="explicit-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=UID;RELTYPE=CHILD:child-uid",
            "child-uid",
            RelationshipType.CHILD,
            "child-uid",
            id="child",
        ),
        pytest.param(
            'RELATED-TO;VALUE="UID";RELTYPE=SIBLING:sibling-uid',
            "sibling-uid",
            RelationshipType.SIBLING,
            "sibling-uid",
            id="quoted-uid",
        ),
        pytest.param(
            "RELATED-TO;VALUE=UID;RELTYPE=FINISHTOSTART:successor-uid",
            "successor-uid",
            RelationshipType("FINISHTOSTART"),
            "successor-uid",
            id="temporal-reltype",
        ),
        pytest.param(
            r"RELATED-TO;VALUE=UID:uid-1\nuid-2\;a\,b\\c",
            "uid-1\nuid-2;a,b\\c",
            RelationshipType.PARENT,
            r"uid-1\nuid-2\;a\,b\\c",
            id="escaped-text",
        ),
    ],
)
def test_explicit_value_uid_roundtrip(
    related_line: str,
    expected_uid: str,
    expected_reltype: RelationshipType,
    expected_wire_value: str,
) -> None:
    """Explicit VALUE=UID parses as text and serializes without redundant VALUE=UID."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        f"{related_line}\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.todos[0].related_to == [
        RelatedTo(uid=expected_uid, reltype=expected_reltype)
    ]
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    assert "VALUE=UID" not in serialized
    assert (
        f"RELATED-TO;RELTYPE={expected_reltype.value}:{expected_wire_value}"
        in serialized
    )


def test_lowercase_value_uid_param() -> None:
    """Lowercase value=uid parameter parses case-insensitively."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="related-to",
                    value="parent-uid",
                    params=[ParsedPropertyParameter(name="value", values=["uid"])],
                )
            ]
        },
    )
    assert model.example == RelatedTo(uid="parent-uid", reltype=RelationshipType.PARENT)


@pytest.mark.parametrize(
    ("related_line", "error_match"),
    [
        pytest.param(
            "RELATED-TO;VALUE=URI;RELTYPE=PARENT:https://example.com/parent.ics",
            r"RELTYPE=PARENT requires VALUE=UID",
            id="uri-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=URI:https://example.com/default-parent.ics",
            r"RELTYPE=PARENT requires VALUE=UID",
            id="uri-default-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=XML-REFERENCE;RELTYPE=PARENT:https://example.com/doc.xml#p",
            r"Unsupported VALUE type for RELATED-TO: 'XML-REFERENCE'",
            id="xml-reference",
        ),
        pytest.param(
            "RELATED-TO;VALUE=TEXT;RELTYPE=PARENT:parent-uid",
            r"RELTYPE=PARENT requires VALUE=UID",
            id="text-parent",
        ),
        pytest.param(
            "RELATED-TO;VALUE=:parent-uid",
            r"Unsupported VALUE type for RELATED-TO: ''",
            id="empty-value",
        ),
        pytest.param(
            'RELATED-TO;VALUE="":parent-uid',
            r"Unsupported VALUE type for RELATED-TO: ''",
            id="quoted-empty-value",
        ),
    ],
)
def test_invalid_value_param_rejected(related_line: str, error_match: str) -> None:
    """Unsupported VALUE types or non-UID VALUE on hierarchical RELTYPE fail."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        f"{related_line}\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match=error_match):
        IcsCalendarStream.calendar_from_ics(ics)


def test_multi_value_value_param_rejected() -> None:
    """Multi-valued VALUE parameter on RELATED-TO is rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:test-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "RELATED-TO;VALUE=UID,TEXT:parent-uid\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def _todo_ics(related_line: str) -> str:
    """Wrap a single RELATED-TO line inside a minimal valid VCALENDAR/VTODO."""
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        f"{related_line}\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )


@pytest.mark.parametrize(
    ("gap_param", "expected_gap", "expected_wire_gap"),
    [
        pytest.param("GAP=P1D", Duration(nominal_days=1), "P1D", id="lag-p1d"),
        pytest.param("GAP=+P2D", Duration(nominal_days=2), "P2D", id="lag-plus-p2d"),
        pytest.param("GAP=P1W", Duration(nominal_days=7), "P1W", id="lag-week"),
        pytest.param(
            "GAP=PT24H",
            Duration(elapsed_seconds=86400, has_time_part=True),
            "PT24H",
            id="lag-hours",
        ),
        pytest.param(
            "GAP=-PT2H",
            Duration(elapsed_seconds=-7200, has_time_part=True),
            "-PT2H",
            id="lead-negative",
        ),
        pytest.param(
            "GAP=PT0S",
            Duration(elapsed_seconds=0, has_time_part=True),
            "PT0S",
            id="zero-time",
        ),
        pytest.param(
            "GAP=P0D",
            Duration(nominal_days=0, has_time_part=False),
            "P0D",
            id="zero-days",
        ),
        pytest.param("gap=p1d", Duration(nominal_days=1), "P1D", id="lowercase"),
    ],
)
def test_gap_param_roundtrip(
    gap_param: str,
    expected_gap: Duration,
    expected_wire_gap: str,
) -> None:
    """RFC 9253 Section 6.2 GAP durations parse and round-trip preserving units and sign."""
    ics = _todo_ics(f"RELATED-TO;RELTYPE=FINISHTOSTART;{gap_param}:todo-2")
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.todos[0].related_to == [
        RelatedTo(
            uid="todo-2",
            reltype=RelationshipType.FINISHTOSTART,
            gap=expected_gap,
        )
    ]
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    assert (
        f"RELATED-TO;RELTYPE=FINISHTOSTART;GAP={expected_wire_gap}:todo-2" in serialized
    )


@pytest.mark.parametrize(
    "bad_gap_param",
    [
        pytest.param("GAP=1DAY", id="invalid-unit"),
        pytest.param("GAP=P", id="bare-p"),
        pytest.param("GAP=+P", id="plus-p"),
        pytest.param("GAP=-PT", id="empty-time"),
        pytest.param("GAP=", id="empty"),
        pytest.param("GAP=P1D;GAP=P2D", id="duplicate"),
        pytest.param("GAP=P1D,P2D", id="multi-value"),
    ],
)
def test_invalid_gap_param_rejected(bad_gap_param: str) -> None:
    """Malformed, empty, duplicate, or multi-valued GAP parameters are rejected."""
    ics = _todo_ics(f"RELATED-TO;RELTYPE=FINISHTOSTART;{bad_gap_param}:todo-2")
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_value_uri_roundtrip_preserves_unencoded_uri() -> None:
    """VALUE=URI on non-hierarchical RELTYPE round-trips without TEXT escaping."""
    uri = "https://example.com/cal/task;v=1,2.ics"
    ics = _todo_ics(f"RELATED-TO;VALUE=URI;RELTYPE=STARTTOFINISH;GAP=+P2D:{uri}")
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    expected = [
        RelatedTo(
            uid=uri,
            reltype=RelationshipType.STARTTOFINISH,
            gap=Duration(nominal_days=2),
            value_type=RelatedValueType.URI,
        )
    ]
    assert calendar.todos[0].related_to == expected
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    unfolded = serialized.replace("\r\n ", "").replace("\n ", "")
    assert f"RELATED-TO;VALUE=URI;RELTYPE=STARTTOFINISH;GAP=P2D:{uri}" in unfolded
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.todos[0].related_to == expected


@pytest.mark.parametrize(
    "bad_uri",
    [
        pytest.param("not-a-uri", id="no-scheme"),
        pytest.param("https://example.com/has space", id="whitespace"),
        pytest.param("", id="empty"),
    ],
)
def test_value_uri_rejects_invalid_uri(bad_uri: str) -> None:
    """VALUE=URI on RELATED-TO rejects non-URI values."""
    ics = _todo_ics(f"RELATED-TO;VALUE=URI;RELTYPE=DEPENDS-ON:{bad_uri}")
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_value_text_non_hierarchical_roundtrip() -> None:
    """VALUE=TEXT on non-hierarchical RELTYPE round-trips with TEXT escaping."""
    ics = _todo_ics(r"RELATED-TO;VALUE=TEXT;RELTYPE=REFID:group\;1\,2")
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.todos[0].related_to == [
        RelatedTo(
            uid="group;1,2",
            reltype=RelationshipType.REFID,
            value_type=RelatedValueType.TEXT,
        )
    ]
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    assert r"RELATED-TO;VALUE=TEXT;RELTYPE=REFID:group\;1\,2" in serialized


def test_multi_valued_extension_param_allowed() -> None:
    """RFC 5545 Section 3.2 multi-valued X-* parameters on RELATED-TO are tolerated."""
    ics = _todo_ics("RELATED-TO;RELTYPE=DEPENDS-ON;X-TAGS=a,b:todo-2")
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.todos[0].related_to == [
        RelatedTo(uid="todo-2", reltype=RelationshipType.DEPENDS_ON)
    ]


def test_python_constructed_related_to_with_gap_and_uri() -> None:
    """Python-constructed RelatedTo with timedelta gap and VALUE=URI encodes cleanly."""
    rel = RelatedTo(
        uid="https://example.com/task.ics",
        reltype=RelationshipType.FINISHTOSTART,
        gap=datetime.timedelta(hours=-2),
        value_type=RelatedValueType.URI,
    )
    prop = RelatedTo.__encode_property__(rel)
    assert prop == ParsedProperty(
        name="",
        value="https://example.com/task.ics",
        params=[
            ParsedPropertyParameter(name="VALUE", values=["URI"]),
            ParsedPropertyParameter(name="RELTYPE", values=["FINISHTOSTART"]),
            ParsedPropertyParameter(name="GAP", values=["-PT2H"]),
        ],
    )


def test_python_constructed_related_to_rejects_hierarchical_uri() -> None:
    """Direct Python construction rejects VALUE=URI with hierarchical RELTYPE."""
    with pytest.raises(ValueError, match="RELTYPE=PARENT requires VALUE=UID"):
        RelatedTo(
            uid="https://example.com/parent.ics",
            reltype=RelationshipType.PARENT,
            value_type=RelatedValueType.URI,
        )


def test_python_constructed_related_to_rejects_invalid_uri() -> None:
    """Direct Python construction rejects invalid URI when value_type is URI."""
    with pytest.raises(ValueError, match="requires a valid URI"):
        RelatedTo(
            uid="not-a-uri",
            reltype=RelationshipType.DEPENDS_ON,
            value_type=RelatedValueType.URI,
        )
