"""RFC 5545 Section 3.1 ABNF grammar differential and wire-format compliance tests.

Verifies:
1. Differential parsing parity between the clean-room ABNF oracle and
   `ical.parsing.property.parse_contentlines` across all golden `.ics`
   fixtures and invalid syntax inputs.
2. ABNF & wire-format compliance of `ical`'s serialized `.ics` output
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
from ical.parsing.property import parse_contentlines
from ical.types import CalAddress, Recur

from .builders import normalize_ical_property
from ..checks.abnf import (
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


@pytest.mark.spec_invariant("I-W-001")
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
        normalize_ical_property(p) for p in parse_contentlines(unfolded_lines(raw))
    ]
    assert ical_props == abnf_props


@pytest.mark.spec_invariant("I-W-001")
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
