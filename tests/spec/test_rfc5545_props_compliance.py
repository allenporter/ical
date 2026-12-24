"""Live RFC 5545 compliance tests for `I-W-018`, `I-W-019`, and `I-W-020`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VCALENDAR`, `VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`, `VALARM`, and
`VTIMEZONE` for:
- `I-W-018`: §3.1.1-§3.1.4 & §3.3 separators, multi-value, inline binary, UTF-8,
  and value data types (`BINARY`, `CAL-ADDRESS`, `DURATION`, `PERIOD`, `URI`,
  `UTC-OFFSET`).
- `I-W-019`: §3.8.1 descriptive properties (`ATTACH`, `CATEGORIES`, `CLASS`,
  `COMMENT`, `DESCRIPTION`, `GEO`, `LOCATION`, `RESOURCES`, `SUMMARY`) and §3.8.4
  relationship properties (`ATTENDEE`, `CONTACT`, `ORGANIZER`, `URL`).
- `I-W-020`: §3.8.8.3 `REQUEST-STATUS` (and RFC 5546 §3.6 cross-RFC status replies).

Pairs passing controls with burnable `@pytest.mark.xfail(strict=True)` tests for
verified `ical` gaps.
"""

from __future__ import annotations

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.exceptions import CalendarParseError

from .checks.harness import ALL_INVARIANTS
from .checks.registry import run_wire_check
from .checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_VALUE_TYPES = _INV_BY_ID["I-W-018"]
_INV_DESC_REL_PROPS = _INV_BY_ID["I-W-019"]
_INV_REQUEST_STATUS = _INV_BY_ID["I-W-020"]

_CRLF = EncodeOptions(crlf=True)


def _roundtrip(ics: str) -> tuple[Calendar, str]:
    cal = IcsCalendarStream.calendar_from_ics(ics)
    return cal, IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)


# ---------------------------------------------------------------------------
# I-W-018: RFC 5545 §3.1.1-§3.1.4 & §3.3 (Separators, Multi-Value, Inline
# BINARY/BASE64, UTF-8, CAL-ADDRESS, DURATION, PERIOD, URI, UTC-OFFSET)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-018")
def test_rfc5545_value_types_and_separators_roundtrip() -> None:
    """UTF-8, inline BASE64 BINARY, external URI, CAL-ADDRESS, DURATION, PERIOD, and UTC-OFFSET round-trip."""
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
    cal, ics_after = _roundtrip(ics_before)
    assert cal.events[0].summary == "Bistro \u00fcber \u4f1a\u8b70 \U0001f4c5"
    assert cal.events[0].categories == ["MEETING", "ENGINEERING"]
    assert cal.events[0].attach[0].content == b"Hello world"
    assert str(cal.events[0].attach[1].uri) == "https://example.com/agenda.pdf"
    assert len(cal.freebusy[0].freebusy) == 2

    errors = run_wire_check(
        _INV_VALUE_TYPES,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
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
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-invalid-period\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        f"FREEBUSY:{period_value}\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-018")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.3.14 gap: UtcOffset accepts forbidden '-0000'/'-000000' and unsigned offsets",
)
@pytest.mark.parametrize(
    "bad_offset",
    [
        pytest.param("-0000", id="negative-zero-4digit"),
        pytest.param("-000000", id="negative-zero-6digit"),
        pytest.param("0500", id="missing-sign"),
    ],
)
def test_rfc5545_utc_offset_rejects_forbidden_and_unsigned_values(
    bad_offset: str,
) -> None:
    """RFC 5545 §3.3.14: UTC-OFFSET MUST reject -0000, -000000, and unsigned offsets."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:Etc/InvalidOffset\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19700101T000000\r\n"
        "TZOFFSETFROM:+0000\r\n"
        f"TZOFFSETTO:{bad_offset}\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-019: RFC 5545 §3.8.1 Descriptive & §3.8.4 Relationship Properties
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-019")
def test_rfc5545_descriptive_and_relationship_properties_roundtrip() -> None:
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
    cal, ics_after = _roundtrip(ics_before)
    assert cal.events[0].geo is not None
    assert cal.events[0].geo.lat == pytest.approx(37.386013)
    assert cal.events[0].geo.lng == pytest.approx(-122.082932)
    assert cal.todos[0].classification == "X-INTERNAL"
    assert str(cal.freebusy[0].url) == "https://example.com/fb/alice"

    errors = run_wire_check(
        _INV_DESC_REL_PROPS,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-019")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.1.5 gap: Journal.description is scalar str | None and rejects multiple DESCRIPTION properties",
)
def test_rfc5545_vjournal_multiple_description_roundtrip() -> None:
    """RFC 5545 §3.8.1.5: VJOURNAL allows multiple DESCRIPTION properties."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:jour-multi-desc\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "SUMMARY:Multi-part journal\r\n"
        "DESCRIPTION:First paragraph\r\n"
        "DESCRIPTION:Second paragraph\r\n"
        "END:VJOURNAL\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_DESC_REL_PROPS,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-019")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.1.6 gap: Geo does not validate latitude [-90, 90] or longitude [-180, 180] bounds",
)
def test_rfc5545_geo_rejects_out_of_range_coordinates() -> None:
    """RFC 5545 §3.8.1.6: GEO rejects out-of-range latitude/longitude coordinates."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:geo-oob\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "GEO:95.5;-122.0\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-019")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.4.1 gap: VFREEBUSY ATTENDEE does not reject forbidden group-scheduling parameters",
)
def test_rfc5545_vfreebusy_attendee_rejects_forbidden_params() -> None:
    """RFC 5545 §3.8.4.1: ATTENDEE in VFREEBUSY MUST NOT carry ROLE/CN/PARTSTAT/RSVP parameters."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-bad-att-params\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        'ATTENDEE;ROLE=REQ-PARTICIPANT;CN="Bob":mailto:bob@example.com\r\n'
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-019")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.4.1 gap: VALARM ATTENDEE does not reject forbidden group-scheduling parameters",
)
def test_rfc5545_valarm_attendee_rejects_forbidden_params() -> None:
    """RFC 5545 §3.8.4.1: ATTENDEE in VALARM MUST NOT carry PARTSTAT/RSVP/ROLE/CN parameters."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-bad-alarm-att\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT10M\r\n"
        "SUMMARY:Alert\r\n"
        "DESCRIPTION:Body\r\n"
        "ATTENDEE;PARTSTAT=ACCEPTED;RSVP=TRUE:mailto:bob@example.com\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-019")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.4.1 gap: METHOD:PUBLISH does not reject ATTENDEE properties",
)
def test_rfc5545_method_publish_rejects_attendee() -> None:
    """RFC 5545 §3.8.4.1: ATTENDEE MUST NOT be specified when publishing (METHOD:PUBLISH)."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "METHOD:PUBLISH\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:pub-bad-att\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "ATTENDEE:mailto:bob@example.com\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-020: RFC 5545 §3.8.8.3 REQUEST-STATUS (and RFC 5546 §3.6)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-020")
def test_rfc5545_request_status_two_level_roundtrip_across_components() -> None:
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
    cal, ics_after = _roundtrip(ics_before)
    assert len(cal.events[0].request_status) == 2
    assert cal.events[0].request_status[0].statdesc == "Success"
    assert cal.events[0].request_status[1].exdata == "RRULE:FREQ=WEEKLY;INTERVAL=2"
    assert cal.todos[0].request_status[0].exdata == "DUE:bad-date"
    assert cal.journal[0].request_status[0].statdesc == "Event conflict."
    assert cal.freebusy[0].request_status[0].exdata == "ATTENDEE:mailto:bad@example.com"

    errors = run_wire_check(
        _INV_REQUEST_STATUS,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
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
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:rs-malformed\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        f"REQUEST-STATUS:{bad_value}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-020")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.8.3 gap: RequestStatus.statcode is float so 3-level codes like 2.0.1 fail to parse",
)
def test_rfc5545_request_status_three_level_statcode_roundtrip() -> None:
    """RFC 5545 §3.8.8.3 / RFC 5546 §3.6: 3-level statcode (2.0.1) parses and round-trips."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:rs-3level\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "REQUEST-STATUS:2.0.1;Success\\, fallback taken on one or more property values.;DTSTART:20250501T090000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_REQUEST_STATUS,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-020")
@pytest.mark.xfail(
    strict=True,
    reason="RFC 5545 §3.8.8.3 gap: RequestStatus drops LANGUAGE parameter on round-trip",
)
def test_rfc5545_request_status_preserves_language_param() -> None:
    """RFC 5545 §3.8.8.3: REQUEST-STATUS preserves LANGUAGE parameter on round-trip."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:rs-lang\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "REQUEST-STATUS;LANGUAGE=en:2.0;Success\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_REQUEST_STATUS,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
    assert not errors, errors
