"""RFC 5545 Section 3.1 ABNF grammar, wire-format, and differential tests.

Verifies:
1. The standalone pyparsing RFC 5545 §3.1 ABNF grammar and wire-format checker
   (CRLF, 75-octet UTF-8 folding, balanced BEGIN/END).
2. Differential parsing parity between the clean-room ABNF oracle and
   `ical.parsing.property.parse_contentlines` across all golden `.ics`
   fixtures and invalid syntax inputs.
3. ABNF & wire-format compliance of `ical`'s serialized `.ics` output
   across all spec scenarios and synthetic edge-case calendars.
"""

from __future__ import annotations

import datetime
import pathlib

import pytest

from ical.alarm import Alarm
from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.component import unfolded_lines
from ical.parsing.property import ParsedProperty, parse_contentlines
from ical.types import CalAddress, Recur

from ..checks.abnf import (
    AbnfParameter,
    AbnfProperty,
    WireViolationKind,
    parse_contentline_abnf,
    parse_ics_abnf,
    validate_ics_wire_format,
)
from ..ical_bridge import (
    execute_scenario_on_ical,
    ical_compatible_scenarios,
)

VALID_PARSING_FILES = sorted(pathlib.Path("tests/parsing/testdata/valid").glob("*.ics"))
COMPATIBLE_SCENARIOS = ical_compatible_scenarios()
SCENARIO_PARAMS = [
    pytest.param(rule_id, idx, name, scen, id=f"{rule_id}[{idx}]-{name}")
    for rule_id, idx, name, scen in COMPATIBLE_SCENARIOS
]


def _normalize_ical_property(prop: ParsedProperty) -> AbnfProperty:
    """Project an ical ParsedProperty into the clean-room AbnfProperty shape."""
    params = tuple(
        AbnfParameter(
            name=p.name.upper(),
            values=tuple(str(v) for v in p.values),
        )
        for p in (prop.params or ())
    )
    return AbnfProperty(name=prop.name.lower(), value=prop.value, params=params)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param(
            "SUMMARY:Team meeting",
            AbnfProperty(name="summary", value="Team meeting"),
            id="simple-property",
        ),
        pytest.param(
            "DUE;VALUE=DATE:20070501",
            AbnfProperty(
                name="due",
                value="20070501",
                params=(AbnfParameter(name="VALUE", values=("DATE",)),),
            ),
            id="single-param",
        ),
        pytest.param(
            'ATTENDEE;CN="Doe, Jane";ROLE=REQ-PARTICIPANT:mailto:jane@example.com',
            AbnfProperty(
                name="attendee",
                value="mailto:jane@example.com",
                params=(
                    AbnfParameter(name="CN", values=("Doe, Jane",)),
                    AbnfParameter(name="ROLE", values=("REQ-PARTICIPANT",)),
                ),
            ),
            id="quoted-and-unquoted-params",
        ),
        pytest.param(
            'PROP;PARAM=val1,"val:2",val3:BODY',
            AbnfProperty(
                name="prop",
                value="BODY",
                params=(AbnfParameter(name="PARAM", values=("val1", "val:2", "val3")),),
            ),
            id="multi-value-param",
        ),
        pytest.param(
            "X-ACME-CUSTOM;X-EMPTY=:value\twith\ttabs",
            AbnfProperty(
                name="x-acme-custom",
                value="value\twith\ttabs",
                params=(AbnfParameter(name="X-EMPTY", values=("",)),),
            ),
            id="x-name-empty-param-and-htab",
        ),
        pytest.param(
            "SUMMARY:会議 🎉 café",
            AbnfProperty(name="summary", value="会議 🎉 café"),
            id="non-us-ascii-utf8",
        ),
        pytest.param(
            "DESCRIPTION:",
            AbnfProperty(name="description", value=""),
            id="empty-value",
        ),
    ],
)
def test_abnf_valid_contentlines(line: str, expected: AbnfProperty) -> None:
    """Valid RFC 5545 §3.1 content lines parse into the expected structure."""
    assert parse_contentline_abnf(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("NO-COLON", id="missing-colon"),
        pytest.param(":value", id="empty-name"),
        pytest.param("BAD_NAME:value", id="underscore-in-name"),
        pytest.param("PROP;PARAM:value", id="param-missing-equals"),
        pytest.param("PROP;BAD_PARAM=1:value", id="underscore-in-param-name"),
        pytest.param('PROP;PARAM="unclosed:value', id="unclosed-quote"),
        pytest.param('PROP;PARAM=bad"quote:value', id="dquote-in-unquoted-param"),
        pytest.param("SUMMARY:bad\x00control", id="nul-control-in-value"),
        pytest.param("SUMMARY:bad\x0bcontrol", id="vt-control-in-value"),
        pytest.param("SUMMARY:bad\x7fdel", id="del-control-in-value"),
        pytest.param("PROP;PARAM=bad\x07bell:value", id="control-in-param"),
    ],
)
def test_abnf_invalid_contentlines(line: str) -> None:
    """Lines violating RFC 5545 §3.1 ABNF are rejected."""
    with pytest.raises(ValueError, match="ABNF"):
        parse_contentline_abnf(line)


