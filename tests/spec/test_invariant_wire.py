"""Wire-format & ICS round-trip invariant sweeps (`I-W-001`, `I-W-002`, `I-W-003`).

Applies the first-class ``WIRE`` invariants across:
1. A spec-derived RFC 5545 / RFC 7986 component x property x parameter matrix
   (with a strict ``xfail`` burndown table for known parameter-loss bugs).
2. All 46 golden ``.ics`` fixtures in ``tests/testdata/`` and
   ``tests/examples/testdata/`` (both ``I-W-002`` parameter conservation and
   ``I-W-003`` round-trip idempotence).
3. All ``ICAL_POLICY``-compatible spec scenarios (``I-W-002`` + ``I-W-003``).
"""

from __future__ import annotations

import pathlib
from typing import Any

import pytest

from ical.calendar_stream import IcsCalendarStream

from .ical_bridge import execute_scenario_on_ical, ical_compatible_scenarios
from .invariant_harness import ALL_INVARIANTS
from .invariant_registry import run_wire_check
from .invariant_wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_PARAMS_PRESERVED = _INV_BY_ID["I-W-002"]
_INV_ROUNDTRIP_IDEMPOTENT = _INV_BY_ID["I-W-003"]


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
    "vevent-recurrence-id-value-date": "RecurrenceId drops VALUE=DATE on serialization (RFC 5545 §3.8.4.4)",
    "valarm-trigger-value-datetime": "Alarm.trigger drops VALUE=DATE-TIME on serialization (RFC 5545 §3.8.6.3)",
    "valarm-trigger-related-end": "Alarm.trigger drops RELATED=END on round-trip (RFC 5545 §3.8.6.3)",
    "vevent-conference-params": "Conference drops VALUE=URI on serialization (RFC 7986 §5.11)",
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
    "tests/testdata/duration_negative.ics": "Alarm.trigger drops VALUE=DATE-TIME (RFC 5545 §3.8.6.3)",
    "tests/testdata/event_resources.ics": "TextEncoder drops LANGUAGE on RESOURCES",
    "tests/testdata/rrule-monthly.ics": "RecurrenceId drops VALUE=DATE (RFC 5545 §3.8.4.4)",
    "tests/examples/testdata/google_calendar_invalid_offset.ics": "EXDATE drops VALUE=DATE when DTSTART is DATETIME",
    "tests/examples/testdata/recurring_event.ics": "RecurrenceId drops VALUE=DATE (RFC 5545 §3.8.4.4)",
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


@pytest.mark.parametrize("fixture_path", _FIXTURE_PARAM_CASES)
def test_wire_invariant_golden_fixtures_preserve_parameters(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-002: Golden ICS fixtures preserve all valid property parameters on round-trip."""
    ics_in = fixture_path.read_text("utf-8")
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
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
    cal1 = IcsCalendarStream.calendar_from_ics(fixture_path.read_text("utf-8"))
    ics1 = IcsCalendarStream.calendar_to_ics(cal1)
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
    """I-W-002 + I-W-003 hold on serialized ICS round-trips for all spec scenarios."""
    backend, _comps, _tl = execute_scenario_on_ical(scenario)
    ics1 = IcsCalendarStream.calendar_to_ics(backend.calendar)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)
    pair = WirePair(ics_before=ics1, ics_after=ics2)
    param_errors = run_wire_check(_INV_PARAMS_PRESERVED, pair)
    assert not param_errors, f"{rule_id}[{idx}] ({name}) I-W-002: {param_errors}"
    idemp_errors = run_wire_check(_INV_ROUNDTRIP_IDEMPOTENT, pair)
    assert not idemp_errors, f"{rule_id}[{idx}] ({name}) I-W-003: {idemp_errors}"
