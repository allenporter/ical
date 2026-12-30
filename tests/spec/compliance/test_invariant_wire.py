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

from collections.abc import Callable
from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.exceptions import CalendarParseError
from ical.timezone import Timezone
from ical.todo import Todo

from .builders import (
    wrap_component as _wrap_component,
    wrap_vevent as _wrap_vevent,
    wrap_vevent_date as _wrap_vevent_date,
)
from .conftest import CRLF_OPTIONS, IcsRoundtripFn, WireCheckFn
from ..checks.harness import get_invariant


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
    (
        "vevent-attach-uri-fmttype",
        _wrap_vevent(
            [
                "SUMMARY:Doc",
                "ATTACH;FMTTYPE=application/pdf:https://example.com/report.pdf",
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
        "vevent-attendee-delegated-member",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                'ATTENDEE;DELEGATED-FROM="mailto:a@example.com","mailto:b@example.com";'
                'DELEGATED-TO="mailto:c@example.com";'
                'MEMBER="mailto:team@example.com";'
                'SENT-BY="mailto:sec@example.com":mailto:jane@example.com',
            ]
        ),
    ),
    (
        "vevent-attendee-unknown-tokens",
        _wrap_vevent(
            [
                "SUMMARY:Meeting",
                "ATTENDEE;CUTYPE=X-BOT;PARTSTAT=X-MAYBE;ROLE=X-LURKER:mailto:bot@example.com",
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
        "vfreebusy-fbtype-extensible",
        _wrap_component(
            "VFREEBUSY",
            ["FREEBUSY;FBTYPE=X-CUSTOM:20250501T090000Z/20250501T100000Z"],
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
def test_wire_invariant_param_matrix_conservation(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """I-W-002: RFC 5545 / 7986 property parameters survive ICS round-trip."""
    _cal, ics_out = ics_roundtrip(ics_in)
    errors = wire_check("I-W-002", ics_before=ics_in, ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-002", "I-W-049")
@pytest.mark.parametrize(
    "ics_in",
    [
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Meeting", "ATTENDEE;X-FOO=bar:mailto:u@example.com"]
            ),
            id="attendee-xparam",
        ),
        pytest.param(
            _wrap_component(
                "VEVENT",
                ["DTSTART;X-FOO=bar:20250501T090000Z", "SUMMARY:Meeting"],
            ),
            id="dtstart-xparam",
        ),
        pytest.param(
            _wrap_vevent(
                [
                    "SUMMARY:Doc",
                    "ATTACH;FMTTYPE=text/plain;X-FOO=bar:https://example.com/a.txt",
                ]
            ),
            id="attach-xparam",
        ),
        pytest.param(
            _wrap_vevent(
                ["SUMMARY:Meeting", "RELATED-TO;RELTYPE=PARENT;X-FOO=bar:other-uid"]
            ),
            id="related-to-xparam",
        ),
        pytest.param(
            _wrap_vevent(["SUMMARY:Meeting", "STATUS;X-FOO=bar:CONFIRMED"]),
            id="status-xparam",
        ),
        pytest.param(
            _wrap_component(
                "VFREEBUSY",
                [
                    "FREEBUSY;FBTYPE=BUSY;X-FOO=bar:20250501T090000Z/20250501T100000Z",
                ],
            ),
            id="freebusy-xparam",
        ),
        pytest.param(
            _wrap_vevent(
                [
                    'SUMMARY;LANGUAGE=en-US;X-QUOTED="a:b;c,d";X-LIST=one,two:Meeting',
                    "GEO;X-ACCURACY=1M:37.386013;-122.082932",
                ]
            ),
            id="quoted-list-and-xparam",
        ),
        pytest.param(
            _wrap_component(
                "VTODO",
                [
                    'LOCATION;ALTREP="https://example.com/room";LANGUAGE=fr-FR;X-FLOOR=3:Salle 1',
                ],
                extra=(
                    "BEGIN:VALARM\r\n"
                    "ACTION:DISPLAY\r\n"
                    "DESCRIPTION:Wrap up\r\n"
                    "TRIGGER;RELATED=END;X-SNOOZE=5M:PT15M\r\n"
                    "END:VALARM\r\n"
                ),
            ),
            id="vtodo-valarm-general-and-xparam",
        ),
        pytest.param(
            _wrap_component(
                "VJOURNAL",
                ['SUMMARY;LANGUAGE=en;X-TOPIC="notes:q2":Quarterly Log'],
            ),
            id="vjournal-xparam",
        ),
    ],
)
def test_wire_invariant_typed_property_xparam_conservation(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """I-W-002 / I-W-049: General, quoted, and X-* parameters survive ICS round-trip."""
    _cal, ics_out = ics_roundtrip(ics_in)
    for inv_id in ("I-W-002", "I-W-049"):
        errors = wire_check(inv_id, ics_before=ics_in, ics_after=ics_out)
        assert not errors, f"{inv_id}: {errors}"


@pytest.mark.spec_invariant("I-W-049")
def test_rfc5545_property_parameters_case_insensitive_unquoted_values(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.2: Unquoted parameter names and values are parsed case-insensitively."""
    ics_in = _wrap_vevent(
        [
            "SUMMARY;language=en-us:Meeting",
            "ATTENDEE;role=req-participant;rsvp=true:mailto:bob@example.com",
        ]
    )
    cal, ics_out = ics_roundtrip(ics_in)
    assert cal.events[0].attendees[0].rsvp is True
    assert cal.events[0].attendees[0].role is not None
    assert cal.events[0].attendees[0].role.upper() == "REQ-PARTICIPANT"
    assert "LANGUAGE=en-us" in ics_out

    errors = wire_check("I-W-049", ics_before=ics_in, ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-049")
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param("SUMMARY;CUSTOMPARAM=val:Meeting", id="text-unknown-iana"),
        pytest.param(
            "DTSTART;CUSTOMPARAM=val:20250501T090000Z", id="dtstart-unknown-iana"
        ),
        pytest.param(
            "ATTENDEE;CUSTOMPARAM=val:mailto:bob@example.com",
            id="attendee-unknown-iana",
        ),
    ],
)
def test_rfc5545_property_parameters_ignores_unrecognized_iana_params(
    prop_line: str,
) -> None:
    """RFC 5545 §3.2: Applications MUST ignore unrecognized iana-param values without error."""
    ics_in = _wrap_component("VEVENT", [prop_line])
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    assert len(cal.events) == 1


@pytest.mark.spec_invariant("I-W-049")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param('SUMMARY;X-FOO="bad"quote":Meeting', id="quoted-inner-dquote"),
        pytest.param('SUMMARY;X-FOO=bad"quote:Meeting', id="unquoted-dquote"),
    ],
)
def test_rfc5545_property_parameters_rejects_raw_dquote(bad_line: str) -> None:
    """RFC 5545 §3.2: Property parameter values MUST NOT contain raw DQUOTE characters."""
    ics_in = _wrap_vevent([bad_line])
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics_in)


@pytest.mark.spec_invariant("I-W-050")
def test_rfc5545_vtodo_programmatic_emits_required_utc_dtstamp(
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.6.2: Programmatically created VTODO always emits one UTC DTSTAMP."""
    cal = Calendar(todos=[Todo(summary="Buy milk")])
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-050", ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-050")
@pytest.mark.parametrize(
    "ics_in",
    [
        pytest.param(
            _wrap_component("VTODO", ["SUMMARY:Minimal"]),
            id="minimal-vtodo",
        ),
        pytest.param(
            _wrap_component(
                "VTODO",
                [
                    "DTSTART:20250501T090000Z",
                    "DUE:20250502T170000Z",
                    "SUMMARY:Full todo",
                    "STATUS:IN-PROCESS",
                ],
                extra=(
                    "BEGIN:VALARM\r\n"
                    "ACTION:DISPLAY\r\n"
                    "TRIGGER:-PT15M\r\n"
                    "DESCRIPTION:Due soon\r\n"
                    "END:VALARM\r\n"
                ),
            ),
            id="full-vtodo-with-valarm",
        ),
        pytest.param(
            (
                "BEGIN:VCALENDAR\r\n"
                "VERSION:2.0\r\n"
                "PRODID:-//Spec//EN\r\n"
                "BEGIN:VTODO\r\n"
                "UID:todo-missing-dtstamp\r\n"
                "SUMMARY:Legacy todo without DTSTAMP\r\n"
                "END:VTODO\r\n"
                "END:VCALENDAR\r\n"
            ),
            id="missing-dtstamp-populated-on-roundtrip",
        ),
    ],
)
def test_rfc5545_vtodo_roundtrip_emits_required_utc_dtstamp(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.6.2: Round-tripped VTODO always emits exactly one UTC DTSTAMP."""
    _cal, ics_out = ics_roundtrip(ics_in)
    errors = wire_check("I-W-050", ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-050")
def test_rfc5545_vtodo_rejects_duplicate_dtstamp() -> None:
    """RFC 5545 §3.6.2: VTODO MUST NOT contain more than one DTSTAMP."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-dup-dtstamp\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTAMP:20250502T080000Z\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics_in)


@pytest.mark.spec_invariant("I-W-050")
@pytest.mark.xfail(
    strict=True,
    reason="Todo.dtstamp accepts non-UTC floating, TZID, and VALUE=DATE values without rejecting or normalizing to UTC",
)
@pytest.mark.parametrize(
    "dtstamp_line",
    [
        pytest.param("DTSTAMP:20250501T080000", id="floating-dtstamp"),
        pytest.param(
            "DTSTAMP;TZID=America/New_York:20250501T080000", id="tzid-dtstamp"
        ),
        pytest.param("DTSTAMP;VALUE=DATE:20250501", id="value-date-dtstamp"),
    ],
)
def test_rfc5545_vtodo_rejects_non_utc_dtstamp(dtstamp_line: str) -> None:
    """RFC 5545 §3.6.2 / §3.8.7.2: VTODO DTSTAMP MUST be a UTC DATE-TIME without TZID."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-non-utc-dtstamp\r\n"
        f"{dtstamp_line}\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics_in)


@pytest.mark.spec_invariant("I-W-050")
@pytest.mark.xfail(
    strict=True,
    reason="Todo.dtstamp synthesizes a default DTSTAMP even under CompatOptions.strict()",
)
def test_rfc5545_vtodo_strict_rejects_missing_dtstamp() -> None:
    """RFC 5545 §3.6.2: Strict parsing rejects VTODO missing required DTSTAMP."""
    ics_in = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-missing-dtstamp\r\n"
        "SUMMARY:No timestamp\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with (
        with_compat_options(CompatOptions.strict()),
        pytest.raises(CalendarParseError),
    ):
        IcsCalendarStream.calendar_from_ics(ics_in)


@pytest.mark.spec_invariant("I-W-003")
@pytest.mark.parametrize(
    "ics_in",
    [pytest.param(ics, id=case_id) for case_id, ics in _PARAM_MATRIX_CASES],
)
def test_wire_invariant_param_matrix_idempotent(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """I-W-003: Second ICS round-trip is idempotent across the entire parameter matrix."""
    _cal1, ics1 = ics_roundtrip(ics_in)
    _cal2, ics2 = ics_roundtrip(ics1)
    errors = wire_check("I-W-003", ics_before=ics1, ics_after=ics2)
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
def test_wire_invariant_text_escaping_matrix(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """I-W-004: TEXT escaping and logical unescaped values survive ICS round-trip."""
    _cal, ics_out = ics_roundtrip(ics_in)
    errors = wire_check("I-W-004", ics_before=ics_in, ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-004")
@pytest.mark.parametrize(
    "bad_ics",
    [
        pytest.param(
            _wrap_vevent([r"DESCRIPTION:Bad \"escaping\" here."]),
            id="escaped-dquote",
        ),
        pytest.param(
            _wrap_vevent([r"SUMMARY:Tab\tEscape"]),
            id="escaped-tab",
        ),
        pytest.param(
            _wrap_vevent([r"SUMMARY:Bad\xEscape"]),
            id="escaped-x",
        ),
        pytest.param(
            _wrap_vevent([r"SUMMARY:Three\\\"Quote"]),
            id="three-backslashes-quote",
        ),
        pytest.param(
            _wrap_vevent(["SUMMARY:Trailing\\"]),
            id="trailing-backslash",
        ),
        pytest.param(
            _wrap_vevent([r"CATEGORIES:Work,Bad\xCategory"]),
            id="list-text-invalid-escape",
        ),
    ],
)
def test_wire_invariant_text_escaping_rejects_invalid_backslashes(
    bad_ics: str,
) -> None:
    """I-W-004: Production ICS parser rejects invalid TEXT backslash escapes."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant("I-W-004")
def test_wire_invariant_text_escaping_accepts_escaped_backslash_before_quote() -> None:
    """I-W-004: Parser accepts an escaped backslash followed by a literal double quote."""
    ics_in = _wrap_vevent([r'DESCRIPTION:Literal \\"quoted\\" text.'])
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    assert cal.events[0].description == r"Literal \"quoted\" text."


@pytest.mark.spec_invariant("I-W-007")
def test_wire_invariant_from_tzif_all_iana_zones_vtimezone_valid(
    wire_check: WireCheckFn,
) -> None:
    """I-W-007: Every loadable IANA zone generated via Timezone.from_tzif satisfies RFC 5545 §3.6.5."""
    failures: list[tuple[str, list[str]]] = []
    tested = 0
    for tz_key in sorted(zoneinfo.available_timezones()):
        if tz_key == "localtime":
            continue
        cal = Calendar()
        cal.timezones.append(Timezone.from_tzif(tz_key))
        ics_out = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
        errors = wire_check("I-W-007", ics_after=ics_out)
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
def test_wire_invariant_valarm_matrix_valid(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """I-W-008: Round-tripped VALARM matrix satisfies RFC 5545 §3.6.6 / §3.8.6.3."""
    _cal, ics_out = ics_roundtrip(ics_in)
    errors = wire_check("I-W-008", ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-009")
@pytest.mark.parametrize(
    "example",
    [pytest.param(ex, id=ex.name) for ex in get_invariant("I-W-009").negative_examples],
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
def test_wire_invariant_rfc6868_caret_roundtrip(
    ics_in: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """I-W-011: RFC 6868 ^n/^'/^^ escapes and unknown ^X pass-through survive round-trip."""
    _cal, ics_out = ics_roundtrip(ics_in)
    errors = wire_check("I-W-011", ics_before=ics_in, ics_after=ics_out)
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
def test_wire_invariants_vlocation_roundtrip(
    parent: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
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
    _cal, ics_out = ics_roundtrip(ics_in)
    errors = wire_check(
        ("I-W-001", "I-W-002", "I-W-003", "I-W-004", "I-W-005", "I-W-011", "I-W-012"),
        ics_before=ics_in,
        ics_after=ics_out,
    )
    assert not errors, f"{parent}: {errors}"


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
def test_wire_invariants_strict_top_level_x_comp_roundtrip(
    strict_parse: Callable[[str], Calendar],
    wire_check: WireCheckFn,
) -> None:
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
    cal = strict_parse(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check(
        ("I-W-001", "I-W-002", "I-W-003", "I-W-004", "I-W-005"),
        ics_before=ics_in,
        ics_after=ics_out,
    )
    assert not errors, errors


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
def test_wire_invariant_i_w_005_strict_rejects_invalid_inputs(
    bad_ics: str,
    strict_parse: Callable[[str], Calendar],
    wire_check: WireCheckFn,
) -> None:
    """I-W-005: CompatOptions.strict() rejects VERSION violations and core components in x-comp."""
    assert wire_check("I-W-005", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        strict_parse(bad_ics)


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
    strict_parse: Callable[[str], Calendar],
) -> None:
    """I-K-006: CompatOptions.strict() rejects VTIMEZONE/TZID violations on wire parse."""
    with pytest.raises(CalendarParseError):
        strict_parse(bad_ics)
