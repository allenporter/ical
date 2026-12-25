"""Tests for handling rfc5545 properties and parameters.

This reuses the test data made for testing full components, but also exercises
the same lower level components.
"""

import pathlib
import random

import pytest
from syrupy import SnapshotAssertion

from ical.exceptions import CalendarParseError
from ical.parsing.property import (
    _MAX_PROPERTY_PARAM_VALUES,
    ParsedProperty,
    ParsedPropertyParameter,
    parse_contentlines,
)
from ical.parsing.component import unfolded_lines


TESTDATA_PATH = pathlib.Path("tests/parsing/testdata/valid/")
TESTDATA_FILES = list(TESTDATA_PATH.glob("*.ics"))
TESTDATA_IDS = [x.stem for x in TESTDATA_FILES]


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_from_ics(filename: pathlib.Path, snapshot: SnapshotAssertion) -> None:
    """Fixture to read golden file and compare to golden output."""
    properties = list(parse_contentlines(unfolded_lines(filename.read_text("utf-8"))))
    assert properties == snapshot


@pytest.mark.parametrize(
    "ics",
    [
        "PROP-VALUE",
        "PROP;:VALUE",
        "PROP;PARAM:VALUE",
        ";VALUE",
        ";:VALUE",
    ],
)
def test_invalid_format(ics: str) -> None:
    """Test parsing invalid property format."""
    with pytest.raises(CalendarParseError):
        list(parse_contentlines([ics]))


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("PROP;", id="after-property-name"),
        pytest.param("0;", id="single-char-name"),
        pytest.param("PROP;P=1;", id="after-param"),
        pytest.param("PROP;P=1,2;", id="after-multi-value-param"),
        pytest.param('PROP;P="a:b";', id="after-quoted-param-with-colon"),
        pytest.param("PROP;P1=1;P2=2;", id="after-multiple-params"),
    ],
)
def test_trailing_semicolon_without_colon_raises_parse_error(line: str) -> None:
    """Contentlines ending in ';' without a ':' value delimiter raise CalendarParseError."""
    with pytest.raises(CalendarParseError, match="missing ':' value delimiter"):
        ParsedProperty.from_ics(line)


@pytest.mark.parametrize(
    "ics",
    [
        "X-TEST-BLANK;VALUE=URI;X-TEST-BLANK-PARAM=:VALUE",
        "X-TEST-BLANK;VALUE=URI;X-TEST-BLANK-PARAM=:VALUE",
        "X-TEST-BLANK;VALUE=URI;X-TEST-BLANK-PARAM=:VALUE",
        "X-TEST-BLANK;VALUE=URI;X-TEST-BLANK-PARAM=:VALUE",
    ],
)
def test_blank_parameters(ics: str) -> None:
    """Test parsing invalid property format."""
    properties = list(parse_contentlines([ics]))
    assert len(properties) == 1
    prop = properties[0]
    assert prop.name == "x-test-blank"
    assert prop.value == "VALUE"
    assert prop.params is not None
    assert len(prop.params) == 2
    assert prop.params[0].name == "VALUE"
    assert prop.params[0].values == ["URI"]
    assert prop.params[1].name == "X-TEST-BLANK-PARAM"
    assert prop.params[1].values == [""]


@pytest.mark.parametrize(
    "ics",
    [
        "BEGIN:VEVENT",
        "begin:VEVENT",
        "Begin:VEVENT",
        "bEgiN:VEVENT",
    ],
)
def test_mixed_case_property_name(ics: str) -> None:
    """Test property name is case-insensitive."""
    properties = list(parse_contentlines([ics]))
    assert len(properties) == 1
    prop = properties[0]
    assert prop.name == "begin"
    assert prop.value == "VEVENT"
    assert prop.params is None


def test_parameter_quoting_parsing() -> None:
    """Test parsing and serialization of single quoted and unquoted parameter values."""
    properties = list(parse_contentlines(['PROP;PARAM1=value1;PARAM2="value2":VAL']))
    assert len(properties) == 1
    prop = properties[0]
    assert prop.name == "prop"
    assert prop.value == "VAL"
    assert prop.params == [
        ParsedPropertyParameter(name="PARAM1", values=["value1"]),
        ParsedPropertyParameter(name="PARAM2", values=["value2"]),
    ]
    # Check serialization of safe values (no quotes generated)
    assert prop.ics() == "PROP;PARAM1=value1;PARAM2=value2:VAL"


def test_parameter_quoting_multiple_values() -> None:
    """Test parsing and serialization of multiple parameter values (comma-separated)."""
    properties = list(parse_contentlines(['PROP;PARAM=value1,"value2",value3:VAL']))
    assert len(properties) == 1
    assert properties[0].params == [
        ParsedPropertyParameter(name="PARAM", values=["value1", "value2", "value3"])
    ]
    assert properties[0].ics() == "PROP;PARAM=value1,value2,value3:VAL"


