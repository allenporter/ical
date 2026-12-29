"""Tests for component encoding and decoding."""

import copy
import datetime
import logging
import pickle
from types import MappingProxyType
from typing import Annotated, Any
import zoneinfo

from pydantic import ValidationError
import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.component import ComponentModel
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.parse_context import allow_partial_parse, retain_raw_properties
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.recurrence import Recurrences
from ical.todo import Todo
from ical.types import Frequency, Period, Recur, Uri
from ical.types.data_types import PropertySpec


def test_encode_component() -> None:
    """Test for a text property value."""

    class OtherComponent(ComponentModel):
        """Model used as a sub-component."""

        other_value: str
        second_value: str | None = None

    class TestModel(ComponentModel):
        """Model with a Text value."""

        text_value: str
        repeated_text_value: list[str]
        some_component: list[OtherComponent]
        single_component: OtherComponent
        dt: datetime.datetime

    model = TestModel.model_validate(
        {
            "text_value": "Example text",
            "repeated_text_value": ["a", "b", "c"],
            "some_component": [
                {"other_value": "value1", "second_value": "valuez"},
                {"other_value": "value2"},
            ],
            "single_component": {
                "other_value": "value3",
            },
            "dt": [ParsedProperty(name="dt", value="20220724T120000")],
        }
    )
    component = model.__encode_component_root__()
    assert component.name == "TestModel"
    assert component.properties == [
        ParsedProperty(name="text_value", value="Example text"),
        ParsedProperty(name="repeated_text_value", value="a"),
        ParsedProperty(name="repeated_text_value", value="b"),
        ParsedProperty(name="repeated_text_value", value="c"),
        ParsedProperty(name="dt", value="20220724T120000"),
    ]
    assert component.components == [
        ParsedComponent(
            name="some_component",
            properties=[
                ParsedProperty(name="other_value", value="value1"),
                ParsedProperty(name="second_value", value="valuez"),
            ],
        ),
        ParsedComponent(
            name="some_component",
            properties=[
                ParsedProperty(name="other_value", value="value2"),
            ],
        ),
        ParsedComponent(
            name="single_component",
            properties=[
                ParsedProperty(name="other_value", value="value3"),
            ],
        ),
    ]


def test_list_parser() -> None:
    """Test for a repeated property value."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: list[datetime.datetime]

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(name="dt", value="20220724T120000"),
                ParsedProperty(name="dt", value="20220725T130000"),
            ],
        }
    )
    assert model.dt == [
        datetime.datetime(2022, 7, 24, 12, 0, 0),
        datetime.datetime(2022, 7, 25, 13, 0, 0),
    ]


def test_list_union_parser() -> None:
    """Test for a repeated union value."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: list[datetime.datetime | datetime.date]

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(name="dt", value="20220724T120000"),
                ParsedProperty(name="dt", value="20220725"),
            ],
        }
    )
    assert model.dt == [
        datetime.datetime(2022, 7, 24, 12, 0, 0),
        datetime.date(2022, 7, 25),
    ]


def test_optional_field_parser() -> None:
    """Test for an optional field parser."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: datetime.datetime | None = None

    model = TestModel.model_validate(
        {"dt": [ParsedProperty(name="dt", value="20220724T120000")]}
    )
    assert model.dt == datetime.datetime(2022, 7, 24, 12, 0, 0)


def test_union_parser() -> None:
    """Test for a union value."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: datetime.datetime | datetime.date

    with pytest.raises(CalendarParseError, match=r".*Expected one value for field: dt"):
        model = TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(name="dt", value="20220724T120000"),
                    ParsedProperty(name="dt", value="20220725"),
                ],
            },
        )

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(name="dt", value="20220724T120000"),
            ],
        }
    )
    assert model.dt == datetime.datetime(2022, 7, 24, 12, 0, 0)

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(name="dt", value="20220725"),
            ],
        }
    )
    assert model.dt == datetime.date(2022, 7, 25)

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(
                    name="dt",
                    value="20220724T120000",
                    params=[ParsedPropertyParameter("TZID", ["America/New_York"])],
                ),
            ],
        }
    )
    assert model.dt == datetime.datetime(
        2022, 7, 24, 12, 0, 0, tzinfo=zoneinfo.ZoneInfo(key="America/New_York")
    )
    assert model.dt != datetime.datetime(2022, 7, 24, 12, 0, 0)

    with pytest.raises(
        CalendarParseError,
        match=r"Expected DATE-TIME TZID value 'America/New_Mork' to be valid timezone.*",
    ):
        model = TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(
                        name="dt",
                        value="20220724T120000",
                        params=[ParsedPropertyParameter("TZID", ["America/New_Mork"])],
                    ),
                ],
            }
        )

    with pytest.raises(
        CalendarParseError,
        match=r".*The calendar is not valid: Failed to parse TESTMODEL component: Value error, Failed to validate '2025NotADateOrADateTime' as datetime or date: Expected value to match DATE-TIME pattern: .*Expected value to match DATE pattern: .*",
    ):
        model = TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(name="dt", value="2025NotADateOrADateTime"),
                ],
            }
        )


def test_unknown_value_type_proton_mail_example() -> None:
    """Test the real-world Proton Mail example from issue #567."""

    class TestModel(ComponentModel):
        """Model under test."""

        summary: str

    # Use the actual failing case from Proton Mail
    model = TestModel.model_validate(
        {
            "summary": [
                ParsedProperty(
                    name="summary",
                    value="IBE150 NAME NAMESON\\n A285\\n",
                    params=[
                        ParsedPropertyParameter(
                            "VALUE", ["IBE150 NAME NAMESON^n A285^n"]
                        )
                    ],
                ),
            ],
        }
    )
    assert model.summary == "IBE150 NAME NAMESON\n A285\n"


def test_multiple_unknown_value_types() -> None:
    """Test handling of multiple properties with unknown VALUE types."""

    class TestModel(ComponentModel):
        """Model under test."""

        summary: str
        description: str

    model = TestModel.model_validate(
        {
            "summary": [
                ParsedProperty(
                    name="summary",
                    value="Test summary",
                    params=[ParsedPropertyParameter("VALUE", ["CUSTOM-TYPE-1"])],
                ),
            ],
            "description": [
                ParsedProperty(
                    name="description",
                    value="Test description",
                    params=[ParsedPropertyParameter("VALUE", ["CUSTOM-TYPE-2"])],
                ),
            ],
        }
    )
    assert model.summary == "Test summary"
    assert model.description == "Test description"


def test_unknown_value_type_text_escaping() -> None:
    """Test that TEXT escape sequences are properly handled in fallback."""

    class TestModel(ComponentModel):
        """Model under test."""

        summary: str

    model = TestModel.model_validate(
        {
            "summary": [
                ParsedProperty(
                    name="summary",
                    value="Line 1\\nLine 2\\;semicolon\\,comma\\\\backslash",
                    params=[ParsedPropertyParameter("VALUE", ["X-CUSTOM"])],
                ),
            ],
        }
    )
    assert model.summary == "Line 1\nLine 2;semicolon,comma\\backslash"


def test_unknown_value_type_warning_logged(caplog) -> None:
    """Test that a warning is logged when encountering unknown VALUE types."""

    class TestModel(ComponentModel):
        """Model under test."""

        summary: str

    with caplog.at_level(logging.DEBUG):
        model = TestModel.model_validate(
            {
                "summary": [
                    ParsedProperty(
                        name="summary",
                        value="Test",
                        params=[ParsedPropertyParameter("VALUE", ["UNKNOWN-TYPE"])],
                    ),
                ],
            }
        )

    assert model.summary == "Test"
    # Check that debug log was logged
    assert any(
        "unsupported VALUE type" in record.message and "UNKNOWN-TYPE" in record.message
        for record in caplog.records
    )
    assert any("falling back to TEXT" in record.message for record in caplog.records)


def test_rdate_tzid_does_not_inject_value_period() -> None:
    """Test that RDATE with a TZID datetime does not inject VALUE=PERIOD on serialization."""
    tz = zoneinfo.ZoneInfo("America/New_York")
    event = Event(
        uid="rdate-tzid-test",
        dtstamp=datetime.datetime(2022, 1, 1, 0, 0, 0, tzinfo=datetime.UTC),
        dtstart=datetime.datetime(2022, 1, 1, 9, 0, 0, tzinfo=tz),
        dtend=datetime.datetime(2022, 1, 1, 10, 0, 0, tzinfo=tz),
        summary="Meeting",
        rdate=[datetime.datetime(2022, 1, 5, 9, 0, 0, tzinfo=tz)],
    )
    cal = Calendar(events=[event])
    ics_text = IcsCalendarStream.calendar_to_ics(cal)
    assert "VALUE=PERIOD" not in ics_text
    assert "RDATE;TZID=America/New_York:20220105T090000" in ics_text

    parsed = IcsCalendarStream.calendar_from_ics(ics_text)
    assert parsed.events[0].rdate == [datetime.datetime(2022, 1, 5, 9, 0, 0, tzinfo=tz)]


def test_event_rrule_and_period_rdate_validation() -> None:
    """Test that combining rrule and Period in rdate validates and expands on datetime events, and rejects Period on all-day events."""
    tz = zoneinfo.ZoneInfo("America/New_York")
    p = Period(
        start=datetime.datetime(2022, 1, 5, 14, 0, 0, tzinfo=tz),
        duration=datetime.timedelta(hours=2),
    )
    event = Event(
        dtstart=datetime.datetime(2022, 1, 1, 9, 0, 0, tzinfo=tz),
        dtend=datetime.datetime(2022, 1, 1, 10, 0, 0, tzinfo=tz),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
        rdate=[p, datetime.date(2022, 1, 6)],
    )
    assert event.rdate[0] == p
    assert event.rdate[1] == datetime.datetime(2022, 1, 6, 9, 0, 0, tzinfo=tz)
    rrule_iter = event.as_rrule()
    assert rrule_iter is not None
    assert list(rrule_iter) == [
        datetime.datetime(2022, 1, 1, 9, 0, 0, tzinfo=tz),
        datetime.datetime(2022, 1, 2, 9, 0, 0, tzinfo=tz),
        datetime.datetime(2022, 1, 5, 14, 0, 0, tzinfo=tz),
        datetime.datetime(2022, 1, 6, 9, 0, 0, tzinfo=tz),
    ]

    with pytest.raises(
        CalendarParseError,
        match="RDATE PERIOD values are not supported when DTSTART is a DATE",
    ):
        Event(
            dtstart=datetime.date(2022, 1, 1),
            dtend=datetime.date(2022, 1, 2),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[p],
        )

    # Even without rrule, Period in rdate on an all-day event is rejected
    with pytest.raises(
        CalendarParseError,
        match="RDATE PERIOD values are not supported when DTSTART is a DATE",
    ):
        Event(
            dtstart=datetime.date(2022, 1, 1),
            dtend=datetime.date(2022, 1, 2),
            rdate=[p],
        )

    # Naive Period in rdate against timezone-aware dtstart is aligned to dtstart.tzinfo
    naive_period = Period(
        start=datetime.datetime(2022, 1, 5, 14, 0, 0),
        end=datetime.datetime(2022, 1, 5, 16, 0, 0),
    )
    aware_event = Event(
        dtstart=datetime.datetime(2022, 1, 1, 9, 0, 0, tzinfo=tz),
        dtend=datetime.datetime(2022, 1, 1, 10, 0, 0, tzinfo=tz),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
        rdate=[naive_period],
    )
    aligned_period = aware_event.rdate[0]
    assert isinstance(aligned_period, Period)
    assert aligned_period.start == datetime.datetime(2022, 1, 5, 14, 0, 0, tzinfo=tz)
    assert aligned_period.end == datetime.datetime(2022, 1, 5, 16, 0, 0, tzinfo=tz)
    aware_iter = aware_event.as_rrule()
    assert aware_iter is not None
    assert list(aware_iter) == [
        datetime.datetime(2022, 1, 1, 9, 0, 0, tzinfo=tz),
        datetime.datetime(2022, 1, 2, 9, 0, 0, tzinfo=tz),
        datetime.datetime(2022, 1, 5, 14, 0, 0, tzinfo=tz),
    ]

    # Without rrule, date in rdate on a datetime event is coerced to datetime
    rdate_only_event = Event(
        dtstart=datetime.datetime(2022, 1, 1, 9, 0, 0, tzinfo=tz),
        dtend=datetime.datetime(2022, 1, 1, 10, 0, 0, tzinfo=tz),
        rdate=[datetime.date(2022, 1, 6)],
    )
    assert rdate_only_event.rdate == [datetime.datetime(2022, 1, 6, 9, 0, 0, tzinfo=tz)]


def test_validate_until_dtstart_does_not_mutate_shared_recur() -> None:
    """Test that validate_until_dtstart copies Recur before adjusting until."""
    shared_rule = Recur(
        freq=Frequency.DAILY,
        until=datetime.datetime(2022, 1, 10, 0, 0, 0, tzinfo=datetime.UTC),
    )
    ev = Event(
        dtstart=datetime.date(2022, 1, 1),
        dtend=datetime.date(2022, 1, 2),
        rrule=shared_rule,
    )
    assert ev.rrule is not None
    assert ev.rrule.until == datetime.date(2022, 1, 10)
    assert isinstance(shared_rule.until, datetime.datetime)


_UTC = datetime.UTC


def _event_ics(dtstart: str, recurrence: str) -> str:
    """Build a calendar holding a single recurring event."""
    return f"""BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20250715T100000Z
UID:1
{dtstart}
{recurrence}
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


_TODO_ICS = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VTODO
DTSTAMP:20250715T100000Z
UID:1
SUMMARY:Water the plants
DTSTART:20250715T140000Z
DUE:20250715T150000Z
RRULE:FREQ=DAILY;UNTIL={until}
END:VTODO
END:VCALENDAR
"""