def test_wire_format_accepts_valid_crlf_and_folded_utf8() -> None:
    """A CRLF-delimited stream with <=75-octet UTF-8 lines has zero violations."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:123\r\n"
        "SUMMARY:A folded line that stays well within the\r\n"
        " 75-octet limit even with emoji 🎉\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert validate_ics_wire_format(ics) == []


def test_wire_format_catches_lf_only_line_endings() -> None:
    """LF-only line endings are flagged as LINE_ENDING_NOT_CRLF."""
    ics = "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"
    violations = validate_ics_wire_format(ics, require_crlf=True)
    assert [v.kind for v in violations] == [
        WireViolationKind.LINE_ENDING_NOT_CRLF,
        WireViolationKind.LINE_ENDING_NOT_CRLF,
        WireViolationKind.LINE_ENDING_NOT_CRLF,
    ]
    assert [v.line_number for v in violations] == [1, 2, 3]


def test_wire_format_catches_bare_cr_and_missing_trailing_crlf() -> None:
    """Bare CR and missing final CRLF are flagged as LINE_ENDING_NOT_CRLF."""
    ics = "BEGIN:VCALENDAR\rEND:VCALENDAR"
    violations = validate_ics_wire_format(ics, require_crlf=True)
    assert [v.kind for v in violations] == [
        WireViolationKind.LINE_ENDING_NOT_CRLF,
        WireViolationKind.LINE_ENDING_NOT_CRLF,
    ]


def test_wire_format_catches_utf8_octet_overflow() -> None:
    """A line <=75 characters but >75 UTF-8 octets is flagged."""
    # 30 emoji * 4 UTF-8 bytes = 120 octets (+ 8 ASCII bytes = 128 octets),
    # even though len(line) is only 38 characters.
    line = "SUMMARY:" + ("🎉" * 30)
    assert len(line) < 75
    assert len(line.encode("utf-8")) > 75
    ics = f"BEGIN:VCALENDAR\r\n{line}\r\nEND:VCALENDAR\r\n"
    violations = validate_ics_wire_format(ics, require_crlf=True, max_octets=75)
    assert len(violations) == 1
    assert violations[0].kind == WireViolationKind.LINE_EXCEEDS_MAX_OCTETS
    assert violations[0].line_number == 2


def test_wire_format_catches_unbalanced_components() -> None:
    """Mismatched or unclosed BEGIN/END pairs are flagged."""
    ics = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nEND:VTODO\r\n"
    violations = validate_ics_wire_format(ics, require_crlf=True)
    assert {v.kind for v in violations} == {WireViolationKind.UNBALANCED_COMPONENT}
    assert len(violations) == 2


@pytest.mark.parametrize(
    "fixture_path",
    VALID_PARSING_FILES,
    ids=[p.stem for p in VALID_PARSING_FILES],
)
def test_differential_parsing_parity_against_ical(
    fixture_path: pathlib.Path,
) -> None:
    """ABNF oracle and ical.parsing.property produce identical results on all golden fixtures."""
    raw = fixture_path.read_text("utf-8")
    abnf_props = parse_ics_abnf(raw, decode_caret_escapes=True)
    ical_props = [
        _normalize_ical_property(p) for p in parse_contentlines(unfolded_lines(raw))
    ]
    assert ical_props == abnf_props


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("PROP-VALUE", id="missing-colon"),
        pytest.param("PROP;:VALUE", id="empty-param"),
        pytest.param("PROP;PARAM:VALUE", id="param-missing-equals"),
        pytest.param(";VALUE", id="leading-semicolon"),
        pytest.param('PROP;PARAM="unclosed:VAL', id="unclosed-quote"),
        pytest.param('PROP;PARAM="val"quote:VAL', id="trailing-chars-after-quote"),
        pytest.param("SUMMARY:bad\x00value", id="control-char-in-value"),
    ],
)
def test_differential_invalid_syntax_rejected_by_both(line: str) -> None:
    """Both the ABNF oracle and ical.parsing.property reject malformed lines."""
    with pytest.raises(ValueError, match="ABNF"):
        parse_contentline_abnf(line)
    with pytest.raises(CalendarParseError):
        list(parse_contentlines([line]))


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), SCENARIO_PARAMS)
def test_ical_serialized_spec_scenarios_match_abnf(
    rule_id: str, idx: int, name: str, scenario: dict[str, object]
) -> None:
    """Every spec scenario serialized by ical conforms to RFC 5545 ABNF and component balance."""
    backend, _comps, _tl = execute_scenario_on_ical(scenario)
    ics = IcsCalendarStream.calendar_to_ics(backend.calendar)
    violations = validate_ics_wire_format(ics, require_crlf=False, max_octets=None)
    assert violations == [], (
        f"{rule_id}[{idx}] ({name}) ABNF/structure violations: {violations}"
    )


@pytest.mark.spec_invariant("I-W-001")
def test_ical_serialized_edge_case_calendar_matches_abnf() -> None:
    """Serialized calendars with long text, emoji, alarms, and quoted params match ABNF."""
    cal = Calendar()
    cal.events.append(
        Event(
            summary="Quarterly planning 🎉 — " + ("x" * 120),
            description="Line 1\nLine 2; with, special\\chars",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
            attendees=[
                CalAddress(
                    uri="mailto:babe@example.com",
                    common_name='George Herman "Babe", Ruth',
                )
            ],
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Reminder",
                    trigger=datetime.timedelta(minutes=-15),
                )
            ],
        )
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    violations = validate_ics_wire_format(ics, require_crlf=False, max_octets=75)
    assert violations == []


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.1 gap: default ical encoder emits LF; opt-in via EncodeOptions(crlf=True)",
)
def test_ical_encoder_emits_crlf_line_endings() -> None:
    """Default ical serialized ICS output does not yet emit RFC 5545 §3.1 CRLF."""
    cal = Calendar()
    cal.events.append(
        Event(
            summary="CRLF check",
            dtstart=datetime.date(2025, 5, 1),
            dtend=datetime.date(2025, 5, 2),
        )
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    violations = validate_ics_wire_format(ics, require_crlf=True, max_octets=75)
    assert violations == []


@pytest.mark.spec_invariant("I-W-001")
def test_ical_encoder_crlf_option_emits_rfc5545_wire_format() -> None:
    """ical's serialized ICS with EncodeOptions(crlf=True) satisfies CRLF and 75-octet folding."""
    cal = Calendar()
    cal.events.append(
        Event(
            summary="CRLF check " + "🎉" * 30,
            description="Line 1\nLine 2; with, comma and \\backslash",
            dtstart=datetime.date(2025, 5, 1),
            dtend=datetime.date(2025, 5, 2),
            attendees=[CalAddress(uri="mailto:a@b.com", common_name="Foo\r\nBar\rBaz")],
        )
    )
    ics = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    assert "CN=Foo^nBar^nBaz" in ics
    violations = validate_ics_wire_format(ics, require_crlf=True, max_octets=75)
    assert violations == []


