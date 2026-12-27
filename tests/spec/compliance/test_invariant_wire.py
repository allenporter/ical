"""Wire-format & ICS round-trip invariant sweeps (`I-W-001` through `I-W-012`).

Applies the first-class `WIRE` invariants across:
1. A spec-derived RFC 5545 / RFC 6868 / RFC 7986 component x property x parameter
   matrix and a TEXT-escaping matrix (`I-W-002`, `I-W-003`, `I-W-004`).
2. `Timezone.from_tzif` generated `VTIMEZONE` blocks (`I-W-007`).
3. A synthetic `VALARM` matrix covering `DISPLAY`, `EMAIL`, `AUDIO`,
   absolute UTC triggers, and relative `RELATED=START|END` triggers on both
   `VEVENT` and `VTODO` (`I-W-008`).
4. `VFREEBUSY` negative examples (`I-W-009`), RFC 6868 caret escaping (`I-W-011`),
   `VLOCATION` round-trips and rejection (`I-W-012`), and strict-mode `VERSION` /
   `VTIMEZONE` rejection (`I-W-005`, `I-K-006`).
"""

from __future__ import annotations

from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.exceptions import CalendarParseError
from ical.timezone import Timezone

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_WIRE_ABNF = _INV_BY_ID["I-W-001"]
_INV_PARAMS_PRESERVED = _INV_BY_ID["I-W-002"]
_INV_ROUNDTRIP_IDEMPOTENT = _INV_BY_ID["I-W-003"]
_INV_TEXT_ESCAPING = _INV_BY_ID["I-W-004"]
_INV_CALENDAR_NESTING = _INV_BY_ID["I-W-005"]
_INV_VTIMEZONE_VALID = _INV_BY_ID["I-W-007"]
_INV_VALARM_VALID = _INV_BY_ID["I-W-008"]
_INV_VFREEBUSY_VALID = _INV_BY_ID["I-W-009"]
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


_MATRIX_PARAMS = [pytest.param(ics, id=case_id) for case_id, ics in _PARAM_MATRIX_CASES]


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