def _until(calendar: Calendar) -> datetime.datetime | datetime.date:
    """Read UNTIL off the first event, asserting the rule survived parsing."""
    rrule = calendar.events[0].rrule
    assert rrule is not None
    assert rrule.until is not None
    return rrule.until


def _occurrences(calendar: Calendar) -> list[datetime.datetime | datetime.date]:
    """Expand the first month of the calendar."""
    return [
        event.start
        for event in calendar.timeline.included(
            datetime.datetime(2025, 7, 1, tzinfo=_UTC),
            datetime.datetime(2025, 8, 1, tzinfo=_UTC),
        )
    ]


def test_naive_until_against_utc_dtstart() -> None:
    """rfc5545 3.3.10 requires UNTIL in UTC when DTSTART is timezone-aware.

    A naive UNTIL used to validate cleanly and then fail much later, inside
    the recurrence iterator, with an error naming neither event nor rule.
    Under a UTC DTSTART it is read as UTC.
    """
    calendar = IcsCalendarStream.calendar_from_ics(
        _event_ics("DTSTART:20250715T140000Z", "RRULE:FREQ=DAILY;UNTIL=20250718T140000")
    )

    assert _until(calendar) == datetime.datetime(2025, 7, 18, 14, 0, tzinfo=_UTC)
    assert len(_occurrences(calendar)) == 4


def test_naive_until_against_a_tzid_dtstart() -> None:
    """A floating UNTIL is the same wall-clock time as a TZID DTSTART."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _event_ics(
            "DTSTART;TZID=America/Denver:20250715T140000",
            "RRULE:FREQ=DAILY;UNTIL=20250718T140000",
        )
    )

    # 14:00 in Denver (MDT, UTC-6) is 20:00 UTC; the last day is kept
    assert _until(calendar) == datetime.datetime(2025, 7, 18, 20, 0, tzinfo=_UTC)
    assert len(_occurrences(calendar)) == 4


def test_naive_until_on_a_todo_as_well() -> None:
    """`validate_until_dtstart` is shared by VEVENT, VTODO and VJOURNAL."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _TODO_ICS.format(until="20250718T140000")
    )

    rrule = calendar.todos[0].rrule
    assert rrule is not None
    assert rrule.until == datetime.datetime(2025, 7, 18, 14, 0, tzinfo=_UTC)


def test_a_conforming_until_is_untouched() -> None:
    """The valid case has to keep working, or this trades one break for another."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _event_ics(
            "DTSTART:20250715T140000Z", "RRULE:FREQ=DAILY;UNTIL=20250718T140000Z"
        )
    )

    assert _until(calendar) == datetime.datetime(2025, 7, 18, 14, 0, tzinfo=_UTC)
    assert len(_occurrences(calendar)) == 4


def test_a_floating_dtstart_still_takes_a_floating_until() -> None:
    """Both naive is the other legal combination, and must not be caught."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _event_ics("DTSTART:20250715T140000", "RRULE:FREQ=DAILY;UNTIL=20250718T140000")
    )

    assert _until(calendar) == datetime.datetime(2025, 7, 18, 14, 0)


def _recur_date_calendar(dtstart: str, recur_date: str) -> Calendar:
    return IcsCalendarStream.calendar_from_ics(
        _event_ics(dtstart, f"RRULE:FREQ=DAILY;COUNT=3\n{recur_date}")
    )


def test_a_naive_exdate_against_an_aware_dtstart_still_excludes() -> None:
    """It raised RecurrenceError out of the iterator instead of excluding."""
    calendar = _recur_date_calendar(
        "DTSTART:20250715T140000Z", "EXDATE:20250716T140000"
    )

    assert _occurrences(calendar) == [
        datetime.datetime(2025, 7, 15, 14, 0, tzinfo=_UTC),
        datetime.datetime(2025, 7, 17, 14, 0, tzinfo=_UTC),
    ]


def test_a_naive_exdate_against_a_tzid_dtstart() -> None:
    """A TZID reference is aware too, so it hit the same failure."""
    calendar = _recur_date_calendar(
        "DTSTART;TZID=America/Denver:20250715T140000", "EXDATE:20250716T140000"
    )

    denver = zoneinfo.ZoneInfo("America/Denver")
    assert _occurrences(calendar) == [
        datetime.datetime(2025, 7, 15, 14, 0, tzinfo=denver),
        datetime.datetime(2025, 7, 17, 14, 0, tzinfo=denver),
    ]


def test_a_naive_rdate_against_an_aware_dtstart_still_adds() -> None:
    """RDATE took the whole expansion down the same way EXDATE did."""
    calendar = _recur_date_calendar("DTSTART:20250715T140000Z", "RDATE:20250720T140000")

    assert datetime.datetime(2025, 7, 20, 14, 0, tzinfo=_UTC) in _occurrences(calendar)


def test_a_conforming_exdate_is_untouched() -> None:
    """Matching awareness must not be rewritten."""
    calendar = _recur_date_calendar(
        "DTSTART:20250715T140000Z", "EXDATE:20250716T140000Z"
    )

    assert _occurrences(calendar) == [
        datetime.datetime(2025, 7, 15, 14, 0, tzinfo=_UTC),
        datetime.datetime(2025, 7, 17, 14, 0, tzinfo=_UTC),
    ]


def test_an_exdate_in_another_zone_still_matches_by_instant() -> None:
    """A different TZID is legal and already worked; it compares absolutely."""
    calendar = _recur_date_calendar(
        "DTSTART:20250715T140000Z", "EXDATE;TZID=America/Denver:20250716T080000"
    )

    assert len(_occurrences(calendar)) == 2


def test_an_aware_recurrence_date_against_a_floating_dtstart_keeps_its_offset() -> None:
    """The mirror case already expanded correctly and must not be rewritten.

    Aligning it too would drop the offset, so an EXDATE naming a zone and an
    RDATE in UTC would both come back out as floating times -- a different
    instant than the producer wrote, and a silent change on round trip.
    """
    ics = _event_ics(
        "DTSTART:20250715T140000",
        "RRULE:FREQ=DAILY;COUNT=3\n"
        "EXDATE;TZID=America/Denver:20250716T140000\n"
        "RDATE:20250725T190000Z",
    )

    event = IcsCalendarStream.calendar_from_ics(ics).events[0]
    assert event.exdate == [
        datetime.datetime(
            2025, 7, 16, 14, 0, tzinfo=zoneinfo.ZoneInfo("America/Denver")
        )
    ]
    assert event.rdate == [datetime.datetime(2025, 7, 25, 19, 0, tzinfo=_UTC)]

    output = IcsCalendarStream.calendar_to_ics(IcsCalendarStream.calendar_from_ics(ics))
    assert "EXDATE;TZID=America/Denver:20250716T140000" in output
    assert "RDATE:20250725T190000Z" in output


# Real-world shapes from Home Assistant issues: each producer below writes a
# recurrence that rfc5545 doesn't allow, and each must still expand.


def test_date_until_keeps_the_occurrence_on_that_day() -> None:
    """Google Calendar writes UNTIL as a DATE under a DATE-TIME DTSTART.

    Read as midnight, UNTIL fell before the 14:00 occurrence on the last day
    and silently dropped it.
    """
    calendar = IcsCalendarStream.calendar_from_ics(
        _event_ics("DTSTART:20250715T140000Z", "RRULE:FREQ=DAILY;UNTIL=20250718")
    )

    assert _occurrences(calendar) == [
        datetime.datetime(2025, 7, day, 14, 0, tzinfo=_UTC) for day in range(15, 19)
    ]


def test_date_until_against_a_tzid_dtstart() -> None:
    """The end of the UNTIL day is taken in DTSTART's zone, not in UTC."""
    calendar = IcsCalendarStream.calendar_from_ics(
        _event_ics(
            "DTSTART;TZID=America/Denver:20250715T200000",
            "RRULE:FREQ=DAILY;UNTIL=20250718",
        )
    )

    # 20:00 in Denver is 02:00 UTC the next day: still on the 18th locally
    assert _until(calendar) == datetime.datetime(2025, 7, 19, 5, 59, 59, tzinfo=_UTC)
    assert len(_occurrences(calendar)) == 4


def test_x_wr_timezone_floating_until_and_exdate_list() -> None:
    """Evolution and Thunderbird exports: floating values under X-WR-TIMEZONE.

    DTSTART is promoted to the calendar's zone, while UNTIL (inside RRULE) and
    the second value of an EXDATE list were left floating, so the expansion
    raised instead of returning the series.
    """
    calendar = IcsCalendarStream.calendar_from_ics(
        """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
X-WR-TIMEZONE:America/Denver
BEGIN:VEVENT
DTSTAMP:20250715T100000Z
UID:1
DTSTART:20250715T140000
RRULE:FREQ=DAILY;UNTIL=20250718T140000
EXDATE:20250716T140000,20250717T140000
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""
    )

    denver = zoneinfo.ZoneInfo("America/Denver")
    assert _occurrences(calendar) == [
        datetime.datetime(2025, 7, 15, 14, 0, tzinfo=denver),
        datetime.datetime(2025, 7, 18, 14, 0, tzinfo=denver),
    ]


def test_property_params_not_leaked_into_model_dump_and_preserved_across_encodes() -> (
    None
):
    """Preserved TEXT params are not smuggled in model_dump and survive repeated encodes."""
    event = Event.model_validate(
        {
            "uid": "params-1",
            "dtstamp": [ParsedProperty(name="dtstamp", value="20250101T000000Z")],
            "dtstart": [ParsedProperty(name="dtstart", value="20250101T100000Z")],
            "summary": [
                ParsedProperty(
                    name="summary",
                    value="Bonjour",
                    params=[ParsedPropertyParameter(name="LANGUAGE", values=["fr"])],
                )
            ],
        }
    )
    dumped = event.model_dump(mode="json", context={"ics": True})
    assert "__property_params__" not in dumped
    assert dumped["summary"] == "Bonjour"

    first = event.__encode_component_root__()
    second = event.__encode_component_root__()
    expected_params = [ParsedPropertyParameter(name="LANGUAGE", values=["fr"])]
    first_summary = next(p for p in first.properties if p.name == "summary")
    second_summary = next(p for p in second.properties if p.name == "summary")
    assert first_summary.params == expected_params
    assert second_summary.params == expected_params
    assert first_summary.params is not second_summary.params
    assert first_summary.params[0].values is not second_summary.params[0].values


@pytest.mark.parametrize(
    "component_cls",
    [Event, Todo, Journal, Recurrences],
    ids=["event", "todo", "journal", "recurrences"],
)
def test_rdate_period_emits_value_period_on_all_rdate_components(
    component_cls: type[Event | Todo | Journal | Recurrences],
) -> None:
    """All components using RDateList emit VALUE=PERIOD only for Period items."""
    period = Period(
        start=datetime.datetime(2025, 1, 5, 14, 0, tzinfo=_UTC),
        duration=datetime.timedelta(hours=1),
    )
    dt = datetime.datetime(2025, 1, 6, 14, 0, tzinfo=_UTC)
    component = component_cls(dtstart=dt, rdate=[period, dt])
    encoded = component.__encode_component_root__()
    rdate_props = [p for p in encoded.properties if p.name == "rdate"]
    assert len(rdate_props) == 2
    assert rdate_props[0].params == [
        ParsedPropertyParameter(name="VALUE", values=["PERIOD"])
    ]
    assert rdate_props[1].params is None


def test_freebusy_period_omits_value_period() -> None:
    """FREEBUSY defaults to PERIOD and does not emit VALUE=PERIOD."""
    fb = FreeBusy(
        uid="fb-1",
        freebusy=[
            Period(
                start=datetime.datetime(2025, 1, 5, 14, 0, tzinfo=_UTC),
                end=datetime.datetime(2025, 1, 5, 15, 0, tzinfo=_UTC),
            )
        ],
    )
    encoded = fb.__encode_component_root__()
    fb_props = [p for p in encoded.properties if p.name == "freebusy"]
    assert fb_props == [
        ParsedProperty(
            name="freebusy",
            value="20250105T140000Z/20250105T150000Z",
            params=None,
        )
    ]


_RICH_EVENT_ICS = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20250101T000000Z
UID:raw-1
DTSTART;VALUE=DATE-TIME;TZID=America/New_York:20250101T090000
SUMMARY;LANGUAGE=en;ALTREP="http://example.com/s";VALUE=TEXT;X-TAG=a:Hello\\, world
CATEGORIES;X-SRC=cat:WORK,PERSONAL
ATTENDEE;CN=Alice;X-ROLE=lead:mailto:alice@example.com
ATTENDEE;CN=Bob:mailto:bob@example.com
X-VENDOR;X-OPT=1,2:raw\\;value
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER;RELATED=END:-PT15M
DESCRIPTION;LANGUAGE=fr:Rappel
END:VALARM
BEGIN:VLOCATION
UID:loc-1
LOCATION-TYPE;X-LOC=1:auditorium,parking
NAME:Main Hall
END:VLOCATION
END:VEVENT
BEGIN:VTODO
DTSTAMP:20250101T000000Z
UID:todo-1
SUMMARY;LANGUAGE=de:Aufgabe
END:VTODO
BEGIN:VJOURNAL
DTSTAMP:20250101T000000Z
UID:journal-1
SUMMARY;ALTREP="http://example.com/j":Note
END:VJOURNAL
END:VCALENDAR
"""


def test_raw_properties_empty_by_default_and_for_direct_models() -> None:
    """raw_properties stays empty outside retain_raw_properties() and on direct models."""
    calendar = IcsCalendarStream.calendar_from_ics(_RICH_EVENT_ICS)
    assert calendar.raw_properties == {}
    assert calendar.events[0].raw_properties == {}
    assert calendar.events[0].alarm[0].raw_properties == {}
    assert calendar.events[0].locations[0].raw_properties == {}
    assert calendar.todos[0].raw_properties == {}
    assert calendar.journal[0].raw_properties == {}

    direct = Event(
        uid="direct-1",
        dtstamp=datetime.datetime(2025, 1, 1, 0, 0, tzinfo=_UTC),
        summary="Direct",
    )
    assert direct.raw_properties == {}


def test_retain_raw_properties_captures_metadata_across_components() -> None:
    """retain_raw_properties() retains params, VALUE, raw text, repeats, and extras."""
    with retain_raw_properties():
        calendar = IcsCalendarStream.calendar_from_ics(_RICH_EVENT_ICS)

    assert calendar.raw_properties["prodid"][0].value == "-//Example//Example//EN"

    event = calendar.events[0]
    assert event.summary == "Hello, world"
    summary_prop = event.raw_properties["summary"][0]
    assert summary_prop.value == r"Hello\, world"
    assert summary_prop.get_parameter_value("language") == "en"
    assert summary_prop.get_parameter_value("ALTREP") == "http://example.com/s"
    assert summary_prop.get_parameter_value("VALUE") == "TEXT"
    assert summary_prop.get_parameter_value("X-TAG") == "a"

    dtstart_prop = event.raw_properties["dtstart"][0]
    assert dtstart_prop.get_parameter_value("VALUE") == "DATE-TIME"
    assert dtstart_prop.get_parameter_value("TZID") == "America/New_York"

    # Comma-delimited properties remain unexpanded in wire order.
    categories_props = event.raw_properties["categories"]
    assert len(categories_props) == 1
    assert categories_props[0].value == "WORK,PERSONAL"
    assert categories_props[0].get_parameter_value("X-SRC") == "cat"

    # Repeated properties keep per-occurrence parameter association.
    attendees = event.raw_properties["attendee"]
    assert len(attendees) == 2
    assert attendees[0].get_parameter_value("CN") == "Alice"
    assert attendees[0].get_parameter_value("X-ROLE") == "lead"
    assert attendees[1].get_parameter_value("CN") == "Bob"
    assert attendees[1].get_parameter("X-ROLE") is None

    vendor_prop = event.raw_properties["x-vendor"][0]
    assert vendor_prop.value == r"raw\;value"
    assert vendor_prop.get_parameter("X-OPT") == ParsedPropertyParameter(
        name="X-OPT", values=["1", "2"]
    )

    # Subcomponents and sibling components retain their own raw properties.
    alarm = event.alarm[0]
    assert alarm.raw_properties["trigger"][0].get_parameter_value("RELATED") == "END"
    assert (
        alarm.raw_properties["description"][0].get_parameter_value("LANGUAGE") == "fr"
    )

    location = event.locations[0]
    assert location.raw_properties["location-type"][0].value == "auditorium,parking"
    assert (
        location.raw_properties["location-type"][0].get_parameter_value("X-LOC") == "1"
    )

    assert (
        calendar.todos[0].raw_properties["summary"][0].get_parameter_value("LANGUAGE")
        == "de"
    )
    assert (
        calendar.journal[0].raw_properties["summary"][0].get_parameter_value("ALTREP")
        == "http://example.com/j"
    )


def test_retain_raw_properties_preserves_x_wr_timezone_and_vtimezone() -> None:
    """Calendar retains resolved X-WR-TIMEZONE and parsed (not synthesized) VTIMEZONE."""
    ics_resolved = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
X-WR-TIMEZONE;X-SRC=feed:America/New_York
BEGIN:VTIMEZONE
TZID;X-TZ=1:Custom/Test
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0000
TZOFFSETTO:+0000
END:STANDARD
END:VTIMEZONE
END:VCALENDAR
"""
    with retain_raw_properties():
        cal_resolved = IcsCalendarStream.calendar_from_ics(ics_resolved)

    assert (
        cal_resolved.raw_properties["x-wr-timezone"][0].get_parameter_value("X-SRC")
        == "feed"
    )
    custom_tz = next(tz for tz in cal_resolved.timezones if tz.tz_id == "Custom/Test")
    synthesized_tz = next(
        tz for tz in cal_resolved.timezones if tz.tz_id == "America/New_York"
    )
    assert custom_tz.raw_properties["tzid"][0].get_parameter_value("X-TZ") == "1"
    assert custom_tz.standard[0].raw_properties["tzoffsetto"][0].value == "+0000"
    assert synthesized_tz.raw_properties == {}


def test_retain_raw_properties_preserves_unresolved_and_solo_x_wr_timezone() -> None:
    """Calendar retains X-WR-TIMEZONE when unresolved or when it is the only raw property."""
    ics_unresolved = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
X-WR-TIMEZONE;X-SRC=bad:Not/A_Zone
END:VCALENDAR
"""
    with retain_raw_properties():
        cal_unresolved = IcsCalendarStream.calendar_from_ics(ics_unresolved)
        cal_only_x_wr = Calendar.model_validate(
            {
                "x-wr-timezone": [
                    ParsedProperty(
                        name="x-wr-timezone",
                        value="America/New_York",
                        params=[ParsedPropertyParameter(name="X-ONLY", values=["1"])],
                    )
                ]
            }
        )

    assert (
        cal_unresolved.raw_properties["x-wr-timezone"][0].get_parameter_value("X-SRC")
        == "bad"
    )
    assert (
        cal_only_x_wr.raw_properties["x-wr-timezone"][0].get_parameter_value("X-ONLY")
        == "1"
    )


def test_retain_raw_properties_preserves_equality_and_ics_output() -> None:
    """Retained raw properties do not affect equality or serialized ICS output."""
    plain = IcsCalendarStream.calendar_from_ics(_RICH_EVENT_ICS)
    with retain_raw_properties():
        retained = IcsCalendarStream.calendar_from_ics(_RICH_EVENT_ICS)

    assert plain == retained
    assert retained == plain
    assert plain.events[0] == retained.events[0]
    assert retained.events[0] != "not-an-event"
    assert retained.events[0] != retained.events[0].model_copy(
        update={"summary": "Different"}
    )
    assert IcsCalendarStream.calendar_to_ics(
        retained
    ) == IcsCalendarStream.calendar_to_ics(plain)

    direct = Event(
        uid="raw-1",
        dtstamp=datetime.datetime(2025, 1, 1, 0, 0, tzinfo=_UTC),
        summary="Hello",
    )
    with retain_raw_properties():
        parsed_simple = IcsCalendarStream.calendar_from_ics(
            "BEGIN:VCALENDAR\nPRODID:-//E//E//EN\nVERSION:2.0\n"
            "BEGIN:VEVENT\nDTSTAMP:20250101T000000Z\nUID:raw-1\nSUMMARY:Hello\n"
            "END:VEVENT\nEND:VCALENDAR\n"
        ).events[0]
    assert parsed_simple == direct
    assert direct == parsed_simple


def test_retain_raw_properties_excluded_from_model_dump() -> None:
    """Retained raw properties are not leaked into dict or JSON model_dump output."""
    with retain_raw_properties():
        event = IcsCalendarStream.calendar_from_ics(_RICH_EVENT_ICS).events[0]

    dumped = event.model_dump()
    dumped_json = event.model_dump(mode="json", context={"ics": True})
    assert "_raw_properties" not in dumped
    assert "raw_properties" not in dumped
    assert "_raw_properties" not in dumped_json
    assert "raw_properties" not in dumped_json


def _sample_retained_event(source_values: list[str]) -> Event:
    """Parse an event with retained raw properties backed by source_values."""
    source_prop = ParsedProperty(
        name="summary",
        value="Hello",
        params=[ParsedPropertyParameter(name="LANGUAGE", values=source_values)],
    )
    with retain_raw_properties():
        return Event.model_validate(
            {
                "uid": [ParsedProperty(name="uid", value="iso-1")],
                "dtstamp": [ParsedProperty(name="dtstamp", value="20250101T000000Z")],
                "dtstart": [
                    ParsedProperty(
                        name="dtstart",
                        value="20250101T100000Z",
                        params=[ParsedPropertyParameter(name="X-DT", values=["1"])],
                    )
                ],
                "rrule": [ParsedProperty(name="rrule", value="FREQ=DAILY;COUNT=2")],
                "summary": [source_prop],
            }
        )


def test_retain_raw_properties_mapping_is_read_only() -> None:
    """raw_properties exposes a read-only mapping view."""
    event = _sample_retained_event(["en"])
    raw_mapping: Any = event.raw_properties
    with pytest.raises(TypeError):
        raw_mapping["summary"] = ()


def test_retain_raw_properties_survives_copy_pickle_and_timeline() -> None:
    """Retained metadata survives deepcopy, model_copy, pickle, and timeline expansion."""
    event = _sample_retained_event(["en"])
    deep = copy.deepcopy(event)
    copied = event.model_copy(deep=True)
    unpickled = pickle.loads(pickle.dumps(event))

    assert deep.raw_properties["summary"][0].get_parameter_value("LANGUAGE") == "en"
    assert copied.raw_properties["summary"][0].get_parameter_value("LANGUAGE") == "en"
    assert (
        unpickled.raw_properties["summary"][0].get_parameter_value("LANGUAGE") == "en"
    )

    deep.raw_properties["summary"][0].params = None
    copied.raw_properties["summary"][0].params = None
    assert event.raw_properties["summary"][0].get_parameter_value("LANGUAGE") == "en"

    occurrences = list(Calendar(events=[event]).timeline)
    assert len(occurrences) == 2
    assert (
        occurrences[1].raw_properties["dtstart"][0].get_parameter_value("X-DT") == "1"
    )


def test_retain_raw_properties_copy_and_validate_drops_updated_and_extras() -> None:
    """copy_and_validate keeps untouched metadata and drops updated fields and extras."""
    with retain_raw_properties():
        event = Event.model_validate(
            {
                "uid": [ParsedProperty(name="uid", value="cv-1")],
                "dtstamp": [ParsedProperty(name="dtstamp", value="20250101T000000Z")],
                "recurrence-id": [
                    ParsedProperty(
                        name="recurrence-id",
                        value="20250101T100000Z",
                        params=[ParsedPropertyParameter(name="X-RID", values=["1"])],
                    )
                ],
                "summary": [
                    ParsedProperty(
                        name="summary",
                        value="Old",
                        params=[
                            ParsedPropertyParameter(name="LANGUAGE", values=["en"])
                        ],
                    )
                ],
                "location": [
                    ParsedProperty(
                        name="location",
                        value="Room 1",
                        params=[
                            ParsedPropertyParameter(
                                name="ALTREP", values=["http://example.com/r"]
                            )
                        ],
                    )
                ],
                "x-custom": [
                    ParsedProperty(
                        name="x-custom",
                        value="val",
                        params=[ParsedPropertyParameter(name="X-P", values=["1"])],
                    )
                ],
            }
        )

    updated = event.copy_and_validate({"summary": "New", "extras": []})
    assert "summary" not in updated.raw_properties
    assert "x-custom" not in updated.raw_properties
    assert (
        updated.raw_properties["location"][0].get_parameter_value("ALTREP")
        == "http://example.com/r"
    )
    updated.raw_properties["location"][0].params = None
    assert (
        event.raw_properties["location"][0].get_parameter_value("ALTREP")
        == "http://example.com/r"
    )
    assert event.raw_properties["summary"][0].get_parameter_value("LANGUAGE") == "en"

    # Non-field alias keys do not update the field, so their metadata is preserved.
    untouched = event.copy_and_validate({"recurrence-id": "ignored"})
    assert untouched.recurrence_id == event.recurrence_id
    assert (
        untouched.raw_properties["recurrence-id"][0].get_parameter_value("X-RID") == "1"
    )

    cleared = event.copy_and_validate(
        {
            "uid": "cv-2",
            "dtstamp": datetime.datetime(2025, 1, 2, 0, 0, tzinfo=_UTC),
            "recurrence_id": None,
            "summary": "New",
            "location": "Room 2",
            "extras": [],
        }
    )
    assert cleared.raw_properties == {}


def test_retain_raw_properties_composes_with_allow_partial_parse() -> None:
    """Valid components keep raw_properties when allow_partial_parse skips broken ones."""
    ics = """BEGIN:VCALENDAR
PRODID:-//Example//Example//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20250101T000000Z
UID:good-1
DTSTART:20250101T100000Z
SUMMARY;LANGUAGE=es:Hola
END:VEVENT
BEGIN:VEVENT
DTSTAMP:20250101T000000Z
UID:bad-1
DTSTART:not-a-date
END:VEVENT
END:VCALENDAR
"""
    with allow_partial_parse(), retain_raw_properties():
        calendar = IcsCalendarStream.calendar_from_ics(ics)

    assert len(calendar.events) == 1
    assert (
        calendar.events[0].raw_properties["summary"][0].get_parameter_value("LANGUAGE")
        == "es"
    )


@pytest.mark.parametrize(
    ("component_cls", "module_path", "kwargs"),
    [
        pytest.param(
            Event, "ical.event.uid_factory", {"summary": "No UID"}, id="event"
        ),
        pytest.param(Todo, "ical.todo.uid_factory", {"summary": "No UID"}, id="todo"),
        pytest.param(
            Journal, "ical.journal.uid_factory", {"summary": "No UID"}, id="journal"
        ),
        pytest.param(FreeBusy, "ical.freebusy.uid_factory", {}, id="freebusy"),
    ],
)
def test_strict_uid_rejects_omitted_without_synthesizing(
    component_cls: type[Event | Todo | Journal | FreeBusy],
    module_path: str,
    kwargs: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitting uid with allow_missing_uid=False raises CalendarParseError before uid_factory."""
    calls = 0

    def _fake_uid() -> str:
        nonlocal calls
        calls += 1
        return f"generated-{calls}"

    monkeypatch.setattr(module_path, _fake_uid)

    with (
        pytest.raises(CalendarParseError, match="UID is required"),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        component_cls(**kwargs)
    assert calls == 0

    # Outside allow_missing_uid=False, default UUID synthesis remains unchanged.
    created = component_cls(**kwargs)
    assert created.uid == "generated-1"
    assert calls == 1


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        pytest.param({"uid": None}, "UID is required", id="none"),
        pytest.param({"UID": "uppercase-key"}, "UID is required", id="uppercase-key"),
        pytest.param({"uid": ""}, "UID must not be empty", id="empty-str"),
        pytest.param({"uid": "   \t\n"}, "UID must not be empty", id="whitespace-only"),
        pytest.param({"uid": []}, "Input should be a valid string", id="empty-list"),
    ],
)
def test_strict_uid_rejects_invalid_python_inputs(
    kwargs: dict[str, object], match: str
) -> None:
    """Direct construction with allow_missing_uid=False rejects missing, None, and blank UIDs."""
    with (
        pytest.raises(CalendarParseError, match=match),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        Event(**kwargs)


def test_strict_uid_rejects_non_dict_mapping_without_uid() -> None:
    """Non-dict Mapping inputs (e.g. MappingProxyType) cannot bypass allow_missing_uid=False."""
    with (
        pytest.raises(ValidationError, match="UID is required"),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        Event.model_validate(MappingProxyType({"summary": "No UID"}))


def test_strict_uid_copy_and_validate_preserves_uid() -> None:
    """copy_and_validate succeeds under allow_missing_uid=False when UID remains valid."""
    with with_compat_options(CompatOptions(allow_missing_uid=False)):
        event = Event(uid="evt-1", summary="Initial")
        updated = event.copy_and_validate({"summary": "Renamed"})
    assert updated.uid == "evt-1"
    assert updated.summary == "Renamed"


def test_strict_uid_copy_and_validate_rejects_blank_uid() -> None:
    """copy_and_validate rejects blanking UID under allow_missing_uid=False."""
    event = Event(uid="evt-1", summary="Initial")
    with (
        pytest.raises(CalendarParseError, match="UID must not be empty"),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        event.copy_and_validate({"uid": "  "})


def test_strict_uid_assignment_rejects_blank_uid() -> None:
    """Assigning a blank UID under allow_missing_uid=False raises ValidationError."""
    event = Event(uid="evt-1", summary="Initial")
    with (
        pytest.raises(ValidationError, match="UID must not be empty"),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        event.uid = ""


def test_label_preserved_on_typed_properties_with_existing_params() -> None:
    """LABEL survives round-tripping on typed properties whose encoders emit params."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:label-1
DTSTAMP:20250501T080000Z
DTSTART:20250501T090000Z
RDATE;VALUE=PERIOD;LABEL=Extra slot:20250502T090000Z/PT1H
URL;LABEL=Agenda:https://example.com/agenda
IMAGE;VALUE=URI;DISPLAY=BADGE;LABEL=Logo:https://example.com/logo.png
END:VEVENT
END:VCALENDAR"""
    output = IcsCalendarStream.calendar_to_ics(IcsCalendarStream.calendar_from_ics(ics))
    assert "URL;LABEL=Agenda:https://example.com/agenda" in output
    assert (
        "IMAGE;DISPLAY=BADGE;VALUE=URI;LABEL=Logo:https://example.com/logo.png"
        in output
    )
    assert "RDATE;LABEL=Extra slot;VALUE=PERIOD:20250502T090000Z/PT1H" in output


def test_conference_label_clear_does_not_resurrect_old_label() -> None:
    """Conference models LABEL directly so clearing label drops it on re-encode."""
    ics = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:conf-label-1
DTSTAMP:20250501T080000Z
DTSTART:20250501T090000Z
CONFERENCE;VALUE=URI;LABEL="Old room":https://meet.example.com/room
END:VEVENT
END:VCALENDAR"""
    cal = IcsCalendarStream.calendar_from_ics(ics)
    cal.events[0].conference[0].label = None
    output = IcsCalendarStream.calendar_to_ics(cal)
    assert "LABEL=" not in output
    assert "CONFERENCE;VALUE=URI:https://meet.example.com/room" in output


@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param("URL;LABEL=A;LABEL=B:https://example.com", id="duplicate-label"),
        pytest.param(
            "URL;label=A;LABEL=B:https://example.com",
            id="duplicate-label-case-insensitive",
        ),
        pytest.param("URL;LABEL=A,B:https://example.com", id="multi-value-label"),
        pytest.param(
            "X-LINK;LABEL=A;LABEL=B:https://example.com", id="extra-duplicate-label"
        ),
    ],
)
def test_component_rejects_duplicate_and_multi_value_label(prop_line: str) -> None:
    """RFC 7986 §6.4: ComponentModel rejects duplicate or multi-valued LABEL on any property."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Test//EN\n"
        "BEGIN:VEVENT\n"
        "UID:label-err-1\n"
        "DTSTAMP:20250501T080000Z\n"
        "DTSTART:20250501T090000Z\n"
        f"{prop_line}\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    with pytest.raises(CalendarParseError, match="LABEL"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_component_allows_repeated_x_param() -> None:
    """RFC 5545 allows X-* extension parameters to occur more than once on a property."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "VERSION:2.0\n"
        "PRODID:-//Test//EN\n"
        "BEGIN:VEVENT\n"
        "UID:x-param-1\n"
        "DTSTAMP:20250501T080000Z\n"
        "DTSTART:20250501T090000Z\n"
        "X-LINK;X-TAG=a;X-TAG=b:https://example.com\n"
        "END:VEVENT\n"
        "END:VCALENDAR\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert len(cal.events[0].extras) == 1
    assert cal.events[0].extras[0].params is not None
    assert len(cal.events[0].extras[0].params) == 2


def test_property_spec_explicit_value_type_emits_once() -> None:
    """PropertySpec(explicit_value_type=...) prepends VALUE without duplicating it."""

    class _Model(ComponentModel):
        interval: Annotated[
            datetime.timedelta, PropertySpec(explicit_value_type="DURATION")
        ]
        day: Annotated[datetime.date, PropertySpec(explicit_value_type="DATE")]

    model = _Model(
        interval=datetime.timedelta(hours=1),
        day=datetime.date(2025, 5, 1),
    )
    encoded = model.__encode_component_root__()
    assert encoded.properties == [
        ParsedProperty(
            name="interval",
            value="PT1H",
            params=[ParsedPropertyParameter(name="VALUE", values=["DURATION"])],
        ),
        ParsedProperty(
            name="day",
            value="20250501",
            params=[ParsedPropertyParameter(name="VALUE", values=["DATE"])],
        ),
    ]


def test_concept_and_refid_roundtrip_across_components() -> None:
    """CONCEPT and REFID parse into typed fields and round-trip on Calendar, Event, FreeBusy, and Alarm."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "CONCEPT:https://example.com/calendars/work\r\n"
        "REFID:workspace-1\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "CONCEPT;X-TAXONOMY=v1:https://example.com/events/music;live,1\r\n"
        r"REFID;X-GROUP=travel:trip\;2025\,eu"
        "\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Reminder\r\n"
        "CONCEPT:urn:example:alarm:reminder\r\n"
        "REFID:alarm-group-1\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "CONCEPT:https://example.com/freebusy/work\r\n"
        "REFID:fb-group-1\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.concept == ["https://example.com/calendars/work"]
    assert cal.refid == ["workspace-1"]
    assert cal.events[0].concept == ["https://example.com/events/music;live,1"]
    assert cal.events[0].refid == ["trip;2025,eu"]
    assert cal.events[0].alarm[0].concept == ["urn:example:alarm:reminder"]
    assert cal.events[0].alarm[0].refid == ["alarm-group-1"]
    assert cal.freebusy[0].concept == ["https://example.com/freebusy/work"]
    assert cal.freebusy[0].refid == ["fb-group-1"]

    serialized = IcsCalendarStream.calendar_to_ics(cal)
    unfolded = serialized.replace("\r\n ", "").replace("\n ", "")
    assert "CONCEPT;X-TAXONOMY=v1:https://example.com/events/music;live,1" in unfolded
    assert r"REFID;X-GROUP=travel:trip\;2025\,eu" in unfolded
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].concept == cal.events[0].concept
    assert reparsed.events[0].refid == cal.events[0].refid


def test_concept_python_construction_rejects_invalid_uri() -> None:
    """Direct Python construction rejects non-URI CONCEPT values."""
    with pytest.raises(CalendarParseError, match="Expected a valid URI with scheme"):
        Event(
            uid="evt-bad-concept",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            concept=[Uri("not-a-uri")],
        )


def test_refid_python_construction_rejects_empty_string() -> None:
    """Direct Python construction rejects empty REFID values."""
    with pytest.raises(CalendarParseError, match="at least 1 character"):
        Event(
            uid="evt-bad-refid",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            refid=[""],
        )


def test_observance_concept_and_refid_roundtrip() -> None:
    """STANDARD observance parses and round-trips CONCEPT and REFID."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:Etc/UTC\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:19700101T000000\r\n"
        "TZOFFSETFROM:+0000\r\n"
        "TZOFFSETTO:+0000\r\n"
        "CONCEPT:https://example.com/tz/utc\r\n"
        "REFID:tz-group-1\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.timezones[0].standard[0].concept == ["https://example.com/tz/utc"]
    assert cal.timezones[0].standard[0].refid == ["tz-group-1"]
    serialized = IcsCalendarStream.calendar_to_ics(cal)
    assert "CONCEPT:https://example.com/tz/utc" in serialized
    assert "REFID:tz-group-1" in serialized


def test_order_and_derived_preserved_on_typed_properties() -> None:
    """ORDER and DERIVED round-trip on typed properties without resurrecting cleared LABEL."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "ATTACH;ORDER=1;DERIVED=TRUE:https://example.com/a.pdf\r\n"
        "CONFERENCE;VALUE=URI;ORDER=2;LABEL=Call:https://example.com/meet\r\n"
        "LINK;VALUE=URI;LINKREL=alternate;ORDER=3;LABEL=Docs:https://example.com/docs\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    cal.events[0].conference[0].label = None
    cal.events[0].link[0].label = None
    out = IcsCalendarStream.calendar_to_ics(cal)
    assert "ATTACH;ORDER=1;DERIVED=TRUE:https://example.com/a.pdf" in out
    assert "CONFERENCE;VALUE=URI;ORDER=2:https://example.com/meet" in out
    assert "LINK;VALUE=URI;LINKREL=alternate;ORDER=3:https://example.com/docs" in out
    assert "LABEL=Call" not in out
    assert "LABEL=Docs" not in out


def test_ignored_styled_description_does_not_shift_extra_params_onto_sibling() -> None:
    """Ignoring an unknown-VALUE STYLED-DESCRIPTION does not leak its X-* or LABEL onto siblings."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-sd-xparam\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "STYLED-DESCRIPTION;VALUE=X-FUTURE;DERIVED=TRUE;X-IGN=1;LABEL=Drop:opaque\r\n"
        "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html;X-KEPT=2;LABEL=Keep:<p>hi</p>\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    out = IcsCalendarStream.calendar_to_ics(cal)
    assert "X-KEPT=2" in out
    assert "LABEL=Keep" in out
    assert "X-IGN=1" not in out
    assert "LABEL=Drop" not in out


def test_property_model_in_place_list_mutation_keeps_extra_params_attached() -> None:
    """Reordering or popping PropertyModel items in place keeps each item's extra params."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-mutate-params\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "ATTENDEE;X-ROLE=first:mailto:a@example.com\r\n"
        "ATTENDEE;X-ROLE=second:mailto:b@example.com\r\n"
        "ATTACH;DERIVED=TRUE;X-DOC=drop:https://example.com/1.pdf\r\n"
        "ATTACH;X-DOC=keep:https://example.com/2.pdf\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    event = cal.events[0]
    event.attendees.reverse()
    event.attach.pop(0)
    out = IcsCalendarStream.calendar_to_ics(cal)
    assert "ATTENDEE;X-ROLE=second:mailto:b@example.com" in out
    assert "ATTENDEE;X-ROLE=first:mailto:a@example.com" in out
    assert "ATTACH;X-DOC=keep:https://example.com/2.pdf" in out
    assert "X-DOC=drop" not in out
    assert "DERIVED=TRUE" not in out


def test_copy_and_validate_preserves_property_model_extra_params() -> None:
    """ComponentModel.copy_and_validate preserves PropertyModel extra params."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-copy-params\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "ATTENDEE;X-FOO=bar;DERIVED=TRUE:mailto:a@example.com\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    updated = cal.events[0].copy_and_validate({"summary": "Edited"})
    out = IcsCalendarStream.calendar_to_ics(Calendar(events=[updated]))
    assert "X-FOO=bar" in out
    assert "DERIVED=TRUE" in out


def test_rdate_union_period_extra_params_do_not_leak_onto_datetime_sibling() -> None:
    """Period RDATE params stay on the Period item and do not leak onto datetime siblings."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-rdate-union\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "RDATE;VALUE=PERIOD;LABEL=Slot;DERIVED=TRUE:20250502T090000Z/PT1H\r\n"
        "RDATE:20250503T090000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    cal.events[0].rdate.reverse()
    out = IcsCalendarStream.calendar_to_ics(cal)
    assert "RDATE:20250503T090000Z\n" in out
    assert "RDATE;LABEL=Slot;DERIVED=TRUE;VALUE=PERIOD:20250502T090000Z/PT1H\n" in out


def test_primitive_typed_property_preserves_repeated_x_params_on_roundtrip() -> None:
    """Primitive typed properties preserve repeated X-* params across round-trip and copy_and_validate."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-xparam-1\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART;X-TAG=a;x-tag=b:20250501T090000Z\r\n"
        "STATUS;X-EXT=1:CONFIRMED\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    serialized = IcsCalendarStream.calendar_to_ics(cal)
    assert "DTSTART;X-TAG=a;X-TAG=b:20250501T090000Z\n" in serialized
    assert "STATUS;X-EXT=1:CONFIRMED\n" in serialized

    updated = cal.events[0].copy_and_validate({"summary": "Renamed"})
    updated_ics = IcsCalendarStream.calendar_to_ics(Calendar(events=[updated]))
    assert "DTSTART;X-TAG=a;X-TAG=b:20250501T090000Z\n" in updated_ics
    assert "STATUS;X-EXT=1:CONFIRMED\n" in updated_ics
