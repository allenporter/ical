"""Tests for timeline related calendar eents."""

from __future__ import annotations

import datetime
import zoneinfo
from typing import Any

import pytest
from pydantic import ValidationError

from ical.exceptions import CalendarParseError

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat.recurrence_id_compat import enable_recurrence_id_compat
from ical.event import Event
from ical.parsing.component import parse_content
from ical.types.recur import Frequency, Recur, RecurrenceId
from ical.recurrence import Recurrences, normalize_recurrence_ids
from ical.types import Period


def test_from_contentlines() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART;TZID=America/New_York:20220802T060000",
            "RRULE:FREQ=DAILY;COUNT=3",
        ]
    )
    assert recurrences.rrule == [
        Recur(
            freq=Frequency.DAILY,
            count=3,
        )
    ]
    assert recurrences.dtstart == datetime.datetime(
        2022, 8, 2, 6, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
    )


def test_from_contentlines_rdate() -> None:
    """Test parsing a recurrence rule with RDATE from a string."""

    lines = [
        "RRULE:FREQ=DAILY;COUNT=3",
        "RDATE;VALUE=DATE:20220803,20220804",
        "IGNORED:20250806",
    ]

    # parse using full ical parser
    content = [
        "BEGIN:RECURRENCE",
        *lines,
        "END:RECURRENCE",
    ]
    component = parse_content("\n".join(content))
    assert component
    Recurrences.model_validate(component[0].as_dict())
    recurrences = Recurrences.from_basic_contentlines(lines)
    assert recurrences.rrule == [
        Recur(
            freq=Frequency.DAILY,
            count=3,
        )
    ]
    assert recurrences.rdate == [
        datetime.date(2022, 8, 3),
        datetime.date(2022, 8, 4),
    ]


@pytest.mark.parametrize("property", ["RDATE", "EXDATE"])
@pytest.mark.parametrize(
    ("date_value", "expected"),
    [
        ("{property}:20220803T060000", [datetime.datetime(2022, 8, 3, 6, 0, 0)]),
        (
            "{property}:20220803T060000,20220804T060000",
            [
                datetime.datetime(2022, 8, 3, 6, 0, 0),
                datetime.datetime(2022, 8, 4, 6, 0, 0),
            ],
        ),
        ("{property}:20220803", [datetime.date(2022, 8, 3)]),
        (
            "{property}:20220803,20220804",
            [datetime.date(2022, 8, 3), datetime.date(2022, 8, 4)],
        ),
        (
            "{property};VALUE=DATE:20220803,20220804",
            [datetime.date(2022, 8, 3), datetime.date(2022, 8, 4)],
        ),
        (
            "{property};VALUE=DATE-TIME:20220803T060000,20220804T060000",
            [
                datetime.datetime(2022, 8, 3, 6, 0, 0),
                datetime.datetime(2022, 8, 4, 6, 0, 0),
            ],
        ),
        (
            "{property}:20220803T060000Z,20220804T060000Z",
            [
                datetime.datetime(2022, 8, 3, 6, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
            ],
        ),
        (
            "{property};TZID=America/New_York:19980119T020000",
            [
                datetime.datetime(
                    1998, 1, 19, 2, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
                )
            ],
        ),
    ],
)
def test_from_contentlines_date_values(
    property: str, date_value: str, expected: list[datetime.datetime | datetime.date]
) -> None:
    """Test parsing a recurrence rule with RDATE from a string."""
    lines = [
        "RRULE:FREQ=DAILY;COUNT=3",
        date_value.format(property=property),
    ]

    # Parse using full ical parser with a fake component
    content = [
        "BEGIN:RECURRENCE",
        *lines,
        "END:RECURRENCE",
    ]
    # assert content == 'a'
    component = parse_content("\n".join(content))
    assert component
    orig_recurrences = Recurrences.model_validate(component[0].as_dict())

    # Parse using optimized parser
    recurrences = Recurrences.from_basic_contentlines(lines)

    # Compare both approaches
    assert orig_recurrences == recurrences

    # Additionally assert expected values from test parameters
    assert recurrences.rrule == [
        Recur(
            freq=Frequency.DAILY,
            count=3,
        )
    ]
    attr = property.lower()
    assert getattr(recurrences, attr) == expected


@pytest.mark.parametrize(
    "contentlines",
    [
        ["RRULE;COUNT=3"],
        ["RRULE:COUNT=3;FREQ=invalid"],
        ["EXDATE"],
        ["RDATE"],
        ["RRULE;COUNT=3", "EXDATE"],
        ["EXDATE", "RDATE"],
        ["EXDATE:20220803T060000", "RDATE:"],
    ],
)
def test_from_invalid_contentlines(contentlines: list[str]) -> None:
    """Test parsing content lines that are not valid."""
    with pytest.raises(CalendarParseError):
        Recurrences.from_basic_contentlines(contentlines)


def test_as_rrule() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART:20220802T060000Z",
            "RRULE:FREQ=DAILY;COUNT=3",
            "EXDATE:20220803T060000Z",
        ]
    )
    assert list(recurrences.as_rrule()) == [
        datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
    ]


