"""Tests for Free/Busy component."""

from __future__ import annotations

from collections.abc import Generator
import copy
import datetime
import functools
import inspect
from unittest.mock import patch
import zoneinfo
from typing import Any, cast

import pytest
from freezegun import freeze_time

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty
from ical.store import EventStore
from ical.timezone import (
    IcsTimezoneInfo,
    Observance,
    Timezone,
    TimezoneModel,
    build_tzinfos,
    tzinfo_tz_id,
)
from ical.tzif import timezoneinfo, tz_rule
from ical.types import Range, UtcOffset
from ical.types.recur import Frequency, Recur, Weekday, WeekdayValue
from ical.tzif.timezoneinfo import TimezoneInfoError

TEST_RECUR = Recur(
    freq=Frequency.YEARLY,
    bymonth=[10],
    byday=[WeekdayValue(Weekday.SUNDAY, occurrence=-1)],
    until=datetime.datetime(2006, 10, 29, 6, 0, 0),
)


def test_requires_subcompnent() -> None:
    """Test Timezone constructor."""
    with pytest.raises(
        CalendarParseError, match=r"At least one standard or daylight.*"
    ):
        Timezone(tzid="America/New_York")


def test_daylight() -> None:
    """Test a Timezone object with a daylight observance."""
    timezone = Timezone(
        tzid="America/New_York",
        last_modified=datetime.datetime(2005, 8, 9, 5),
        daylight=[
            Observance(
                start=datetime.datetime(1967, 10, 29, 2, 0, 0, 0),
                tz_offset_to=UtcOffset(datetime.timedelta(hours=-4)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=-5)),
                tz_name=["edt"],
                rrule=TEST_RECUR,
            ),
        ],
    )
    assert len(timezone.daylight) == 1
    assert timezone.daylight[0].tz_name == ["edt"]

    tz_info = IcsTimezoneInfo.from_timezone(timezone)

    value = datetime.datetime(1967, 10, 29, 1, 59, 0, 0, tzinfo=tz_info)
    assert not tz_info.tzname(value)
    assert not tz_info.utcoffset(value)
    assert not tz_info.dst(value)

    value = datetime.datetime(1967, 10, 29, 2, 00, 0, 0, tzinfo=tz_info)
    assert tz_info.tzname(value) == "edt"
    assert tz_info.utcoffset(value) == datetime.timedelta(hours=-4)
    assert tz_info.dst(value) == datetime.timedelta(hours=1)


def test_timezone_observence_start_time_validation() -> None:
    """Verify that a start time must be in local time."""
    with pytest.raises(
        CalendarParseError, match=r".*Start time must be in local time format*"
    ):
        Observance(
            start=datetime.datetime(1967, 10, 29, 2, tzinfo=datetime.UTC),
            tz_offset_to=UtcOffset(datetime.timedelta(hours=-5)),
            tz_offset_from=UtcOffset(datetime.timedelta(hours=-4)),
            tz_name=["est"],
            rrule=TEST_RECUR,
        )


@pytest.mark.parametrize(
    "rdate_value",
    [
        pytest.param(datetime.datetime(2026, 3, 29, 2, tzinfo=datetime.UTC), id="utc"),
        pytest.param(
            datetime.datetime(
                2026,
                3,
                29,
                2,
                tzinfo=datetime.timezone(datetime.timedelta(hours=2)),
            ),
            id="fixed-offset",
        ),
    ],
)
def test_observance_rdate_rejects_aware_datetime(
    rdate_value: datetime.datetime,
) -> None:
    """Observance RDATE must be naive local time per RFC 5545 §3.6.5."""
    with pytest.raises(CalendarParseError, match=r"RDATE must be in local time format"):
        Observance(
            start=datetime.datetime(2025, 3, 30, 2, 0),
            tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
            tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
            rdate=[rdate_value],
        )


def test_observance_rdate_rejects_aware_datetime_from_ics() -> None:
    """Parsing a VTIMEZONE observance with a UTC RDATE raises CalendarParseError."""
    ics_content = """BEGIN:VCALENDAR
PRODID:-//Test//EN
VERSION:2.0
BEGIN:VTIMEZONE
TZID:Custom/AwareRdate
BEGIN:STANDARD
DTSTART:20251026T030000
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
RDATE:20261025T030000Z
END:STANDARD
END:VTIMEZONE
END:VCALENDAR"""
    with pytest.raises(CalendarParseError, match=r"RDATE must be in local time format"):
        IcsCalendarStream.calendar_from_ics(ics_content)


@freeze_time("2022-08-22 12:30:00")
def test_from_tzif_timezoneinfo_with_dst(
    mock_prodid: Generator[None, None, None],
) -> None:
    """Verify a timezone created from a tzif timezone info with DST information."""

    timezone = Timezone.from_tzif("America/New_York")

    calendar = Calendar()
    calendar.timezones.append(timezone)

    stream = IcsCalendarStream(vcalendar=[calendar])
    assert stream.ics() == inspect.cleandoc(
        """
       BEGIN:VCALENDAR
       PRODID:-//example//1.2.3
       VERSION:2.0
       BEGIN:VTIMEZONE
       TZID:America/New_York
       BEGIN:STANDARD
       DTSTART:20101107T020000
       TZOFFSETTO:-0500
       TZOFFSETFROM:-0400
       RRULE:FREQ=YEARLY;BYDAY=1SU;BYMONTH=11
       TZNAME:EST
       END:STANDARD
       BEGIN:DAYLIGHT
       DTSTART:20100314T020000
       TZOFFSETTO:-0400
       TZOFFSETFROM:-0500
       RRULE:FREQ=YEARLY;BYDAY=2SU;BYMONTH=3
       TZNAME:EDT
       END:DAYLIGHT
       END:VTIMEZONE
       END:VCALENDAR
    """
    )

    tz_info = IcsTimezoneInfo.from_timezone(timezone)

    value = datetime.datetime(2010, 11, 7, 1, 59, 0)
    assert tz_info.tzname(value) == "EDT"
    assert tz_info.utcoffset(value) == datetime.timedelta(hours=-4)
    assert tz_info.dst(value) == datetime.timedelta(hours=1)

    value = datetime.datetime(2010, 11, 7, 2, 0, 0)
    assert tz_info.tzname(value) == "EST"
    assert tz_info.utcoffset(value) == datetime.timedelta(hours=-5)
    assert tz_info.dst(value) == datetime.timedelta(hours=0)

    value = datetime.datetime(2011, 3, 13, 1, 59, 0)
    assert tz_info.tzname(value) == "EST"
    assert tz_info.utcoffset(value) == datetime.timedelta(hours=-5)
    assert tz_info.dst(value) == datetime.timedelta(hours=0)

    value = datetime.datetime(2011, 3, 14, 2, 0, 0)
    assert tz_info.tzname(value) == "EDT"
    assert tz_info.utcoffset(value) == datetime.timedelta(hours=-4)
    assert tz_info.dst(value) == datetime.timedelta(hours=1)


@freeze_time("2022-08-22 12:30:00")
def test_from_tzif_timezoneinfo_fixed_offset(
    mock_prodid: Generator[None, None, None],
) -> None:
    """Verify a timezone created from a tzif timezone info with a fixed offset"""

    timezone = Timezone.from_tzif("Asia/Tokyo")

    calendar = Calendar()
    calendar.timezones.append(timezone)

    stream = IcsCalendarStream(vcalendar=[calendar])
    assert stream.ics() == inspect.cleandoc(
        """
       BEGIN:VCALENDAR
       PRODID:-//example//1.2.3
       VERSION:2.0
       BEGIN:VTIMEZONE
       TZID:Asia/Tokyo
       BEGIN:STANDARD
       DTSTART:20100101T000000
       TZOFFSETTO:+0900
       TZOFFSETFROM:+0900
       TZNAME:JST
       END:STANDARD
       END:VTIMEZONE
       END:VCALENDAR
    """
    )


def test_invalid_tzif_key() -> None:
    """Test creating a timezone object from tzif data that does not exist."""

    with pytest.raises(TimezoneInfoError, match=r"Unable to find timezone"):
        Timezone.from_tzif("invalid")


