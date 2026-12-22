"""Wire-format & ICS round-trip invariant sweeps (`I-W-001` through `I-W-008`).

Applies the first-class ``WIRE`` invariants across:
1. A spec-derived RFC 5545 / RFC 6868 / RFC 7986 component x property x parameter
   matrix (with a strict ``xfail`` burndown table for known parameter-loss bugs)
   and a TEXT-escaping matrix (``I-W-004``).
2. All 46 golden ``.ics`` fixtures in ``tests/testdata/`` and
   ``tests/examples/testdata/`` (``I-W-001`` through ``I-W-008``).
3. ``Timezone.from_tzif`` generated ``VTIMEZONE`` blocks (``I-W-007``).
4. All ``ICAL_POLICY``-compatible spec scenarios (``I-W-002`` through ``I-W-008``).
5. A synthetic ``VALARM`` matrix covering ``DISPLAY``, ``EMAIL``, ``AUDIO``,
   absolute UTC triggers, and relative ``RELATED=START|END`` triggers on both
   ``VEVENT`` and ``VTODO`` (``I-W-008``).
6. A Python-model ``I-W-001`` wire-encoding edge-case matrix (with a strict
   ``xfail`` burndown table for encoders that currently emit unescaped control
   characters, newlines, or invalid property names).
"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import functools
import pathlib
from typing import Any
import zoneinfo

import pytest

from ical.alarm import Alarm
from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.timezone import Timezone
from ical.types import (
    Attachment,
    CalAddress,
    Classification,
    Conference,
    ExtraProperty,
    ExtraPropertyParameter,
    Image,
    RelatedTo,
)

from .ical_bridge import execute_scenario_on_ical, ical_compatible_scenarios
from .invariant_harness import ALL_INVARIANTS
from .invariant_registry import run_wire_check
from .invariant_wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_WIRE_ABNF = _INV_BY_ID["I-W-001"]
_INV_PARAMS_PRESERVED = _INV_BY_ID["I-W-002"]
_INV_ROUNDTRIP_IDEMPOTENT = _INV_BY_ID["I-W-003"]
_INV_TEXT_ESCAPING = _INV_BY_ID["I-W-004"]
_INV_CALENDAR_NESTING = _INV_BY_ID["I-W-005"]
_INV_NO_DST_GAP = _INV_BY_ID["I-W-006"]
_INV_VTIMEZONE_VALID = _INV_BY_ID["I-W-007"]
_INV_VALARM_VALID = _INV_BY_ID["I-W-008"]
_INV_VFREEBUSY_VALID = _INV_BY_ID["I-W-009"]
_INV_VJOURNAL_VALID = _INV_BY_ID["I-W-010"]


def _wrap_component(component: str, body_lines: list[str], extra: str = "") -> str:
    body = "\r\n".join(body_lines)
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        f"BEGIN:{component}\r\n"
        "UID:wire-matrix-1\r\n"
        "DTSTAMP:20250501T090000Z\r\n"
        f"{body}\r\n"
        f"{extra}"
        f"END:{component}\r\n"
        "END:VCALENDAR\r\n"
    )


def _wrap_vevent(lines: list[str], extra: str = "") -> str:
    return _wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", "DTEND:20250501T100000Z", *lines],
        extra=extra,
    )


def _wrap_vevent_date(lines: list[str]) -> str:
    return _wrap_component(
        "VEVENT",
        ["DTSTART;VALUE=DATE:20250501", "DTEND;VALUE=DATE:20250502", *lines],
    )


# Spec-derived RFC 5545 / RFC 7986 component x property x parameter matrix.
_PARAM_MATRIX_CASES: list[tuple[str, str]] = [
    # Text properties with LANGUAGE, ALTREP, and X-* parameters
    ("vevent-summary-language", _wrap_vevent(["SUMMARY;LANGUAGE=fr-FR:Réunion"])),
    (
        "vevent-summary-altrep",
        _wrap_vevent(['SUMMARY;ALTREP="http://example.com/s":Meeting']),
    ),
    ("vevent-summary-xparam", _wrap_vevent(["SUMMARY;X-CUSTOM=urgent:Meeting"])),
    (
        "vevent-description-language",
        _wrap_vevent(["DESCRIPTION;LANGUAGE=es:Detalles"]),
    ),
    (
        "vevent-description-altrep",
        _wrap_vevent(['DESCRIPTION;ALTREP="cid:part1@example.org":Details']),
    ),
    (
        "vevent-location-altrep-language",
        _wrap_vevent(
            ['LOCATION;ALTREP="http://example.com/r";LANGUAGE=en-US:Room 101']
        ),
    ),
    ("vevent-comment-language", _wrap_vevent(["COMMENT;LANGUAGE=de:Notiz"])),
    (
        "vevent-categories-language",
        _wrap_vevent(["CATEGORIES;LANGUAGE=en:WORK,MEETING"]),
    ),
    ("vevent-resources-language", _wrap_vevent(["RESOURCES;LANGUAGE=fr:Projecteur"])),
    (
        "vevent-contact-altrep",
        _wrap_vevent(['CONTACT;ALTREP="http://example.com/c":Jane Doe']),
    ),
    (
        "vtodo-summary-language",
        _wrap_component("VTODO", ["SUMMARY;LANGUAGE=fr-FR:Tâche"]),
    ),
    (
        "vtodo-description-altrep",
        _wrap_component("VTODO", ['DESCRIPTION;ALTREP="http://example.com/d":Details']),
    ),
    (
        "vjournal-summary-language",
        _wrap_component("VJOURNAL", ["SUMMARY;LANGUAGE=de:Eintrag"]),
    ),
    (
        "vjournal-description-altrep",
        _wrap_component(
            "VJOURNAL", ['DESCRIPTION;ALTREP="http://example.com/j":Notes']
        ),
    ),
    # Non-default VALUE parameters (RFC 5545 §3.2.20 / §3.8.4.4 / §3.8.6.3)
    ("vevent-dtstart-dtend-value-date", _wrap_vevent_date(["SUMMARY:All day"])),
    (
        "vevent-exdate-value-date",
        _wrap_vevent_date(["SUMMARY:All day", "EXDATE;VALUE=DATE:20250503"]),
    ),
    (
        "vevent-rdate-value-date",
        _wrap_vevent_date(["SUMMARY:All day", "RDATE;VALUE=DATE:20250505"]),
    ),
    (
        "vevent-rdate-value-period",
        _wrap_vevent(["SUMMARY:Period", "RDATE;VALUE=PERIOD:20250502T090000Z/PT1H"]),
    ),
    (
        "vevent-recurrence-id-value-date",
        _wrap_vevent_date(["SUMMARY:Override", "RECURRENCE-ID;VALUE=DATE:20250501"]),
    ),
    (
        "vtodo-due-value-date",
        _wrap_component(
            "VTODO",
            ["SUMMARY:Task", "DTSTART;VALUE=DATE:20250501", "DUE;VALUE=DATE:20250502"],
        ),
    ),
    (
        "valarm-trigger-value-datetime",
        _wrap_vevent(
            ["SUMMARY:Alarm"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Ping\r\n"
                "TRIGGER;VALUE=DATE-TIME:20250501T084500Z\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "valarm-trigger-related-end",
        _wrap_vevent(
            ["SUMMARY:Alarm"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Wrap up\r\n"
                "TRIGGER;RELATED=END:PT15M\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vevent-attach-binary-base64",
        _wrap_vevent(
            [
                "SUMMARY:Doc",
                "ATTACH;FMTTYPE=text/plain;ENCODING=BASE64;VALUE=BINARY:SGVsbG8=",
            ]
        ),
    ),
    # Structured RFC 5545 / RFC 7986 / X-* parameters
    (
        "vevent-attendee-params",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                'ATTENDEE;CN="Jane Doe";ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED;'
                "CUTYPE=INDIVIDUAL;RSVP=TRUE:mailto:jane@example.com",
            ]
        ),
    ),
    (
        "vevent-organizer-params",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                'ORGANIZER;CN="Boss";DIR="ldap://example.com";'
                'SENT-BY="mailto:sec@example.com";LANGUAGE=en:mailto:boss@example.com',
            ]
        ),
    ),
    (
        "vevent-related-to-reltype",
        _wrap_vevent(["SUMMARY:Meeting", "RELATED-TO;RELTYPE=SIBLING:other-uid"]),
    ),
    (
        "vevent-recurrence-id-range",
        _wrap_vevent(
            ["SUMMARY:Meeting", "RECURRENCE-ID;RANGE=THISANDFUTURE:20250501T090000Z"]
        ),
    ),
    (
        "vfreebusy-fbtype",
        _wrap_component(
            "VFREEBUSY",
            ["FREEBUSY;FBTYPE=BUSY-UNAVAILABLE:20250501T090000Z/20250501T100000Z"],
        ),
    ),
    (
        "vevent-conference-params",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                'CONFERENCE;VALUE=URI;FEATURE=VIDEO;LABEL="Join";LANGUAGE=en:'
                "https://meet.example.com/1",
            ]
        ),
    ),
    (
        "vevent-image-params",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                "IMAGE;VALUE=URI;DISPLAY=BADGE;FMTTYPE=image/png:https://example.com/i.png",
            ]
        ),
    ),
    (
        "vevent-xprop-xparam",
        _wrap_vevent(["SUMMARY:Meeting", "X-CUSTOM;X-FOO=bar:val"]),
    ),
    (
        "vevent-attendee-rfc6868-caret",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                'ATTENDEE;CN="O^\'Brien^nLine2^^":mailto:ob@example.com',
            ]
        ),
    ),
]

# Strict xfail burndown table for known I-W-002 parameter-loss bugs.
_KNOWN_MATRIX_PARAM_LOSS: dict[str, str] = {
    "vevent-summary-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-summary-altrep": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-summary-xparam": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-description-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-description-altrep": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-location-altrep-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-comment-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-categories-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-resources-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vevent-contact-altrep": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vtodo-summary-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vtodo-description-altrep": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vjournal-summary-language": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
    "vjournal-description-altrep": "TextEncoder drops LANGUAGE/ALTREP/X-* parameters",
}

_MATRIX_PARAMS = [
    pytest.param(
        ics,
        id=case_id,
        marks=(
            pytest.mark.xfail(strict=True, reason=_KNOWN_MATRIX_PARAM_LOSS[case_id])
            if case_id in _KNOWN_MATRIX_PARAM_LOSS
            else ()
        ),
    )
    for case_id, ics in _PARAM_MATRIX_CASES
]

# Golden ICS fixtures across tests/testdata/ and tests/examples/testdata/.
_GOLDEN_FIXTURES = sorted(
    [
        *pathlib.Path("tests/testdata").glob("*.ics"),
        *pathlib.Path("tests/examples/testdata").glob("*.ics"),
    ]
)

# Fixtures that intentionally contain malformed VALUE/TZID parameters that compat
# parsing discards by design; excluded from I-W-002 parameter conservation.
_MALFORMED_PARAM_FIXTURES = {
    "tests/testdata/todo-invalid-dtstart-tzid.ics",
    "tests/testdata/unknown_value_custom.ics",
    "tests/testdata/unknown_value_proton_mail.ics",
}

# Strict xfail burndown table for real RFC 5545 parameter-loss bugs in golden fixtures.
_KNOWN_FIXTURE_PARAM_LOSS: dict[str, str] = {
    "tests/testdata/description_altrep.ics": "TextEncoder drops ALTREP on DESCRIPTION",
    "tests/testdata/event_resources.ics": "TextEncoder drops LANGUAGE on RESOURCES",
    "tests/examples/testdata/google_calendar_invalid_offset.ics": "EXDATE drops VALUE=DATE when DTSTART is DATETIME",
}

_FIXTURE_PARAM_CASES = [
    pytest.param(
        path,
        id=str(path),
        marks=(
            pytest.mark.xfail(strict=True, reason=_KNOWN_FIXTURE_PARAM_LOSS[str(path)])
            if str(path) in _KNOWN_FIXTURE_PARAM_LOSS
            else ()
        ),
    )
    for path in _GOLDEN_FIXTURES
    if str(path) not in _MALFORMED_PARAM_FIXTURES
]

_COMPATIBLE_SCENARIOS = ical_compatible_scenarios()
_SCENARIO_PARAMS = [
    pytest.param(rule_id, idx, name, scen, id=f"{rule_id}[{idx}]-{name}")
    for rule_id, idx, name, scen in _COMPATIBLE_SCENARIOS
]


@pytest.mark.parametrize("ics_in", _MATRIX_PARAMS)
def test_wire_invariant_param_matrix_conservation(ics_in: str) -> None:
    """I-W-002: RFC 5545 / 7986 property parameters survive ICS round-trip."""
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    errors = run_wire_check(
        _INV_PARAMS_PRESERVED,
        WirePair(ics_before=ics_in, ics_after=ics_out),
    )
    assert not errors, errors


@pytest.mark.parametrize(
    "ics_in",
    [pytest.param(ics, id=case_id) for case_id, ics in _PARAM_MATRIX_CASES],
)
def test_wire_invariant_param_matrix_idempotent(ics_in: str) -> None:
    """I-W-003: Second ICS round-trip is idempotent across the entire parameter matrix."""
    cal1 = IcsCalendarStream.calendar_from_ics(ics_in)
    ics1 = IcsCalendarStream.calendar_to_ics(cal1)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)
    errors = run_wire_check(
        _INV_ROUNDTRIP_IDEMPOTENT,
        WirePair(ics_before=ics1, ics_after=ics2),
    )
    assert not errors, errors


@functools.cache
def _load_golden_fixture(
    fixture_path: pathlib.Path,
) -> tuple[str, Calendar, str]:
    """Parse and serialize a golden fixture once for reuse across wire invariant checks."""
    ics_in = fixture_path.read_text("utf-8")
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    return ics_in, cal, ics_out


@pytest.mark.parametrize("fixture_path", _FIXTURE_PARAM_CASES)
def test_wire_invariant_golden_fixtures_preserve_parameters(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-002: Golden ICS fixtures preserve all valid property parameters on round-trip."""
    ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(
        _INV_PARAMS_PRESERVED,
        WirePair(ics_before=ics_in, ics_after=ics_out),
    )
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_idempotent(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-003: Every golden ICS fixture converges on a second round-trip."""
    _ics_in, _cal1, ics1 = _load_golden_fixture(fixture_path)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)
    errors = run_wire_check(
        _INV_ROUNDTRIP_IDEMPOTENT,
        WirePair(ics_before=ics1, ics_after=ics2),
    )
    assert not errors, errors


@pytest.mark.parametrize(("rule_id", "idx", "name", "scenario"), _SCENARIO_PARAMS)
def test_wire_invariants_on_spec_scenarios(
    rule_id: str, idx: int, name: str, scenario: dict[str, Any]
) -> None:
    """I-W-002 through I-W-008 hold on serialized ICS round-trips for all spec scenarios."""
    backend, _comps, _tl = execute_scenario_on_ical(scenario)
    ics1 = IcsCalendarStream.calendar_to_ics(backend.calendar)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)
    pair = WirePair(ics_before=ics1, ics_after=ics2)
    param_errors = run_wire_check(_INV_PARAMS_PRESERVED, pair)
    assert not param_errors, f"{rule_id}[{idx}] ({name}) I-W-002: {param_errors}"
    idemp_errors = run_wire_check(_INV_ROUNDTRIP_IDEMPOTENT, pair)
    assert not idemp_errors, f"{rule_id}[{idx}] ({name}) I-W-003: {idemp_errors}"
    text_errors = run_wire_check(_INV_TEXT_ESCAPING, pair)
    assert not text_errors, f"{rule_id}[{idx}] ({name}) I-W-004: {text_errors}"
    nesting_errors = run_wire_check(_INV_CALENDAR_NESTING, WirePair(ics_after=ics1))
    assert not nesting_errors, f"{rule_id}[{idx}] ({name}) I-W-005: {nesting_errors}"
    dst_errors = run_wire_check(_INV_NO_DST_GAP, WirePair(ics_after=ics1))
    assert not dst_errors, f"{rule_id}[{idx}] ({name}) I-W-006: {dst_errors}"
    vtz_errors = run_wire_check(_INV_VTIMEZONE_VALID, WirePair(ics_after=ics1))
    assert not vtz_errors, f"{rule_id}[{idx}] ({name}) I-W-007: {vtz_errors}"
    valarm_errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics1))
    assert not valarm_errors, f"{rule_id}[{idx}] ({name}) I-W-008: {valarm_errors}"


_TEXT_ESCAPE_CASES: list[tuple[str, str]] = [
    (
        "scalar-text-all-escapes",
        _wrap_vevent(
            [
                r"SUMMARY:A\, B\; C\\D\nLine2",
                r"DESCRIPTION:Line1\NLine2\,x\;y\\z",
                r"LOCATION:Room 1\, Floor 2\; Bldg\\A",
                r"COMMENT:Note\, with\; escapes\\and\nnewline",
                r"CONTACT:Doe\, Jane\; ext\\42",
            ]
        ),
    ),
    (
        "list-text-escaped-commas-and-semicolons",
        _wrap_vevent(
            [
                "SUMMARY:Tagged",
                r"CATEGORIES:Work\, Inc.,Urgent\;High,Path\\Dir",
                r"RESOURCES:Room A\, West,Projector\;HD",
            ]
        ),
    ),
    (
        "backslash-edge-cases-and-list-delimiter",
        _wrap_vevent(
            [
                r"SUMMARY:Literal\\nNewlineAndTrail\\",
                r"CATEGORIES:foo\\,bar,baz\\;qux",
                r"RESOURCES:res\\,two",
            ]
        ),
    ),
    (
        "vtodo-and-valarm-text-escapes",
        _wrap_component(
            "VTODO",
            [
                r"SUMMARY:Task\, 1\; Path\\A\nLine2",
                r"DESCRIPTION:Detail\, with\; escapes\\",
                r"CATEGORIES:Home\, Office,Urgent\;Now",
            ],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:EMAIL\r\n"
                r"SUMMARY:Alarm\, Sum\; \\n" + "\r\n"
                r"DESCRIPTION:Alarm\, Desc\; \\n" + "\r\n"
                "TRIGGER:-PT15M\r\n"
                "ATTENDEE:mailto:a@example.com\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vjournal-text-escapes",
        _wrap_component(
            "VJOURNAL",
            [
                r"SUMMARY:Journal\, Entry\; \\n",
                r"DESCRIPTION:Line1\NLine2\,x\;y\\z",
                r"CATEGORIES:Notes\, Daily,Work\;Log",
            ],
        ),
    ),
]


@pytest.mark.parametrize(
    "ics_in",
    [pytest.param(ics, id=case_id) for case_id, ics in _TEXT_ESCAPE_CASES],
)
def test_wire_invariant_text_escaping_matrix(ics_in: str) -> None:
    """I-W-004: TEXT escaping and logical unescaped values survive ICS round-trip."""
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    errors = run_wire_check(
        _INV_TEXT_ESCAPING,
        WirePair(ics_before=ics_in, ics_after=ics_out),
    )
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_text_escaping(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-004: Golden ICS fixtures preserve valid RFC 5545 TEXT escaping on round-trip."""
    ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(
        _INV_TEXT_ESCAPING,
        WirePair(ics_before=ics_in, ics_after=ics_out),
    )
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_abnf_crlf(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-001: Serialized golden ICS fixtures with EncodeOptions(crlf=True) satisfy RFC 5545 §3.1."""
    _ics_in, cal, _ics_out = _load_golden_fixture(fixture_path)
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_WIRE_ABNF, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_calendar_nesting(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-005: Serialized golden ICS fixtures have valid VCALENDAR headers and nesting."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_CALENDAR_NESTING, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_no_dst_gap(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-006: Serialized golden ICS fixtures emit no spring-forward DST gap times."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_NO_DST_GAP, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_vtimezone_valid(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-007: Serialized VTIMEZONE blocks in golden fixtures satisfy RFC 5545 §3.6.5."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_VTIMEZONE_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


def test_wire_invariant_from_tzif_all_iana_zones_vtimezone_valid() -> None:
    """I-W-007: Every loadable IANA zone generated via Timezone.from_tzif satisfies RFC 5545 §3.6.5."""
    failures: list[tuple[str, list[str]]] = []
    tested = 0
    for tz_key in sorted(zoneinfo.available_timezones()):
        if tz_key == "localtime":
            continue
        cal = Calendar()
        cal.timezones.append(Timezone.from_tzif(tz_key))
        ics_out = IcsCalendarStream.calendar_to_ics(cal)
        errors = run_wire_check(_INV_VTIMEZONE_VALID, WirePair(ics_after=ics_out))
        tested += 1
        if errors:
            failures.append((tz_key, errors))
    assert tested > 100
    assert not failures, failures


_VALARM_MATRIX_CASES: list[tuple[str, str]] = [
    (
        "vevent-display-relative-start",
        _wrap_vevent(
            ["SUMMARY:Standup"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Starts in 15m\r\n"
                "TRIGGER:-PT15M\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vevent-display-related-end-repeat",
        _wrap_vevent(
            ["SUMMARY:Workshop"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Wrap up\r\n"
                "TRIGGER;RELATED=END:-PT5M\r\n"
                "REPEAT:2\r\n"
                "DURATION:PT5M\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vevent-duration-parent-related-end",
        _wrap_component(
            "VEVENT",
            [
                "DTSTART:20250501T090000Z",
                "DURATION:PT1H",
                "SUMMARY:Duration Event",
            ],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Ending\r\n"
                "TRIGGER;RELATED=END:PT0S\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vevent-audio-absolute-utc-attach",
        _wrap_vevent(
            ["SUMMARY:Chime"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:AUDIO\r\n"
                "TRIGGER;VALUE=DATE-TIME:20250501T085500Z\r\n"
                "ATTACH;FMTTYPE=audio/basic:https://example.com/chime.wav\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vevent-email-required-fields",
        _wrap_vevent(
            ["SUMMARY:Reminder"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:EMAIL\r\n"
                "SUMMARY:Meeting reminder\r\n"
                "DESCRIPTION:Starts soon\r\n"
                "TRIGGER:-PT30M\r\n"
                "ATTENDEE:mailto:alice@example.com\r\n"
                "ATTACH:https://example.com/agenda.pdf\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vtodo-display-related-start",
        _wrap_component(
            "VTODO",
            [
                "DTSTART:20250501T090000Z",
                "DUE:20250501T170000Z",
                "SUMMARY:File report",
            ],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Start task\r\n"
                "TRIGGER:-PT10M\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
    (
        "vtodo-display-due-related-end",
        _wrap_component(
            "VTODO",
            ["DUE:20250501T170000Z", "SUMMARY:Submit taxes"],
            extra=(
                "BEGIN:VALARM\r\n"
                "ACTION:DISPLAY\r\n"
                "DESCRIPTION:Due soon\r\n"
                "TRIGGER;RELATED=END:-PT1H\r\n"
                "END:VALARM\r\n"
            ),
        ),
    ),
]


@pytest.mark.parametrize(
    "ics_in",
    [pytest.param(ics, id=case_id) for case_id, ics in _VALARM_MATRIX_CASES],
)
def test_wire_invariant_valarm_matrix_valid(ics_in: str) -> None:
    """I-W-008: Round-tripped VALARM matrix satisfies RFC 5545 §3.6.6 / §3.8.6.3."""
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


# Strict xfail burndown table for real RFC 5545 VALARM violations re-emitted by ical.
_KNOWN_FIXTURE_VALARM_VIOLATIONS: dict[str, str] = {
    "tests/testdata/duration_negative.ics": (
        "ical re-emits negative mixed-unit VALARM DURATION (-P1W6DT15H)"
    ),
}

_FIXTURE_VALARM_CASES = [
    pytest.param(
        path,
        id=str(path),
        marks=(
            pytest.mark.xfail(
                strict=True, reason=_KNOWN_FIXTURE_VALARM_VIOLATIONS[str(path)]
            )
            if str(path) in _KNOWN_FIXTURE_VALARM_VIOLATIONS
            else ()
        ),
    )
    for path in _GOLDEN_FIXTURES
]


@pytest.mark.parametrize("fixture_path", _FIXTURE_VALARM_CASES)
def test_wire_invariant_golden_fixtures_valarm_valid(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-008: Serialized VALARM blocks in golden fixtures satisfy RFC 5545 §3.6.6."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_vfreebusy_valid(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-009: Serialized VFREEBUSY blocks in golden fixtures satisfy RFC 5545 §3.6.4."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_VFREEBUSY_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariant_golden_fixtures_vjournal_valid(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-010: Serialized VJOURNAL blocks in golden fixtures satisfy RFC 5545 §3.6.3."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_VJOURNAL_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


def _base_event(**kwargs: Any) -> Event:
    defaults: dict[str, Any] = {
        "summary": "Wire encode test",
        "dtstart": datetime.date(2025, 5, 1),
        "dtend": datetime.date(2025, 5, 2),
    }
    return Event(**(defaults | kwargs))


# Python-model wire-encoding edge cases checked against I-W-001 (RFC 5545 §3.1 ABNF).
_WIRE_ENCODE_EDGE_CASES: list[tuple[str, Callable[[], Event]]] = [
    (
        "text-control-chars-and-newlines",
        lambda: _base_event(
            summary="Title\r\nLine2\x00",
            description="A;B,C\\D\nE\x07",
        ),
    ),
    (
        "param-control-char",
        lambda: _base_event(
            organizer=CalAddress(uri="mailto:a@b.com", common_name="Alice\x00Smith")
        ),
    ),
    (
        "related-to-newline",
        lambda: _base_event(related_to=[RelatedTo(uid="uid-1\nuid-2")]),
    ),
    (
        "uri-url-newline",
        lambda: _base_event(url="https://example.com/\nfoo"),
    ),
    (
        "cal-address-uri-newline",
        lambda: _base_event(attendees=[CalAddress(uri="mailto:a@b.com\nX-BAD:1")]),
    ),
    (
        "conference-uri-newline",
        lambda: _base_event(conference=[Conference(uri="https://example.com\nfoo")]),
    ),
    (
        "attachment-uri-newline",
        lambda: _base_event(attach=[Attachment(uri="https://example.com\nfoo")]),
    ),
    (
        "image-uri-newline",
        lambda: _base_event(image=[Image(uri="https://example.com\nfoo")]),
    ),
    (
        "extra-property-newline",
        lambda: _base_event(
            extras=[ExtraProperty(name="X-NOTE", value="line1\nline2")]
        ),
    ),
    (
        "extra-property-invalid-name",
        lambda: _base_event(extras=[ExtraProperty(name="X_BAD", value="ok")]),
    ),
    (
        "extra-param-invalid-name",
        lambda: _base_event(
            extras=[
                ExtraProperty(
                    name="X-OK",
                    value="ok",
                    params=[ExtraPropertyParameter(name="X_BAD", values=["1"])],
                )
            ]
        ),
    ),
    (
        "classification-newline",
        lambda: _base_event(classification=Classification("X-CUSTOM\nBAD")),
    ),
]

# Strict xfail burndown table for known I-W-001 wire-encoding bugs.
_KNOWN_WIRE_ENCODE_VIOLATIONS: dict[str, str] = {
    "param-control-char": "_encode_parameter_value emits raw RFC 5545 CONTROL chars",
    "related-to-newline": "RelatedTo.__encode_property__ emits raw uid without TextEncoder",
    "uri-url-newline": "Uri accepts and emits raw newlines/control chars",
    "cal-address-uri-newline": "CalAddress.__encode_property__ emits raw uri with newlines",
    "conference-uri-newline": "Conference.__encode_property__ emits raw uri with newlines",
    "attachment-uri-newline": "Attachment.__encode_property__ emits raw uri with newlines",
    "image-uri-newline": "Image.__encode_property__ emits raw uri with newlines",
    "extra-property-newline": "ExtraPropertyEncoder emits raw value with newlines",
    "extra-property-invalid-name": "ExtraPropertyEncoder emits invalid ABNF property name",
    "extra-param-invalid-name": "ExtraPropertyEncoder emits invalid ABNF parameter name",
    "classification-newline": "Classification emits raw string with newlines",
}

_WIRE_ENCODE_EDGE_PARAMS = [
    pytest.param(
        event_factory,
        id=case_id,
        marks=(
            pytest.mark.xfail(
                strict=True, reason=_KNOWN_WIRE_ENCODE_VIOLATIONS[case_id]
            )
            if case_id in _KNOWN_WIRE_ENCODE_VIOLATIONS
            else ()
        ),
    )
    for case_id, event_factory in _WIRE_ENCODE_EDGE_CASES
]


@pytest.mark.parametrize("event_factory", _WIRE_ENCODE_EDGE_PARAMS)
def test_wire_invariant_model_encoding_edge_cases(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-001: Serializing Python models with EncodeOptions(crlf=True) yields valid ABNF."""
    cal = Calendar(events=[event_factory()])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_WIRE_ABNF, WirePair(ics_after=ics_out))
    assert not errors, errors


# Python-model VALARM encoding edge cases checked against I-W-008 (RFC 5545 §3.6.6 / §3.8.6.3).
_VALARM_MODEL_EDGE_CASES: list[tuple[str, Callable[[], Event]]] = [
    (
        "alarm-utc-trigger",
        lambda: _base_event(
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Hi",
                    trigger=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                )
            ]
        ),
    ),
    (
        "alarm-non-utc-trigger",
        lambda: _base_event(
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Hi",
                    trigger=datetime.datetime(
                        2025, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
                    ),
                )
            ]
        ),
    ),
    (
        "alarm-naive-trigger",
        lambda: _base_event(
            alarm=[
                Alarm(
                    action="DISPLAY",
                    description="Hi",
                    trigger=datetime.datetime(2025, 5, 1, 9, 0),
                )
            ]
        ),
    ),
]

_KNOWN_VALARM_MODEL_VIOLATIONS: dict[str, str] = {
    "alarm-non-utc-trigger": (
        "Alarm emits TZID on non-UTC absolute TRIGGER instead of UTC (RFC 5545 §3.8.6.3)"
    ),
    "alarm-naive-trigger": (
        "Alarm accepts and emits floating absolute TRIGGER instead of UTC (RFC 5545 §3.8.6.3)"
    ),
}

_VALARM_MODEL_EDGE_PARAMS = [
    pytest.param(
        event_factory,
        id=case_id,
        marks=(
            pytest.mark.xfail(
                strict=True, reason=_KNOWN_VALARM_MODEL_VIOLATIONS[case_id]
            )
            if case_id in _KNOWN_VALARM_MODEL_VIOLATIONS
            else ()
        ),
    )
    for case_id, event_factory in _VALARM_MODEL_EDGE_CASES
]


@pytest.mark.parametrize("event_factory", _VALARM_MODEL_EDGE_PARAMS)
def test_wire_invariant_valarm_model_encoding_edge_cases(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-008: Serializing Alarm models produces RFC 5545 §3.6.6 / §3.8.6.3 compliant VALARM."""
    cal = Calendar(events=[event_factory()])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors
