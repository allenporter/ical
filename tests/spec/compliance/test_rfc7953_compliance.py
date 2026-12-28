"""Live RFC 7953 compliance tests for `I-W-033`, `I-W-034`, and `I-W-035`.

Exercises `ical` parsing, serialization, and privacy-safe free-busy evaluation
for `VAVAILABILITY`, `AVAILABLE`, and `BUSYTYPE` against the clean-room wire
oracles in `tests/spec/checks/rfc7953.py`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.availability import BusyType
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError

from .builders import wrap_vcalendar
from .conftest import IcsRoundtripFn, WireCheckFn

_VTIMEZONE_MONTREAL = (
    "BEGIN:VTIMEZONE\r\n"
    "TZID:America/Montreal\r\n"
    "BEGIN:STANDARD\r\n"
    "DTSTART:20071104T020000\r\n"
    "TZOFFSETFROM:-0400\r\n"
    "TZOFFSETTO:-0500\r\n"
    "END:STANDARD\r\n"
    "END:VTIMEZONE\r\n"
)


# ---------------------------------------------------------------------------
# I-W-033: RFC 7953 §3.1/§3.2 (VAVAILABILITY, AVAILABLE, BUSYTYPE Syntax)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-033")
def test_rfc7953_vavailability_wire_oracle_control(wire_check: WireCheckFn) -> None:
    """Passing control: clean-room I-W-033 accepts valid VAVAILABILITY and rejects BUSYTYPE:FREE."""
    valid_ics = wrap_vcalendar(
        [],
        extra=(
            _VTIMEZONE_MONTREAL + "BEGIN:VAVAILABILITY\r\n"
            "UID:84D0F948-7FC6-4C1D-BBF3-BA9827B424B5\r\n"
            "DTSTAMP:20111005T133225Z\r\n"
            "BUSYTYPE:BUSY\r\n"
            "DTSTART;TZID=America/Montreal:20111002T000000\r\n"
            "DTEND;TZID=America/Montreal:20111202T000000\r\n"
            "BEGIN:AVAILABLE\r\n"
            "UID:7B33093A-7F98-4EED-B381-A5652530F04D\r\n"
            "DTSTAMP:20111005T133225Z\r\n"
            "DTSTART;TZID=America/Montreal:20111002T090000\r\n"
            "DTEND;TZID=America/Montreal:20111002T170000\r\n"
            "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR\r\n"
            "END:AVAILABLE\r\n"
            "END:VAVAILABILITY\r\n"
        ),
    )
    assert not wire_check("I-W-033", ics_before=valid_ics, ics_after=valid_ics)

    bad_ics = wrap_vcalendar(
        [],
        extra=(
            "BEGIN:VAVAILABILITY\r\n"
            "UID:va-bad-free\r\n"
            "DTSTAMP:20250501T000000Z\r\n"
            "BUSYTYPE:FREE\r\n"
            "END:VAVAILABILITY\r\n"
        ),
    )
    assert wire_check("I-W-033", ics_after=bad_ics)


@pytest.mark.spec_invariant("I-W-033")
def test_rfc7953_vavailability_and_available_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7953 §3.1/§3.2: VAVAILABILITY and nested AVAILABLE parse into models and round-trip."""
    ics_before = wrap_vcalendar(
        [],
        extra=(
            _VTIMEZONE_MONTREAL + "BEGIN:VAVAILABILITY\r\n"
            "UID:84D0F948-7FC6-4C1D-BBF3-BA9827B424B5\r\n"
            "DTSTAMP:20111005T133225Z\r\n"
            "BUSYTYPE:BUSY\r\n"
            "DTSTART;TZID=America/Montreal:20111002T000000\r\n"
            "DTEND;TZID=America/Montreal:20111202T000000\r\n"
            "BEGIN:AVAILABLE\r\n"
            "UID:7B33093A-7F98-4EED-B381-A5652530F04D\r\n"
            "DTSTAMP:20111005T133225Z\r\n"
            "SUMMARY:Monday to Friday 9-5\r\n"
            "DTSTART;TZID=America/Montreal:20111002T090000\r\n"
            "DTEND;TZID=America/Montreal:20111002T170000\r\n"
            "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR\r\n"
            "END:AVAILABLE\r\n"
            "END:VAVAILABILITY\r\n"
        ),
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.availability) == 1
    assert cal.availability[0].busytype == BusyType.BUSY
    assert len(cal.availability[0].available) == 1
    assert not cal.extra_components
    errors = wire_check("I-W-033", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-033")
@pytest.mark.parametrize(
    "vavail_body",
    [
        pytest.param(
            ["UID:va-1", "DTSTAMP:20250501T000000Z", "BUSYTYPE:FREE"],
            id="busytype-free-forbidden",
        ),
        pytest.param(
            ["UID:va-2", "DTSTAMP:20250501T000000Z", "DURATION:PT8H"],
            id="duration-without-dtstart",
        ),
        pytest.param(
            [
                "UID:va-3",
                "DTSTAMP:20250501T000000Z",
                "DTSTART:20250501T090000Z",
                "DTEND:20250501T170000Z",
                "DURATION:PT8H",
            ],
            id="both-dtend-and-duration",
        ),
        pytest.param(
            ["UID:va-4", "DTSTAMP:20250501T000000Z", "DTSTART:20250501T090000"],
            id="floating-dtstart-forbidden",
        ),
        pytest.param(
            [
                "UID:va-5",
                "DTSTAMP:20250501T000000Z",
                "DTSTART:20250501T170000Z",
                "DTEND:20250501T090000Z",
            ],
            id="dtend-before-dtstart",
        ),
        pytest.param(
            [
                "UID:va-6",
                "DTSTAMP:20250501T000000Z",
                "DTSTART:20250501T090000Z",
                "DURATION:-PT1H",
            ],
            id="negative-duration",
        ),
        pytest.param(
            ["UID:va-7", "DTSTAMP:20250501T000000Z", "PRIORITY:99"],
            id="priority-out-of-range",
        ),
        pytest.param(
            [
                "UID:va-8",
                "DTSTAMP:20250501T000000Z",
                "BEGIN:AVAILABLE",
                "UID:av-1",
                "DTSTAMP:20250501T000000Z",
                "END:AVAILABLE",
            ],
            id="available-missing-dtstart",
        ),
        pytest.param(
            [
                "UID:va-9",
                "DTSTAMP:20250501T000000Z",
                "BEGIN:AVAILABLE",
                "UID:av-2",
                "DTSTAMP:20250501T000000Z",
                "DTSTART:20250501T170000Z",
                "DTEND:20250501T090000Z",
                "END:AVAILABLE",
            ],
            id="available-dtend-before-dtstart",
        ),
    ],
)
def test_rfc7953_vavailability_rejects_invalid_wire_syntax(
    vavail_body: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 7953 §3.1/§3.2: Invalid VAVAILABILITY/AVAILABLE structures MUST raise CalendarParseError."""
    ics = wrap_vcalendar(
        [],
        extra="BEGIN:VAVAILABILITY\r\n"
        + "\r\n".join(vavail_body)
        + "\r\nEND:VAVAILABILITY\r\n",
    )
    assert wire_check("I-W-033", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-034: RFC 7953 §4/§5 (Combining VAVAILABILITY & Free-Busy Calculation)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-034")
def test_rfc7953_freebusy_evaluation_oracle_control(wire_check: WireCheckFn) -> None:
    """Passing control: clean-room I-W-034 verifies recurring AVAILABLE, priority, and VEVENT overlay."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:va-base\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "PRIORITY:0\r\n"
        "BEGIN:AVAILABLE\r\n"
        "UID:av-work\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250501T080000Z\r\n"
        "DTEND:20250501T180000Z\r\n"
        "RRULE:FREQ=DAILY\r\n"
        "END:AVAILABLE\r\n"
        "END:VAVAILABILITY\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-lunch\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250503T120000Z\r\n"
        "DURATION:PT2H\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    ics_after = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-1\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250503T000000Z\r\n"
        "DTEND:20250504T000000Z\r\n"
        "FREEBUSY;FBTYPE=BUSY-UNAVAILABLE:20250503T000000Z/20250503T080000Z,"
        "20250503T180000Z/20250504T000000Z\r\n"
        "FREEBUSY;FBTYPE=BUSY:20250503T120000Z/PT2H\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    assert not wire_check("I-W-034", ics_before=ics_before, ics_after=ics_after)


@pytest.mark.spec_invariant("I-W-034")
def test_rfc7953_calendar_evaluates_vavailability_to_vfreebusy(
    wire_check: WireCheckFn,
) -> None:
    """RFC 7953 §4/§5: Calendar parses VAVAILABILITY and evaluates free-busy over a query window."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:va-base\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "PRIORITY:0\r\n"
        "BEGIN:AVAILABLE\r\n"
        "UID:av-work\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250501T080000Z\r\n"
        "DTEND:20250501T180000Z\r\n"
        "RRULE:FREQ=DAILY\r\n"
        "END:AVAILABLE\r\n"
        "END:VAVAILABILITY\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:va-override\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "PRIORITY:1\r\n"
        "BUSYTYPE:BUSY\r\n"
        "DTSTART:20250503T100000Z\r\n"
        "DTEND:20250503T120000Z\r\n"
        "END:VAVAILABILITY\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-lunch\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250503T140000Z\r\n"
        "DURATION:PT1H\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 3, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 4, 0, 0, tzinfo=datetime.UTC),
    )
    ics_after = IcsCalendarStream.calendar_to_ics(Calendar(freebusy=[fb]))
    errors = wire_check("I-W-034", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-035: RFC 7953 §9 (Privacy-Safe VFREEBUSY Generation)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-035")
def test_rfc7953_vfreebusy_privacy_oracle_control(wire_check: WireCheckFn) -> None:
    """Passing control: clean-room I-W-035 accepts clean VFREEBUSY and rejects leaked SUMMARY/params."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:va-1\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "SUMMARY:Private medical leave\r\n"
        "LOCATION:Clinic Room 4\r\n"
        "END:VAVAILABILITY\r\n"
        "END:VCALENDAR\r\n"
    )
    clean_vfb = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-1\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "DTSTART:20250501T000000Z\r\n"
        "DTEND:20250502T000000Z\r\n"
        "FREEBUSY;FBTYPE=BUSY-UNAVAILABLE:20250501T000000Z/20250502T000000Z\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    assert not wire_check("I-W-035", ics_before=ics_before, ics_after=clean_vfb)

    leaked_vfb = clean_vfb.replace(
        "END:VFREEBUSY\r\n",
        "SUMMARY:Private medical leave\r\nEND:VFREEBUSY\r\n",
    )
    assert wire_check("I-W-035", ics_before=ics_before, ics_after=leaked_vfb)


@pytest.mark.spec_invariant("I-W-035")
def test_rfc7953_generated_vfreebusy_strips_user_properties(
    wire_check: WireCheckFn,
) -> None:
    """RFC 7953 §9: Generated VFREEBUSY from VAVAILABILITY MUST strip SUMMARY/LOCATION/DESCRIPTION."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:va-1\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        "SUMMARY:Private medical leave\r\n"
        "LOCATION:Clinic Room 4\r\n"
        "DESCRIPTION:Confidential appointment\r\n"
        "COMMENT:Do not share\r\n"
        "CONTACT:Dr. Smith\r\n"
        "CATEGORIES:MEDICAL\r\n"
        "END:VAVAILABILITY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    fb = cal.evaluate_freebusy(
        datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 2, 0, 0, tzinfo=datetime.UTC),
    )
    ics_after = IcsCalendarStream.calendar_to_ics(Calendar(freebusy=[fb]))
    errors = wire_check("I-W-035", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