@pytest.mark.parametrize(
    ("tz_str", "expected_offset"),
    [
        pytest.param("EST5EDT", datetime.timedelta(hours=-5), id="dst-without-dates"),
        pytest.param(
            "<+0330>-3:30<+0430>,J79/24,J263/24",
            datetime.timedelta(hours=3, minutes=30),
            id="dst-with-julian-days",
        ),
    ],
)
def test_from_tzif_dst_without_rule_dates_uses_std_offset_for_tz_offset_from(
    tz_str: str,
    expected_offset: datetime.timedelta,
) -> None:
    """Rules with DST but no RuleDate transitions emit standard-only offsets."""
    with patch(
        "ical.tzif.timezoneinfo.read_rule",
        return_value=tz_rule.parse_tz_rule(tz_str),
    ):
        vtz = Timezone.from_tzif("Custom/NoRuleDate")

    assert vtz.daylight == []
    assert len(vtz.standard) == 1
    assert vtz.standard[0].tz_offset_to.offset == expected_offset
    assert vtz.standard[0].tz_offset_from.offset == expected_offset
    ics_tz = IcsTimezoneInfo.from_timezone(vtz)
    assert ics_tz.utcoffset(datetime.datetime(2005, 6, 15, 12, 0)) == expected_offset


@freeze_time("2022-08-22 12:30:00")
def test_clear_old_dtstamp(mock_prodid: Generator[None, None, None]) -> None:
    """Verify a timezone created from a tzif timezone info with a fixed offset"""

    stream = IcsCalendarStream.from_ics(
        inspect.cleandoc("""
       BEGIN:VCALENDAR
       PRODID:-//example//1.2.3
       VERSION:2.0
       BEGIN:VTIMEZONE
       DTSTAMP:20220822T123000
       TZID:Asia/Tokyo
       BEGIN:STANDARD
       DTSTART:20100101T000000
       TZOFFSETTO:+0900
       TZOFFSETFROM:+0900
       TZNAME:JST
       END:STANDARD
       END:VTIMEZONE
       END:VCALENDAR
    """)
    )
    # DTSTAMP is omitted from the output
    assert stream.ics() == inspect.cleandoc("""
       BEGIN:VCALENDAR
       PRODID:-//example//1.2.3
       VERSION:2.0
       BEGIN:VTIMEZONE
       TZID:Asia/Tokyo
       DTSTAMP:20220822T123000
       BEGIN:STANDARD
       DTSTART:20100101T000000
       TZOFFSETTO:+0900
       TZOFFSETFROM:+0900
       TZNAME:JST
       END:STANDARD
       END:VTIMEZONE
       END:VCALENDAR
    """)


def _customized_timezone() -> Timezone:
    """Build a Microsoft "Customized Time Zone" style embedded VTIMEZONE.

    These are emitted by Office 365/Exchange with the observance `DTSTART` in
    year 1601 and an unbounded `YEARLY` recurrence. They are kept as an
    embedded timezone (rather than mapped to a named `TzInfo`), so offsets are
    resolved through `Timezone.get_observance`.
    """
    last_sunday = [WeekdayValue(Weekday.SUNDAY, occurrence=-1)]
    return Timezone(
        tzid="Customized Time Zone",
        standard=[
            Observance(
                start=datetime.datetime(1601, 1, 1, 3, 0, 0),
                tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=2)),
                rrule=Recur(freq=Frequency.YEARLY, bymonth=[10], byday=last_sunday),
            ),
        ],
        daylight=[
            Observance(
                start=datetime.datetime(1601, 1, 1, 2, 0, 0),
                tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                rrule=Recur(freq=Frequency.YEARLY, bymonth=[3], byday=last_sunday),
            ),
        ],
    )


def test_customized_timezone_observance_offsets() -> None:
    """Resolve offsets for a "Customized Time Zone" across repeated lookups.

    The observance recurrence starts in year 1601 with an unbounded yearly rule,
    so a single timezone is queried for many datetimes spanning multiple years
    (the Office 365 scenario behind allenporter/ical#593). Each lookup must
    return the correct observance: +02:00 in summer, +01:00 in winter.
    """
    timezone = _customized_timezone()

    for year in range(2020, 2027):
        summer = timezone.get_observance(datetime.datetime(year, 7, 15, 12, 0, 0))
        winter = timezone.get_observance(datetime.datetime(year, 1, 15, 12, 0, 0))
        assert summer is not None
        assert summer.observance.tz_offset_to.offset == datetime.timedelta(hours=2)
        assert winter is not None
        assert winter.observance.tz_offset_to.offset == datetime.timedelta(hours=1)


def test_fixed_offset_observance_without_rrule() -> None:
    """Resolve the offset of an observance with neither RRULE nor RDATE.

    Its DTSTART is its only onset, as in the fixed offset VTIMEZONE built for
    Asia/Tokyo.
    """
    tz_info = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("Asia/Tokyo"))
    value = datetime.datetime(2026, 1, 15, 12, 0, 0)
    assert tz_info.utcoffset(value) == datetime.timedelta(hours=9)
    assert tz_info.tzname(value) == "JST"


def test_rdate_observance_starts_at_dtstart() -> None:
    """Resolve offsets of observances listing their onsets with RDATE.

    DTSTART is the first onset of each observance, before the RDATE ones.
    """
    timezone = Timezone(
        tzid="Custom RDATE Zone",
        standard=[
            Observance(
                start=datetime.datetime(2025, 10, 26, 3, 0, 0),
                tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=2)),
                rdate=[datetime.datetime(2026, 10, 25, 3, 0, 0)],
            ),
        ],
        daylight=[
            Observance(
                start=datetime.datetime(2025, 3, 30, 2, 0, 0),
                tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                rdate=[datetime.datetime(2026, 3, 29, 2, 0, 0)],
            ),
        ],
    )

    for value, hours in (
        (datetime.datetime(2025, 7, 15, 12, 0, 0), 2),
        (datetime.datetime(2025, 12, 15, 12, 0, 0), 1),
        (datetime.datetime(2026, 7, 15, 12, 0, 0), 2),
        (datetime.datetime(2026, 12, 15, 12, 0, 0), 1),
    ):
        observance = timezone.get_observance(value)
        assert observance is not None, value
        assert observance.observance.tz_offset_to.offset == datetime.timedelta(
            hours=hours
        )


def _rscale_timezone(daylight_start: datetime.datetime, rrule: str) -> Timezone:
    """Return a custom timezone whose daylight observance repeats with an RRULE."""
    return Timezone(
        tzid="Custom RSCALE Zone",
        standard=[
            Observance(
                start=datetime.datetime(2023, 10, 29, 3, 0, 0),
                tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=2)),
                rrule=Recur.from_rrule("FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU"),
            ),
        ],
        daylight=[
            Observance(
                start=daylight_start,
                tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                rrule=Recur.from_rrule(rrule),
            ),
        ],
    )


@pytest.mark.parametrize(
    ("daylight_start", "rrule"),
    [
        (
            datetime.datetime(2024, 3, 31, 2, 0, 0),
            "RSCALE=GREGORIAN;FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=31;SKIP=BACKWARD",
        ),
        (datetime.datetime(2024, 3, 29, 2, 0, 0), "RSCALE=HEBREW;FREQ=YEARLY"),
    ],
    ids=["gregorian-skip", "hebrew"],
)
def test_rscale_observance_repeats(
    daylight_start: datetime.datetime, rrule: str
) -> None:
    """An observance with an RSCALE rule starts again in later years."""
    timezone = _rscale_timezone(daylight_start, rrule)
    observance = timezone.get_observance(datetime.datetime(2026, 7, 15, 12, 0, 0))
    assert observance is not None
    assert observance.observance.tz_offset_to.offset == datetime.timedelta(hours=2)


def test_unknown_rscale_observance_raises() -> None:
    """An observance whose RSCALE rule cannot be expanded raises an error."""
    timezone = _rscale_timezone(
        datetime.datetime(2024, 3, 29, 2, 0, 0), "RSCALE=X-UNKNOWN;FREQ=YEARLY"
    )
    with pytest.raises(
        ValueError, match="RSCALE=X-UNKNOWN rule of a VTIMEZONE observance"
    ):
        timezone.get_observance(datetime.datetime(2026, 7, 15, 12, 0, 0))


