"""Live RFC 5545 compliance tests for `I-W-018`..`I-W-020` and `I-W-046`..`I-W-048`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VCALENDAR`, `VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`, `VALARM`, and
`VTIMEZONE` for:
- `I-W-018`: §3.1.2-§3.1.3 & §3.3 multi-value, inline binary, and value data
  types (`BINARY`, `CAL-ADDRESS`, `DURATION`, `PERIOD`, `URI`).
- `I-W-019`: §3.8.1 descriptive properties (`ATTACH`, `CATEGORIES`, `CLASS`,
  `COMMENT`, `DESCRIPTION`, `LOCATION`, `RESOURCES`, `SUMMARY`) and §3.8.4
  relationship properties (`ATTENDEE`, `CONTACT`, `ORGANIZER`, `URL`).
- `I-W-020`: §3.8.8.3 `REQUEST-STATUS` (and RFC 5546 §3.6 cross-RFC status replies).
- `I-W-046`: §3.8.1.6 `GEO` (semicolon-separated floats, bounds, placement, precision).
- `I-W-047`: §3.3.14 `UTC-OFFSET` (sign, HH/MM/SS bounds, forbidding `-0000`/`-000000` and `second=60`).
- `I-W-048`: §3.1.1 & §3.1.4 list/field/parameter separators, parameter quoting, and UTF-8.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.component import EncodeOptions
from ical.types.cal_address import CalAddress

from .builders import wrap_component
from .conftest import IcsRoundtripFn, WireCheckFn


# ---------------------------------------------------------------------------
# I-W-018: RFC 5545 §3.1.1-§3.1.4 & §3.3 (Separators, Multi-Value, Inline
# BINARY/BASE64, UTF-8, CAL-ADDRESS, DURATION, PERIOD, URI)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-018")
def test_rfc5545_value_types_and_separators_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """UTF-8, inline BASE64 BINARY, external URI, CAL-ADDRESS, DURATION, and PERIOD round-trip."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:America/New_York\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19701101T020000\r\n"
        "TZOFFSETFROM:-0400\r\n"
        "TZOFFSETTO:-0500\r\n"
        "END:STANDARD\r\n"
        "BEGIN:DAYLIGHT\r\n"
        "DTSTART:19700308T020000\r\n"
        "TZOFFSETFROM:-0500\r\n"
        "TZOFFSETTO:-0400\r\n"
        "END:DAYLIGHT\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:val-types-rt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DURATION:PT1H30M\r\n"
        "SUMMARY:Bistro \u00fcber \u4f1a\u8b70 \U0001f4c5\r\n"
        "CATEGORIES:MEETING,ENGINEERING\r\n"
        "URL:https://example.com/events/1\r\n"
        'ORGANIZER;CN="Alice";SENT-BY="mailto:boss@example.com":mailto:alice@example.com\r\n'
        'ATTENDEE;MEMBER="mailto:team-a@example.com","mailto:team-b@example.com":mailto:bob@example.com\r\n'
        "ATTACH;FMTTYPE=text/plain;ENCODING=BASE64;VALUE=BINARY:SGVsbG8gd29ybGQ=\r\n"
        "ATTACH;FMTTYPE=application/pdf:https://example.com/agenda.pdf\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-periods-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER:mailto:alice@example.com\r\n"
        "FREEBUSY;FBTYPE=BUSY:20250501T090000Z/20250501T100000Z,20250501T110000Z/PT45M\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.events[0].summary == "Bistro \u00fcber \u4f1a\u8b70 \U0001f4c5"
    assert cal.events[0].categories == ["MEETING", "ENGINEERING"]
    assert cal.events[0].attach[0].content == b"Hello world"
    assert str(cal.events[0].attach[1].uri) == "https://example.com/agenda.pdf"
    assert len(cal.freebusy[0].freebusy) == 2

    errors = wire_check("I-W-018", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-018")
@pytest.mark.parametrize(
    "period_value",
    [
        pytest.param("20250501T120000Z/20250501T100000Z", id="end-before-start"),
        pytest.param("20250501T100000Z/-PT30M", id="negative-duration"),
    ],
)
def test_rfc5545_freebusy_rejects_invalid_period(period_value: str) -> None:
    """RFC 5545 §3.3.9: FREEBUSY rejects reversed start/end and negative duration periods."""
    ics = wrap_component(
        "VFREEBUSY",
        [f"FREEBUSY:{period_value}"],
        uid="fb-invalid-period",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-018")
@pytest.mark.parametrize(
    "period_value",
    [
        pytest.param("20250501T120000Z/20250501T100000Z", id="end-before-start"),
        pytest.param("20250501T100000Z/20250501T100000Z", id="end-equal-start"),
        pytest.param("20250501T100000Z/PT0S", id="zero-duration"),
        pytest.param("20250501T100000Z/-PT30M", id="negative-duration"),
    ],
)
def test_rfc5545_rdate_rejects_invalid_period(period_value: str) -> None:
    """RFC 5545 §3.3.9: RDATE;VALUE=PERIOD rejects reversed, zero, and negative periods."""
    ics = wrap_component(
        "VEVENT",
        [
            "DTSTART:20250501T090000Z",
            "DTEND:20250501T100000Z",
            f"RDATE;VALUE=PERIOD:{period_value}",
        ],
        uid="rdate-invalid-period",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-048: RFC 5545 §3.1.1 & §3.1.4 Separators, Parameter Quoting, and UTF-8
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-048")
def test_rfc5545_separators_and_parameter_quoting_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.1.1: Comma lists, semicolon params, and quoted delimiter/UTF-8 params round-trip."""
    ics_before = wrap_component(
        "VEVENT",
        [
            "DTSTART:20250501T090000Z",
            'SUMMARY;X-NOTE="a:b;c,d":Architecture Sync',
            'DESCRIPTION;ALTREP="https://example.com/desc":Agenda details',
            "CATEGORIES:WORK\\,INC,Bistro \u00fcber",
            "RESOURCES:PROJECTOR,WHITEBOARD",
            (
                'ATTENDEE;RSVP=TRUE;ROLE=REQ-PARTICIPANT;CN="J\u00fcrgen, Lead; Team: Core";'
                'MEMBER="mailto:team-a@example.com","mailto:team-b@example.com";'
                'SENT-BY="mailto:boss@example.com":mailto:bob@example.com'
            ),
        ],
        uid="sep-rt-1",
        dtstamp="20250501T080000Z",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    ev = cal.events[0]
    assert ev.categories == ["WORK,INC", "Bistro \u00fcber"]
    assert ev.resources == ["PROJECTOR", "WHITEBOARD"]
    assert ev.attendees[0].common_name == "J\u00fcrgen, Lead; Team: Core"
    assert ev.attendees[0].member == [
        "mailto:team-a@example.com",
        "mailto:team-b@example.com",
    ]
    assert ev.attendees[0].sent_by == "mailto:boss@example.com"
    assert 'X-NOTE="a:b;c,d"' in ics_after
    assert 'ALTREP="https://example.com/desc"' in ics_after

    errors = wire_check("I-W-048", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-048")
@pytest.mark.parametrize(
    ("component", "base_lines", "attr"),
    [
        pytest.param("VEVENT", ["DTSTART:20250501T090000Z"], "events", id="vevent"),
        pytest.param("VTODO", [], "todos", id="vtodo"),
        pytest.param("VJOURNAL", [], "journal", id="vjournal"),
    ],
)
def test_rfc5545_utf8_multibyte_and_folding_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
    component: str,
    base_lines: list[str],
    attr: str,
) -> None:
    """RFC 5545 §3.1.4: Multi-byte UTF-8 text survives 75-octet folding."""
    summary = (
        "Bistro \u00fcber \u4f1a\u8b70 \u0391\u03b8\u03ae\u03bd\u03b1 \U0001f4c5 "
        + ("\u00fc" * 35)
    )
    ics_before = wrap_component(
        component,
        [*base_lines, f"SUMMARY:{summary}"],
        uid=f"utf8-{component.lower()}",
        dtstamp="20250501T080000Z",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert getattr(cal, attr)[0].summary == summary
    assert "CHARSET=" not in ics_after

    errors = wire_check("I-W-048", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-048")
def test_rfc5545_constructed_delimiter_params_are_quoted_on_wire(
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.1.1: Programmatically built delimiter-bearing parameters emit quoted strings."""
    ev = Event(
        uid="sep-constructed-1",
        dtstamp=datetime.datetime(2025, 5, 1, 8, 0, tzinfo=datetime.UTC),
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        summary="Bistro \u00fcber \U0001f4c5",
        categories=["WORK,INC", "ENGINEERING"],
        attendees=[
            CalAddress(
                uri="mailto:bob@example.com",
                common_name="Smith, Bob; Lead: Core",
                sent_by="mailto:boss@example.com",
                member=["mailto:a@example.com", "mailto:b@example.com"],
            )
        ],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(
        Calendar(events=[ev]),
        options=EncodeOptions(crlf=True),
    )
    assert 'CN="Smith, Bob; Lead: Core"' in ics_after
    assert 'SENT-BY="mailto:boss@example.com"' in ics_after

    errors = wire_check("I-W-048", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-048")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param(
            "ATTENDEE;CN=Smith;Bob:mailto:bob@example.com",
            id="unquoted-semicolon",
        ),
        pytest.param(
            'ATTENDEE;CN="Smith, Bob:mailto:bob@example.com',
            id="unclosed-quote",
        ),
        pytest.param(
            "ATTENDEE;CN=Smith,Bob:mailto:bob@example.com",
            id="unquoted-comma-cn",
        ),
        pytest.param(
            "SUMMARY;LANGUAGE=en,fr:Hello",
            id="unquoted-comma-language",
        ),
        pytest.param(
            'ATTENDEE;CN=Bob "The" Smith:mailto:bob@example.com',
            id="dquote-inside-param",
        ),
    ],
)
def test_rfc5545_separators_rejects_malformed_parameter_quoting(bad_line: str) -> None:
    """RFC 5545 §3.1.1: Reject unquoted parameter delimiters and malformed quotes."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", bad_line],
        uid="sep-bad-param",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-047: RFC 5545 §3.3.14 UTC-OFFSET
# ---------------------------------------------------------------------------


def _vtimezone_ics(
    tzoffsetfrom: str,
    tzoffsetto: str,
    tzid: str = "Etc/Test",
) -> str:
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        f"TZID:{tzid}\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19700101T000000\r\n"
        f"TZOFFSETFROM:{tzoffsetfrom}\r\n"
        f"TZOFFSETTO:{tzoffsetto}\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "END:VCALENDAR\r\n"
    )


@pytest.mark.spec_invariant("I-W-047")
def test_rfc5545_utc_offset_roundtrip_standard_and_daylight(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.3.14: STANDARD and DAYLIGHT TZOFFSETFROM/TZOFFSETTO round-trip cleanly."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:America/New_York\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19701101T020000\r\n"
        "TZOFFSETFROM:-0400\r\n"
        "TZOFFSETTO:-0500\r\n"
        "END:STANDARD\r\n"
        "BEGIN:DAYLIGHT\r\n"
        "DTSTART:19700308T020000\r\n"
        "TZOFFSETFROM:-0500\r\n"
        "TZOFFSETTO:-0400\r\n"
        "END:DAYLIGHT\r\n"
        "END:VTIMEZONE\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    tz = cal.timezones[0]
    assert tz.standard[0].tz_offset_from.offset == datetime.timedelta(hours=-4)
    assert tz.standard[0].tz_offset_to.offset == datetime.timedelta(hours=-5)
    assert tz.daylight[0].tz_offset_from.offset == datetime.timedelta(hours=-5)
    assert tz.daylight[0].tz_offset_to.offset == datetime.timedelta(hours=-4)

    errors = wire_check("I-W-047", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-047")
@pytest.mark.parametrize(
    ("raw_offset", "expected_delta", "expected_wire"),
    [
        pytest.param("+0000", datetime.timedelta(0), "+0000", id="zero-4digit"),
        pytest.param(
            "+000000", datetime.timedelta(0), "+0000", id="zero-6digit-normalizes"
        ),
        pytest.param(
            "+053030",
            datetime.timedelta(hours=5, minutes=30, seconds=30),
            "+053030",
            id="positive-hhmmss",
        ),
        pytest.param(
            "-033045",
            -datetime.timedelta(hours=3, minutes=30, seconds=45),
            "-033045",
            id="negative-hhmmss",
        ),
        pytest.param(
            "+235959",
            datetime.timedelta(hours=23, minutes=59, seconds=59),
            "+235959",
            id="max-positive-235959",
        ),
        pytest.param(
            "-235959",
            -datetime.timedelta(hours=23, minutes=59, seconds=59),
            "-235959",
            id="max-negative-235959",
        ),
        pytest.param(
            "+000059",
            datetime.timedelta(seconds=59),
            "+000059",
            id="subminute-positive",
        ),
        pytest.param(
            "-000059",
            -datetime.timedelta(seconds=59),
            "-000059",
            id="subminute-negative",
        ),
    ],
)
def test_rfc5545_utc_offset_bounds_and_seconds_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
    raw_offset: str,
    expected_delta: datetime.timedelta,
    expected_wire: str,
) -> None:
    """RFC 5545 §3.3.14: Valid HHMM/HHMMSS bounds and zero-second normalization round-trip."""
    ics_before = _vtimezone_ics("+0000", raw_offset, tzid="Etc/Bounds")
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.timezones[0].standard[0].tz_offset_to.offset == expected_delta
    assert f"TZOFFSETTO:{expected_wire}\r\n" in ics_after

    errors = wire_check("I-W-047", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-047")
@pytest.mark.parametrize(
    ("offset_from", "offset_to"),
    [
        pytest.param("+0000", "-0000", id="to-negative-zero-4digit"),
        pytest.param("+0000", "-000000", id="to-negative-zero-6digit"),
        pytest.param("+0000", "0500", id="to-missing-sign"),
        pytest.param("+0000", "+2400", id="to-hour-24"),
        pytest.param("+0000", "-2400", id="to-negative-hour-24"),
        pytest.param("+0000", "+0560", id="to-minute-60"),
        pytest.param("+0000", "+053060", id="to-second-60"),
        pytest.param("+0000", "-053060", id="to-negative-second-60"),
        pytest.param("+0000", "+05", id="to-truncated-hh"),
        pytest.param("+0000", "+05300", id="to-five-digits"),
        pytest.param("+0000", "+05:30", id="to-iso-colon"),
        pytest.param("+0000", "Z", id="to-utc-z-designator"),
        pytest.param("-0000", "+0000", id="from-negative-zero-4digit"),
        pytest.param("0500", "+0000", id="from-missing-sign"),
    ],
)
def test_rfc5545_utc_offset_rejects_invalid_values(
    offset_from: str,
    offset_to: str,
) -> None:
    """RFC 5545 §3.3.14: UTC-OFFSET MUST reject -0000/-000000, second=60, unsigned, and out-of-range values."""
    ics = _vtimezone_ics(offset_from, offset_to, tzid="Etc/InvalidOffset")
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-019: RFC 5545 §3.8.1 Descriptive & §3.8.4 Relationship Properties
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-019")
def test_rfc5545_descriptive_and_relationship_properties_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """All §3.8.1 descriptive and §3.8.4 relationship properties round-trip across components."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:America/New_York\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19701101T020000\r\n"
        "TZOFFSETFROM:-0400\r\n"
        "TZOFFSETTO:-0500\r\n"
        "COMMENT:Eastern Standard Time\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-desc-rel-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "SUMMARY;LANGUAGE=en:Architecture Review\r\n"
        'DESCRIPTION;ALTREP="https://example.com/desc":Discuss RFC 5545\r\n'
        "LOCATION:Room 4B\r\n"
        "GEO:37.386013;-122.082932\r\n"
        "CLASS:CONFIDENTIAL\r\n"
        "CATEGORIES:ENGINEERING,SPEC\r\n"
        "RESOURCES:PROJECTOR,WHITEBOARD\r\n"
        "COMMENT:Bring laptops\r\n"
        "CONTACT:Jim Dolittle\\, ABC Industries\r\n"
        "URL:https://example.com/events/arch\r\n"
        'ORGANIZER;CN="Alice":mailto:alice@example.com\r\n'
        'ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED;RSVP=TRUE;CN="Bob":mailto:bob@example.com\r\n'
        "ATTACH;FMTTYPE=application/pdf:https://example.com/slides.pdf\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT15M\r\n"
        "SUMMARY:Reminder\r\n"
        "DESCRIPTION:Meeting starts in 15m\r\n"
        "ATTENDEE:mailto:bob@example.com\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:todo-desc-rel-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "SUMMARY:Ship compliance suite\r\n"
        "CLASS:X-INTERNAL\r\n"
        "GEO:0.0;0.0\r\n"
        "URL:https://example.com/todos/1\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:AUDIO\r\n"
        "TRIGGER:-PT5M\r\n"
        "ATTACH;FMTTYPE=audio/basic:https://example.com/chime.wav\r\n"
        "END:VALARM\r\n"
        "END:VTODO\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:jour-desc-rel-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "SUMMARY:Notes\r\n"
        "DESCRIPTION:Single description paragraph\r\n"
        "CLASS:PRIVATE\r\n"
        "URL:https://example.com/journal/1\r\n"
        "END:VJOURNAL\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-desc-rel-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER:mailto:alice@example.com\r\n"
        "ATTENDEE:mailto:bob@example.com\r\n"
        "CONTACT:Scheduling Desk\r\n"
        "URL:https://example.com/fb/alice\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.events[0].geo is not None
    assert cal.events[0].geo.lat == pytest.approx(37.386013)
    assert cal.events[0].geo.lng == pytest.approx(-122.082932)
    assert cal.todos[0].classification == "X-INTERNAL"
    assert str(cal.freebusy[0].url) == "https://example.com/fb/alice"

    errors = wire_check("I-W-019", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-019")
def test_rfc5545_vjournal_multiple_description_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.8.1.5: VJOURNAL allows multiple DESCRIPTION properties."""
    ics_before = wrap_component(
        "VJOURNAL",
        [
            "SUMMARY:Multi-part journal",
            "DESCRIPTION:First paragraph",
            "DESCRIPTION:Second paragraph",
        ],
        uid="jour-multi-desc",
        dtstamp="20250501T080000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-019", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-046: RFC 5545 §3.8.1.6 GEO (Geographic Position)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-046")
def test_rfc5545_geo_roundtrip_vevent_and_vtodo(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.8.1.6: GEO with 6-decimal precision and X-* params round-trips on VEVENT and VTODO."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:geo-evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "GEO;X-ACCURACY=1M:37.386013;-122.082932\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:geo-todo-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "GEO:-33.868820;151.209290\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.events[0].geo is not None
    assert cal.events[0].geo.lat == pytest.approx(37.386013)
    assert cal.events[0].geo.lng == pytest.approx(-122.082932)
    assert cal.todos[0].geo is not None
    assert cal.todos[0].geo.lat == pytest.approx(-33.86882)
    assert cal.todos[0].geo.lng == pytest.approx(151.20929)
    assert "GEO;X-ACCURACY=1M:37.386013;-122.082932\r\n" in ics_after

    errors = wire_check("I-W-046", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-046")
@pytest.mark.parametrize(
    ("raw_geo", "expected_lat", "expected_lng"),
    [
        pytest.param("+90.0;+180.0", 90.0, 180.0, id="north-pole-plus-180"),
        pytest.param("-90;-180", -90.0, -180.0, id="south-pole-minus-180"),
        pytest.param("0;0", 0.0, 0.0, id="equator-prime-meridian"),
        pytest.param(
            "0.000001;-0.000001",
            0.000001,
            -0.000001,
            id="small-decimal-no-scientific-notation",
        ),
        pytest.param(
            "37.3860131234;-122.0829325678",
            37.3860131234,
            -122.0829325678,
            id="greater-than-six-decimals",
        ),
    ],
)
def test_rfc5545_geo_boundaries_and_precision_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
    raw_geo: str,
    expected_lat: float,
    expected_lng: float,
) -> None:
    """RFC 5545 §3.8.1.6: Poles, meridians, plus sign, and >=6 decimal precision round-trip."""
    ics_before = wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", f"GEO:{raw_geo}"],
        uid="geo-boundary",
        dtstamp="20250501T080000Z",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.events[0].geo is not None
    assert cal.events[0].geo.lat == pytest.approx(expected_lat)
    assert cal.events[0].geo.lng == pytest.approx(expected_lng)

    errors = wire_check("I-W-046", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-046")
@pytest.mark.parametrize(
    "bad_geo",
    [
        pytest.param("90.000001;0.0", id="lat-above-90"),
        pytest.param("-90.000001;0.0", id="lat-below-neg90"),
        pytest.param("0.0;180.000001", id="lon-above-180"),
        pytest.param("0.0;-180.000001", id="lon-below-neg180"),
        pytest.param("37.386013", id="missing-longitude"),
        pytest.param("37.386013;-122.082932;0.0", id="too-many-parts"),
        pytest.param("north;west", id="non-float"),
        pytest.param("37.386\\;-122.082", id="escaped-semicolon"),
        pytest.param("1e2;0", id="scientific-notation"),
        pytest.param("NaN;0", id="nan-value"),
        pytest.param(";0", id="empty-latitude"),
    ],
)
@pytest.mark.parametrize(
    ("component", "base_lines"),
    [
        pytest.param("VEVENT", ["DTSTART:20250501T090000Z"], id="vevent"),
        pytest.param("VTODO", [], id="vtodo"),
    ],
)
def test_rfc5545_geo_rejects_out_of_range_and_malformed(
    component: str,
    base_lines: list[str],
    bad_geo: str,
) -> None:
    """RFC 5545 §3.8.1.6: GEO rejects out-of-range and malformed coordinate values."""
    ics = wrap_component(
        component,
        [*base_lines, f"GEO:{bad_geo}"],
        uid="geo-invalid",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-046")
@pytest.mark.parametrize(
    ("component", "base_lines"),
    [
        pytest.param("VEVENT", ["DTSTART:20250501T090000Z"], id="vevent"),
        pytest.param("VTODO", [], id="vtodo"),
    ],
)
def test_rfc5545_geo_rejects_duplicate(
    component: str,
    base_lines: list[str],
) -> None:
    """RFC 5545 §3.8.1.6 / §3.6.1 / §3.6.2: GEO MUST NOT occur more than once."""
    ics = wrap_component(
        component,
        [*base_lines, "GEO:37.386013;-122.082932", "GEO:40.712776;-74.005974"],
        uid="geo-dup",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-019")
def test_rfc5545_vfreebusy_attendee_rejects_forbidden_params() -> None:
    """RFC 5545 §3.8.4.1: ATTENDEE in VFREEBUSY MUST NOT carry ROLE/CN/PARTSTAT/RSVP parameters."""
    ics = wrap_component(
        "VFREEBUSY",
        ['ATTENDEE;ROLE=REQ-PARTICIPANT;CN="Bob":mailto:bob@example.com'],
        uid="fb-bad-att-params",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-019")
def test_rfc5545_valarm_attendee_rejects_forbidden_params() -> None:
    """RFC 5545 §3.8.4.1: ATTENDEE in VALARM MUST NOT carry PARTSTAT/RSVP/ROLE/CN parameters."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z"],
        uid="evt-bad-alarm-att",
        dtstamp="20250501T080000Z",
        extra=(
            "BEGIN:VALARM\r\n"
            "ACTION:EMAIL\r\n"
            "TRIGGER:-PT10M\r\n"
            "SUMMARY:Alert\r\n"
            "DESCRIPTION:Body\r\n"
            "ATTENDEE;PARTSTAT=ACCEPTED;RSVP=TRUE:mailto:bob@example.com\r\n"
            "END:VALARM\r\n"
        ),
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-019")
def test_rfc5545_method_publish_rejects_attendee() -> None:
    """RFC 5545 §3.8.4.1: ATTENDEE MUST NOT be specified when publishing (METHOD:PUBLISH)."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", "ATTENDEE:mailto:bob@example.com"],
        uid="pub-bad-att",
        dtstamp="20250501T080000Z",
        cal_lines=["METHOD:PUBLISH"],
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-020: RFC 5545 §3.8.8.3 REQUEST-STATUS (and RFC 5546 §3.6)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-020")
def test_rfc5545_request_status_two_level_roundtrip_across_components(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.8.8.3: 2-level REQUEST-STATUS with escaped statdesc/extdata round-trips cleanly."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:rs-evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "REQUEST-STATUS:2.0;Success\r\n"
        "REQUEST-STATUS:2.8;Success\\, repeating event ignored.;RRULE:FREQ=WEEKLY\\;INTERVAL=2\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:rs-todo-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "REQUEST-STATUS:3.1;Invalid property value;DUE:bad-date\r\n"
        "END:VTODO\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:rs-jour-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "REQUEST-STATUS:4.1;Event conflict.\r\n"
        "END:VJOURNAL\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:rs-fb-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "REQUEST-STATUS:3.7;Invalid calendar user;ATTENDEE:mailto:bad@example.com\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.events[0].request_status) == 2
    assert cal.events[0].request_status[0].statdesc == "Success"
    assert cal.events[0].request_status[1].exdata == "RRULE:FREQ=WEEKLY;INTERVAL=2"
    assert cal.todos[0].request_status[0].exdata == "DUE:bad-date"
    assert cal.journal[0].request_status[0].statdesc == "Event conflict."
    assert cal.freebusy[0].request_status[0].exdata == "ATTENDEE:mailto:bad@example.com"

    errors = wire_check("I-W-020", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-020")
@pytest.mark.parametrize(
    "bad_value",
    [
        pytest.param("2.0", id="missing-statdesc"),
        pytest.param("2.8;Success;RRULE:FREQ=WEEKLY;INTERVAL=2", id="four-parts"),
    ],
)
def test_rfc5545_request_status_rejects_malformed_parts(bad_value: str) -> None:
    """RFC 5545 §3.8.8.3: REQUEST-STATUS rejects values with fewer than 2 or more than 3 parts."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", f"REQUEST-STATUS:{bad_value}"],
        uid="rs-malformed",
        dtstamp="20250501T080000Z",
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-020")
def test_rfc5545_request_status_three_level_statcode_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.8.8.3 / RFC 5546 §3.6: 3-level statcode (2.0.1) parses and round-trips."""
    ics_before = wrap_component(
        "VEVENT",
        [
            "DTSTART:20250501T090000Z",
            "REQUEST-STATUS:2.0.1;Success\\, fallback taken on one or more property values.;DTSTART:20250501T090000Z",
        ],
        uid="rs-3level",
        dtstamp="20250501T080000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-020", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-020")
def test_rfc5545_request_status_preserves_language_param(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 5545 §3.8.8.3: REQUEST-STATUS preserves LANGUAGE parameter on round-trip."""
    ics_before = wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", "REQUEST-STATUS;LANGUAGE=en:2.0;Success"],
        uid="rs-lang",
        dtstamp="20250501T080000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-020", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
