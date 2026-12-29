"""Tests for shared RFC parameter cardinality validation."""

from __future__ import annotations

from types import UnionType
from typing import Union, get_args, get_origin

import pytest

from pydantic import ValidationError

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import (
    Attachment,
    CalAddress,
    Conference,
    Image,
    Link,
    LinkValueType,
    StructuredData,
    StructuredDataValueType,
    StyledDescription,
    StyledDescriptionValueType,
)
from ical.types.data_types import get_field_type_info
from ical.types.parsing import (
    MULTI_VALUE_STANDARD_PARAMS,
    SINGLE_VALUE_STANDARD_PARAMS,
    validate_standard_params,
)


@pytest.mark.parametrize(
    "param_name",
    [
        "ALTREP",
        "CN",
        "ENCODING",
        "FILENAME",
        "FMTTYPE",
        "LABEL",
        "LANGUAGE",
        "MANAGED-ID",
        "RELTYPE",
        "SIZE",
        "TZID",
        "VALUE",
    ],
)
def test_single_value_standard_param_rejects_duplicate(param_name: str) -> None:
    """Standard single-value parameters MUST NOT occur more than once."""
    prop = ParsedProperty(
        name="summary",
        value="Meeting",
        params=[
            ParsedPropertyParameter(name=param_name, values=["a"]),
            ParsedPropertyParameter(name=param_name.lower(), values=["b"]),
        ],
    )
    with pytest.raises(ValueError, match="must not occur more than once"):
        validate_standard_params(prop)


@pytest.mark.parametrize("param_name", ["CN", "LANGUAGE", "RELTYPE", "TZID", "VALUE"])
def test_single_value_standard_param_rejects_multi_value(param_name: str) -> None:
    """Standard single-value parameters MUST have exactly one value."""
    prop = ParsedProperty(
        name="summary",
        value="Meeting",
        params=[ParsedPropertyParameter(name=param_name, values=["a", "b"])],
    )
    with pytest.raises(ValueError, match="must have a single value"):
        validate_standard_params(prop)


@pytest.mark.parametrize(
    "param_name",
    ["DELEGATED-FROM", "DELEGATED-TO", "DISPLAY", "FEATURE", "MEMBER"],
)
def test_multi_value_standard_param_allows_list_but_rejects_duplicate(
    param_name: str,
) -> None:
    """Multi-value standard parameters allow comma-separated lists in one occurrence."""
    single_occ = ParsedProperty(
        name="attendee",
        value="mailto:alice@example.com",
        params=[ParsedPropertyParameter(name=param_name, values=["a", "b"])],
    )
    validate_standard_params(single_occ)

    dup_occ = ParsedProperty(
        name="attendee",
        value="mailto:alice@example.com",
        params=[
            ParsedPropertyParameter(name=param_name, values=["a"]),
            ParsedPropertyParameter(name=param_name, values=["b"]),
        ],
    )
    with pytest.raises(ValueError, match="must not occur more than once"):
        validate_standard_params(dup_occ)


@pytest.mark.parametrize("param_name", ["X-CUSTOM", "FUTURE-IANA-PARAM"])
def test_extension_params_may_repeat_with_multiple_values(param_name: str) -> None:
    """X-* and unknown iana-param parameters remain repeatable per RFC 5545 §3.2."""
    prop = ParsedProperty(
        name="summary",
        value="Meeting",
        params=[
            ParsedPropertyParameter(name=param_name, values=["a", "b"]),
            ParsedPropertyParameter(name=param_name, values=["c"]),
        ],
    )
    validate_standard_params(prop)


def test_component_parse_rejects_duplicate_standard_param_and_preserves_x_param() -> (
    None
):
    """End-to-end ICS parsing enforces standard parameter cardinality while keeping X-*."""
    valid_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-param-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "X-NOTE;X-TAG=a;X-TAG=b:hello\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(valid_ics)
    assert len(cal.events[0].extras) == 1
    assert cal.events[0].extras[0].params is not None
    assert len(cal.events[0].extras[0].params) == 2

    bad_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-param-2\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        'ATTENDEE;CN="Alice";CN="Bob":mailto:alice@example.com\r\n'
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