def test_unknown_rscale_observance_fails_to_parse() -> None:
    """A calendar using a zone with an unexpandable RSCALE rule fails to parse."""
    ics = inspect.cleandoc(
        """
        BEGIN:VCALENDAR
        PRODID:-//example//EN
        VERSION:2.0
        BEGIN:VTIMEZONE
        TZID:Custom RSCALE Zone
        BEGIN:STANDARD
        DTSTART:20231029T030000
        TZOFFSETFROM:+0200
        TZOFFSETTO:+0100
        RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
        END:STANDARD
        BEGIN:DAYLIGHT
        DTSTART:20240329T020000
        TZOFFSETFROM:+0100
        TZOFFSETTO:+0200
        RRULE:RSCALE=X-UNKNOWN;FREQ=YEARLY
        END:DAYLIGHT
        END:VTIMEZONE
        BEGIN:VEVENT
        UID:event
        DTSTAMP:20240101T000000Z
        DTSTART;TZID=Custom RSCALE Zone:20260715T120000
        SUMMARY:Event
        END:VEVENT
        END:VCALENDAR
        """
    )
    with pytest.raises(
        CalendarParseError, match="RSCALE=X-UNKNOWN rule of a VTIMEZONE observance"
    ):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.benchmark(min_rounds=1, warmup=False)
def test_benchmark_get_observance_repeated_calls(benchmark: Any) -> None:
    """Benchmark get_observance on a "Customized Time Zone" embedded VTIMEZONE.

    With the observance cache, repeated lookups are O(log n) over the cached
    transitions instead of re-expanding the (year 1601) recurrence each call.
    """
    timezone = _customized_timezone()
    dts = [
        datetime.datetime(2024 + (i % 2), 1 + (i % 12), 1 + (i % 28), 12, 0, 0)
        for i in range(1000)
    ]

    def lookup() -> int:
        for dt in dts:
            timezone.get_observance(dt)
        return len(dts)

    result = benchmark(lookup)
    assert result == len(dts)


def test_calendar_deepcopy() -> None:
    """Verify that a calendar can be deepcopied cleanly through the public API."""

    ics_content = """BEGIN:VCALENDAR
PRODID:-//Example Corp//Cal//EN
VERSION:2.0
BEGIN:VTIMEZONE
TZID:Custom Time Zone
BEGIN:STANDARD
DTSTART:16010101T020000
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:event-1
SUMMARY:Test Event
DTSTART;TZID=Custom Time Zone:20241025T090000
DTEND;TZID=Custom Time Zone:20241025T100000
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics_content)
    # Trigger timeline/observance cache initialization
    events = list(calendar.timeline)
    assert len(events) == 1
    assert isinstance(events[0].dtstart, datetime.datetime)
    assert events[0].dtstart.tzinfo is not None

    # Deepcopy the calendar (which deepcopies the custom TzInfo and Timezone components)
    copied_calendar = copy.deepcopy(calendar)

    # Verify the copied calendar operates identically
    copied_events = list(copied_calendar.timeline)
    assert len(copied_events) == 1
    assert copied_events[0].summary == "Test Event"
    assert copied_events[0].dtstart == events[0].dtstart
    # Verify that the tzinfo of the copied event still works correctly
    assert isinstance(copied_events[0].dtstart, datetime.datetime)
    assert copied_events[0].dtstart.tzname() == events[0].dtstart.tzname()
    assert copied_events[0].dtstart.utcoffset() == events[0].dtstart.utcoffset()


@pytest.mark.parametrize(
    ("key", "start_wall"),
    [
        pytest.param(
            "America/Los_Angeles",
            datetime.datetime(2023, 3, 12, 0, 30),
            id="america_los_angeles_spring",
        ),
        pytest.param(
            "America/Los_Angeles",
            datetime.datetime(2023, 11, 5, 0, 0),
            id="america_los_angeles_fall",
        ),
        pytest.param(
            "Australia/Sydney",
            datetime.datetime(2024, 10, 6, 0, 30),
            id="australia_sydney_spring",
        ),
        pytest.param(
            "Australia/Sydney",
            datetime.datetime(2024, 4, 7, 1, 0),
            id="australia_sydney_fall",
        ),
        pytest.param(
            "Asia/Tokyo",
            datetime.datetime(2023, 3, 12, 0, 0),
            id="asia_tokyo_fixed",
        ),
    ],
)
def test_ics_timezone_info_fold_parity_with_zoneinfo(
    key: str,
    start_wall: datetime.datetime,
) -> None:
    """Verify IcsTimezoneInfo matches ZoneInfo for fold=0 and fold=1 across transitions."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(key))
    zi = zoneinfo.ZoneInfo(key)

    for step in range(16):
        wall_naive = start_wall + datetime.timedelta(minutes=15 * step)
        for fold in (0, 1):
            d_ics = wall_naive.replace(tzinfo=ics_tz, fold=fold)
            d_zi = wall_naive.replace(tzinfo=zi, fold=fold)
            assert d_ics.utcoffset() == d_zi.utcoffset()
            assert d_ics.dst() == d_zi.dst()
            assert d_ics.tzname() == d_zi.tzname()


def test_ics_timezone_info_pre_onset_fallback() -> None:
    """Verify lookups preceding the first VTIMEZONE transition fall back to TZOFFSETFROM."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    # First transition is 2010-03-14 02:00 EST -> 03:00 EDT
    pre = datetime.datetime(2010, 3, 14, 1, 30, tzinfo=ics_tz)
    assert (pre.utcoffset(), pre.tzname()) == (datetime.timedelta(hours=-5), "EST")


def test_ics_timezone_info_none_datetime_returns_none() -> None:
    """IcsTimezoneInfo honors datetime.tzinfo contract for dt=None."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    assert ics_tz.utcoffset(None) is None
    assert ics_tz.dst(None) is None
    assert ics_tz.tzname(None) is None