def test_as_rrule_with_rdate() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART:20220801",
            "RDATE:20220803",
            "RDATE:20220804",
            "RDATE:20220805",
        ]
    )
    assert list(recurrences.as_rrule()) == [
        datetime.date(2022, 8, 1),
        datetime.date(2022, 8, 3),
        datetime.date(2022, 8, 4),
        datetime.date(2022, 8, 5),
    ]


def test_as_rrule_with_date() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "RRULE:FREQ=DAILY;COUNT=3",
            "EXDATE:20220803T060000Z",
        ]
    )
    assert list(
        recurrences.as_rrule(
            datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC)
        )
    ) == [
        datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
    ]


def test_as_rrule_without_date() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "RRULE:FREQ=DAILY;COUNT=3",
            "EXDATE:20220803T060000Z",
        ]
    )
    with pytest.raises(ValueError, match="dtstart is required"):
        list(recurrences.as_rrule())


def test_naive_exdate_aligned_with_aware_dtstart() -> None:
    """Naive EXDATE is aligned to a timezone-aware DTSTART."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART:20220802T060000Z",
            "RRULE:FREQ=DAILY;COUNT=3",
            "EXDATE:20220803T060000",
        ]
    )
    assert list(recurrences.as_rrule()) == [
        datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
    ]
    assert recurrences.ics() == [
        "DTSTART:20220802T060000Z",
        "RRULE:FREQ=DAILY;COUNT=3",
        "EXDATE:20220803T060000Z",
    ]


def test_ics() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART:20220802T060000Z",
            "RRULE:FREQ=DAILY;COUNT=3",
            "EXDATE:20220803T060000Z",
        ]
    )
    assert recurrences.ics() == [
        "DTSTART:20220802T060000Z",
        "RRULE:FREQ=DAILY;COUNT=3",
        "EXDATE:20220803T060000Z",
    ]


def test_mismatch_date_and_datetime_types() -> None:
    """DATE RDATE values are aligned to a DATE-TIME DTSTART."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART:20220801T060000Z",
            "RDATE:20220803",
            "RDATE:20220804T060000Z",
            "RDATE:20220805",
        ]
    )
    assert list(recurrences.as_rrule()) == [
        datetime.datetime(2022, 8, 1, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 3, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 5, 6, 0, 0, tzinfo=datetime.UTC),
    ]


def test_as_rrule_explicit_dtstart_aligns_without_mutating() -> None:
    """Passing dtstart to as_rrule() aligns naive UNTIL/EXDATE/RDATE without mutating self."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "RRULE:FREQ=DAILY;UNTIL=20220804T060000",
            "EXDATE:20220803T060000",
            "RDATE:20220806T060000",
        ]
    )
    dtstart = datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC)
    assert list(recurrences.as_rrule(dtstart)) == [
        datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 6, 6, 0, 0, tzinfo=datetime.UTC),
    ]
    # Original model fields remain unmodified
    assert recurrences.dtstart is None
    assert recurrences.rrule[0].until == datetime.datetime(2022, 8, 4, 6, 0, 0)
    assert recurrences.exdate == [datetime.datetime(2022, 8, 3, 6, 0, 0)]
    assert recurrences.rdate == [datetime.datetime(2022, 8, 6, 6, 0, 0)]


def test_multiple_rrules_until_aligned_with_dtstart() -> None:
    """Every RRULE in Recurrences.rrule has its UNTIL aligned to DTSTART."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART;TZID=America/New_York:20250501T090000",
            "RRULE:FREQ=DAILY;UNTIL=20250502T090000",
            "RRULE:FREQ=WEEKLY;UNTIL=20250508",
        ]
    )
    assert recurrences.rrule[0].until == datetime.datetime(
        2025, 5, 2, 13, 0, 0, tzinfo=datetime.UTC
    )
    assert recurrences.rrule[1].until == datetime.datetime(
        2025, 5, 9, 3, 59, 59, tzinfo=datetime.UTC
    )
    tz = zoneinfo.ZoneInfo("America/New_York")
    assert list(recurrences.as_rrule()) == [
        datetime.datetime(2025, 5, 1, 9, 0, 0, tzinfo=tz),
        datetime.datetime(2025, 5, 2, 9, 0, 0, tzinfo=tz),
        datetime.datetime(2025, 5, 8, 9, 0, 0, tzinfo=tz),
    ]


def test_assigning_dtstart_aligns_recurrence_fields() -> None:
    """Assigning dtstart after construction aligns UNTIL, EXDATE, and RDATE."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "RRULE:FREQ=DAILY;UNTIL=20220804T060000",
            "EXDATE:20220803T060000",
            "RDATE:20220806T060000",
        ]
    )
    recurrences.dtstart = datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC)
    assert recurrences.rrule[0].until == datetime.datetime(
        2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC
    )
    assert recurrences.exdate == [
        datetime.datetime(2022, 8, 3, 6, 0, 0, tzinfo=datetime.UTC)
    ]
    assert recurrences.rdate == [
        datetime.datetime(2022, 8, 6, 6, 0, 0, tzinfo=datetime.UTC)
    ]
    assert list(recurrences.as_rrule()) == [
        datetime.datetime(2022, 8, 2, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=datetime.UTC),
        datetime.datetime(2022, 8, 6, 6, 0, 0, tzinfo=datetime.UTC),
    ]


@pytest.mark.parametrize(
    ("contentlines", "dtstart"),
    [
        pytest.param(
            ["RRULE:FREQ=DAILY;UNTIL=20250503T090000Z"],
            datetime.datetime(2025, 5, 1, 9, 0, 0),
            id="floating-dtstart-utc-until",
        ),
        pytest.param(
            ["RDATE;VALUE=PERIOD:20250503T090000/PT1H"],
            datetime.date(2025, 5, 1),
            id="date-dtstart-period-rdate",
        ),
    ],
)
def test_as_rrule_explicit_dtstart_rejects_invalid_combinations(
    contentlines: list[str],
    dtstart: datetime.date | datetime.datetime,
) -> None:
    """Passing an incompatible dtstart to as_rrule() raises ValueError."""
    recurrences = Recurrences.from_basic_contentlines(contentlines)
    with pytest.raises(ValueError):
        list(recurrences.as_rrule(dtstart))


@pytest.mark.parametrize(
    ("wkst", "expected"),
    [
        (
            "WKST=MO",
            [
                datetime.datetime(1997, 8, 5, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(1997, 8, 10, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(1997, 8, 19, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(1997, 8, 24, 0, 0, tzinfo=datetime.UTC),
            ],
        ),
        (
            "WKST=SU",
            [
                datetime.datetime(1997, 8, 5, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(1997, 8, 17, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(1997, 8, 19, 0, 0, tzinfo=datetime.UTC),
                datetime.datetime(1997, 8, 31, 0, 0, tzinfo=datetime.UTC),
            ],
        ),
    ],
)
def test_wkst(wkst: str, expected: list[datetime.datetime | datetime.date]) -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART;TZID=America/New_York:19970805T090000",
            f"RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;{wkst}",
        ]
    )
    assert (
        list(
            recurrences.as_rrule(
                datetime.datetime(1997, 8, 5, 0, 0, 0, tzinfo=datetime.UTC)
            )
        )
        == expected
    )


def test_ics_wkst() -> None:
    """Test parsing a recurrence rule from a string."""
    recurrences = Recurrences.from_basic_contentlines(
        [
            "DTSTART:20220802T060000Z",
            "RRULE:FREQ=WEEKLY;COUNT=3;WKST=SU",
        ]
    )
    assert recurrences.ics() == [
        "DTSTART:20220802T060000Z",
        "RRULE:FREQ=WEEKLY;COUNT=3;WKST=SU",
    ]


def test_parse_rdate_period_naive() -> None:
    """Test parsing naive RDATE periods."""
    lines = [
        "DTSTART:19960403T020000",
        "RDATE;VALUE=PERIOD:19960403T020000/19960403T040000,19960404T020000/PT3H",
    ]
    recurrences = Recurrences.from_basic_contentlines(lines)
    assert len(recurrences.rdate) == 2

    p1 = recurrences.rdate[0]
    assert isinstance(p1, Period)
    assert p1.start == datetime.datetime(1996, 4, 3, 2, 0, 0)
    assert p1.end == datetime.datetime(1996, 4, 3, 4, 0, 0)
    assert p1.duration is None
    assert p1.end_value == datetime.datetime(1996, 4, 3, 4, 0, 0)

    p2 = recurrences.rdate[1]
    assert isinstance(p2, Period)
    assert p2.start == datetime.datetime(1996, 4, 4, 2, 0, 0)
    assert p2.end is None
    assert p2.duration == datetime.timedelta(hours=3)
    assert p2.end_value == datetime.datetime(1996, 4, 4, 5, 0, 0)


def test_parse_rdate_period_tzid() -> None:
    """Test parsing RDATE periods with a timezone (TZID)."""
    lines = [
        "DTSTART;TZID=America/New_York:19960403T020000",
        "RDATE;VALUE=PERIOD;TZID=America/New_York:19960403T020000/19960403T040000",
    ]
    recurrences = Recurrences.from_basic_contentlines(lines)
    assert len(recurrences.rdate) == 1

    p1 = recurrences.rdate[0]
    assert isinstance(p1, Period)
    tz = zoneinfo.ZoneInfo("America/New_York")
    assert p1.start == datetime.datetime(1996, 4, 3, 2, 0, 0, tzinfo=tz)
    assert p1.end == datetime.datetime(1996, 4, 3, 4, 0, 0, tzinfo=tz)


def test_rdate_period_serialization() -> None:
    """Test serializing RDATE properties with PERIOD values."""
    event = Event(
        summary="Test Serialization",
        dtstart=datetime.datetime(2022, 8, 7, 9, 0, 0),
        dtend=datetime.datetime(2022, 8, 7, 10, 0, 0),
        rdate=[
            Period(
                start=datetime.datetime(2022, 8, 8, 10, 0, 0),
                end=datetime.datetime(2022, 8, 8, 12, 0, 0),
            )
        ],
    )
    calendar = Calendar(vevent=[event])
    ics_content = IcsCalendarStream.calendar_to_ics(calendar)

    assert "RDATE;VALUE=PERIOD:20220808T100000/20220808T120000" in ics_content


def test_parse_rdate_list_strings() -> None:
    """Test before validator parse_rdate_list with strings."""
    rdate_data: list[Any] = [
        "20220804T100000/20220804T120000",  # Period format
        "20220805T060000Z",  # Datetime format
        "20220806",  # Date format
    ]
    recurrences = Recurrences(
        dtstart=datetime.datetime(2022, 8, 3, 6, 0, 0),
        rdate=rdate_data,
    )
    assert len(recurrences.rdate) == 3
    assert isinstance(recurrences.rdate[0], Period)
    assert isinstance(recurrences.rdate[1], datetime.datetime)
    assert isinstance(recurrences.rdate[2], datetime.date)


def test_parse_rdate_mixed() -> None:
    """Test parsing a recurrence rule with mixed RDATE value types."""
    lines = [
        "DTSTART:19960403T020000",
        "RDATE;VALUE=DATE:19960404,19960405",
        "RDATE;VALUE=PERIOD:19960406T020000/PT3H",
        "RDATE:19960407T020000",
    ]
    recurrences = Recurrences.from_basic_contentlines(lines)
    assert len(recurrences.rdate) == 4
    assert isinstance(recurrences.rdate[0], datetime.date)
    assert isinstance(recurrences.rdate[1], datetime.date)
    assert isinstance(recurrences.rdate[2], Period)
    assert isinstance(recurrences.rdate[3], datetime.datetime)


def test_rdate_with_datetime_objects() -> None:
    """Test validation of Recurrences when rdate contains datetime/date objects directly."""
    recurrences = Recurrences(
        dtstart=datetime.datetime(2022, 8, 3, 6, 0, 0),
        rdate=[
            datetime.datetime(2022, 8, 5, 6, 0, 0, tzinfo=datetime.UTC),
            datetime.date(2022, 8, 6),
        ],
    )
    assert len(recurrences.rdate) == 2
    assert isinstance(recurrences.rdate[0], datetime.datetime)
    assert isinstance(recurrences.rdate[1], datetime.date)


def test_normalize_recurrence_ids_handles_malformed_exdate() -> None:
    """Malformed EXDATE on an aware series does not crash normalize_recurrence_ids."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    master = Event.model_construct(
        uid="bad-exdate",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=ny),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=ny),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        rdate=[],
        exdate=[datetime.datetime(2025, 5, 2, 9, 0)],
        recurrence_id=None,
    )
    override = Event.model_construct(
        uid="bad-exdate",
        dtstart=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=ny),
        dtend=datetime.datetime(2025, 5, 2, 12, 0, tzinfo=ny),
        rrule=None,
        rdate=[],
        exdate=[],
        recurrence_id=RecurrenceId("20250502T000000", tzinfo=ny),
    )
    normalize_recurrence_ids([master, override])
    assert override.recurrence_id == "20250502T000000"


@pytest.mark.parametrize(
    "rrule_str",
    [
        pytest.param("FREQ=MONTHLY;BYDAY=53MO;COUNT=1", id="monthly-byday-53"),
        pytest.param("FREQ=MONTHLY;BYDAY=-6MO;COUNT=1", id="monthly-byday-neg-6"),
        pytest.param(
            "FREQ=YEARLY;BYMONTH=2;BYDAY=53MO;COUNT=1", id="yearly-bymonth-byday-53"
        ),
        pytest.param(
            "FREQ=YEARLY;BYMONTH=12;BYDAY=-6FR;COUNT=1", id="yearly-bymonth-byday-neg-6"
        ),
    ],
)
def test_impossible_monthly_byday_occurrence_rejected(rrule_str: str) -> None:
    """Monthly BYDAY ordinals outside -5..5 are rejected cleanly instead of crashing dateutil."""
    with pytest.raises(ValidationError, match="Monthly BYDAY occurrence"):
        Recur.from_rrule(rrule_str)

    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//EN\n"
        "BEGIN:VEVENT\nUID:1\nDTSTART:20250101T090000Z\nDTEND:20250101T100000Z\n"
        f"RRULE:{rrule_str}\nSUMMARY:Bad\nEND:VEVENT\nEND:VCALENDAR"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    "until_str",
    [
        pytest.param("99991231", id="date-until-year-9999"),
        pytest.param("99991231T230000", id="floating-until-year-9999"),
    ],
)
def test_until_utc_conversion_overflow_raises_parse_error(until_str: str) -> None:
    """UNTIL overflowing datetime.max when converted to UTC raises CalendarParseError."""
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//EN\n"
        "BEGIN:VEVENT\nUID:1\n"
        "DTSTART;TZID=America/New_York:99991231T230000\n"
        "DTEND;TZID=America/New_York:99991231T233000\n"
        f"RRULE:FREQ=DAILY;UNTIL={until_str}\n"
        "SUMMARY:Edge\nEND:VEVENT\nEND:VCALENDAR"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_year_9999_negative_offset_event_raises_parse_error() -> None:
    """Event with year-9999 negative-offset datetime fails validation cleanly with CalendarParseError."""
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//EN\n"
        "BEGIN:VEVENT\nUID:1\n"
        "DTSTART;TZID=America/New_York:99991231T230000\n"
        "DTEND;TZID=America/New_York:99991231T233000\n"
        "SUMMARY:Edge\nEND:VEVENT\nEND:VCALENDAR"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_observance_extreme_until_clamps_without_overflow() -> None:
    """VTIMEZONE observance with UNTIL at year 9999 clamps cleanly without OverflowError."""
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//EN\n"
        "BEGIN:VTIMEZONE\nTZID:Custom/Extreme\n"
        "BEGIN:STANDARD\nDTSTART:20200101T000000\nTZOFFSETFROM:+0500\nTZOFFSETTO:+0500\n"
        "RRULE:FREQ=YEARLY;UNTIL=99991231T230000Z\nEND:STANDARD\n"
        "END:VTIMEZONE\n"
        "BEGIN:VEVENT\nUID:1\nDTSTART;TZID=Custom/Extreme:20250101T090000\n"
        "DTEND;TZID=Custom/Extreme:20250101T100000\nSUMMARY:Test\nEND:VEVENT\n"
        "END:VCALENDAR"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert len(list(cal.timeline)) == 1


