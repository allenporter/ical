"""Wire-format & ICS round-trip invariant sweeps (`I-W-001` through `I-W-012`).

Applies the first-class `WIRE` invariants across:
1. A spec-derived RFC 5545 / RFC 6868 / RFC 7986 component x property x parameter
   matrix (with a strict `xfail` burndown table for known parameter-loss bugs)
   and a TEXT-escaping matrix (`I-W-004`).
2. Golden `.ics` fixtures in `tests/testdata/` and
   `tests/examples/testdata/` (`I-W-001` through `I-W-010`), plus
   `tests/compat/testdata/` under `enable_compat_mode()` (`I-W-001`
   through `I-W-010`, with exact `TZID`-rewrite exemptions for the two
   Office 365 timezone fixtures), and `CheckedTimeline` plus strict
   round-trip occurrence/DST preservation across both `tests/compat/testdata/`
   and `tests/examples/testdata/`.
3. `Timezone.from_tzif` generated `VTIMEZONE` blocks (`I-W-007`).
4. A synthetic `VALARM` matrix covering `DISPLAY`, `EMAIL`, `AUDIO`,
   absolute UTC triggers, and relative `RELATED=START|END` triggers on both
   `VEVENT` and `VTODO` (`I-W-008`).
5. A Python-model `I-W-001` wire-encoding edge-case matrix (with a strict
   `xfail` burndown table for encoders that currently emit unescaped control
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
from ical.compat import CompatOptions, enable_compat_mode, with_compat_options
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.location import Location
from ical.timezone import Timezone
from ical.todo import Todo
from ical.types import (
    Attachment,
    CalAddress,
    Classification,
    Conference,
    ExtraProperty,
    ExtraPropertyParameter,
    Geo,
    Image,
    RelatedTo,
)

from ..checked_timeline import CheckedTimeline
from ..ical_bridge import format_ical_rid
from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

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
_INV_RFC6868_CARET = _INV_BY_ID["I-W-011"]
_INV_VLOCATION_VALID = _INV_BY_ID["I-W-012"]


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
        "vevent-related-to-reltype-extensible",
        _wrap_vevent(["SUMMARY:Meeting", "RELATED-TO;RELTYPE=SNOOZE:other-uid"]),
    ),
    (
        "vevent-related-to-reltype-xname-lower",
        _wrap_vevent(["SUMMARY:Meeting", "RELATED-TO;RELTYPE=x-custom:other-uid"]),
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


def _xfail_params(
    cases: list[tuple[str, Any]], known_xfails: dict[str, str]
) -> list[Any]:
    """Wrap `(case_id, value)` pairs as pytest params with strict xfails."""
    return [
        pytest.param(
            value,
            id=case_id,
            marks=(
                pytest.mark.xfail(strict=True, reason=known_xfails[case_id])
                if case_id in known_xfails
                else ()
            ),
        )
        for case_id, value in cases
    ]


_MATRIX_PARAMS = [pytest.param(ics, id=case_id) for case_id, ics in _PARAM_MATRIX_CASES]

# Golden ICS fixtures across tests/testdata/ and tests/examples/testdata/.
_EXAMPLE_FIXTURES = sorted(pathlib.Path("tests/examples/testdata").glob("*.ics"))
_COMPAT_FIXTURES = sorted(pathlib.Path("tests/compat/testdata").glob("*.ics"))
_GOLDEN_FIXTURES = sorted(
    [
        *pathlib.Path("tests/testdata").glob("*.ics"),
        *_EXAMPLE_FIXTURES,
    ]
)

# Exact I-W-002 diffs expected where enable_compat_mode() intentionally rewrites
# or drops non-IANA TZIDs so any non-TZID parameter loss still fails loudly.
_COMPAT_REWRITTEN_TZID_ERRORS = {
    "tests/compat/testdata/office_365_extended_timezone.ics": frozenset(
        {
            "VCALENDAR[0]/VEVENT[0]/dtstart: missing [('TZID', ('W. Europe Standard Time',))] (actual=[('TZID', ('Europe/Berlin',))])",
            "VCALENDAR[0]/VEVENT[0]/dtend: missing [('TZID', ('W. Europe Standard Time',))] (actual=[('TZID', ('Europe/Berlin',))])",
        }
    ),
    "tests/compat/testdata/office_365_invalid_timezone.ics": frozenset(
        {
            "VCALENDAR[0]/VEVENT[0]/dtstart: missing [('TZID', ('Customized Time Zone',))] (actual=[])",
            "VCALENDAR[0]/VEVENT[0]/dtend: missing [('TZID', ('Customized Time Zone',))] (actual=[])",
        }
    ),
}

_CORPUS_EVENT_CASES = [
    pytest.param(
        path,
        use_compat,
        id=f"{'compat' if use_compat else 'examples'}/{path.stem}",
    )
    for path, use_compat in [
        *[(p, True) for p in _COMPAT_FIXTURES],
        *[(p, False) for p in _EXAMPLE_FIXTURES],
    ]
    if "BEGIN:VEVENT" in path.read_text("utf-8").upper()
]

# Fixtures that intentionally contain malformed VALUE/TZID parameters that
# parsing normalizes or discards by design; excluded from I-W-002 parameter conservation.
_MALFORMED_PARAM_FIXTURES = {
    "tests/testdata/todo-invalid-dtstart-tzid.ics",
    "tests/testdata/unknown_value_custom.ics",
    "tests/testdata/unknown_value_proton_mail.ics",
    # Malformed EXDATE;VALUE=DATE on a DATE-TIME DTSTART series (RFC 5545 §3.8.5.1 /
    # I-C-011); ical intentionally coerces EXDATE to DATE-TIME matching DTSTART's TZID.
    "tests/examples/testdata/google_calendar_invalid_offset.ics",
}

_FIXTURE_PARAM_CASES = [
    pytest.param(path, id=str(path))
    for path in _GOLDEN_FIXTURES
    if str(path) not in _MALFORMED_PARAM_FIXTURES
]


@pytest.mark.spec_invariant("I-W-002")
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


@pytest.mark.spec_invariant("I-W-003")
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


@pytest.mark.spec_invariant("I-W-002")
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


def _common_wire_checks(
    ics_in: str, ics1: str, ics_crlf: str, ics2: str
) -> list[tuple[Any, WirePair]]:
    """Build the shared wire-invariant check list for golden and compat fixtures."""
    return [
        (_INV_WIRE_ABNF, WirePair(ics_after=ics_crlf)),
        (_INV_ROUNDTRIP_IDEMPOTENT, WirePair(ics_before=ics1, ics_after=ics2)),
        (_INV_TEXT_ESCAPING, WirePair(ics_before=ics_in, ics_after=ics1)),
        (_INV_CALENDAR_NESTING, WirePair(ics_after=ics1)),
        (_INV_NO_DST_GAP, WirePair(ics_after=ics1)),
        (_INV_VTIMEZONE_VALID, WirePair(ics_after=ics1)),
        (_INV_VFREEBUSY_VALID, WirePair(ics_after=ics1)),
        (_INV_VJOURNAL_VALID, WirePair(ics_after=ics1)),
        (_INV_RFC6868_CARET, WirePair(ics_after=ics1)),
        (_INV_VLOCATION_VALID, WirePair(ics_after=ics1)),
    ]


@pytest.mark.spec_invariant(
    "I-W-001",
    "I-W-003",
    "I-W-004",
    "I-W-005",
    "I-W-006",
    "I-W-007",
    "I-W-009",
    "I-W-010",
    "I-W-011",
    "I-W-012",
)
@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariants_golden_fixtures(fixture_path: pathlib.Path) -> None:
    """I-W-001, I-W-003..007, I-W-009..012 hold on every golden ICS fixture."""
    ics_in, cal, ics1 = _load_golden_fixture(fixture_path)
    ics_crlf = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)

    for inv, pair in _common_wire_checks(ics_in, ics1, ics_crlf, ics2):
        errors = run_wire_check(inv, pair)
        assert not errors, f"{fixture_path} {inv.id}: {errors}"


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


@pytest.mark.spec_invariant("I-W-004")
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


@pytest.mark.spec_invariant("I-W-007")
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


@pytest.mark.spec_invariant("I-W-008")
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
        "ical deliberately preserves negative VALARM DURATION (-P13DT15H) for #477 compat"
    ),
}

_FIXTURE_VALARM_CASES = _xfail_params(
    [
        (str(path), path)
        for path in _GOLDEN_FIXTURES
        if "BEGIN:VALARM" in path.read_text("utf-8").upper()
    ],
    _KNOWN_FIXTURE_VALARM_VIOLATIONS,
)


@pytest.mark.spec_invariant("I-W-008")
@pytest.mark.parametrize("fixture_path", _FIXTURE_VALARM_CASES)
def test_wire_invariant_golden_fixtures_valarm_valid(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-008: Serialized VALARM blocks in golden fixtures satisfy RFC 5545 §3.6.6."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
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
        "extra-property-newline",
        lambda: _base_event(
            extras=[ExtraProperty(name="X-NOTE", value="line1\nline2")]
        ),
    ),
]

# Malformed Python-model inputs that must be rejected rather than emitting invalid ABNF.
_WIRE_ENCODE_REJECT_CASES: list[tuple[str, Callable[[], Event]]] = [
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


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(
    "event_factory",
    [pytest.param(fn, id=case_id) for case_id, fn in _WIRE_ENCODE_EDGE_CASES],
)
def test_wire_invariant_model_encoding_edge_cases(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-001: Serializing Python models with EncodeOptions(crlf=True) yields valid ABNF."""
    cal = Calendar(events=[event_factory()])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_WIRE_ABNF, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-001")
