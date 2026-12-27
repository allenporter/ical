"""Live RFC 7529 (`RSCALE`) compliance tests for `I-W-022`, `I-W-023`, and `I-W-024`.

Pairs passing controls (plain Gregorian `RRULE` parsing/expansion, rejection of
`"L"`/`BYMONTH=13` without `RSCALE`, Gregorian boundary properties, and iTIP
`REQUEST-STATUS` round-trip) with burnable `@pytest.mark.xfail(strict=True)`
tests targeting `#988` against `IcsCalendarStream` and `calendar.timeline`.
"""

from __future__ import annotations

import datetime

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError

from ._builders import (
    materialize_event_dates_ics as _materialize_event_dates_ics,
    wrap_component,
)
from .conftest import CRLF_OPTIONS, IcsRoundtripFn, WireCheckFn

_XFAIL_REASON = "RFC 7529 not yet implemented (#988)"


# ---------------------------------------------------------------------------
# I-W-022: RFC 7529 §4 & §4.2 (RSCALE, SKIP, Leap-Month 'L', Extended Ranges)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-022")
def test_rfc7529_plain_gregorian_rrule_without_rscale_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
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
    cal, ics_after = ics_roundtrip(ics_before)
    assert [ev.start for ev in cal.timeline] == [
        datetime.date(2012, 2, 29),
        datetime.date(2016, 2, 29),
        datetime.date(2020, 2, 29),
    ]
    errors = wire_check("I-W-022", ics_before=ics_before, ics_after=ics_after)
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
    wire_check: WireCheckFn,
) -> None:
    """Passing control: BYMONTH=5L and BYMONTH=13 without RSCALE are rejected."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART;VALUE=DATE:20140208", f"RRULE:{rrule}"],
        uid="bad-no-rscale",
        dtstamp="20250101T000000Z",
    )
    assert wire_check("I-W-022", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-022")
def test_rfc7529_rejects_skip_without_rscale(wire_check: WireCheckFn) -> None:
    """RFC 7529 §4: SKIP MUST NOT be present unless RSCALE is present."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART;VALUE=DATE:20120229", "RRULE:FREQ=YEARLY;SKIP=FORWARD"],
        uid="skip-no-rscale",
        dtstamp="20250101T000000Z",
    )
    assert wire_check("I-W-022", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-022")
def test_rfc7529_rejects_invalid_skip_value(wire_check: WireCheckFn) -> None:
    """RFC 7529 §4: SKIP only permits OMIT, BACKWARD, or FORWARD."""
    ics = wrap_component(
        "VEVENT",
        [
            "DTSTART;VALUE=DATE:20120229",
            "RRULE:RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=NEAREST",
        ],
        uid="skip-invalid",
        dtstamp="20250101T000000Z",
    )
    assert wire_check("I-W-022", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-022")
def test_rfc7529_rscale_and_skip_roundtrip_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: RSCALE=GREGORIAN and SKIP=FORWARD round-trip without loss."""
    ics_before = wrap_component(
        "VEVENT",
        [
            "DTSTART;VALUE=DATE:20120229",
            "RRULE:RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=FORWARD;COUNT=4",
            "SUMMARY:Leap Day Forward",
        ],
        uid="rscale-rt-1",
        dtstamp="20250101T000000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-022", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-022")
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
    uid: str,
    dtstart: str,
    rrule: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7529 §4/§4.2: BYMONTH=5L and BYMONTH=13 parse and round-trip when RSCALE is present."""
    ics_before = wrap_component(
        "VEVENT",
        [f"DTSTART;VALUE=DATE:{dtstart}", f"RRULE:{rrule}", "SUMMARY:Extended RSCALE"],
        uid=uid,
        dtstamp="20250101T000000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-022", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-023: RFC 7529 §4, §4.1 & §4.3 (Gregorian Boundary, SKIP, Golden Vectors)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-023")
def test_rfc7529_plain_gregorian_boundary_and_overrides_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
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
    cal, ics_after = ics_roundtrip(ics_before)
    assert [ev.start for ev in cal.timeline] == [
        datetime.date(2025, 5, 1),
        datetime.date(2025, 5, 3),
        datetime.date(2025, 5, 4),
        datetime.date(2025, 5, 6),
    ]
    errors = wire_check("I-W-023", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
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
            marks=pytest.mark.xfail(strict=True, reason=_XFAIL_REASON),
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
            marks=pytest.mark.xfail(strict=True, reason=_XFAIL_REASON),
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
    wire_check: WireCheckFn,
) -> None:
    """RFC 7529 §4.3.1-§4.3.4 golden recurrence expansion vectors."""
    ics_before = wrap_component(
        "VEVENT",
        [f"DTSTART;VALUE=DATE:{dtstart}", f"RRULE:{rrule}", "SUMMARY:Golden Vector"],
        uid=uid,
        dtstamp="20250101T000000Z",
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    actual = [ev.start for ev in cal.timeline]
    assert actual == expected
    materialized = _materialize_event_dates_ics(
        uid, [d if isinstance(d, datetime.date) else d.date() for d in actual]
    )
    errors = wire_check("I-W-023", ics_before=ics_before, ics_after=materialized)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
def test_rfc7529_skip_backward_applied_before_byday(wire_check: WireCheckFn) -> None:
    """RFC 7529 §4.1: SKIP=BACKWARD resolves Feb 31 -> Feb 28 before BYDAY=FR filters."""
    ics_before = wrap_component(
        "VEVENT",
        [
            "DTSTART;VALUE=DATE:20250131",
            "RRULE:RSCALE=GREGORIAN;FREQ=MONTHLY;BYMONTHDAY=31;SKIP=BACKWARD;BYDAY=FR;COUNT=2",
            "SUMMARY:Skip Order",
        ],
        uid="skip-order-live",
        dtstamp="20250101T000000Z",
    )
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    actual = [ev.start for ev in cal.timeline]
    assert actual == [datetime.date(2025, 1, 31), datetime.date(2025, 2, 28)]
    materialized = _materialize_event_dates_ics(
        "skip-order-live",
        [d if isinstance(d, datetime.date) else d.date() for d in actual],
    )
    errors = wire_check("I-W-023", ics_before=ics_before, ics_after=materialized)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
def test_rfc7529_datetime_gregorian_skip_backward(wire_check: WireCheckFn) -> None:
    """RFC 7529 §4/§4.1: UTC DATE-TIME VEVENT with RSCALE=GREGORIAN;SKIP=BACKWARD preserves time."""
    ics_before = wrap_component(
        "VEVENT",
        [
            "DTSTART:20120229T090000Z",
            "DTEND:20120229T100000Z",
            "RRULE:RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=BACKWARD;COUNT=3",
            "SUMMARY:Leap UTC",
        ],
        uid="dt-skip-back",
        dtstamp="20250101T000000Z",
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
    errors = wire_check("I-W-023", ics_before=ics_before, ics_after=materialized)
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
def test_rfc7529_itip_request_status_codes_roundtrip_control(
    status_line: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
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
    _, reply_after = ics_roundtrip(reply_ics)
    errors = wire_check("I-W-024", ics_before=request_ics, ics_after=reply_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-024")
def test_rfc7529_itip_request_status_2_10_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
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
    _, reply_after = ics_roundtrip(reply_ics)
    errors = wire_check("I-W-024", ics_before=request_ics, ics_after=reply_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-024")
def test_rfc7529_rejects_cldr_underscore_rscale(wire_check: WireCheckFn) -> None:
    """RFC 7529 §5: CLDR calendar system names never contain '_'."""
    ics = wrap_component(
        "VEVENT",
        ["DTSTART;VALUE=DATE:20250101", "RRULE:RSCALE=ISLAMIC_CIVIL;FREQ=YEARLY"],
        uid="cldr-underscore",
        dtstamp="20250101T000000Z",
    )
    assert wire_check("I-W-024", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-024")
def test_rfc7529_cldr_deprecated_alias_islamicc(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7529 §5: Deprecated CLDR alias ISLAMICC resolves equivalently to ISLAMIC-CIVIL."""
    ics_before = wrap_component(
        "VEVENT",
        [
            "DTSTART;VALUE=DATE:20250301",
            "RRULE:RSCALE=ISLAMICC;FREQ=YEARLY;COUNT=2",
            "SUMMARY:Ramadan Start",
        ],
        uid="islamicc-alias",
        dtstamp="20250101T000000Z",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-024", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
    # An Islamic lunar year is ~354 days, never a 365-day Gregorian year.
    starts = [ev.start for ev in cal.timeline]
    assert len(starts) == 2
    assert starts[1] != datetime.date(2026, 3, 1)


@pytest.mark.spec_invariant("I-W-024")
@pytest.mark.xfail(strict=True, reason=_XFAIL_REASON)
def test_rfc7529_unsupported_rscale_rejected_with_same_uid_overrides(
    wire_check: WireCheckFn,
) -> None:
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
    errors = wire_check("I-W-024", ics_before=ics_before, ics_after=materialized)
    assert not errors, errors
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    wire_errors = wire_check("I-W-024", ics_before=ics_before, ics_after=ics_after)
    assert not wire_errors, wire_errors
    assert all(ev.uid != "unsup-series-1" for ev in cal.events)