def test_ics_timezone_info_first_transition_spring_gap() -> None:
    """Verify fold=0/fold=1 disambiguation inside the first VTIMEZONE spring-forward gap."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    gap_fold0 = datetime.datetime(2010, 3, 14, 2, 30, tzinfo=ics_tz, fold=0)
    gap_fold1 = datetime.datetime(2010, 3, 14, 2, 30, tzinfo=ics_tz, fold=1)
    assert (gap_fold0.utcoffset(), gap_fold0.tzname()) == (
        datetime.timedelta(hours=-5),
        "EST",
    )
    assert (gap_fold1.utcoffset(), gap_fold1.tzname()) == (
        datetime.timedelta(hours=-4),
        "EDT",
    )


def test_custom_vtimezone_timeline_across_dst_fallback() -> None:
    """Verify Timeline & Timespan order fold=0/fold=1 events under an embedded custom VTIMEZONE."""
    ics_tz = IcsTimezoneInfo.from_timezone(_customized_timezone())
    ev_first = Event(
        summary="First (02:45+02)",
        start=datetime.datetime(2023, 10, 29, 2, 45, tzinfo=ics_tz, fold=0),
        end=datetime.datetime(2023, 10, 29, 2, 55, tzinfo=ics_tz, fold=0),
    )
    ev_second = Event(
        summary="Second (02:15+01)",
        start=datetime.datetime(2023, 10, 29, 2, 15, tzinfo=ics_tz, fold=1),
        end=datetime.datetime(2023, 10, 29, 2, 30, tzinfo=ics_tz, fold=1),
    )
    cal = Calendar(events=[ev_second, ev_first])
    tl = cal.timeline_tz(ics_tz)
    assert [e.summary for e in tl.on_date(datetime.date(2023, 10, 29))] == [
        "First (02:45+02)",
        "Second (02:15+01)",
    ]


def test_ics_timezone_info_duplicate_local_onset() -> None:
    """Verify observances sharing a local onset do not crash MergedIterator."""
    dup_tz = IcsTimezoneInfo.from_timezone(
        Timezone(
            tzid="Custom/DuplicateOnset",
            standard=[
                Observance(
                    start=datetime.datetime(2023, 1, 1, 0, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                    rdate=[datetime.datetime(2023, 10, 29, 3, 0)],
                ),
            ],
            daylight=[
                Observance(
                    start=datetime.datetime(2023, 1, 1, 0, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                    rdate=[datetime.datetime(2023, 3, 26, 2, 0)],
                ),
            ],
        )
    )
    assert datetime.datetime(2023, 7, 1, 12, 0, tzinfo=dup_tz).utcoffset() == (
        datetime.timedelta(hours=2)
    )


def test_ics_timezone_info_inverted_local_utc_transition_order() -> None:
    """Verify closely-spaced transitions whose local order inverts their UTC order."""
    # T1: 02:00+02 -> +01 at 00:00Z; T2: 01:30+01 -> +03 at 00:30Z
    inverted_tz = IcsTimezoneInfo.from_timezone(
        Timezone(
            tzid="Custom/InvertedUtcOrder",
            standard=[
                Observance(
                    start=datetime.datetime(2023, 1, 1, 2, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=2)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                    tz_name=["T1"],
                ),
                Observance(
                    start=datetime.datetime(2023, 1, 1, 1, 30),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=3)),
                    tz_name=["T2"],
                ),
            ],
            daylight=[
                Observance(
                    start=datetime.datetime(2023, 6, 1, 2, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=3)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                    tz_name=["DST"],
                ),
            ],
        )
    )
    # 01:15 occurs twice: fold=0 in DST (+02) and fold=1 in T1 (+01)
    t_fold0 = datetime.datetime(2023, 1, 1, 1, 15, tzinfo=inverted_tz, fold=0)
    t_fold1 = datetime.datetime(2023, 1, 1, 1, 15, tzinfo=inverted_tz, fold=1)
    assert (t_fold0.utcoffset(), t_fold0.tzname()) == (
        datetime.timedelta(hours=2),
        "DST",
    )
    assert (t_fold1.utcoffset(), t_fold1.tzname()) == (
        datetime.timedelta(hours=1),
        "T1",
    )
    # Months later, T2 (+03) remains active
    later = datetime.datetime(2023, 3, 1, 12, 0, tzinfo=inverted_tz)
    assert (later.utcoffset(), later.tzname()) == (datetime.timedelta(hours=3), "T2")


def test_ics_timezone_info_extreme_datetime_bounds() -> None:
    """Verify sentinel datetime.min/datetime.max onsets do not raise OverflowError."""
    bounds_tz = IcsTimezoneInfo.from_timezone(
        Timezone(
            tzid="Custom/Bounds",
            standard=[
                Observance(
                    start=datetime.datetime(1, 1, 1, 0, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=2)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                    tz_name=["MIN"],
                ),
            ],
            daylight=[
                Observance(
                    start=datetime.datetime(9999, 12, 31, 23, 30),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=-5)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=-4)),
                    tz_name=["MAX"],
                ),
            ],
        )
    )
    assert datetime.datetime(
        1, 1, 1, 0, 0, tzinfo=bounds_tz, fold=1
    ).utcoffset() == datetime.timedelta(hours=1)
    assert datetime.datetime(
        9999, 12, 31, 23, 45, tzinfo=bounds_tz, fold=0
    ).utcoffset() == datetime.timedelta(hours=1)


def test_ics_timezone_info_prior_fallback_prefers_opposite_type() -> None:
    """Verify pre-onset fallback prefers DAYLIGHT over STANDARD before a STANDARD onset."""
    multi_tz = IcsTimezoneInfo.from_timezone(
        Timezone(
            tzid="Custom/PriorPreference",
            standard=[
                Observance(
                    start=datetime.datetime(2020, 10, 25, 3, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=2)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=1)),
                    tz_name=["STD1"],
                ),
                Observance(
                    start=datetime.datetime(2025, 1, 1, 0, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                    tz_name=["STD2"],
                ),
            ],
            daylight=[
                Observance(
                    start=datetime.datetime(2021, 3, 28, 2, 0),
                    tz_offset_from=UtcOffset(datetime.timedelta(hours=1)),
                    tz_offset_to=UtcOffset(datetime.timedelta(hours=2)),
                    tz_name=["DST2"],
                ),
            ],
        )
    )
    pre_first = datetime.datetime(2020, 6, 1, 12, 0, tzinfo=multi_tz)
    assert pre_first.utcoffset() == datetime.timedelta(hours=2)
    assert pre_first.tzname() == "DST2"
    assert pre_first.dst() == datetime.timedelta(hours=1)


@pytest.mark.parametrize(
    ("key", "start_utc"),
    [
        pytest.param(
            "America/Los_Angeles",
            datetime.datetime(2023, 3, 12, 8, 30, tzinfo=datetime.UTC),
            id="america_los_angeles_spring",
        ),
        pytest.param(
            "America/Los_Angeles",
            datetime.datetime(2023, 11, 5, 7, 30, tzinfo=datetime.UTC),
            id="america_los_angeles_fall",
        ),
        pytest.param(
            "America/New_York",
            datetime.datetime(2026, 3, 8, 6, 0, tzinfo=datetime.UTC),
            id="america_new_york_spring",
        ),
        pytest.param(
            "America/New_York",
            datetime.datetime(2026, 11, 1, 4, 30, tzinfo=datetime.UTC),
            id="america_new_york_fall",
        ),
        pytest.param(
            "Australia/Sydney",
            datetime.datetime(2024, 10, 5, 15, 0, tzinfo=datetime.UTC),
            id="australia_sydney_spring",
        ),
        pytest.param(
            "Australia/Sydney",
            datetime.datetime(2024, 4, 6, 14, 30, tzinfo=datetime.UTC),
            id="australia_sydney_fall",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime.datetime(2026, 10, 3, 14, 30, tzinfo=datetime.UTC),
            id="australia_lord_howe_spring_30m",
        ),
        pytest.param(
            "Asia/Tokyo",
            datetime.datetime(2023, 3, 12, 0, 0, tzinfo=datetime.UTC),
            id="asia_tokyo_fixed",
        ),
    ],
)
def test_ics_timezone_info_fromutc_parity_with_zoneinfo(
    key: str,
    start_utc: datetime.datetime,
) -> None:
    """Verify IcsTimezoneInfo.fromutc matches ZoneInfo across DST transitions."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(key))
    zi = zoneinfo.ZoneInfo(key)

    for step in range(16):
        utc_dt = start_utc + datetime.timedelta(minutes=15 * step)
        local_ics = utc_dt.astimezone(ics_tz)
        local_zi = utc_dt.astimezone(zi)
        assert local_ics.replace(tzinfo=None) == local_zi.replace(tzinfo=None)
        assert local_ics.fold == local_zi.fold
        assert local_ics.utcoffset() == local_zi.utcoffset()
        assert local_ics.astimezone(datetime.UTC) == utc_dt


def test_ics_timezone_info_fromutc_pre_onset() -> None:
    """Verify fromutc falls back to TZOFFSETFROM before the earliest transition."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    pre_utc = datetime.datetime(2010, 3, 14, 6, 30, tzinfo=datetime.UTC)
    pre_local = pre_utc.astimezone(ics_tz)
    assert pre_local == datetime.datetime(2010, 3, 14, 1, 30, tzinfo=ics_tz, fold=0)
    assert pre_local.fold == 0


def test_ics_timezone_info_fromutc_spring_gap_roundtrip() -> None:
    """Verify a non-existent spring-forward gap resolves forward across UTC roundtrip."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    gap = datetime.datetime(2026, 3, 8, 2, 30, tzinfo=ics_tz)
    resolved = gap.astimezone(datetime.UTC).astimezone(ics_tz)
    assert resolved == datetime.datetime(2026, 3, 8, 3, 30, tzinfo=ics_tz, fold=0)
    assert resolved.utcoffset() == datetime.timedelta(hours=-4)


def test_ics_timezone_info_fromutc_fallback_fold1_roundtrip() -> None:
    """Verify an ambiguous fall-back fold=1 datetime preserves fold=1 across UTC."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ics_tz, fold=1)
    rt_fold1 = fold1.astimezone(datetime.UTC).astimezone(ics_tz)
    assert rt_fold1.replace(tzinfo=None) == datetime.datetime(2026, 11, 1, 1, 30)
    assert rt_fold1.fold == 1
    assert rt_fold1.utcoffset() == datetime.timedelta(hours=-5)


def test_ics_timezone_info_fromutc_rejects_non_datetime() -> None:
    """Verify fromutc raises TypeError for non-datetime arguments."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    with pytest.raises(TypeError, match="datetime"):
        ics_tz.fromutc(cast(Any, "2026-03-08T07:30:00Z"))