def test_parameter_quoting_unsafe_characters() -> None:
    """Test that parameter values containing unsafe characters are quoted on serialization."""
    properties = list(
        parse_contentlines(
            ['PROP;PARAM1="val,one";PARAM2="val:two";PARAM3="val;three":VAL']
        )
    )
    assert len(properties) == 1
    assert properties[0].params == [
        ParsedPropertyParameter(name="PARAM1", values=["val,one"]),
        ParsedPropertyParameter(name="PARAM2", values=["val:two"]),
        ParsedPropertyParameter(name="PARAM3", values=["val;three"]),
    ]
    # Check serialization preserves quoting for unsafe characters
    assert (
        properties[0].ics()
        == 'PROP;PARAM1="val,one";PARAM2="val:two";PARAM3="val;three":VAL'
    )


@pytest.mark.parametrize(
    "ics",
    [
        'PROP;PARAM="unclosed:VAL',
        'PROP;PARAM="val"quote:VAL',
    ],
)
def test_parameter_quoting_parse_errors(ics: str) -> None:
    """Test error handling during parsing of invalid quoted parameters."""
    with pytest.raises(CalendarParseError):
        list(parse_contentlines([ics]))


def test_rfc6868_ical_parameter_decoding() -> None:
    """Test RFC 6868 Section 3.1 iCalendar parameter decoding."""
    prop = ParsedProperty.from_ics(
        "ATTENDEE;CN=George Herman ^'Babe^' Ruth:mailto:babe@example.com"
    )
    assert prop.name == "attendee"
    assert prop.value == "mailto:babe@example.com"
    assert prop.get_parameter_value("CN") == 'George Herman "Babe" Ruth'


def test_rfc6868_vcard_parameter_decoding() -> None:
    """Test RFC 6868 Section 3.2 vCard parameter decoding."""
    prop = ParsedProperty.from_ics(
        'GEO;X-ADDRESS="Pittsburgh Pirates^n115 Federal St^nPittsburgh, PA 15212":geo:40.446816,-80.00566'
    )
    assert prop.name == "geo"
    assert prop.value == "geo:40.446816,-80.00566"
    assert (
        prop.get_parameter_value("X-ADDRESS")
        == "Pittsburgh Pirates\n115 Federal St\nPittsburgh, PA 15212"
    )


@pytest.mark.parametrize(
    ("ics_line", "expected_value"),
    [
        ("X-TEST;KEY=^^:VALUE", "^"),
        ("X-TEST-2;KEY=^^n:VALUE", "^n"),
        ("X-TEST-3;KEY=a^:VALUE", "a^"),
        ("X-TEST-4;KEY=a^x:VALUE", "a^x"),
    ],
)
def test_rfc6868_caret_parameter_decoding(ics_line: str, expected_value: str) -> None:
    """Test RFC 6868 circumflex escaping edge cases during decoding."""
    prop = ParsedProperty.from_ics(ics_line)
    assert prop.get_parameter_value("KEY") == expected_value


def test_rfc6868_ical_parameter_encoding() -> None:
    """Test RFC 6868 Section 3.1 iCalendar parameter encoding."""
    prop = ParsedProperty(
        name="ATTENDEE",
        value="mailto:babe@example.com",
        params=[
            ParsedPropertyParameter(name="CN", values=['George Herman "Babe" Ruth'])
        ],
    )
    assert (
        prop.ics() == "ATTENDEE;CN=George Herman ^'Babe^' Ruth:mailto:babe@example.com"
    )


def test_rfc6868_vcard_parameter_encoding() -> None:
    """Test RFC 6868 Section 3.2 vCard parameter encoding."""
    prop = ParsedProperty(
        name="GEO",
        value="geo:40.446816,-80.00566",
        params=[
            ParsedPropertyParameter(
                name="X-ADDRESS",
                values=["Pittsburgh Pirates\n115 Federal St\nPittsburgh, PA 15212"],
            )
        ],
    )
    assert (
        prop.ics()
        == 'GEO;X-ADDRESS="Pittsburgh Pirates^n115 Federal St^nPittsburgh, PA 15212":geo:40.446816,-80.00566'
    )


@pytest.mark.parametrize(
    ("input_value", "expected_ics", "expected_roundtrip"),
    [
        pytest.param("^", "X-TEST;KEY=^^:VALUE", "^", id="caret"),
        pytest.param("^n", "X-TEST-2;KEY=^^n:VALUE", "^n", id="caret-n"),
        pytest.param("a^", "X-TEST-3;KEY=a^^:VALUE", "a^", id="trailing-caret"),
        pytest.param(
            "Line1\r\nLine2",
            "X-TEST-4;KEY=Line1^nLine2:VALUE",
            "Line1\nLine2",
            id="crlf",
        ),
        pytest.param(
            "Line1\rLine2",
            "X-TEST-5;KEY=Line1^nLine2:VALUE",
            "Line1\nLine2",
            id="bare-cr",
        ),
        pytest.param("^\r\n", "X-TEST-6;KEY=^^^n:VALUE", "^\n", id="caret-before-crlf"),
        pytest.param(
            "\r\n\r\n",
            "X-TEST-7;KEY=^n^n:VALUE",
            "\n\n",
            id="consecutive-crlf",
        ),
    ],
)
def test_rfc6868_caret_parameter_encoding(
    input_value: str, expected_ics: str, expected_roundtrip: str
) -> None:
    """Test RFC 6868 circumflex escaping edge cases during encoding and round-trip."""
    prop_name = expected_ics.split(";")[0]
    prop = ParsedProperty(
        name=prop_name,
        value="VALUE",
        params=[ParsedPropertyParameter(name="KEY", values=[input_value])],
    )
    encoded = prop.ics()
    assert encoded == expected_ics
    reparsed = ParsedProperty.from_ics(encoded)
    assert reparsed.get_parameter_value("KEY") == expected_roundtrip


