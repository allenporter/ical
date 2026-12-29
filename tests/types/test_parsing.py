"""Tests for shared RFC parameter cardinality validation."""

from __future__ import annotations

from types import UnionType
from typing import Union, get_args, get_origin

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import (
    Attachment,
    CalAddress,
    Conference,
    Image,
    Link,
    StructuredData,
    StyledDescription,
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