@pytest.mark.parametrize(
    "event_factory",
    [pytest.param(fn, id=case_id) for case_id, fn in _WIRE_ENCODE_REJECT_CASES],
)
def test_wire_invariant_model_encoding_rejects_invalid_inputs(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-001: Malformed URIs, names, and tokens are rejected instead of emitting invalid ABNF."""
    with pytest.raises((CalendarParseError, ValueError)):
        cal = Calendar(events=[event_factory()])
        IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))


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


@pytest.mark.spec_invariant("I-W-008")
@pytest.mark.parametrize(
    "event_factory",
    [pytest.param(fn, id=case_id) for case_id, fn in _VALARM_MODEL_EDGE_CASES],
)
def test_wire_invariant_valarm_model_encoding_edge_cases(
    event_factory: Callable[[], Event],
) -> None:
    """I-W-008: Serializing Alarm models produces RFC 5545 §3.6.6 / §3.8.6.3 compliant VALARM."""
    cal = Calendar(events=[event_factory()])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-009")
@pytest.mark.parametrize(
    "example",
    [pytest.param(ex, id=ex.name) for ex in _INV_VFREEBUSY_VALID.negative_examples],
)
def test_wire_invariant_vfreebusy_rejects_negative_examples(example: Any) -> None:
    """I-W-009: Production ICS parser rejects every VFREEBUSY negative example."""
    assert example.ics_after is not None
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(example.ics_after)


_RFC6868_MATRIX_CASES: list[tuple[str, str]] = [
    (
        "vevent-unquoted-dquote-escape",
        _wrap_vevent(
            [
                "SUMMARY:Game",
                "ATTENDEE;CN=George Herman ^'Babe^' Ruth:mailto:babe@example.com",
            ]
        ),
    ),
    (
        "vevent-quoted-all-escapes",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                'ATTENDEE;CN="O^\'Brien^nLine2, ^^caret":mailto:ob@example.com',
            ]
        ),
    ),
    (
        "vevent-unknown-caret-sequences-passthrough",
        _wrap_vevent(
            [
                "SUMMARY:Note",
                "ATTENDEE;CN=foo^xbar^Nbaz:mailto:a@example.com",
                "X-TAG;X-TRAIL=end^:val",
            ]
        ),
    ),
    (
        "vtodo-multi-value-param-caret-escapes",
        _wrap_component(
            "VTODO",
            [
                "SUMMARY:Task",
                "X-META;X-LIST=one^" + '\'two,"three^nfour,five^^six":body',
            ],
        ),
    ),
    (
        "vjournal-caret-in-xparam",
        _wrap_component(
            "VJOURNAL",
            [
                "SUMMARY:Journal",
                "DESCRIPTION;X-NOTE=\"Line1^nLine2; ^'quoted^' ^^\":Body",
            ],
        ),
    ),
    (
        "vlocation-param-caret-escapes",
        _wrap_vevent(
            ["SUMMARY:Venue"],
            extra=(
                "BEGIN:VLOCATION\r\n"
                "UID:loc-caret-1\r\n"
                "NAME;X-LABEL=\"Hall ^'A^'^nFloor ^^2\":Main Hall\r\n"
                "END:VLOCATION\r\n"
            ),
        ),
    ),
]


@pytest.mark.spec_invariant("I-W-011")
@pytest.mark.parametrize(
    "ics_in",
    [pytest.param(ics, id=case_id) for case_id, ics in _RFC6868_MATRIX_CASES],
)
def test_wire_invariant_rfc6868_caret_roundtrip(ics_in: str) -> None:
    """I-W-011: RFC 6868 ^n/^'/^^ escapes and unknown ^X pass-through survive round-trip."""
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(
        _INV_RFC6868_CARET, WirePair(ics_before=ics_in, ics_after=ics_out)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-011")
def test_wire_invariant_rfc6868_model_encoding() -> None:
    """I-W-011: Python model parameter values with quotes, newlines, and carets encode cleanly."""
    event = _base_event(
        attendees=[
            CalAddress(
                uri="mailto:babe@example.com",
                common_name='George "Babe"\nRuth ^x ^',
            )
        ],
        extras=[
            ExtraProperty(
                name="X-NOTE",
                value="ok",
                params=[
                    ExtraPropertyParameter(
                        name="X-ADDR",
                        values=['Line1\r\nLine2, "Quoted"; ^^raw^z'],
                    )
                ],
            )
        ],
    )
    cal = Calendar(events=[event])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    assert not run_wire_check(_INV_RFC6868_CARET, WirePair(ics_after=ics_out))

    cal2 = IcsCalendarStream.calendar_from_ics(ics_out)
    assert cal2.events[0].attendees[0].common_name == 'George "Babe"\nRuth ^x ^'
    assert cal2.events[0].extras[0].params == [
        ExtraPropertyParameter(
            name="X-ADDR",
            values=['Line1\nLine2, "Quoted"; ^^raw^z'],
        )
    ]


@pytest.mark.spec_invariant("I-W-011")
@pytest.mark.parametrize(
    "bad_ics",
    [
        pytest.param(
            _wrap_vevent(['ATTENDEE;CN="George "Babe" Ruth":mailto:babe@example.com']),
            id="unescaped-dquote",
        ),
        pytest.param(
            _wrap_vevent(['ATTENDEE;CN="Line1\r\nLine2":mailto:a@example.com']),
            id="unescaped-crlf-newline",
        ),
        pytest.param(
            _wrap_vevent(['ATTENDEE;CN="Line1\nLine2":mailto:a@example.com']),
            id="unescaped-lf-newline",
        ),
    ],
)
def test_wire_invariant_rfc6868_rejects_unescaped_wire_inputs(bad_ics: str) -> None:
    """I-W-011: Production ICS parser rejects unescaped quotes and raw newlines in params."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant(
    "I-W-001", "I-W-002", "I-W-003", "I-W-004", "I-W-005", "I-W-011", "I-W-012"
)
@pytest.mark.parametrize("parent", ["VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"])
def test_wire_invariants_vlocation_roundtrip(parent: str) -> None:
    """I-W-001..005, I-W-011, and I-W-012 hold for VLOCATION inside every supported parent."""
    ics_in = _wrap_component(
        parent,
        ["DTSTART:20250501T090000Z"],
        extra=(
            "BEGIN:VLOCATION\r\n"
            "UID:loc-1\r\n"
            "NAME;LANGUAGE=en:Main\\, Hall\r\n"
            "DESCRIPTION:Level\\; 2\r\n"
            "GEO:40.7651;-73.9799\r\n"
            "LOCATION-TYPE;LANGUAGE=en:hotel,restaurant\r\n"
            "STRUCTURED-DATA;VALUE=URI:http://dir.example.com/venues/hall.vcf\r\n"
            "STRUCTURED-DATA;VALUE=URI:https://maps.example.com/hall\r\n"
            "X-FLOOR:2\r\n"
            "END:VLOCATION\r\n"
            "BEGIN:VLOCATION\r\n"
            "UID:loc-2\r\n"
            "END:VLOCATION\r\n"
        ),
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    pair = WirePair(ics_before=ics_in, ics_after=ics_out)
    for inv in (
        _INV_WIRE_ABNF,
        _INV_PARAMS_PRESERVED,
        _INV_ROUNDTRIP_IDEMPOTENT,
        _INV_TEXT_ESCAPING,
        _INV_CALENDAR_NESTING,
        _INV_RFC6868_CARET,
        _INV_VLOCATION_VALID,
    ):
        errors = run_wire_check(inv, pair)
        assert not errors, f"{parent} {inv.id}: {errors}"


@pytest.mark.spec_invariant("I-W-012")
def test_wire_invariant_vlocation_model_encoding() -> None:
    """I-W-012: Serializing Location models on all four parent components satisfies RFC 9073 §7.2."""
    venue = Location(
        uid="loc-venue",
        name="Main, Hall",
        description="Level; 2",
        geo=Geo(lat=40.7651, lng=-73.9799),
        location_type=["hotel", "restaurant"],
        extras=[
            ExtraProperty(
                name="STRUCTURED-DATA",
                value="http://dir.example.com/venues/hall.vcf",
                params=[ExtraPropertyParameter(name="VALUE", values=["URI"])],
            ),
            ExtraProperty(name="X-ACCESS", value="wheelchair"),
        ],
    )
    minimal = Location(uid="loc-min")
    cal = Calendar(
        events=[_base_event(locations=[venue, minimal])],
        todos=[Todo(summary="Inspect venue", locations=[venue])],
        journal=[Journal(summary="Site notes", locations=[minimal])],
        freebusy=[FreeBusy(locations=[minimal])],
    )
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    errors = run_wire_check(_INV_VLOCATION_VALID, WirePair(ics_after=ics_out))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-012")
@pytest.mark.parametrize(
    "bad_ics",
    [
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Missing UID"],
                extra="BEGIN:VLOCATION\r\nNAME:No UID\r\nEND:VLOCATION\r\n",
            ),
            id="missing-uid",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Dup UID"],
                extra="BEGIN:VLOCATION\r\nUID:a\r\nUID:b\r\nEND:VLOCATION\r\n",
            ),
            id="duplicate-uid",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Dup NAME"],
                extra="BEGIN:VLOCATION\r\nUID:a\r\nNAME:One\r\nNAME:Two\r\nEND:VLOCATION\r\n",
            ),
            id="duplicate-name",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Dup DESCRIPTION"],
                extra=(
                    "BEGIN:VLOCATION\r\n"
                    "UID:a\r\n"
                    "DESCRIPTION:First\r\n"
                    "DESCRIPTION:Second\r\n"
                    "END:VLOCATION\r\n"
                ),
            ),
            id="duplicate-description",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Dup GEO"],
                extra=(
                    "BEGIN:VLOCATION\r\n"
                    "UID:a\r\n"
                    "GEO:40.7651;-73.9799\r\n"
                    "GEO:37.7749;-122.4194\r\n"
                    "END:VLOCATION\r\n"
                ),
            ),
            id="duplicate-geo",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Dup LOCATION-TYPE"],
                extra=(
                    "BEGIN:VLOCATION\r\n"
                    "UID:a\r\n"
                    "LOCATION-TYPE:hotel\r\n"
                    "LOCATION-TYPE:parking\r\n"
                    "END:VLOCATION\r\n"
                ),
            ),
            id="duplicate-location-type",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Bad GEO"],
                extra="BEGIN:VLOCATION\r\nUID:a\r\nGEO:not-a-geo\r\nEND:VLOCATION\r\n",
            ),
            id="invalid-geo",
        ),
    ],
)
def test_wire_invariant_vlocation_rejects_invalid_inputs(bad_ics: str) -> None:
    """I-W-012: Production ICS parser rejects malformed VLOCATION components."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


def _parse_corpus_fixture(
    fixture_path: pathlib.Path, *, use_compat: bool
) -> tuple[str, Calendar]:
    """Read and parse a corpus fixture strictly or under `enable_compat_mode()`."""
    ics_in = fixture_path.read_text("utf-8")
    if use_compat:
        with enable_compat_mode(ics_in) as compat_ics:
            return ics_in, IcsCalendarStream.calendar_from_ics(compat_ics)
    return ics_in, IcsCalendarStream.calendar_from_ics(ics_in)


def _fixture_horizon_end(
    cal: Calendar, tz: datetime.tzinfo, first_start: datetime.datetime
) -> datetime.datetime:
    """Span all finite event ends, overrides, and UNTIL values (capped at 4 years)."""
    bounds = [first_start, *(ev.timespan_of(tz).end_utc for ev in cal.events)]
    for ev in cal.events:
        if ev.rrule is not None and ev.rrule.until is not None:
            until = ev.rrule.until
            if isinstance(until, datetime.datetime):
                bounds.append(
                    (until if until.tzinfo else until.replace(tzinfo=tz)).astimezone(
                        datetime.UTC
                    )
                )
            else:
                bounds.append(
                    datetime.datetime(
                        until.year, until.month, until.day, tzinfo=datetime.UTC
                    )
                )
    horizon = max(
        first_start + datetime.timedelta(days=365),
        max(bounds) + datetime.timedelta(days=7),
    )
    return min(horizon, first_start + datetime.timedelta(days=365 * 4))


def _occurrence_signature(ev: Event, tz: datetime.tzinfo) -> tuple[Any, ...]:
    """Build a round-trip comparison tuple preserving UTC instants, TZID, and RECURRENCE-ID metadata."""
    span = ev.timespan_of(tz)
    return (
        ev.uid,
        format_ical_rid(ev.recurrence_id, stored=True),
        ev.recurrence_id.range if ev.recurrence_id is not None else None,
        span.start_utc,
        span.end_utc,
        str(ev.start.tzinfo) if isinstance(ev.start, datetime.datetime) else None,
        ev.summary,
    )


@pytest.mark.spec_invariant(
    "I-W-001",
    "I-W-002",
    "I-W-003",
    "I-W-004",
    "I-W-005",
    "I-W-006",
    "I-W-007",
    "I-W-008",
    "I-W-009",
    "I-W-010",
    "I-W-011",
    "I-W-012",
)
@pytest.mark.parametrize(
    "fixture_path",
    _COMPAT_FIXTURES,
    ids=[str(p) for p in _COMPAT_FIXTURES],
)
def test_wire_invariants_compat_fixtures(fixture_path: pathlib.Path) -> None:
    """I-W-001 through I-W-012 hold after compat parse and strict ICS re-parse.

    Allows only the exact expected `TZID` rewrites/drops on the two Office 365
    timezone fixtures for `I-W-002`.
    """
    ics_in, cal = _parse_corpus_fixture(fixture_path, use_compat=True)
    ics1 = IcsCalendarStream.calendar_to_ics(cal)
    ics_crlf = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    # Serialized output from compat mode must parse cleanly in strict mode.
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)

    checks = [
        *_common_wire_checks(ics_in, ics1, ics_crlf, ics2),
        (_INV_VALARM_VALID, WirePair(ics_after=ics1)),
    ]
    for inv, pair in checks:
        errors = run_wire_check(inv, pair)
        assert not errors, f"{fixture_path} {inv.id}: {errors}"

    expected_tzid_diffs = _COMPAT_REWRITTEN_TZID_ERRORS.get(
        str(fixture_path), frozenset()
    )
    param_errors = [
        err
        for err in run_wire_check(
            _INV_PARAMS_PRESERVED, WirePair(ics_before=ics_in, ics_after=ics1)
        )
        if err not in expected_tzid_diffs
    ]
    assert not param_errors, f"{fixture_path} I-W-002: {param_errors}"


@pytest.mark.parametrize(("fixture_path", "use_compat"), _CORPUS_EVENT_CASES)
def test_corpus_event_timeline_invariants_and_roundtrip(
    fixture_path: pathlib.Path,
    use_compat: bool,
) -> None:
    """Compat and example event fixtures satisfy CheckedTimeline laws and preserve occurrences/DST."""
    _ics_in, cal1 = _parse_corpus_fixture(fixture_path, use_compat=use_compat)
    ics1 = IcsCalendarStream.calendar_to_ics(cal1)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)

    for tz_name, tz in (
        ("UTC", datetime.UTC),
        ("America/New_York", zoneinfo.ZoneInfo("America/New_York")),
    ):
        first = next(iter(cal1.timeline_tz(tz)), None)
        assert first is not None, f"{fixture_path} [{tz_name}] yielded no events"
        first_start = first.timespan_of(tz).start_utc
        # Pad window start by 1 day so a shifted first occurrence stays in view.
        window_start = first_start - datetime.timedelta(days=1)
        horizon_end = _fixture_horizon_end(cal1, tz, first_start)
        checked = CheckedTimeline(
            cal1.timeline_tz(tz),
            tz,
            horizon_end=horizon_end,
            max_items=500,
            strict=True,
        )
        violations = checked.sweep_boundary_queries(max_points=4)
        assert not violations, f"{fixture_path} [{tz_name}]: {violations}"

        # Directly probe every override start/window so late overrides are not clipped by max_points.
        override_spans = [
            ev.timespan_of(tz)
            for ev in cal1.events
            if ev.recurrence_id is not None
            and ev.timespan_of(tz).end_utc + datetime.timedelta(hours=1) <= horizon_end
        ]
        for ov_span in override_spans:
            checked.at_instant(ov_span.start_utc)
            checked.overlapping(
                ov_span.start_utc - datetime.timedelta(hours=1),
                ov_span.end_utc + datetime.timedelta(hours=1),
            )

        occs_before = [
            _occurrence_signature(ev, tz)
            for ev in cal1.timeline_tz(tz).overlapping(window_start, horizon_end)
        ]
        occs_after = [
            _occurrence_signature(ev, tz)
            for ev in cal2.timeline_tz(tz).overlapping(window_start, horizon_end)
        ]
        assert occs_after == occs_before, f"{fixture_path} [{tz_name}] round-trip"


