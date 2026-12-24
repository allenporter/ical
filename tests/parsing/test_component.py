"""Tests for parsing raw components."""

import json
import pathlib
import random
from typing import Any

import pytest
from syrupy import SnapshotAssertion

from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.parsing.component import (
    _MAX_COMPONENT_DEPTH,
    EncodeOptions,
    encode_content,
    parse_content,
)

TESTDATA_PATH = pathlib.Path("tests/parsing/testdata/valid/")
TESTDATA_FILES = list(TESTDATA_PATH.glob("*.ics"))
TESTDATA_IDS = [x.stem for x in TESTDATA_FILES]

INVALID_TESTDATA_PATH = pathlib.Path("tests/parsing/testdata/invalid/")
INVALID_TESTDATA_FILES = list(INVALID_TESTDATA_PATH.glob("*.ics"))
INVALID_TESTDATA_IDS = [x.stem for x in INVALID_TESTDATA_FILES]


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_parse_contentlines(
    filename: pathlib.Path, snapshot: SnapshotAssertion, json_encoder: json.JSONEncoder
) -> None:
    """Fixture to read golden file and compare to golden output."""
    values = parse_content(filename.read_text(encoding="utf-8"))
    values = json.loads(json_encoder.encode(values))
    assert values == snapshot


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_encode_contentlines(
    filename: pathlib.Path, snapshot: SnapshotAssertion
) -> None:
    """Fixture to read golden file and serialize back to same format."""
    values = parse_content(filename.read_text(encoding="utf-8"))
    ics = encode_content(values)
    assert ics == snapshot


@pytest.mark.parametrize("filename", INVALID_TESTDATA_FILES, ids=INVALID_TESTDATA_IDS)
def test_invalid_contentlines(
    filename: pathlib.Path, snapshot: SnapshotAssertion, json_encoder: json.JSONEncoder
) -> None:
    """Fixture to read file inputs that should fail parsing."""
    with pytest.raises(CalendarParseError) as exc_info:
        parse_content(filename.read_text(encoding="utf-8"))
    assert (str(exc_info.value), exc_info.value.detailed_error) == snapshot


@pytest.mark.parametrize("filename", TESTDATA_FILES, ids=TESTDATA_IDS)
def test_parse_contentlines_benchmark(
    filename: pathlib.Path, json_encoder: json.JSONEncoder, benchmark: Any
) -> None:
    """Benchmark to measure the speed of parsing."""

    def parse() -> None:
        values = parse_content(filename.read_text(encoding="utf-8"))
        json.loads(json_encoder.encode(values))

    benchmark(parse)


def _build_large_ics(num_events: int = 500) -> str:
    """Build a multi-event ICS string with parameters and folded lines."""
    lines = [
        "BEGIN:VCALENDAR",
        "PRODID:-//example//1.2.3",
        "VERSION:2.0",
    ]
    for i in range(num_events):
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:event-{i}@example.com",
                f"SUMMARY:Event {i} with a short summary",
                "DTSTART;TZID=America/New_York:20250101T090000",
                "DTEND;TZID=America/New_York:20250101T100000",
                "ATTENDEE;CN=Jane Doe;PARTSTAT=ACCEPTED;RSVP=TRUE:mailto:jane@example.com",
                f"DESCRIPTION:Event {i} has a longer description that exceeds the seventy-five character folding limit in RFC 5545.",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\n".join(lines)


def test_parse_large_component_benchmark(benchmark: Any) -> None:
    """Benchmark parsing a 500-event ICS payload into ParsedComponents."""
    ics = _build_large_ics(500)
    components = benchmark(parse_content, ics)
    assert len(components[0].components) == 500


def test_encode_large_component_benchmark(benchmark: Any) -> None:
    """Benchmark encoding a 500-event ParsedComponent tree back to ICS."""
    ics = _build_large_ics(500)
    components = parse_content(ics)
    encoded = benchmark(encode_content, components)
    assert encoded.startswith("BEGIN:VCALENDAR\n")


def test_unfold_preserves_leading_pipe() -> None:
    """Test that a newline followed by '|' is not treated as a fold."""
    ics = "BEGIN:VEVENT\nSUMMARY:Line1\n|Line2\nEND:VEVENT"
    with pytest.raises(CalendarParseError):
        parse_content(ics)


@pytest.mark.parametrize(
    "invalid_ics",
    [
        "END:STREAM",
        "END:VCALENDAR",
        "BEGIN:VCALENDAR\nEND:VEVENT",
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VEVENT",
    ],
)
def test_unbalanced_components_raise_parse_error(invalid_ics: str) -> None:
    """Test that unmatched END or unclosed BEGIN raises CalendarParseError."""
    with pytest.raises(CalendarParseError):
        parse_content(invalid_ics)


