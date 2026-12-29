import copy
import datetime
import pytest
from typing import Annotated, Any, List, cast
from pydantic import BaseModel
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.types import Attachment, Link, LinkValueType, RequestStatus
from ical.types.data_types import (
    DATA_TYPE,
    PropertySpec,
    Registry,
    _expand_repeated_property,
    expand_property_items,
    get_property_spec,
)
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter


def test_get_ordered_field_types_unsupported_list() -> None:
    """Test get_ordered_field_types with a list that has no arguments."""
    registry = Registry()
    with pytest.raises(ValueError, match="Unable to determine args of type"):
        registry.get_ordered_field_types(cast(Any, List))


def test_encode_property_failed_encoder() -> None:
    """Test encode_property with an encoder that raises ValueError."""
    registry = Registry()

    @registry.register()
    class BadType:
        @classmethod
        def __encode_property__(cls, value: Any) -> ParsedProperty:
            raise ValueError("Encoding failed deliberately")

    with pytest.raises(
        ValueError,
        match=r"Unable to encode property: .*, errors: \['Encoding failed deliberately'\]",
    ):
        registry.encode_property("key", BadType, "some value")


def test_encode_property_no_encoder() -> None:
    """Test encode_property where no encoder is found for a complex type."""
    registry = Registry()

    @registry.register()
    class NoneType:
        @classmethod
        def __encode_property__(cls, value: Any) -> None:
            return None

    with pytest.raises(ValueError, match="Unable to encode property"):
        registry.encode_property("key", NoneType, "some value")


def test_encode_property_union_does_not_short_circuit_unregistered_member() -> None:
    """Union dispatch skips unregistered members so registered encoders still run."""
    registry = Registry()

    @registry.register(parse_order=2)
    class UnregisteredFirst:
        def __str__(self) -> str:
            return "raw"

    @registry.register(parse_order=1)
    class RegisteredSecond:
        @classmethod
        def __encode_property__(cls, value: Any) -> ParsedProperty | None:
            if isinstance(value, cls):
                return ParsedProperty(name="", value="encoded")
            return None

    prop = registry.encode_property(
        "key", UnregisteredFirst | RegisteredSecond, RegisteredSecond()
    )
    assert prop == ParsedProperty(name="key", value="encoded")

    fallback_prop = registry.encode_property(
        "key", UnregisteredFirst | RegisteredSecond, UnregisteredFirst()
    )
    assert fallback_prop == ParsedProperty(name="key", value="raw")


def test_parse_property_failed() -> None:
    """Test parse_property when all parsers fail."""
    registry = Registry()

    @registry.register()
    class FailType:
        @classmethod
        def __parse_property_value__(cls, prop: ParsedProperty) -> Any:
            raise ValueError("Parsing failed deliberately")

    prop = ParsedProperty(name="key", value="val")
    with pytest.raises(
        ValueError,
        match=r"Failed to validate 'val' as FailType: Parsing failed deliberately",
    ):
        registry.parse_property(FailType, prop)


def test_expand_repeated_property_escaped_commas() -> None:
    """Test _expand_repeated_property only splits on unescaped commas."""
    props = [
        ParsedProperty(name="categories", value=r"Meeting\, Urgent,Project"),
        ParsedProperty(name="categories", value=r"Single\, Category"),
        ParsedProperty(name="categories", value=r"TrailingSlash\\,Next"),
    ]
    expanded = _expand_repeated_property(props)
    assert [p.value for p in expanded] == [
        r"Meeting\, Urgent",
        "Project",
        r"Single\, Category",
        r"TrailingSlash\\",
        "Next",
    ]


@pytest.mark.parametrize("name", ["class", "classification"])
def test_expand_property_items_does_not_split_class(name: str) -> None:
    """Neither `class` nor non-standard `classification` should split on commas."""
    props = [ParsedProperty(name=name, value="X-FOO,BAR")]
    assert expand_property_items(name, props) == props