def test_ics_timezone_info_fromutc_rejects_mismatched_tzinfo() -> None:
    """Verify fromutc raises ValueError when dt.tzinfo is not self."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif("America/New_York"))
    with pytest.raises(ValueError, match="tzinfo"):
        ics_tz.fromutc(datetime.datetime(2026, 3, 8, 7, 30, tzinfo=datetime.UTC))


# Probe far-future dates so every zone (including Morocco's Ramadan table) is in
# its POSIX TZ footer regime rather than historical/table-only transitions.
_VTIMEZONE_FIDELITY_SAMPLE_DATES = (
    datetime.datetime(2090, 1, 15, 12, 0),
    datetime.datetime(2090, 7, 15, 12, 0),
)
_ALL_IANA_ZONES = sorted(zoneinfo.available_timezones() - {"localtime"})


@functools.cache
def _cached_from_tzif(tz_id: str) -> Timezone:
    """Build a VTIMEZONE from tzdata once per IANA zone across fidelity sweeps."""
    return Timezone.from_tzif(tz_id)


@functools.cache
def _cached_ics_timezoneinfo(tz_id: str) -> IcsTimezoneInfo:
    """Build an IcsTimezoneInfo once per IANA zone across fidelity sweeps."""
    return IcsTimezoneInfo.from_timezone(_cached_from_tzif(tz_id))


@pytest.fixture(name="tzdata_zoneinfo", scope="module")
def tzdata_zoneinfo_fixture() -> Generator[None, None, None]:
    """Point stdlib ZoneInfo at the tzdata package (matching Timezone.from_tzif)."""
    original_tzpath = zoneinfo.TZPATH
    zoneinfo.reset_tzpath(())
    zoneinfo.ZoneInfo.clear_cache()
    try:
        yield
    finally:
        zoneinfo.reset_tzpath(original_tzpath)
        zoneinfo.ZoneInfo.clear_cache()


@pytest.mark.parametrize("tz_id", _ALL_IANA_ZONES)
def test_from_tzif_vtimezone_offset_fidelity(
    tz_id: str,
    tzdata_zoneinfo: None,
) -> None:
    """Invariant: Timezone.from_tzif matches ZoneInfo utcoffset across every IANA zone."""
    ics_tz = _cached_ics_timezoneinfo(tz_id)
    zi = zoneinfo.ZoneInfo(tz_id)
    mismatches = [
        (probe, ics_tz.utcoffset(probe), zi.utcoffset(probe))
        for dt in _VTIMEZONE_FIDELITY_SAMPLE_DATES
        for fold in (0, 1)
        if ics_tz.utcoffset(probe := dt.replace(fold=fold)) != zi.utcoffset(probe)
    ]
    assert mismatches == []


@pytest.mark.parametrize("tz_id", _ALL_IANA_ZONES)
def test_from_tzif_vtimezone_transition_parity_with_zoneinfo(
    tz_id: str,
    tzdata_zoneinfo: None,
) -> None:
    """Verify Timezone.from_tzif matches ZoneInfo around every DST transition."""
    result = timezoneinfo.read(tz_id)
    assert result.rule is not None
    ics_tz = _cached_ics_timezoneinfo(tz_id)
    zi = zoneinfo.ZoneInfo(tz_id)

    mismatches: list[
        tuple[str, int, datetime.timedelta | None, datetime.timedelta | None]
    ] = []
    for rule_date in (result.rule.dst_start, result.rule.dst_end):
        if not isinstance(rule_date, tz_rule.RuleDate):
            continue
        # Test both a regular year (2090) and a year where Oct 31 is Thursday (2097)
        # to cover month-boundary transitions like Africa/Cairo's M10.5.4/24.
        for year in (2090, 2097):
            trans_local = next(iter(rule_date.as_rrule(datetime.datetime(year, 1, 1))))
            for delta_m in (-60, -1, 0, 1, 30, 60, 120):
                wall = trans_local + datetime.timedelta(minutes=delta_m)
                for fold in (0, 1):
                    probe = wall.replace(fold=fold)
                    if ics_tz.utcoffset(probe) != zi.utcoffset(probe):
                        mismatches.append(
                            (
                                wall.isoformat(),
                                fold,
                                ics_tz.utcoffset(probe),
                                zi.utcoffset(probe),
                            )
                        )
    assert mismatches == [], f"{tz_id} transition mismatches: {mismatches[:5]}"


@pytest.mark.parametrize("tz_id", _ALL_IANA_ZONES)
def test_from_tzif_vtimezone_observance_offset_consistency(tz_id: str) -> None:
    """Invariant: STANDARD TZOFFSETFROM matches DAYLIGHT TZOFFSETTO across every IANA zone."""
    vtz = _cached_from_tzif(tz_id)
    if vtz.standard and vtz.daylight:
        assert (
            vtz.standard[0].tz_offset_from.offset == vtz.daylight[0].tz_offset_to.offset
        )


@pytest.mark.xfail(
    strict=True,
    reason="Timezone.from_tzif emits only the current POSIX TZ rule from 2010, omitting historical TZif transitions",
)
@pytest.mark.parametrize(
    ("tz_id", "probe"),
    [
        pytest.param(
            "America/Mexico_City",
            datetime.datetime(2021, 7, 15, 12, 0),
            id="mexico-city-pre-2022-dst",
        ),
        pytest.param(
            "America/Sao_Paulo",
            datetime.datetime(2018, 1, 15, 12, 0),
            id="sao-paulo-pre-2019-dst",
        ),
    ],
)
def test_from_tzif_historical_transition_fidelity(
    tz_id: str,
    probe: datetime.datetime,
) -> None:
    """Historical dates after 2010 should match ZoneInfo before DST rule changes."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_id))
    zi = zoneinfo.ZoneInfo(tz_id)
    assert ics_tz.utcoffset(probe) == zi.utcoffset(probe)


def _build_calendar_pair_from_ics(
    iana_tz: str,
    custom_tz: str,
    vevent_template: str,
) -> tuple[Calendar, Calendar]:
    """Parse matching IANA (ZoneInfo) and custom VTIMEZONE (IcsTimezoneInfo) calendars."""
    vtz_iana = Timezone.from_tzif(iana_tz)
    vtz_custom = vtz_iana.model_copy(update={"tz_id": custom_tz})
    ics_iana = IcsCalendarStream.calendar_to_ics(
        Calendar(timezones=[vtz_iana])
    ).replace("END:VCALENDAR", f"{vevent_template.format(tz=iana_tz)}\nEND:VCALENDAR")
    ics_custom = IcsCalendarStream.calendar_to_ics(
        Calendar(timezones=[vtz_custom])
    ).replace("END:VCALENDAR", f"{vevent_template.format(tz=custom_tz)}\nEND:VCALENDAR")
    cal_iana = IcsCalendarStream.calendar_from_ics(ics_iana)
    cal_custom = IcsCalendarStream.calendar_from_ics(ics_custom)
    assert isinstance(cal_custom.events[0].dtstart, datetime.datetime)
    assert isinstance(cal_custom.events[0].dtstart.tzinfo, IcsTimezoneInfo)
    return cal_iana, cal_custom


def _timeline_snapshot(cal: Calendar) -> list[tuple[str, int, str, int, str | None]]:
    """Return canonical (start_iso, start_fold, end_iso, end_fold, summary) tuples."""
    result: list[tuple[str, int, str, int, str | None]] = []
    for event in cal.timeline:
        assert isinstance(event.start, datetime.datetime)
        assert isinstance(event.end, datetime.datetime)
        result.append(
            (
                event.start.isoformat(),
                event.start.fold,
                event.end.isoformat(),
                event.end.fold,
                event.summary,
            )
        )
    return result


@pytest.mark.parametrize(
    ("iana_tz", "custom_tz", "dtstart_str", "dtend_str"),
    [
        pytest.param(
            "America/New_York",
            "Custom/New_York",
            "20260307T023000",
            "20260307T033000",
            id="ny-1h-gap",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            "Custom/Lord_Howe",
            "20261003T021500",
            "20261003T031500",
            id="lord-howe-30m-gap",
        ),
    ],
)
def test_custom_vtimezone_spring_forward_gap_timeline_parity(
    iana_tz: str,
    custom_tz: str,
    dtstart_str: str,
    dtend_str: str,
) -> None:
    """Custom VTIMEZONE matches ZoneInfo on spring-forward DST gap resolution."""
    vevent = (
        "BEGIN:VEVENT\n"
        "UID:gap-1\n"
        "DTSTAMP:20260101T000000Z\n"
        f"DTSTART;TZID={{tz}}:{dtstart_str}\n"
        f"DTEND;TZID={{tz}}:{dtend_str}\n"
        "RRULE:FREQ=DAILY;COUNT=3\n"
        "SUMMARY:Gap\n"
        "END:VEVENT"
    )
    cal_iana, cal_custom = _build_calendar_pair_from_ics(iana_tz, custom_tz, vevent)
    assert _timeline_snapshot(cal_custom) == _timeline_snapshot(cal_iana)
    rt_custom = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal_custom)
    )
    assert _timeline_snapshot(rt_custom) == _timeline_snapshot(cal_iana)