@pytest.mark.parametrize(
    ("summary", "expect_folded"),
    [
        # "SUMMARY:" is 8 bytes; 33 * 2 = 66 bytes -> 74 bytes total (no fold)
        pytest.param("é" * 33, False, id="2byte-under-75-octets"),
        # 8 + 34 * 2 = 76 bytes -> folds
        pytest.param("é" * 34, True, id="2byte-over-75-octets"),
        # 8 + 22 * 3 + 1 = 75 bytes exact -> no fold
        pytest.param("中" * 22 + "a", False, id="3byte-exact-75-octets"),
        # 8 + 23 * 3 = 77 bytes -> folds
        pytest.param("中" * 23, True, id="3byte-over-75-octets"),
        # 8 + 40 * 4 = 168 bytes -> spans 3 physical lines
        pytest.param("🎉" * 40, True, id="4byte-multi-continuation"),
        # Mixed ASCII + multi-byte UTF-8 across boundaries
        pytest.param("abcé中🎉" * 12, True, id="mixed-utf8-widths"),
        # Exact 75-octet continuation line (1-byte indent + 74 content bytes) spilling to line 3
        pytest.param("a" * 67 + "é" + "a" * 73, True, id="exact-75-octet-continuation"),
        # Whitespace landing right at the fold boundary must survive unfolding
        pytest.param("a" * 67 + " é", True, id="leading-space-at-fold-boundary"),
    ],
)
def test_encode_folds_utf8_by_octet_limit(summary: str, expect_folded: bool) -> None:
    """Verify non-ASCII content lines fold within 75 UTF-8 octets and round-trip."""
    ics_in = f"BEGIN:VEVENT\nSUMMARY:{summary}\nEND:VEVENT"
    components = parse_content(ics_in)
    encoded = encode_content(components)

    lines = encoded.split("\n")
    assert all(len(line.encode("utf-8")) <= 75 for line in lines)
    assert (len(lines) > 3) is expect_folded

    reparsed = parse_content(encoded)
    assert reparsed[0].properties[0].value == summary


def test_encode_content_crlf() -> None:
    """Verify EncodeOptions(crlf=True) emits CRLF endings including folded/nested lines."""
    summary = "🎉" * 30
    ics_in = (
        f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:{summary}\nEND:VEVENT\nEND:VCALENDAR"
    )
    components = parse_content(ics_in)

    encoded = encode_content(components, options=EncodeOptions(crlf=True))
    assert encoded.endswith("\r\n")
    assert "\r\n " in encoded
    stripped = encoded.replace("\r\n", "")
    assert "\n" not in stripped
    assert "\r" not in stripped
    assert "\r\n\r\n" not in encoded
    assert parse_content(encoded)[0].components[0].properties[0].value == summary


def test_encode_content_crlf_empty() -> None:
    """Verify EncodeOptions(crlf=True) on an empty list returns an empty string."""
    assert encode_content([], options=EncodeOptions(crlf=True)) == ""


def test_parsed_component_ics_crlf_no_trailing_delimiter() -> None:
    """Verify ParsedComponent.ics(options=EncodeOptions(crlf=True)) omits trailing CRLF."""
    opts = EncodeOptions(crlf=True)
    empty_comp = parse_content("BEGIN:VEVENT\nEND:VEVENT")[0]
    assert empty_comp.ics(options=opts) == "BEGIN:VEVENT\r\nEND:VEVENT"

    populated = parse_content("BEGIN:VEVENT\nSUMMARY:Hello\nEND:VEVENT")[0]
    assert populated.ics(options=opts) == "BEGIN:VEVENT\r\nSUMMARY:Hello\r\nEND:VEVENT"


@pytest.mark.parametrize(
    ("ics", "expected_line"),
    [
        pytest.param(
            "BEGIN:VCALENDAR\r\n"
            "BEGIN:VEVENT\r\n"
            "DESCRIPTION:Line 3\r\n"
            " folded with space\r\n"
            "\tfolded with tab\r\n"
            "\r\n"
            "BAD LINE WITHOUT COLON\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR",
            7,
            id="malformed-property-after-folds-and-blank",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nEND:VCALENDAR\nEND:VEVENT",
            3,
            id="unmatched-end",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Hi\nEND:VTODO\nEND:VCALENDAR",
            4,
            id="mismatched-end",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nSUMMARY:Line 2\nBEGIN:VEVENT\nSUMMARY:Unclosed",
            3,
            id="unclosed-begin",
        ),
        pytest.param(
            "SUMMARY:before\nBEGIN:VCALENDAR\nEND:VCALENDAR",
            1,
            id="stray-property-before-begin",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\nEND:VCALENDAR\nSUMMARY:between\nBEGIN:VCALENDAR\nEND:VCALENDAR",
            3,
            id="stray-property-between-components",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\n"
            "BEGIN:VEVENT\n"
            "DESCRIPTION:Line 3\n"
            " folded with space\n"
            "\n"
            "SUMMARY:Still inside\n"
            "END:VEVENT\n"
            "END:VCALENDAR\n"
            "X-STRAY:after end",
            9,
            id="stray-property-after-end-with-folds-and-blank",
        ),
    ],
)
def test_parse_content_syntax_error_reports_line_number(
    ics: str, expected_line: int
) -> None:
    """Verify syntax-level CalendarParseError includes 1-based physical line number."""
    with pytest.raises(CalendarParseError) as exc_info:
        parse_content(ics)
    err = exc_info.value
    assert err.line_number == expected_line
    assert f"(line {expected_line})" in str(err)
    assert err.detailed_error is not None