def test_lowercase_parameter_names() -> None:
    """Test that lowercase parameter names are accepted and normalized to uppercase."""
    prop = ParsedProperty.from_ics(
        "DTSTART;tzid=America/New_York;value=DATE-TIME:20250501T090000"
    )
    assert prop.name == "dtstart"
    assert prop.params == [
        ParsedPropertyParameter(name="TZID", values=["America/New_York"]),
        ParsedPropertyParameter(name="VALUE", values=["DATE-TIME"]),
    ]


def test_parameter_encoding_strips_control_chars() -> None:
    """RFC 5545 CONTROL characters are stripped from encoded parameter values."""
    prop = ParsedProperty(
        name="ORGANIZER",
        value="mailto:a@b.com",
        params=[ParsedPropertyParameter(name="CN", values=["Alice\x00\x07Smith"])],
    )
    assert prop.ics() == "ORGANIZER;CN=AliceSmith:mailto:a@b.com"


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("SUMMARY:hello\x00world", id="nul-in-value"),
        pytest.param("SUMMARY:hello\rworld", id="cr-in-value"),
        pytest.param("SUMMARY;CN=a\x00b:hello", id="nul-in-param"),
        pytest.param("SUMMARY;CN=a\x07b:hello", id="bell-in-param"),
        pytest.param("SUMMARY:bad\ud800surrogate", id="surrogate-in-value"),
        pytest.param("SUMMARY;CN=bad\udfff:hello", id="surrogate-in-param"),
        pytest.param("BAD\ud800NAME:hello", id="surrogate-in-name"),
    ],
)
def test_control_and_surrogate_chars_raise_parse_error(line: str) -> None:
    """Embedded control bytes and lone UTF-16 surrogates are rejected with CalendarParseError."""
    with pytest.raises(CalendarParseError):
        ParsedProperty.from_ics(line)


def test_parameter_value_count_boundary() -> None:
    """Parameter values up to _MAX_PROPERTY_PARAM_VALUES succeed; more raise CalendarParseError."""
    at_limit = "X-OK" + ";X-P=1" * _MAX_PROPERTY_PARAM_VALUES + ":value"
    prop = ParsedProperty.from_ics(at_limit)
    assert prop.params is not None
    assert len(prop.params) == _MAX_PROPERTY_PARAM_VALUES

    over_params = "X-HUGE" + ";X-P=1" * (_MAX_PROPERTY_PARAM_VALUES + 1) + ":value"
    with pytest.raises(CalendarParseError, match="maximum"):
        ParsedProperty.from_ics(over_params)

    over_values = (
        "X-HUGE;X-P=" + ",".join(["1"] * (_MAX_PROPERTY_PARAM_VALUES + 1)) + ":value"
    )
    with pytest.raises(CalendarParseError, match="maximum"):
        ParsedProperty.from_ics(over_values)


@pytest.mark.parametrize(
    ("line", "expected_message"),
    [
        pytest.param(
            "X-HUGE;X-P=" + ",".join(["1"] * _MAX_PROPERTY_PARAM_VALUES) + ",",
            f"Property exceeds maximum of {_MAX_PROPERTY_PARAM_VALUES} parameter values",
            id="max-values-before-eol",
        ),
        pytest.param(
            "BAD.NAME;BAD.PARAM=1:VAL",
            "Invalid property name 'BAD.NAME'",
            id="property-name-before-param-name",
        ),
        pytest.param(
            "X-TEST;bad.param=1:VAL",
            "Invalid parameter name 'BAD.PARAM'",
            id="lowercase-invalid-param-name-uppercased",
        ),
        pytest.param(
            'X-TEST;X-P=a"b\x00c:VAL',
            "improperly quoted",
            id="quote-check-before-invalid-char-check",
        ),
    ],
)
def test_parse_line_error_precedence(line: str, expected_message: str) -> None:
    """Validation and limit checks keep their existing precedence order."""
    with pytest.raises(CalendarParseError) as exc_info:
        ParsedProperty.from_ics(line)
    assert expected_message in str(exc_info.value)


def test_adversarial_property_line_fuzz() -> None:
    """Deterministic fuzzing of property lines only yields ParsedProperty or CalendarParseError."""
    rng = random.Random(927)
    alphabet = list("ABCXYZ0123-;:=\",\x00\x07\r\t^n'\ud800é🎉")
    for _ in range(300):
        line = "".join(rng.choices(alphabet, k=rng.randint(0, 60)))
        try:
            prop = ParsedProperty.from_ics(line)
        except CalendarParseError:
            continue
        encoded = prop.ics()
        encoded.encode("utf-8")