def test_standard_param_tables_disjoint_and_cover_modeled_aliases() -> None:
    """Guard against drift between standard param tables and BaseModel parameter aliases."""
    assert SINGLE_VALUE_STANDARD_PARAMS.isdisjoint(MULTI_VALUE_STANDARD_PARAMS)

    for model_cls in (
        Attachment,
        CalAddress,
        Conference,
        Image,
        Link,
        StructuredData,
        StyledDescription,
    ):
        for field in model_cls.model_fields.values():
            if field.alias is None:
                continue
            alias = field.alias.upper()
            type_info = get_field_type_info(field.annotation)
            allows_list = type_info.is_repeated or (
                get_origin(type_info.annotation) in (Union, UnionType)
                and any(
                    get_origin(arg) is list for arg in get_args(type_info.annotation)
                )
            )
            if allows_list:
                assert alias in MULTI_VALUE_STANDARD_PARAMS, (
                    f"{model_cls.__name__} list parameter {alias!r} missing from "
                    "MULTI_VALUE_STANDARD_PARAMS"
                )
            else:
                assert alias in SINGLE_VALUE_STANDARD_PARAMS, (
                    f"{model_cls.__name__} scalar parameter {alias!r} missing from "
                    "SINGLE_VALUE_STANDARD_PARAMS"
                )


@pytest.mark.parametrize("raw_order", ["1", "+1", "01", "42", "2147483647"])
def test_order_param_accepts_positive_integers(raw_order: str) -> None:
    """RFC 9073 §5.1 ORDER accepts integers >= 1 up to RFC 5545 32-bit max."""
    prop = ParsedProperty(
        name="comment",
        value="Note",
        params=[ParsedPropertyParameter(name="ORDER", values=[raw_order])],
    )
    validate_standard_params(prop)


@pytest.mark.parametrize("raw_order", ["0", "-1", "abc", "", " 1", "1 ", "2147483648"])
def test_order_param_rejects_invalid_values(raw_order: str) -> None:
    """RFC 9073 §5.1 ORDER rejects 0, negative, non-integer, or out-of-range values."""
    prop = ParsedProperty(
        name="comment",
        value="Note",
        params=[ParsedPropertyParameter(name="ORDER", values=[raw_order])],
    )
    with pytest.raises(ValueError, match="ORDER"):
        validate_standard_params(prop)


@pytest.mark.parametrize("raw_derived", ["TRUE", "FALSE", "true", "false"])
def test_derived_param_accepts_boolean_values(raw_derived: str) -> None:
    """RFC 9073 §5.3 DERIVED accepts TRUE and FALSE case-insensitively."""
    prop = ParsedProperty(
        name="description",
        value="Text",
        params=[ParsedPropertyParameter(name="DERIVED", values=[raw_derived])],
    )
    validate_standard_params(prop)


@pytest.mark.parametrize("raw_derived", ["YES", "1", "0", ""])
def test_derived_param_rejects_invalid_values(raw_derived: str) -> None:
    """RFC 9073 §5.3 DERIVED rejects non-boolean values."""
    prop = ParsedProperty(
        name="description",
        value="Text",
        params=[ParsedPropertyParameter(name="DERIVED", values=[raw_derived])],
    )
    with pytest.raises(ValueError, match="DERIVED"):
        validate_standard_params(prop)