def test_calendar_from_ics_rejects_stray_top_level_property() -> None:
    """A stray property outside BEGIN/END fails instead of returning an empty Calendar."""
    with pytest.raises(CalendarParseError) as exc_info:
        IcsCalendarStream.calendar_from_ics("SUMMARY:not a calendar")
    err = exc_info.value
    assert err.line_number == 1
    assert "(line 1)" in str(err)
    assert err.detailed_error == (
        "Unexpected property 'SUMMARY:not a calendar' outside BEGIN/END block"
    )


def test_component_nesting_depth_boundary() -> None:
    """Nesting at _MAX_COMPONENT_DEPTH succeeds; deeper nesting raises CalendarParseError."""
    at_limit = (
        "BEGIN:VCALENDAR\n" * _MAX_COMPONENT_DEPTH
        + "END:VCALENDAR\n" * _MAX_COMPONENT_DEPTH
    )
    components = parse_content(at_limit)
    assert len(components) == 1
    assert "vcalendar" in components[0].as_dict()
    assert encode_content(components).startswith("BEGIN:VCALENDAR\n")

    over_limit = "BEGIN:VCALENDAR\n" * (
        _MAX_COMPONENT_DEPTH + 1
    ) + "END:VCALENDAR\n" * (_MAX_COMPONENT_DEPTH + 1)
    with pytest.raises(CalendarParseError) as exc_info:
        parse_content(over_limit)
    assert exc_info.value.line_number == _MAX_COMPONENT_DEPTH + 1
    assert "nesting depth" in (exc_info.value.detailed_error or "")


@pytest.mark.parametrize(
    "component_name", ["VCALENDAR", "VEVENT", "VALARM", "X-CUSTOM"]
)
def test_deep_nesting_via_calendar_stream_raises_parse_error(
    component_name: str,
) -> None:
    """Deeply nested components fail with CalendarParseError, never RecursionError."""
    ics = (
        "BEGIN:VCALENDAR\n"
        + f"BEGIN:{component_name}\n" * 1200
        + f"END:{component_name}\n" * 1200
        + "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError) as exc_info:
        IcsCalendarStream.from_ics(ics)
    assert "nesting depth" in (exc_info.value.detailed_error or "")


def test_pathological_folding_and_large_multibyte_lines() -> None:
    """Many folded continuation lines and large multi-byte UTF-8 values parse and fold linearly."""
    folded = "BEGIN:VEVENT\nSUMMARY:a" + "\n b" * 20_000 + "\nEND:VEVENT"
    parsed = parse_content(folded)
    assert len(parsed[0].properties[0].value) == 20_001

    emoji_summary = "🎉" * 10_000
    parsed_emoji = parse_content(f"BEGIN:VEVENT\nSUMMARY:{emoji_summary}\nEND:VEVENT")
    encoded = encode_content(parsed_emoji)
    assert all(len(line.encode("utf-8")) <= 75 for line in encoded.split("\n"))
    assert parse_content(encoded)[0].properties[0].value == emoji_summary


def test_adversarial_ics_fuzz_clean_error_contract() -> None:
    """Deterministic fuzzing of malformed ICS payloads only yields valid trees or CalendarParseError."""
    rng = random.Random(927)
    tokens = [
        "BEGIN:VCALENDAR",
        "END:VCALENDAR",
        "BEGIN:VEVENT",
        "END:VEVENT",
        "BEGIN:VALARM",
        "END:VALARM",
        "SUMMARY:hello",
        'DESCRIPTION;ALTREP="http://x":text',
        " folded",
        "\ttabfold",
        'PROP;A=1;B="unclosed:val',
        "BADLINE",
        "SUMMARY:with\x00nul",
        "SUMMARY:with\rcr",
        "SUMMARY:\ud800surrogate",
        "",
    ]
    for _ in range(200):
        num_lines = rng.randint(1, 25)
        payload = "\n".join(rng.choices(tokens, k=num_lines))
        try:
            components = parse_content(payload)
        except CalendarParseError:
            continue
        # Valid parses must also convert to dict and encode cleanly without crashing.
        for comp in components:
            comp.as_dict()
        encode_content(components)