@pytest.mark.spec_invariant("I-W-001")
def test_ical_encoder_folds_utf8_within_75_octets() -> None:
    """ical's serialized ICS output should fold multi-byte UTF-8 lines within 75 octets."""
    cal = Calendar()
    cal.events.append(
        Event(
            summary="🎉" * 30,
            dtstart=datetime.date(2025, 5, 1),
            dtend=datetime.date(2025, 5, 2),
        )
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    violations = validate_ics_wire_format(ics, require_crlf=False, max_octets=75)
    assert violations == []


@pytest.mark.spec_invariant("I-W-001")
def test_ical_htab_line_unfolding_matches_space_unfolding() -> None:
    """RFC 5545 §3.1 HTAB continuation lines unfold identically to SPACE continuations."""
    space_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:htab-fold\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "SUMMARY:Line folded\r\n"
        "  with continuation\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    htab_ics = space_ics.replace("\r\n ", "\r\n\t")
    cal_space = IcsCalendarStream.calendar_from_ics(space_ics)
    cal_htab = IcsCalendarStream.calendar_from_ics(htab_ics)
    assert cal_htab.events[0].summary == "Line folded with continuation"
    assert cal_htab.events[0].summary == cal_space.events[0].summary


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(
    "ics",
    [
        pytest.param("END:VEVENT\r\n", id="unmatched-end-vevent"),
        pytest.param("END:STREAM\r\n", id="unmatched-end-stream"),
        pytest.param(
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nEND:VTODO\r\nEND:VCALENDAR\r\n",
            id="mismatched-begin-end",
        ),
        pytest.param(
            "SUMMARY:Orphan\r\nBEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\nEND:VCALENDAR\r\n",
            id="property-outside-component",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\nBEGIN:VEVENT\r\nUID:1\r\n",
            id="unclosed-begin-at-eof",
        ),
    ],
)
def test_ical_rejects_malformed_component_structure(ics: str) -> None:
    """RFC 5545 §3.6 unbalanced or stray component structure raises CalendarParseError."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(
    "line",
    [
        pytest.param("SUMMARY:bad\x7fdel", id="del-in-value"),
        pytest.param("SUMMARY:bad\ud800surrogate", id="lone-surrogate-in-value"),
        pytest.param(
            'SUMMARY;FOO="bar"BAZ=1:val',
            id="missing-delimiter-after-quoted-param",
        ),
        pytest.param("SUMMARY;BAD NAME=1:val", id="invalid-param-name"),
        pytest.param('SUMMARY;FOO=a"b:val', id="raw-dquote-in-unquoted-param"),
    ],
)
def test_ical_rejects_invalid_property_syntax_and_chars(line: str) -> None:
    """RFC 5545 §3.1 invalid property characters and parameter syntax raise CalendarParseError."""
    with pytest.raises(CalendarParseError):
        list(parse_contentlines([line]))