def test_custom_vtimezone_hourly_fallback_timeline_parity() -> None:
    """Custom VTIMEZONE matches ZoneInfo on pure FREQ=HOURLY across DST fall-back."""
    vevent = (
        "BEGIN:VEVENT\n"
        "UID:hourly-fb\n"
        "DTSTAMP:20260101T000000Z\n"
        "DTSTART;TZID={tz}:20261101T003000\n"
        "DTEND;TZID={tz}:20261101T010000\n"
        "RRULE:FREQ=HOURLY;COUNT=4\n"
        "SUMMARY:Hourly\n"
        "END:VEVENT"
    )
    cal_iana, cal_custom = _build_calendar_pair_from_ics(
        "America/New_York", "Custom/New_York", vevent
    )
    assert _timeline_snapshot(cal_custom) == _timeline_snapshot(cal_iana)
    rt_custom = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal_custom)
    )
    assert _timeline_snapshot(rt_custom) == _timeline_snapshot(cal_iana)


def test_custom_vtimezone_duration_dst_timeline_parity() -> None:
    """Custom VTIMEZONE matches ZoneInfo on DURATION events across spring-forward."""
    vevent = (
        "BEGIN:VEVENT\n"
        "UID:dur-dst\n"
        "DTSTAMP:20260101T000000Z\n"
        "DTSTART;TZID={tz}:20260307T013000\n"
        "DURATION:PT2H\n"
        "RRULE:FREQ=DAILY;COUNT=3\n"
        "SUMMARY:Dur\n"
        "END:VEVENT"
    )
    cal_iana, cal_custom = _build_calendar_pair_from_ics(
        "America/New_York", "Custom/New_York", vevent
    )
    assert _timeline_snapshot(cal_custom) == _timeline_snapshot(cal_iana)
    rt_custom = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal_custom)
    )
    assert _timeline_snapshot(rt_custom) == _timeline_snapshot(cal_iana)


def test_custom_vtimezone_store_edit_and_delete_parity() -> None:
    """Custom VTIMEZONE matches ZoneInfo across EventStore edits, splits, and round-trip."""
    vevent = (
        "BEGIN:VEVENT\n"
        "UID:store-fb\n"
        "DTSTAMP:20260101T000000Z\n"
        "DTSTART;TZID={tz}:20261101T003000\n"
        "DTEND;TZID={tz}:20261101T010000\n"
        "RRULE:FREQ=HOURLY;COUNT=4\n"
        "SUMMARY:Hourly\n"
        "END:VEVENT"
    )
    cal_iana, cal_custom = _build_calendar_pair_from_ics(
        "America/New_York", "Custom/New_York", vevent
    )
    for cal in (cal_iana, cal_custom):
        store = EventStore(cal)
        # Edit the first 01:30 occurrence (fold=0)
        store.edit(
            "store-fb",
            Event(summary="EditedFold0"),
            recurrence_id="20261101T013000",
        )
        # Split THIS_AND_FUTURE at the second 01:30 occurrence (fold=1, 06:30Z)
        store.edit(
            "store-fb",
            Event(summary="SplitFold1"),
            recurrence_id="20261101T063000Z",
            recurrence_range=Range.THIS_AND_FUTURE,
        )
    assert _timeline_snapshot(cal_custom) == _timeline_snapshot(cal_iana)
    rt_custom = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(cal_custom)
    )
    # Round-trip converts ambiguous fold=1 DTSTART to UTC per DateTimeEncoder,
    # so compare UTC instants across round-trip.
    assert [
        (e.start_datetime, e.end_datetime, e.summary) for e in rt_custom.timeline
    ] == [(e.start_datetime, e.end_datetime, e.summary) for e in cal_iana.timeline]


def test_from_tzif_dublin_and_azores() -> None:
    """Verify Timezone.from_tzif handles 0 DST offsets for Europe/Dublin and Atlantic/Azores."""
    dublin_tz = Timezone.from_tzif("Europe/Dublin")
    dublin_info = IcsTimezoneInfo.from_timezone(dublin_tz)
    assert dublin_info.utcoffset(
        datetime.datetime(2024, 1, 15, 12, 0)
    ) == datetime.timedelta(hours=0)
    assert dublin_info.utcoffset(
        datetime.datetime(2024, 7, 15, 12, 0)
    ) == datetime.timedelta(hours=1)

    azores_tz = Timezone.from_tzif("Atlantic/Azores")
    azores_info = IcsTimezoneInfo.from_timezone(azores_tz)
    assert azores_info.utcoffset(
        datetime.datetime(2024, 1, 15, 12, 0)
    ) == datetime.timedelta(hours=-1)
    assert azores_info.utcoffset(
        datetime.datetime(2024, 7, 15, 12, 0)
    ) == datetime.timedelta(hours=0)


@pytest.mark.parametrize(
    (
        "tz_id",
        "std_offset_str",
        "dst_offset_str",
        "std_offset",
        "dst_offset",
        "std_name",
        "dst_name",
        "until_utc",
    ),
    [
        pytest.param(
            "Custom/Historical_Eastern",
            "-0500",
            "-0400",
            datetime.timedelta(hours=-5),
            datetime.timedelta(hours=-4),
            "EST",
            "EDT",
            "19730429T070000Z",  # 02:00 local at TZOFFSETFROM=-0500
            id="negative-offset-eastern",
        ),
        pytest.param(
            "Custom/Historical_London",
            "+0000",
            "+0100",
            datetime.timedelta(hours=0),
            datetime.timedelta(hours=1),
            "GMT",
            "BST",
            "19730429T020000Z",  # 02:00 local at TZOFFSETFROM=+0000
            id="zero-offset-london",
        ),
        pytest.param(
            "Custom/Historical_Berlin",
            "+0100",
            "+0200",
            datetime.timedelta(hours=1),
            datetime.timedelta(hours=2),
            "CET",
            "CEST",
            "19730429T010000Z",  # 02:00 local at TZOFFSETFROM=+0100
            id="positive-offset-berlin",
        ),
    ],
)
def test_vtimezone_rrule_with_utc_until_invariant(
    tz_id: str,
    std_offset_str: str,
    dst_offset_str: str,
    std_offset: datetime.timedelta,
    dst_offset: datetime.timedelta,
    std_name: str,
    dst_name: str,
    until_utc: str,
) -> None:
    """Invariant (RFC 5545 §3.6.5, lines 3781-3789): VTIMEZONE RRULE UTC UNTIL.

    RFC 5545 Section 3.6.5:
      * If observance is known to have an effective end date, the "UNTIL"
        recurrence rule parameter MUST be used to specify the last valid onset
        of this observance (i.e., the UNTIL DATE-TIME will be equal to the last
        instance generated by the recurrence pattern).  It MUST be specified in
        UTC time.
      * The "DTSTART" and the "TZOFFSETFROM" properties MUST be used when
        generating the onset DATE-TIME values (instances) from the "RRULE".

    Verifies across negative, zero, and positive TZOFFSETFROM values that:
    1. The onset equal to UNTIL is included (inclusive boundary).
    2. After UNTIL, the observance no longer recurs.
    3. ICS serialization preserves the original UTC UNTIL value.
    """
    ics_content = f"""BEGIN:VCALENDAR
PRODID:-//Example Corp//Cal//EN
VERSION:2.0
BEGIN:VTIMEZONE
TZID:{tz_id}
BEGIN:DAYLIGHT
DTSTART:19670430T020000
RRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=-1SU;UNTIL={until_utc}
TZOFFSETFROM:{std_offset_str}
TZOFFSETTO:{dst_offset_str}
TZNAME:{dst_name}
END:DAYLIGHT
BEGIN:STANDARD
DTSTART:19671029T020000
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
TZOFFSETFROM:{dst_offset_str}
TZOFFSETTO:{std_offset_str}
TZNAME:{std_name}
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:event-hist
SUMMARY:Historical Event
DTSTART;TZID={tz_id}:19730429T120000
DTEND;TZID={tz_id}:19730429T130000
END:VEVENT
END:VCALENDAR"""

    calendar = IcsCalendarStream.calendar_from_ics(ics_content)
    assert len(calendar.events) == 1
    ev = calendar.events[0]
    assert isinstance(ev.dtstart, datetime.datetime)
    # 1. Exact UNTIL year (1973-04-29) is included in DAYLIGHT.
    assert ev.dtstart.utcoffset() == dst_offset
    assert ev.dtstart.tzname() == dst_name
    # 2. After UNTIL, DAYLIGHT no longer recurs in 1974 (stays in STANDARD).
    tz_info = IcsTimezoneInfo.from_timezone(calendar.timezones[0])
    after_until = datetime.datetime(1974, 7, 15, 12, 0)
    assert tz_info.utcoffset(after_until) == std_offset
    assert tz_info.tzname(after_until) == std_name
    # 3. Serialization preserves the original UTC UNTIL value.
    serialized = IcsCalendarStream.calendar_to_ics(calendar)
    assert f"UNTIL={until_utc}" in serialized


