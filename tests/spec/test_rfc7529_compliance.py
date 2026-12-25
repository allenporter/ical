"""Live RFC 7529 (`RSCALE`) compliance tests for `I-W-022`, `I-W-023`, and `I-W-024`.

Pairs passing controls (plain Gregorian `RRULE` parsing/expansion, rejection of
`"L"`/`BYMONTH=13` without `RSCALE`, Gregorian boundary properties, and iTIP
`REQUEST-STATUS` round-trip) with burnable `@pytest.mark.xfail(strict=True)`
tests targeting `#988` against `IcsCalendarStream` and `calendar.timeline`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.exceptions import CalendarParseError

from .checks.harness import ALL_INVARIANTS
from .checks.registry import run_wire_check
from .checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_RSCALE_SKIP = _INV_BY_ID["I-W-022"]
_INV_BOUNDARY_EXPANSION = _INV_BY_ID["I-W-023"]
_INV_CLDR_COMPAT_ITIP = _INV_BY_ID["I-W-024"]

_CRLF = EncodeOptions(crlf=True)
_XFAIL_REASON = "RFC 7529 not yet implemented (#988)"


def _roundtrip(ics: str) -> tuple[Calendar, str]:
    cal = IcsCalendarStream.calendar_from_ics(ics)
    return cal, IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)


def _materialize_event_dates_ics(uid: str, dates: list[datetime.date]) -> str:
    """Serialize expanded timeline dates as materialized VEVENTs for I-W-023/I-W-024."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Spec//EN",
        "CALSCALE:GREGORIAN",
    ]
    for dt in dates:
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                "DTSTAMP:20250101T000000Z",
                f"DTSTART;VALUE=DATE:{dt.strftime('%Y%m%d')}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------------------
# I-W-022: RFC 7529 §4 & §4.2 (RSCALE, SKIP, Leap-Month 'L', Extended Ranges)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-022")
def test_rfc7529_plain_gregorian_rrule_without_rscale_control() -> None:
    """Passing control: plain Gregorian RRULE on VEVENT, VTODO, and VTIMEZONE expands cleanly."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:America/New_York\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:20201101T020000\r\n"
        "TZOFFSETFROM:-0400\r\n"
        "TZOFFSETTO:-0500\r\n"
        "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:plain-leap-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20120229\r\n"
        "RRULE:FREQ=YEARLY;COUNT=3\r\n"
        "SUMMARY:Plain Leap Day\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:plain-todo-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250115\r\n"
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=15;COUNT=2\r\n"
        "SUMMARY:Plain Todo\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = _roundtrip(ics_before)
    assert [ev.start for ev in cal.timeline] == [
        datetime.date(2012, 2, 29),
        datetime.date(2016, 2, 29),
        datetime.date(2020, 2, 29),
    ]
    errors = run_wire_check(
        _INV_RSCALE_SKIP, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-022")
@pytest.mark.parametrize(
    ("rrule",),
    [
        pytest.param("FREQ=YEARLY;BYMONTH=5L", id="leap-month-without-rscale"),
        pytest.param("FREQ=MONTHLY;BYMONTH=13", id="bymonth-13-without-rscale"),
    ],
)
def test_rfc7529_rejects_leap_and_extended_bymonth_without_rscale_control(
    rrule: str,
) -> None:
    """Passing control: BYMONTH=5L and BYMONTH=13 without RSCALE are rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:bad-no-rscale\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20140208\r\n"
        f"RRULE:{rrule}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_RSCALE_SKIP, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-022")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_rejects_skip_without_rscale() -> None:
    """RFC 7529 §4: SKIP MUST NOT be present unless RSCALE is present."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:skip-no-rscale\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20120229\r\n"
        "RRULE:FREQ=YEARLY;SKIP=FORWARD\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_RSCALE_SKIP, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-022")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_rejects_invalid_skip_value() -> None:
    """RFC 7529 §4: SKIP only permits OMIT, BACKWARD, or FORWARD."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:skip-invalid\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20120229\r\n"
        "RRULE:RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=NEAREST\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_RSCALE_SKIP, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-022")