def test_request_status_escaped_delimiters() -> None:
    """Test RequestStatus parsing and encoding with escaped semicolons, commas, and backslashes."""
    prop = ParsedProperty(
        name="request-status",
        value=r"2.0;Success\, fallback\; ok;KEY=VAL\;OTHER=1",
    )
    rs = RequestStatus.__parse_property_value__(prop)
    assert rs.statcode == "2.0"
    assert rs.statdesc == "Success, fallback; ok"
    assert rs.exdata == "KEY=VAL;OTHER=1"
    assert rs.language is None

    encoded = RequestStatus.__encode_property_json__(rs)
    assert encoded == r"2.0;Success\, fallback\; ok;KEY=VAL\;OTHER=1"

    roundtripped = RequestStatus.__parse_property_value__(
        ParsedProperty(name="request-status", value=encoded)
    )
    assert roundtripped == rs


@pytest.mark.parametrize(
    "statcode",
    [
        pytest.param("2.0.1", id="three-level"),
        pytest.param("2.10", id="trailing-zero"),
    ],
)
def test_request_status_preserves_statcode_and_language(statcode: str) -> None:
    """RequestStatus preserves hierarchical statcodes, trailing zeros, and LANGUAGE."""
    prop = ParsedProperty(
        name="request-status",
        value=f"{statcode};Success",
        params=[ParsedPropertyParameter(name="LANGUAGE", values=["en"])],
    )
    rs = RequestStatus.__parse_property_value__(prop)
    assert rs.statcode == statcode
    assert rs.language == "en"

    encoded = RequestStatus.__encode_property__(rs)
    assert encoded.value == f"{statcode};Success"
    assert encoded.params == [ParsedPropertyParameter(name="LANGUAGE", values=["en"])]


@pytest.mark.parametrize(
    ("value", "params"),
    [
        pytest.param("2;Success", None, id="single-level-statcode"),
        pytest.param("2.0.1.4;Too deep", None, id="four-level-statcode"),
        pytest.param("2.;Trailing dot", None, id="trailing-dot"),
        pytest.param("2.0;   ", None, id="blank-statdesc"),
        pytest.param("2.0;Success;", None, id="empty-exdata"),
        pytest.param(
            "2.0;Success",
            [ParsedPropertyParameter(name="LANGUAGE", values=[""])],
            id="empty-language",
        ),
        pytest.param(
            "2.0;Success",
            [
                ParsedPropertyParameter(name="LANGUAGE", values=["en"]),
                ParsedPropertyParameter(name="LANGUAGE", values=["fr"]),
            ],
            id="duplicate-language",
        ),
        pytest.param(
            "2.0;Success",
            [ParsedPropertyParameter(name="LANGUAGE", values=["en", "fr"])],
            id="multi-valued-language",
        ),
    ],
)
def test_request_status_rejects_invalid_values(
    value: str, params: list[ParsedPropertyParameter] | None
) -> None:
    """RequestStatus rejects malformed statcodes, empty fields, and invalid LANGUAGE params."""
    prop = ParsedProperty(name="request-status", value=value, params=params)
    with pytest.raises(ValueError):
        RequestStatus.__parse_property_value__(prop)


def test_parse_property_lowercase_value_param() -> None:
    """Test that VALUE property parameter lookup is case-insensitive."""
    prop = ParsedProperty(
        name="dtstart",
        value="20250501",
        params=[ParsedPropertyParameter(name="VALUE", values=["date"])],
    )
    assert DATA_TYPE.parse_property(datetime.date, prop) == datetime.date(2025, 5, 1)


def test_property_spec_distinct_param_accepts_distinct_values() -> None:
    """PropertySpec(distinct_param=...) accepts omitted plus distinct parameter values."""

    class _Model(BaseModel):
        labels: Annotated[list[str], PropertySpec(distinct_param="LANGUAGE")]

    field = _Model.model_fields["labels"]
    assert get_property_spec(field) == PropertySpec(distinct_param="LANGUAGE")
    props = [
        ParsedProperty(name="labels", value="Default"),
        ParsedProperty(
            name="labels",
            value="French",
            params=[ParsedPropertyParameter(name="LANGUAGE", values=["fr"])],
        ),
    ]
    assert DATA_TYPE.parse_field(field, "labels", props) == ["Default", "French"]