def test_normalize_recurrence_ids_handles_unconstructible_rrule() -> None:
    """An unconstructible RRULE (build_rrule raising RecurrenceError) is skipped cleanly."""
    master = Event.model_construct(
        uid="bad-build",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        rrule=Recur.from_rrule("FREQ=HOURLY;INTERVAL=4;BYHOUR=2"),
        rdate=[],
        exdate=[],
        recurrence_id=None,
    )
    override = Event.model_construct(
        uid="bad-build",
        dtstart=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 2, 12, 0, tzinfo=datetime.UTC),
        rrule=None,
        rdate=[],
        exdate=[],
        recurrence_id=RecurrenceId("20250502T000000Z", tzinfo=datetime.UTC),
    )
    normalize_recurrence_ids([master, override])
    assert override.recurrence_id == "20250502T000000Z"


def test_normalize_recurrence_ids_unknown_tzid_ignores_default_tzinfo() -> None:
    """An exception with an unrecognized TZID is not promoted via X-WR-TIMEZONE."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Test//EN\n"
        "X-WR-TIMEZONE:America/New_York\n"
        "BEGIN:VEVENT\n"
        "UID:unknown-tz@example.com\n"
        "DTSTART;TZID=America/New_York:20261029T080000\n"
        "DURATION:PT30M\n"
        "RRULE:FREQ=DAILY;COUNT=3\n"
        "SUMMARY:Original\n"
        "END:VEVENT\n"
        "BEGIN:VEVENT\n"
        "UID:unknown-tz@example.com\n"
        "RECURRENCE-ID;TZID=Invalid/NonExistent:20261030T000000\n"
        "DTSTART;TZID=America/New_York:20261030T100000\n"
        "DURATION:PT30M\n"
        "SUMMARY:Exception\n"
        "END:VEVENT\n"
        "END:VCALENDAR"
    )
    with enable_recurrence_id_compat():
        calendar = IcsCalendarStream.calendar_from_ics(ics)
    rid = calendar.events[1].recurrence_id
    assert rid == "20261030T000000"
    assert rid is not None
    assert rid.tzinfo is None
    assert len(list(calendar.timeline)) == 4


def test_normalize_recurrence_ids_leaves_inline_param_instance_intact() -> None:
    """Directly constructed RecurrenceId instances with inline params are not stripped."""
    chicago = zoneinfo.ZoneInfo("America/Chicago")
    raw_rid = "TZID=America/Chicago;RANGE=THISANDFUTURE:20261030T000000"
    master = Event(
        uid="inline-rid@example.com",
        summary="Original",
        dtstart=datetime.datetime(2026, 10, 29, 8, 0, tzinfo=chicago),
        duration=datetime.timedelta(minutes=30),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
    )
    override = Event(
        uid="inline-rid@example.com",
        summary="Exception",
        dtstart=datetime.datetime(2026, 10, 30, 10, 0, tzinfo=chicago),
        duration=datetime.timedelta(minutes=30),
        recurrence_id=RecurrenceId(raw_rid),
    )
    normalize_recurrence_ids([master, override])
    assert override.recurrence_id == raw_rid
    calendar = Calendar(events=[master, override])
    assert [(str(e.start), e.summary) for e in calendar.timeline] == [
        ("2026-10-29 08:00:00-05:00", "Original"),
        ("2026-10-30 08:00:00-05:00", "Original"),
        ("2026-10-30 10:00:00-05:00", "Exception"),
        ("2026-10-31 08:00:00-05:00", "Original"),
    ]


def test_unknown_rscale_yields_first_occurrence() -> None:
    """An unsupported calendar system yields only DTSTART, not a Gregorian guess."""
    calendar = Calendar(
        events=[
            Event(
                summary="Purim",
                dtstart=datetime.date(2024, 3, 24),
                dtend=datetime.date(2024, 3, 25),
                rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
            )
        ]
    )
    assert [e.dtstart for e in calendar.timeline] == [datetime.date(2024, 3, 24)]


def test_unknown_rscale_yields_first_occurrence_with_timezone() -> None:
    """An aware DTSTART falls back to its single instance through the DST merge."""
    start = datetime.datetime(
        2024, 3, 24, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
    )
    calendar = Calendar(
        events=[
            Event(
                summary="Purim",
                dtstart=start,
                dtend=start + datetime.timedelta(hours=1),
                rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
            )
        ]
    )
    assert [e.dtstart for e in calendar.timeline] == [start]


def test_unknown_rscale_round_trips() -> None:
    """An unsupported RSCALE rule is preserved when the calendar is written."""
    ics = "\n".join(
        [
            "BEGIN:VCALENDAR",
            "PRODID:-//example//test//EN",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "DTSTAMP:20240101T000000Z",
            "UID:purim-1",
            "DTSTART;VALUE=DATE:20240324",
            "DTEND;VALUE=DATE:20240325",
            "SUMMARY:Purim",
            "RRULE:RSCALE=X-UNKNOWN;FREQ=YEARLY",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    output = IcsCalendarStream.calendar_to_ics(IcsCalendarStream.calendar_from_ics(ics))
    assert "RRULE:FREQ=YEARLY;RSCALE=X-UNKNOWN" in output.splitlines()


@pytest.mark.parametrize(
    "rrule",
    ["FREQ=MONTHLY;COUNT=3", "RSCALE=GREGORIAN;FREQ=MONTHLY;COUNT=3"],
    ids=["plain", "gregorian"],
)
def test_gregorian_rscale_matches_plain_rule(rrule: str) -> None:
    """RSCALE=GREGORIAN with the default SKIP expands like a plain rule."""
    calendar = Calendar(
        events=[
            Event(
                summary="Monthly",
                dtstart=datetime.datetime(2024, 1, 31, 9, 0),
                dtend=datetime.datetime(2024, 1, 31, 10, 0),
                rrule=Recur.from_rrule(rrule),
            )
        ]
    )
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2024, 1, 31, 9, 0),
        datetime.datetime(2024, 3, 31, 9, 0),
        datetime.datetime(2024, 5, 31, 9, 0),
    ]


@pytest.mark.parametrize(
    "rrule",
    [
        "FREQ=DAILY;BYHOUR=5;COUNT=2",
        "RSCALE=GREGORIAN;FREQ=DAILY;BYHOUR=5;COUNT=2",
        "RSCALE=gregory;FREQ=DAILY;BYHOUR=5;COUNT=2",
    ],
    ids=["plain", "gregorian", "gregory-alias"],
)
def test_gregorian_alias_matches_plain_rule(rrule: str) -> None:
    """The CLDR alias GREGORY expands like RSCALE=GREGORIAN."""
    calendar = Calendar(
        events=[
            Event(
                summary="Daily",
                dtstart=datetime.datetime(2024, 1, 31, 5, 0),
                rrule=Recur.from_rrule(rrule),
            )
        ]
    )
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2024, 1, 31, 5, 0),
        datetime.datetime(2024, 2, 1, 5, 0),
    ]


@pytest.mark.parametrize(
    ("skip", "expected"),
    [
        (
            "FORWARD",
            [
                datetime.date(2024, 2, 29),
                datetime.date(2025, 3, 1),
                datetime.date(2026, 3, 1),
            ],
        ),
        (
            "BACKWARD",
            [
                datetime.date(2024, 2, 29),
                datetime.date(2025, 2, 28),
                datetime.date(2026, 2, 28),
            ],
        ),
        (
            "OMIT",
            [
                datetime.date(2024, 2, 29),
                datetime.date(2028, 2, 29),
                datetime.date(2032, 2, 29),
            ],
        ),
    ],
    ids=["forward", "backward", "omit"],
)
def test_gregorian_yearly_skip(skip: str, expected: list[datetime.date]) -> None:
    """A leap day birthday moves to a valid day according to SKIP (RFC 7529 §4.1)."""
    calendar = Calendar(
        events=[
            Event(
                summary="Leap day",
                dtstart=datetime.date(2024, 2, 29),
                dtend=datetime.date(2024, 3, 1),
                rrule=Recur.from_rrule(
                    f"RSCALE=GREGORIAN;FREQ=YEARLY;SKIP={skip};COUNT=3"
                ),
            )
        ]
    )
    assert [e.dtstart for e in calendar.timeline] == expected


@pytest.mark.parametrize(
    ("skip", "expected"),
    [
        (
            "BACKWARD",
            [
                datetime.date(2016, 1, 31),
                datetime.date(2016, 2, 29),
                datetime.date(2016, 3, 31),
                datetime.date(2016, 4, 30),
            ],
        ),
        (
            "FORWARD",
            [
                datetime.date(2016, 1, 31),
                datetime.date(2016, 3, 1),
                datetime.date(2016, 3, 31),
                datetime.date(2016, 5, 1),
            ],
        ),
    ],
    ids=["backward", "forward"],
)
def test_gregorian_monthly_skip(skip: str, expected: list[datetime.date]) -> None:
    """A monthly rule on the 31st moves short months according to SKIP."""
    calendar = Calendar(
        events=[
            Event(
                summary="Month end",
                dtstart=datetime.date(2016, 1, 31),
                dtend=datetime.date(2016, 2, 1),
                rrule=Recur.from_rrule(
                    f"RSCALE=GREGORIAN;FREQ=MONTHLY;SKIP={skip};COUNT=4"
                ),
            )
        ]
    )
    assert [e.dtstart for e in calendar.timeline] == expected