def test_rfc7529_rscale_and_skip_roundtrip_control() -> None:
    """Passing control: RSCALE=GREGORIAN and SKIP=FORWARD round-trip without loss."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:rscale-rt-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20120229\r\n"
        "RRULE:RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=FORWARD;COUNT=4\r\n"
        "SUMMARY:Leap Day Forward\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_RSCALE_SKIP, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-022")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
@pytest.mark.parametrize(
    ("uid", "dtstart", "rrule"),
    [
        pytest.param(
            "heb-5l",
            "20140208",
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=8;SKIP=FORWARD",
            id="hebrew-leap-month-5L",
        ),
        pytest.param(
            "eth-13",
            "20130906",
            "RSCALE=ETHIOPIC;FREQ=MONTHLY;BYMONTH=13",
            id="ethiopic-bymonth-13",
        ),
    ],
)
def test_rfc7529_leap_month_and_extended_bymonth_with_rscale(
    uid: str, dtstart: str, rrule: str
) -> None:
    """RFC 7529 §4/§4.2: BYMONTH=5L and BYMONTH=13 parse and round-trip when RSCALE is present."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        f"DTSTART;VALUE=DATE:{dtstart}\r\n"
        f"RRULE:{rrule}\r\n"
        "SUMMARY:Extended RSCALE\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_RSCALE_SKIP, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-023: RFC 7529 §4, §4.1 & §4.3 (Gregorian Boundary, SKIP, Golden Vectors)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-023")