@pytest.mark.parametrize(
    "props",
    [
        pytest.param(
            [
                ParsedProperty(
                    name="labels",
                    value="A",
                    params=[ParsedPropertyParameter(name="LANGUAGE", values=["en"])],
                ),
                ParsedProperty(
                    name="labels",
                    value="B",
                    params=[ParsedPropertyParameter(name="LANGUAGE", values=["EN"])],
                ),
            ],
            id="case-insensitive-duplicate",
        ),
        pytest.param(
            [
                ParsedProperty(name="labels", value="A"),
                ParsedProperty(name="labels", value="B"),
            ],
            id="duplicate-omitted",
        ),
    ],
)
def test_property_spec_distinct_param_rejects_duplicates(
    props: list[ParsedProperty],
) -> None:
    """PropertySpec(distinct_param=...) rejects duplicate parameter values."""

    class _Model(BaseModel):
        labels: Annotated[list[str], PropertySpec(distinct_param="LANGUAGE")]

    field = _Model.model_fields["labels"]
    with pytest.raises(
        ValueError,
        match="Multiple LABELS properties must have distinct LANGUAGE values",
    ):
        DATA_TYPE.parse_field(field, "labels", props)


def test_property_model_equality_ignores_extra_params_and_handles_other_types() -> None:
    """PropertyModel equality compares modeled fields only and handles non-PropertyModel values."""
    prop = ParsedProperty(
        name="link",
        value="https://example.com/a",
        params=[
            ParsedPropertyParameter(name="VALUE", values=["URI"]),
            ParsedPropertyParameter(name="LINKREL", values=["alternate"]),
            ParsedPropertyParameter(name="X-TAG", values=["v1"]),
        ],
    )
    parsed = Link.model_validate(Link.__parse_property_value__(prop))
    direct = Link(
        value="https://example.com/a",
        value_type=LinkValueType.URI,
        linkrel="alternate",
    )
    assert parsed == direct
    assert Link.model_validate_json(parsed.model_dump_json()) == parsed
    assert parsed != "https://example.com/a"
    assert parsed is not None
    assert parsed != Attachment(uri="https://example.com/a")


def test_property_model_preserves_repeated_x_params_and_drops_unknown_iana() -> None:
    """PropertyModel preserves repeated/lowercase X-* params and drops unknown iana-params."""
    prop = ParsedProperty(
        name="link",
        value="https://example.com/a",
        params=[
            ParsedPropertyParameter(name="VALUE", values=["URI"]),
            ParsedPropertyParameter(name="LINKREL", values=["alternate"]),
            ParsedPropertyParameter(name="LABEL", values=["Docs"]),
            ParsedPropertyParameter(name="X-TAG", values=["a"]),
            ParsedPropertyParameter(name="x-tag", values=["b"]),
            ParsedPropertyParameter(name="UNKNOWN-IANA", values=["skip"]),
        ],
    )
    parsed = Link.model_validate(Link.__parse_property_value__(prop))
    parsed.label = None
    encoded = Link.__encode_property__(parsed)
    assert encoded.params is not None
    param_pairs = [(p.name, p.values) for p in encoded.params]
    assert ("X-TAG", ["a"]) in param_pairs
    assert ("x-tag", ["b"]) in param_pairs
    assert all(name.upper() != "UNKNOWN-IANA" for name, _ in param_pairs)
    assert all(name.upper() != "LABEL" for name, _ in param_pairs)


def test_property_model_extra_params_survive_deepcopy_and_copy_and_validate() -> None:
    """PropertyModel extra params survive deepcopy and ComponentModel.copy_and_validate."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-copy-params\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "ATTENDEE;X-FOO=bar;DERIVED=TRUE:mailto:a@example.com\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    deep_out = IcsCalendarStream.calendar_to_ics(
        Calendar(events=[copy.deepcopy(cal.events[0])])
    )
    assert "X-FOO=bar" in deep_out
    assert "DERIVED=TRUE" in deep_out

    updated_out = IcsCalendarStream.calendar_to_ics(
        Calendar(events=[cal.events[0].copy_and_validate({"summary": "Edited"})])
    )
    assert "X-FOO=bar" in updated_out
    assert "DERIVED=TRUE" in updated_out