def test_observance_requires_dtstart() -> None:
    """Observance requires dtstart per RFC 5545 §3.6.5."""
    with pytest.raises(
        CalendarParseError, match="OBSERVANCE component: Field required"
    ) as exc_info:
        Observance.model_validate(
            {
                "tzoffsetfrom": UtcOffset(datetime.timedelta(hours=-5)),
                "tzoffsetto": UtcOffset(datetime.timedelta(hours=-4)),
            }
        )
    assert exc_info.value.detailed_error is not None
    assert "dtstart" in exc_info.value.detailed_error


def test_observance_missing_dtstart_in_ics_raises() -> None:
    """Parsing a VTIMEZONE STANDARD block without DTSTART raises CalendarParseError."""
    ics_content = """BEGIN:VCALENDAR
PRODID:-//Test//EN
VERSION:2.0
BEGIN:VTIMEZONE
TZID:Custom/MissingStart
BEGIN:STANDARD
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
END:STANDARD
END:VTIMEZONE
END:VCALENDAR"""
    with pytest.raises(
        CalendarParseError, match="OBSERVANCE component: Field required"
    ) as exc_info:
        IcsCalendarStream.calendar_from_ics(ics_content)
    assert exc_info.value.detailed_error is not None
    assert "dtstart" in exc_info.value.detailed_error


def test_from_tzinfo_iana_and_custom_ics_timezone() -> None:
    """Timezone.from_tzinfo builds from IANA ZoneInfo and deep-copies IcsTimezoneInfo."""
    ny = Timezone.from_tzinfo(zoneinfo.ZoneInfo("America/New_York"))
    assert ny.tz_id == "America/New_York"

    custom = _customized_timezone()
    copied = Timezone.from_tzinfo(IcsTimezoneInfo.from_timezone(custom))
    assert copied.tz_id == custom.tz_id
    assert copied is not custom
    assert copied.standard is not custom.standard


@pytest.mark.parametrize(
    ("tzinfo", "match"),
    [
        (
            datetime.timezone(datetime.timedelta(hours=-5)),
            r"Fixed-offset datetime\.timezone \(UTC-05:00\) is not supported",
        ),
        (
            datetime.UTC,
            r"Fixed-offset datetime\.timezone \(UTC\) is not supported",
        ),
        (
            IcsTimezoneInfo.from_timezone(
                Timezone(
                    tzid=" ",
                    standard=[
                        Observance(
                            dtstart=datetime.datetime(2020, 1, 1, 0, 0),
                            tzoffsetfrom=UtcOffset(datetime.timedelta(0)),
                            tzoffsetto=UtcOffset(datetime.timedelta(0)),
                        )
                    ],
                )
            ),
            r"TZID cannot be empty or contain control characters",
        ),
    ],
    ids=["fixed_offset", "utc", "blank_tzid"],
)
def test_from_tzinfo_rejects_invalid_timezones(
    tzinfo: datetime.tzinfo,
    match: str,
) -> None:
    """Timezone.from_tzinfo raises TimezoneInfoError for unsupported tzinfo values."""
    with pytest.raises(TimezoneInfoError, match=match):
        Timezone.from_tzinfo(tzinfo)


@pytest.mark.parametrize("deep", [False, True], ids=["shallow", "deep"])
def test_timezone_model_copy_resets_cache(deep: bool) -> None:
    """model_copy does not alias the original timezone's observance cache."""
    tz = Timezone.from_tzif("Asia/Tokyo")
    probe = datetime.datetime(2024, 1, 15, 12, 0)
    assert tz.get_observance(probe) is not None
    orig_cache = tz._year_transitions
    assert 2024 in orig_cache

    copied = tz.model_copy(deep=deep)
    assert copied._year_transitions == {}
    assert tz._year_transitions is orig_cache

    copied_obs = copied.get_observance(probe)
    assert copied_obs is not None
    assert copied_obs.observance.tz_offset_to.offset == datetime.timedelta(hours=9)
    assert 2024 in copied._year_transitions
    assert copied._year_transitions is not orig_cache


def test_timezone_copy_resets_cache() -> None:
    """copy.copy clears the observance cache so reassigned observances take effect."""
    tz = Timezone.from_tzif("Asia/Tokyo")
    probe = datetime.datetime(2024, 1, 15, 12, 0)
    assert tz.get_observance(probe) is not None
    orig_cache = tz._year_transitions
    assert 2024 in orig_cache

    copied = copy.copy(tz)
    assert copied._year_transitions == {}
    assert tz._year_transitions is orig_cache

    copied.standard = [
        Observance(
            dtstart=datetime.datetime(2010, 1, 1, 0, 0),
            tzoffsetfrom=UtcOffset(datetime.timedelta(hours=5)),
            tzoffsetto=UtcOffset(datetime.timedelta(hours=5)),
        )
    ]
    assert IcsTimezoneInfo.from_timezone(copied).utcoffset(probe) == datetime.timedelta(
        hours=5
    )
    assert IcsTimezoneInfo.from_timezone(tz).utcoffset(probe) == datetime.timedelta(
        hours=9
    )


@pytest.mark.parametrize("deep", [False, True], ids=["shallow", "deep"])
def test_timezone_model_copy_update_standard_rebuilds_observances(deep: bool) -> None:
    """model_copy(update={'standard': ...}) rebuilds offsets from the updated standard."""
    tz = Timezone.from_tzif("Asia/Tokyo")
    probe = datetime.datetime(2024, 1, 15, 12, 0)
    assert tz.get_observance(probe) is not None
    orig_cache = tz._year_transitions
    assert 2024 in orig_cache

    new_standard = [
        Observance(
            dtstart=datetime.datetime(2010, 1, 1, 0, 0),
            tzoffsetfrom=UtcOffset(datetime.timedelta(hours=5)),
            tzoffsetto=UtcOffset(datetime.timedelta(hours=5)),
        )
    ]
    copied = tz.model_copy(update={"standard": new_standard}, deep=deep)
    assert copied._year_transitions == {}
    assert tz._year_transitions is orig_cache

    copied_tzinfo = IcsTimezoneInfo.from_timezone(copied)
    assert copied_tzinfo.utcoffset(probe) == datetime.timedelta(hours=5)
    assert datetime.datetime(2024, 1, 15, 12, 0, tzinfo=datetime.UTC).astimezone(
        copied_tzinfo
    ).utcoffset() == datetime.timedelta(hours=5)
    assert IcsTimezoneInfo.from_timezone(tz).utcoffset(probe) == datetime.timedelta(
        hours=9
    )


@pytest.mark.parametrize("deep", [False, True], ids=["shallow", "deep"])
def test_timezone_model_copy_update_daylight_rebuilds_observances(deep: bool) -> None:
    """model_copy(update={'daylight': ...}) rebuilds offsets from the updated daylight."""
    tz = Timezone.from_tzif("America/New_York")
    summer_probe = datetime.datetime(2024, 7, 15, 12, 0)
    assert tz.get_observance(summer_probe) is not None
    orig_cache = tz._year_transitions
    assert 2024 in orig_cache

    new_daylight = [
        tz.daylight[0].model_copy(
            update={"tz_offset_to": UtcOffset(datetime.timedelta(hours=-3))}
        )
    ]
    copied = tz.model_copy(update={"daylight": new_daylight}, deep=deep)
    assert copied._year_transitions == {}
    assert tz._year_transitions is orig_cache

    assert IcsTimezoneInfo.from_timezone(copied).utcoffset(
        summer_probe
    ) == datetime.timedelta(hours=-3)
    assert IcsTimezoneInfo.from_timezone(tz).utcoffset(
        summer_probe
    ) == datetime.timedelta(hours=-4)