def test_rfc7529_plain_gregorian_boundary_and_overrides_control() -> None:
    """Passing control: Gregorian DTSTART/UNTIL/RDATE/EXDATE/RECURRENCE-ID satisfy I-W-023."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "CALSCALE:GREGORIAN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:greg-bound-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250501\r\n"
        "RRULE:FREQ=DAILY;UNTIL=20250504\r\n"
        "EXDATE;VALUE=DATE:20250502\r\n"
        "RDATE;VALUE=DATE:20250506\r\n"
        "SUMMARY:Gregorian Master\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:greg-bound-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "RECURRENCE-ID;VALUE=DATE:20250503\r\n"
        "DTSTART;VALUE=DATE:20250503\r\n"
        "SUMMARY:Gregorian Override\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = _roundtrip(ics_before)
    assert [ev.start for ev in cal.timeline] == [
        datetime.date(2025, 5, 1),
        datetime.date(2025, 5, 3),
        datetime.date(2025, 5, 4),
        datetime.date(2025, 5, 6),
    ]
    errors = run_wire_check(
        _INV_BOUNDARY_EXPANSION, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
@pytest.mark.parametrize(
    ("uid", "dtstart", "rrule", "expected"),
    [
        pytest.param(
            "golden-cny",
            "20130210",
            "RSCALE=CHINESE;FREQ=YEARLY;COUNT=5",
            [
                datetime.date(2013, 2, 10),
                datetime.date(2014, 1, 31),
                datetime.date(2015, 2, 19),
                datetime.date(2016, 2, 8),
                datetime.date(2017, 1, 28),
            ],
            id="rfc7529-4.3.1-chinese-new-year",
        ),
        pytest.param(
            "golden-ethiopic",
            "20130906",
            "RSCALE=ETHIOPIC;FREQ=MONTHLY;BYMONTH=13;COUNT=5",
            [
                datetime.date(2013, 9, 6),
                datetime.date(2014, 9, 6),
                datetime.date(2015, 9, 6),
                datetime.date(2016, 9, 6),
                datetime.date(2017, 9, 6),
            ],
            id="rfc7529-4.3.2-ethiopic-month-13",
        ),
        pytest.param(
            "golden-hebrew",
            "20140208",
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=8;SKIP=FORWARD;COUNT=5",
            [
                datetime.date(2014, 2, 8),
                datetime.date(2015, 2, 27),
                datetime.date(2016, 2, 17),
                datetime.date(2017, 3, 6),
                datetime.date(2018, 2, 23),
            ],
            id="rfc7529-4.3.3-hebrew-5L-skip-forward",
        ),
        pytest.param(
            "golden-gregorian-skip",
            "20120229",
            "RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=FORWARD;COUNT=6",
            [
                datetime.date(2012, 2, 29),
                datetime.date(2013, 3, 1),
                datetime.date(2014, 3, 1),
                datetime.date(2015, 3, 1),
                datetime.date(2016, 2, 29),
                datetime.date(2017, 3, 1),
            ],
            id="rfc7529-4.3.4-gregorian-feb29-skip-forward",
        ),
    ],
)
def test_rfc7529_golden_recurrence_expansion_vectors(
    uid: str,
    dtstart: str,
    rrule: str,
    expected: list[datetime.date],
) -> None:
    """RFC 7529 §4.3.1-§4.3.4 golden recurrence expansion vectors."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        f"DTSTART;VALUE=DATE:{dtstart}\r\n"
        f"RRULE:{rrule}\r\n"
        "SUMMARY:Golden Vector\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    actual = [ev.start for ev in cal.timeline]
    assert actual == expected
    materialized = _materialize_event_dates_ics(
        uid, [d if isinstance(d, datetime.date) else d.date() for d in actual]
    )
    errors = run_wire_check(
        _INV_BOUNDARY_EXPANSION, WirePair(ics_before=ics_before, ics_after=materialized)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_skip_backward_applied_before_byday() -> None:
    """RFC 7529 §4.1: SKIP=BACKWARD resolves Feb 31 -> Feb 28 before BYDAY=FR filters."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:skip-order-live\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250131\r\n"
        "RRULE:RSCALE=GREGORIAN;FREQ=MONTHLY;BYMONTHDAY=31;SKIP=BACKWARD;BYDAY=FR;COUNT=2\r\n"
        "SUMMARY:Skip Order\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    actual = [ev.start for ev in cal.timeline]
    assert actual == [datetime.date(2025, 1, 31), datetime.date(2025, 2, 28)]
    materialized = _materialize_event_dates_ics(
        "skip-order-live",
        [d if isinstance(d, datetime.date) else d.date() for d in actual],
    )
    errors = run_wire_check(
        _INV_BOUNDARY_EXPANSION, WirePair(ics_before=ics_before, ics_after=materialized)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_datetime_gregorian_skip_backward() -> None:
    """RFC 7529 §4/§4.1: UTC DATE-TIME VEVENT with RSCALE=GREGORIAN;SKIP=BACKWARD preserves time."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:dt-skip-back\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART:20120229T090000Z\r\n"
        "DTEND:20120229T100000Z\r\n"
        "RRULE:RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=BACKWARD;COUNT=3\r\n"
        "SUMMARY:Leap UTC\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    actual = [ev.start for ev in cal.timeline]
    assert actual == [
        datetime.datetime(2012, 2, 29, 9, 0, tzinfo=datetime.UTC),
        datetime.datetime(2013, 2, 28, 9, 0, tzinfo=datetime.UTC),
        datetime.datetime(2014, 2, 28, 9, 0, tzinfo=datetime.UTC),
    ]
    materialized = _materialize_event_dates_ics(
        "dt-skip-back",
        [d.date() if isinstance(d, datetime.datetime) else d for d in actual],
    )
    errors = run_wire_check(
        _INV_BOUNDARY_EXPANSION, WirePair(ics_before=ics_before, ics_after=materialized)
    )
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-024: RFC 7529 §5, §6 & §7 (CLDR Naming, Unsupported RSCALE, iTIP)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-024")
@pytest.mark.parametrize(
    ("status_line",),
    [
        pytest.param("3.1;Invalid property value;RSCALE=X-MARS", id="reject-3.1"),
        pytest.param(
            "2.8;Success, repeating event ignored. Scheduled as a single event.",
            id="fallback-2.8",
        ),
    ],
)
def test_rfc7529_itip_request_status_codes_roundtrip_control(status_line: str) -> None:
    """Passing control: iTIP REPLY carrying REQUEST-STATUS 3.1/2.8 round-trips and satisfies I-W-024."""
    request_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:itip-ctrl-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250101\r\n"
        "RRULE:RSCALE=X-MARS;FREQ=YEARLY\r\n"
        "SUMMARY:Martian Year\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    reply_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "METHOD:REPLY\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:itip-ctrl-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250101\r\n"
        f"REQUEST-STATUS:{status_line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, reply_after = _roundtrip(reply_ics)
    errors = run_wire_check(
        _INV_CLDR_COMPAT_ITIP, WirePair(ics_before=request_ics, ics_after=reply_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-024")
@pytest.mark.xfail(
    strict=True,
    reason="REQUEST-STATUS 2.10 loses trailing zero because RequestStatus.statcode is float (#988)",
)
def test_rfc7529_itip_request_status_2_10_roundtrip() -> None:
    """RFC 7529 §7: iTIP REPLY carrying REQUEST-STATUS 2.10 MUST preserve '2.10' (not '2.1')."""
    request_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:itip-210-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250101\r\n"
        "RRULE:RSCALE=X-MARS;FREQ=YEARLY\r\n"
        "SUMMARY:Martian Year\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    reply_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "METHOD:REPLY\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:itip-210-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250101\r\n"
        "REQUEST-STATUS:2.10;Success, repeating event ignored. Scheduled as a single event.\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, reply_after = _roundtrip(reply_ics)
    errors = run_wire_check(
        _INV_CLDR_COMPAT_ITIP, WirePair(ics_before=request_ics, ics_after=reply_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-024")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_rejects_cldr_underscore_rscale() -> None:
    """RFC 7529 §5: CLDR calendar system names never contain '_'."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:cldr-underscore\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250101\r\n"
        "RRULE:RSCALE=ISLAMIC_CIVIL;FREQ=YEARLY\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_CLDR_COMPAT_ITIP, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-024")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_cldr_deprecated_alias_islamicc() -> None:
    """RFC 7529 §5: Deprecated CLDR alias ISLAMICC resolves equivalently to ISLAMIC-CIVIL."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:islamicc-alias\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250301\r\n"
        "RRULE:RSCALE=ISLAMICC;FREQ=YEARLY;COUNT=2\r\n"
        "SUMMARY:Ramadan Start\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_CLDR_COMPAT_ITIP, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors
    # An Islamic lunar year is ~354 days, never a 365-day Gregorian year.
    starts = [ev.start for ev in cal.timeline]
    assert len(starts) == 2
    assert starts[1] != datetime.date(2026, 3, 1)


@pytest.mark.spec_invariant("I-W-024")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_unsupported_rscale_rejected_with_same_uid_overrides() -> None:
    """RFC 7529 §6: Unsupported RSCALE must not silently expand as Gregorian and must reject same-UID overrides."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:unsup-series-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "DTSTART;VALUE=DATE:20250101\r\n"
        "RRULE:RSCALE=X-UNSUPPORTED;FREQ=YEARLY;COUNT=3\r\n"
        "SUMMARY:Unsupported Master\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:unsup-series-1\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        "RECURRENCE-ID;VALUE=DATE:20250101\r\n"
        "DTSTART;VALUE=DATE:20250102\r\n"
        "SUMMARY:Unsupported Override\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    try:
        cal = IcsCalendarStream.calendar_from_ics(ics_before)
    except CalendarParseError:
        # Option 1 (reject entire iCalendar object) is RFC 7529 §6 compliant.
        return

    # If parsing did not raise, Option 2/3 safety must still hold (no silent Gregorian
    # expansion and no orphaned same-UID override).
    starts = [ev.start for ev in cal.timeline]
    materialized = _materialize_event_dates_ics(
        "unsup-series-1",
        [d.date() if isinstance(d, datetime.datetime) else d for d in starts],
    )
    errors = run_wire_check(
        _INV_CLDR_COMPAT_ITIP, WirePair(ics_before=ics_before, ics_after=materialized)
    )
    assert not errors, errors
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    wire_errors = run_wire_check(
        _INV_CLDR_COMPAT_ITIP, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not wire_errors, wire_errors
    assert all(ev.uid != "unsup-series-1" for ev in cal.events)