@pytest.mark.spec_invariant("I-W-001", "I-W-002", "I-W-003", "I-W-004", "I-W-005")
def test_wire_invariants_strict_top_level_x_comp_roundtrip() -> None:
    """I-W-001..005: CompatOptions.strict() accepts top-level RFC 5545 §3.6 x-comp and round-trips."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "PRODID:-//Spec//EN\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:ev-xcomp\r\n"
        "DTSTAMP:20250501T090000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "END:VEVENT\r\n"
        "BEGIN:X-CUSTOM\r\n"
        "X-FLAG:enabled\r\n"
        "END:X-CUSTOM\r\n"
        "END:VCALENDAR\r\n"
    )
    with with_compat_options(CompatOptions.strict()):
        cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    pair = WirePair(ics_before=ics_in, ics_after=ics_out)
    for inv in (
        _INV_WIRE_ABNF,
        _INV_PARAMS_PRESERVED,
        _INV_ROUNDTRIP_IDEMPOTENT,
        _INV_TEXT_ESCAPING,
        _INV_CALENDAR_NESTING,
    ):
        errors = run_wire_check(inv, pair)
        assert not errors, f"{inv.id}: {errors}"


@pytest.mark.spec_invariant("I-W-005")
@pytest.mark.parametrize(
    "bad_ics",
    [
        pytest.param(
            "BEGIN:VCALENDAR\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:VEVENT\r\nUID:s1\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
            id="missing-version",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nPRODID:-//Spec//EN\r\nVERSION:2.0\r\nVERSION:2.0\r\n"
            "END:VCALENDAR\r\n",
            id="duplicate-version",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nPRODID:-//Spec//EN\r\nVERSION:1.0\r\nEND:VCALENDAR\r\n",
            id="non-2-0-version",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:X-CUSTOM\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nEND:VALARM\r\n"
            "END:X-CUSTOM\r\nEND:VCALENDAR\r\n",
            id="valarm-nested-inside-x-component",
        ),
    ],
)
def test_wire_invariant_i_w_005_strict_rejects_invalid_inputs(bad_ics: str) -> None:
    """I-W-005: CompatOptions.strict() rejects VERSION violations and core components in x-comp."""
    assert run_wire_check(_INV_CALENDAR_NESTING, WirePair(ics_after=bad_ics))
    with (
        pytest.raises(CalendarParseError),
        with_compat_options(CompatOptions.strict()),
    ):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant("I-K-006")
@pytest.mark.parametrize(
    "bad_ics",
    [
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:VEVENT\r\nUID:k6-1\r\n"
            "DTSTART;TZID=America/New_York:20250501T090000\r\n"
            "DTEND;TZID=America/New_York:20250501T100000\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n",
            id="missing-vtimezone",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\n"
            "BEGIN:STANDARD\r\nDTSTART:19701025T030000\r\n"
            "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\n"
            "END:VTIMEZONE\r\n"
            "BEGIN:VEVENT\r\nUID:k6-2\r\n"
            "DTSTART;TZID=America/New_York:20250501T090000\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n",
            id="wrong-vtimezone",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:VEVENT\r\nUID:k6-3\r\n"
            "DTSTART;TZID=Mars/Olympus_Mons:20250501T090000\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n",
            id="unknown-tzid-without-vtimezone",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:VTIMEZONE\r\nTZID:America/New_York\r\n"
            "BEGIN:STANDARD\r\nDTSTART:19701101T020000\r\n"
            "TZOFFSETFROM:-0400\r\nTZOFFSETTO:-0500\r\nEND:STANDARD\r\n"
            "END:VTIMEZONE\r\n"
            "BEGIN:VTIMEZONE\r\nTZID:America/New_York\r\n"
            "BEGIN:STANDARD\r\nDTSTART:19701101T020000\r\n"
            "TZOFFSETFROM:-0400\r\nTZOFFSETTO:-0500\r\nEND:STANDARD\r\n"
            "END:VTIMEZONE\r\nEND:VCALENDAR\r\n",
            id="duplicate-vtimezone",
        ),
        pytest.param(
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
            "BEGIN:VTIMEZONE\r\nTZID:\r\n"
            "BEGIN:STANDARD\r\nDTSTART:19701101T020000\r\n"
            "TZOFFSETFROM:-0400\r\nTZOFFSETTO:-0500\r\nEND:STANDARD\r\n"
            "END:VTIMEZONE\r\nEND:VCALENDAR\r\n",
            id="empty-vtimezone-tzid",
        ),
    ],
)
def test_calendar_invariant_i_k_006_strict_rejects_invalid_wire_inputs(
    bad_ics: str,
) -> None:
    """I-K-006: CompatOptions.strict() rejects VTIMEZONE/TZID violations on wire parse."""
    with (
        pytest.raises(CalendarParseError),
        with_compat_options(CompatOptions.strict()),
    ):
        IcsCalendarStream.calendar_from_ics(bad_ics)