def test_order_direct_construction_roundtrip_on_base_model_properties() -> None:
    """Direct Python construction with `order=` emits ORDER and sorts on re-parse."""
    event = Event(
        summary="Ordered",
        attach=[
            Attachment(uri="https://example.com/b.pdf", order=2),
            Attachment(uri="https://example.com/a.pdf", order=1),
        ],
        attendees=[
            CalAddress(uri="mailto:b@example.com", order=2),
            CalAddress(uri="mailto:a@example.com", order=1),
        ],
        conference=[
            Conference(uri="https://meet.example.com/2", order=2),
            Conference(uri="https://meet.example.com/1", order=1),
        ],
        image=[
            Image(uri="https://example.com/2.png", order=2),
            Image(uri="https://example.com/1.png", order=1),
        ],
        link=[
            Link(
                value="https://example.com/2",
                value_type=LinkValueType.URI,
                linkrel="alternate",
                order=2,
            ),
            Link(
                value="https://example.com/1",
                value_type=LinkValueType.URI,
                linkrel="alternate",
                order=1,
            ),
        ],
        styled_description=[
            StyledDescription(
                value="<p>Derived</p>",
                value_type=StyledDescriptionValueType.TEXT,
                derived=True,
                order=2,
            ),
            StyledDescription(
                value="<p>Primary</p>",
                value_type=StyledDescriptionValueType.TEXT,
                order=1,
            ),
        ],
        structured_data=[
            StructuredData(
                value="https://example.com/2.json",
                value_type=StructuredDataValueType.URI,
                order=2,
            ),
            StructuredData(
                value="https://example.com/1.json",
                value_type=StructuredDataValueType.URI,
                order=1,
            ),
        ],
    )
    ics = IcsCalendarStream.calendar_to_ics(Calendar(events=[event]))
    assert "ORDER=1" in ics
    assert "ORDER=2" in ics
    reparsed = IcsCalendarStream.calendar_from_ics(ics).events[0]
    assert [a.order for a in reparsed.attach] == [1, 2]
    assert [a.order for a in reparsed.attendees] == [1, 2]
    assert [c.order for c in reparsed.conference] == [1, 2]
    assert [i.order for i in reparsed.image] == [1, 2]
    assert [lnk.order for lnk in reparsed.link] == [1, 2]
    assert [sd.order for sd in reparsed.styled_description] == [1, 2]
    assert [s.order for s in reparsed.structured_data] == [1, 2]


@pytest.mark.parametrize("bad_order", [0, -1, 2147483648, True, False, 1.5, "abc"])
def test_order_direct_construction_rejects_invalid_values(bad_order: object) -> None:
    """Direct Python construction rejects invalid, bool, float, or out-of-range ORDER values."""
    with pytest.raises(ValidationError):
        Attachment.model_validate(
            {"uri": "https://example.com/a.pdf", "order": bad_order}
        )


def test_order_multi_valued_param_raises_calendar_parse_error() -> None:
    """Multi-valued ORDER=1,2 on repeated properties raises CalendarParseError, not raw ValueError."""
    bad_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-multi-order\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "COMMENT;ORDER=1,2:First\r\n"
        "COMMENT;ORDER=3:Second\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError, match="ORDER"):
        IcsCalendarStream.calendar_from_ics(bad_ics)


def test_order_on_single_instance_organizer_rejected_on_direct_construction() -> None:
    """Direct Python construction rejects `order` on single-instance `organizer`."""
    with pytest.raises(CalendarParseError, match="ORGANIZER"):
        Event(
            summary="Bad organizer",
            organizer=CalAddress(uri="mailto:org@example.com", order=1),
        )


def test_styled_description_unknown_value_preserves_sibling_order() -> None:
    """Ignoring an unknown-VALUE STYLED-DESCRIPTION keeps ORDER on the kept sibling."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-sd-order\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "STYLED-DESCRIPTION;VALUE=X-FUTURE;DERIVED=TRUE;ORDER=1:opaque\r\n"
        "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html;ORDER=2:<p>Keep</p>\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert len(cal.events[0].styled_description) == 1
    assert cal.events[0].styled_description[0].order == 2
    serialized = IcsCalendarStream.calendar_to_ics(cal)
    assert "ORDER=2" in serialized
    assert "ORDER=1" not in serialized