def test_observance_model_validate_accepts_start_alias() -> None:
    """Observance.model_validate accepts 'start' and serializes back as DTSTART."""
    dtstart = datetime.datetime(2024, 1, 1, 2, 0)
    obs = Observance.model_validate(
        {
            "start": dtstart,
            "tzoffsetfrom": UtcOffset(datetime.timedelta(hours=-4)),
            "tzoffsetto": UtcOffset(datetime.timedelta(hours=-5)),
        }
    )
    assert obs.dtstart == dtstart
    assert obs.start_datetime == dtstart
    encoded = obs.__encode_component__("STANDARD")
    assert any(prop.name == "dtstart" for prop in encoded.properties)


def test_observance_dtstart_takes_precedence_over_start_alias() -> None:
    """When both dtstart and start are supplied, dtstart wins."""
    dtstart = datetime.datetime(2024, 1, 1, 2, 0)
    start = datetime.datetime(2024, 6, 1, 2, 0)
    obs = Observance.model_validate(
        {
            "start": start,
            "dtstart": dtstart,
            "tzoffsetfrom": UtcOffset(datetime.timedelta(hours=-4)),
            "tzoffsetto": UtcOffset(datetime.timedelta(hours=-5)),
        }
    )
    assert obs.dtstart == dtstart


def test_timezone_equality_ignores_observance_cache() -> None:
    """Populating the internal observance cache does not affect Timezone equality."""
    tz1 = Timezone.from_tzif("America/New_York")
    tz2 = Timezone.from_tzif("America/New_York")
    assert tz1 == tz2

    assert tz1.get_observance(datetime.datetime(2026, 7, 15, 12, 0)) is not None
    assert 2026 in tz1._year_transitions
    assert tz2._year_transitions == {}
    assert tz1 == tz2
    assert tz2 == tz1


def _custom_timezone(tz_id: str = "X-Test/Custom-Zone") -> Timezone:
    """Build a synthetic VTIMEZONE with annual standard and daylight observances."""
    return Timezone(
        tzid=tz_id,
        standard=[
            Observance(
                dtstart=datetime.datetime(2020, 11, 1, 2, 0),
                tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-4)),
                tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-5)),
                rrule=Recur.from_rrule("FREQ=YEARLY;BYMONTH=11;BYDAY=1SU"),
                tzname=["CSTX"],
            )
        ],
        daylight=[
            Observance(
                dtstart=datetime.datetime(2020, 3, 8, 2, 0),
                tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
                tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
                rrule=Recur.from_rrule("FREQ=YEARLY;BYMONTH=3;BYDAY=2SU"),
                tzname=["CDTX"],
            )
        ],
    )


def test_get_observance_rejects_aware_datetime() -> None:
    """`Timezone.get_observance` requires a naive local wall-clock datetime."""
    tz = Timezone.from_tzinfo(zoneinfo.ZoneInfo("America/New_York"))
    with pytest.raises(ValueError, match="local time"):
        tz.get_observance(datetime.datetime(2026, 6, 1, 12, 0, tzinfo=datetime.UTC))


def test_from_tzinfo_returns_independent_copy_for_ics_timezone_info() -> None:
    """`Timezone.from_tzinfo` deep-copies an `IcsTimezoneInfo`'s backing `Timezone`."""
    original = _custom_timezone()
    ics_tz = IcsTimezoneInfo.from_timezone(original)

    copied = Timezone.from_tzinfo(ics_tz)
    assert copied == original
    assert copied is not original

    copied.standard[0].tz_name.append("MUTATED")
    assert original.standard[0].tz_name == ["CSTX"]


def test_from_tzinfo_rejects_fixed_offset() -> None:
    """`Timezone.from_tzinfo` rejects fixed-offset `datetime.timezone`."""
    with pytest.raises(TimezoneInfoError, match="Fixed-offset"):
        Timezone.from_tzinfo(datetime.timezone(datetime.timedelta(hours=2)))


def test_observance_start_datetime_and_as_ruleset_utc_until_conversion() -> None:
    """`Observance.start_datetime` exposes `dtstart` and `as_ruleset` converts UTC UNTIL."""
    obs = Observance(
        dtstart=datetime.datetime(2024, 3, 10, 2, 0),
        tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
        tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
        rrule=Recur.from_rrule(
            "FREQ=YEARLY;BYMONTH=3;BYDAY=2SU;UNTIL=20260308T070000Z"
        ),
        rdate=[datetime.datetime(2025, 4, 1, 2, 0)],
        tzname=["EDT"],
    )

    assert obs.start_datetime == datetime.datetime(2024, 3, 10, 2, 0)
    onsets = list(obs.as_ruleset())
    assert onsets == [
        datetime.datetime(2024, 3, 10, 2, 0),
        datetime.datetime(2025, 3, 9, 2, 0),
        datetime.datetime(2025, 4, 1, 2, 0),
        datetime.datetime(2026, 3, 8, 2, 0),
    ]


def test_observance_rejects_aware_dtstart_and_rdate() -> None:
    """RFC 5545 §3.6.5 requires VTIMEZONE observance DTSTART and RDATE in local time."""
    with pytest.raises(CalendarParseError, match="local time"):
        Observance(
            dtstart=datetime.datetime(2024, 3, 10, 2, 0, tzinfo=datetime.UTC),
            tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
            tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
        )

    with pytest.raises(CalendarParseError, match="local time"):
        Observance(
            dtstart=datetime.datetime(2024, 3, 10, 2, 0),
            tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
            tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
            rdate=[datetime.datetime(2025, 3, 9, 2, 0, tzinfo=datetime.UTC)],
        )


def test_tzinfo_tz_id_and_build_tzinfos_resolution() -> None:
    """`tzinfo_tz_id` and `build_tzinfos` skip native IANA zones and map custom VTIMEZONEs."""
    custom_tz = _custom_timezone("X-Test/Custom-Zone")
    ny_tz = Timezone.from_tzinfo(zoneinfo.ZoneInfo("America/New_York"))
    utc_tz = Timezone(
        tzid="UTC",
        standard=[
            Observance(
                dtstart=datetime.datetime(1970, 1, 1, 0, 0),
                tzoffsetfrom=UtcOffset(offset=datetime.timedelta(0)),
                tzoffsetto=UtcOffset(offset=datetime.timedelta(0)),
                tzname=["UTC"],
            )
        ],
    )

    assert tzinfo_tz_id(zoneinfo.ZoneInfo("America/New_York")) == "America/New_York"
    assert (
        tzinfo_tz_id(IcsTimezoneInfo.from_timezone(custom_tz)) == "X-Test/Custom-Zone"
    )

    tzinfos = build_tzinfos([utc_tz, ny_tz, custom_tz])
    assert "UTC" not in tzinfos
    assert "America/New_York" not in tzinfos
    assert isinstance(tzinfos["X-Test/Custom-Zone"], IcsTimezoneInfo)

    custom_info = tzinfos["X-Test/Custom-Zone"]
    first_130 = datetime.datetime(2026, 11, 1, 5, 30, tzinfo=datetime.UTC).astimezone(
        custom_info
    )
    second_130 = datetime.datetime(2026, 11, 1, 6, 30, tzinfo=datetime.UTC).astimezone(
        custom_info
    )
    assert first_130.replace(tzinfo=None) == datetime.datetime(2026, 11, 1, 1, 30)
    assert first_130.fold == 0
    assert first_130.utcoffset() == datetime.timedelta(hours=-4)
    assert second_130.replace(tzinfo=None) == datetime.datetime(2026, 11, 1, 1, 30)
    assert second_130.fold == 1
    assert second_130.utcoffset() == datetime.timedelta(hours=-5)


def test_timezone_model_first_pass_parse() -> None:
    """`TimezoneModel` extracts `VTIMEZONE` components from a parsed VCALENDAR."""
    vtz_component = ParsedComponent(
        name="vtimezone",
        properties=[ParsedProperty(name="tzid", value="X-Test/First-Pass")],
        components=[
            ParsedComponent(
                name="standard",
                properties=[
                    ParsedProperty(name="dtstart", value="20200101T000000"),
                    ParsedProperty(name="tzoffsetfrom", value="+0200"),
                    ParsedProperty(name="tzoffsetto", value="+0200"),
                    ParsedProperty(name="tzname", value="FPST"),
                ],
            )
        ],
    )
    parsed_cal = ParsedComponent(name="vcalendar", components=[vtz_component])
    model = TimezoneModel.model_validate(parsed_cal.as_dict())
    assert len(model.timezones) == 1
    assert model.timezones[0].tz_id == "X-Test/First-Pass"
    assert model.timezones[0].standard[0].tz_offset_to.offset == datetime.timedelta(
        hours=2
    )
