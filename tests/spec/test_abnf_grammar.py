"""RFC 5545 Section 3.1 ABNF grammar, wire-format, and differential tests.

Verifies:
1. The standalone pyparsing RFC 5545 §3.1 ABNF grammar and wire-format checker
   (CRLF, 75-octet UTF-8 folding, balanced BEGIN/END).
2. Differential parsing parity between the clean-room ABNF oracle and
   ``ical.parsing.property.parse_contentlines`` across all golden ``.ics``
   fixtures and invalid syntax inputs.
3. ABNF & wire-format compliance of ``ical``'s serialized ``.ics`` output
   across all spec scenarios and synthetic edge-case calendars.
"""

from __future__ import annotations

import datetime
import pathlib

import pytest

from ical.alarm import Alarm
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.component import unfolded_lines
from ical.parsing.property import ParsedProperty, parse_contentlines
from ical.types import CalAddress, Recur

from .abnf_grammar import (
    AbnfParameter,
    AbnfProperty,
    ParameterLossViolation,
    WireViolationKind,
    check_property_parameters_preserved,
    parse_contentline_abnf,
    parse_ics_abnf,
    validate_ics_wire_format,
)
from .ical_bridge import (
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
    abnf_props = parse_ics_abnf(raw, strict_crlf=False, decode_caret_escapes=True)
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
    violations = validate_ics_wire_format(ics, require_crlf=False, max_octets=None)
    assert violations == []


@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.1 gap: ical encoder currently emits LF instead of CRLF",
)
def test_ical_encoder_emits_crlf_line_endings() -> None:
    """ical's serialized ICS output should use RFC 5545 §3.1 CRLF delimiters."""
    cal = Calendar()
    cal.events.append(
        Event(
            summary="CRLF check",
            dtstart=datetime.date(2025, 5, 1),
            dtend=datetime.date(2025, 5, 2),
        )
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    violations = validate_ics_wire_format(ics, require_crlf=True, max_octets=None)
    assert violations == []


@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.1 gap: ical encoder folds by char count rather than 75 UTF-8 octets",
)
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


def test_parameter_invariant_passes_when_parameters_preserved() -> None:
    """Clean-room parameter invariant passes even if parameter order changes."""
    before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p1\r\n"
        'LOCATION;ALTREP="http://example.com/room";LANGUAGE=en-US:Room 101\r\n'
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    after = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p1\r\n"
        'LOCATION;LANGUAGE=en-US;ALTREP="http://example.com/room":Room 101\r\n'
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert check_property_parameters_preserved(before, after) == []


def test_parameter_invariant_canary_catches_dropped_and_altered_params() -> None:
    """Canary test: clean-room invariant flags dropped or mutated property parameters."""
    before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p2\r\n"
        "SUMMARY;LANGUAGE=fr-FR:Réunion\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Reminder\r\n"
        "TRIGGER;RELATED=END:PT15M\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    after = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p2\r\n"
        "SUMMARY:Réunion\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Reminder\r\n"
        "TRIGGER:PT15M\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    violations = check_property_parameters_preserved(before, after)
    assert violations == [
        ParameterLossViolation(
            component_path="VCALENDAR[0]/VEVENT[0]",
            property_name="summary",
            missing_params=(AbnfParameter(name="LANGUAGE", values=("fr-FR",)),),
            actual_params=(),
        ),
        ParameterLossViolation(
            component_path="VCALENDAR[0]/VEVENT[0]/VALARM[0]",
            property_name="trigger",
            missing_params=(AbnfParameter(name="RELATED", values=("END",)),),
            actual_params=(),
        ),
    ]


def test_ical_roundtrip_preserves_structured_and_extra_property_parameters() -> None:
    """Baseline: ATTENDEE and X-* property parameters already survive ICS round-trip."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p-ok\r\n"
        "DTSTAMP:20250501T090000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "SUMMARY:Meeting\r\n"
        'ATTENDEE;CN="Jane Doe";ROLE=REQ-PARTICIPANT:mailto:jane@example.com\r\n'
        "X-CUSTOM;X-FOO=bar:val\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    assert check_property_parameters_preserved(ics_in, ics_out) == []


@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 parameter round-trip gap: TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
)
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param("SUMMARY;LANGUAGE=fr-FR:Réunion d'équipe", id="summary-language"),
        pytest.param(
            'DESCRIPTION;ALTREP="cid:part1.0001@example.org":Conference details',
            id="description-altrep",
        ),
        pytest.param(
            'LOCATION;ALTREP="http://example.com/room";LANGUAGE=en-US:Room 101',
            id="location-altrep-and-language",
        ),
        pytest.param(
            "SUMMARY;X-CUSTOM-TAG=urgent:Release Review",
            id="summary-x-param",
        ),
        pytest.param("COMMENT;LANGUAGE=de:Notiz", id="comment-language"),
        pytest.param("CATEGORIES;LANGUAGE=en:WORK,MEETING", id="categories-language"),
    ],
)
def test_ical_roundtrip_preserves_text_property_parameters(prop_line: str) -> None:
    """Text property parameters (LANGUAGE, ALTREP, X-*) should survive ICS round-trip."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p-text\r\n"
        "DTSTAMP:20250501T090000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        f"{prop_line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    assert check_property_parameters_preserved(ics_in, ics_out) == []


@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 parameter round-trip gap: DESCRIPTION;ALTREP is dropped on round-trip",
)
def test_ical_roundtrip_preserves_description_altrep_fixture() -> None:
    """Golden fixture description_altrep.ics should preserve ALTREP on round-trip."""
    ics_in = pathlib.Path("tests/testdata/description_altrep.ics").read_text("utf-8")
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    assert check_property_parameters_preserved(ics_in, ics_out) == []


@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.6.3 gap: Alarm.trigger drops TRIGGER;RELATED=END on round-trip",
)
def test_ical_roundtrip_preserves_valarm_trigger_related() -> None:
    """VALARM TRIGGER;RELATED=END should survive ICS round-trip."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:p-alarm\r\n"
        "DTSTAMP:20250501T090000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "SUMMARY:Meeting\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Wrap up\r\n"
        "TRIGGER;RELATED=END:PT15M\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    assert check_property_parameters_preserved(ics_in, ics_out) == []
