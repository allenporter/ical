"""Tests for timeline related calendar eents."""

from __future__ import annotations

from collections.abc import Callable
import datetime
import zoneinfo

import pytest
from pydantic import ValidationError
from typing import Any
from ical.exceptions import CalendarParseError

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat.date_compat import enable_allow_invalid_dates
from ical.component import ComponentModel
from ical.event import Event
from ical.parse_context import with_timezones
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.timeline import Timeline
from ical.timezone import Observance, Timezone
from ical.todo import Todo
from ical.types.recur import (
    Frequency,
    MonthValue,
    Range,
    Recur,
    RecurrenceId,
    Skip,
    Weekday,
    WeekdayValue,
)
from ical.types.utc_offset import UtcOffset


def recur_timeline(event: Event) -> Timeline:
    """Create a timeline for the specified recurring event."""
    calendar = Calendar()
    calendar.events.append(event)
    return calendar.timeline


class FakeModel(ComponentModel):
    """Model under test."""

    recurrence_id: RecurrenceId


def test_recurrence_id_datetime() -> None:
    """Test a recurrence id datetime field."""

    model = FakeModel.model_validate(
        {
            "recurrence_id": [
                ParsedProperty(name="recurrence_id", value="20220724T120000")
            ]
        }
    )
    assert model.recurrence_id == "20220724T120000"


def test_recurrence_id_date() -> None:
    """Test a recurrence id date field."""

    model = FakeModel.model_validate(
        {"recurrence_id": [ParsedProperty(name="recurrence_id", value="20220724")]}
    )
    assert model.recurrence_id == "20220724"


def test_recurrence_id_params_range() -> None:
    """Test that RANGE=THISANDFUTURE is captured on the RecurrenceId."""

    model = FakeModel.model_validate(
        {
            "recurrence_id": [
                ParsedProperty(
                    name="recurrence_id",
                    value="20220724T120000",
                    params=[
                        ParsedPropertyParameter(name="RANGE", values=["THISANDFUTURE"]),
                    ],
                )
            ]
        }
    )
    assert model.recurrence_id == "20220724T120000"
    # The RANGE parameter is now preserved on the RecurrenceId instance.
    assert model.recurrence_id.range == Range.THIS_AND_FUTURE


def test_recurrence_id_tzid_param() -> None:
    """Test that TZID property parameter is parsed and stored on RecurrenceId."""

    ny_tz = zoneinfo.ZoneInfo("America/New_York")
    model = FakeModel.model_validate(
        {
            "recurrence_id": [
                ParsedProperty(
                    name="recurrence_id",
                    value="20250511T020000",
                    params=[
                        ParsedPropertyParameter(
                            name="TZID", values=["America/New_York"]
                        ),
                    ],
                )
            ]
        }
    )
    # String value remains the plain datetime for backward compatibility.
    assert model.recurrence_id == "20250511T020000"
    # Timezone metadata is accessible.
    assert model.recurrence_id.tzinfo == ny_tz


def test_recurrence_id_tzid_param_from_parse_context() -> None:
    """Test TZID param resolved via ParseContext tzinfos mapping."""

    ny_tz = zoneinfo.ZoneInfo("America/New_York")
    with with_timezones({"Custom/New_York": ny_tz}):
        model = FakeModel.model_validate(
            {
                "recurrence_id": [
                    ParsedProperty(
                        name="recurrence_id",
                        value="20250511T020000",
                        params=[
                            ParsedPropertyParameter(
                                name="TZID", values=["Custom/New_York"]
                            ),
                        ],
                    )
                ]
            }
        )
    assert model.recurrence_id == "20250511T020000"
    assert model.recurrence_id.tzinfo == ny_tz


def test_recurrence_id_unrecognized_tzid_not_overwritten_by_default_tzinfo() -> None:
    """An explicit unrecognized TZID must not fall back to X-WR-TIMEZONE default_tzinfo."""
    ny_tz = zoneinfo.ZoneInfo("America/New_York")
    with with_timezones({}, default_tzinfo=ny_tz):
        model = FakeModel.model_validate(
            {
                "recurrence_id": [
                    ParsedProperty(
                        name="recurrence-id",
                        value="20250511T020000",
                        params=[
                            ParsedPropertyParameter(
                                name="TZID", values=["Invalid/NonExistent"]
                            ),
                        ],
                    )
                ]
            }
        )
    assert model.recurrence_id == "20250511T020000"
    assert model.recurrence_id.tzinfo is None


def test_recurrence_id_no_params() -> None:
    """Test that tzinfo and range default to None / NONE when no params."""
    model = FakeModel.model_validate(
        {
            "recurrence_id": [
                ParsedProperty(name="recurrence_id", value="20220724T120000")
            ]
        }
    )
    assert model.recurrence_id == "20220724T120000"
    assert model.recurrence_id.tzinfo is None
    assert model.recurrence_id.range == Range.NONE


def test_recurrence_id_unknown_tzid_is_ignored() -> None:
    """Test that an unrecognised TZID is skipped without raising an error."""

    model = FakeModel.model_validate(
        {
            "recurrence_id": [
                ParsedProperty(
                    name="recurrence_id",
                    value="20250511T020000",
                    params=[
                        ParsedPropertyParameter(
                            name="TZID", values=["Not/AReal_Timezone"]
                        ),
                    ],
                )
            ]
        }
    )
    # Still parses; unknown TZID is silently dropped.
    assert model.recurrence_id == "20250511T020000"
    assert model.recurrence_id.tzinfo is None


def test_invalid_recurrence_id() -> None:
    """Test for a recurrence id that is not a valid DATE or DATE-TIME string."""
    model = FakeModel.model_validate(
        {"recurrence_id": [ParsedProperty(name="recurrence_id", value="invalid")]}
    )
    assert model.recurrence_id == "invalid"


def test_recurrence_id_non_string_coercion() -> None:
    """Test that non-string values are coerced via str()."""
    model = FakeModel.model_validate({"recurrence_id": 20250511})
    assert model.recurrence_id == "20250511"
    assert model.recurrence_id.tzinfo is None
    assert model.recurrence_id.range == Range.NONE


@pytest.mark.parametrize(
    "recurrence_id_str,expected",
    [
        # Plain date
        ("20250511", datetime.date(2025, 5, 11)),
        # Naive datetime
        ("20250511T020000", datetime.datetime(2025, 5, 11, 2, 0, 0)),
        # UTC datetime
        (
            "20250511T020000Z",
            datetime.datetime(2025, 5, 11, 2, 0, 0, tzinfo=datetime.UTC),
        ),
        # Inline TZID parameter (the original bug from issue #480)
        (
            "TZID=America/New_York:20250511T020000",
            datetime.datetime(
                2025, 5, 11, 2, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
        ),
    ],
)
def test_recurrence_id_to_value(
    recurrence_id_str: str,
    expected: datetime.date | datetime.datetime,
) -> None:
    """Test RecurrenceId.to_value for all supported input formats."""
    result = RecurrenceId.to_value(recurrence_id_str)
    assert result == expected


def test_recurrence_id_to_value_inline_tzid_returns_aware() -> None:
    """Test that the inline TZID format produces a tz-aware datetime."""
    result = RecurrenceId.to_value("TZID=America/Los_Angeles:20250101T090000")
    assert isinstance(result, datetime.datetime)
    assert result.tzinfo is not None
    assert result.tzinfo == zoneinfo.ZoneInfo("America/Los_Angeles")
    assert result.year == 2025
    assert result.month == 1
    assert result.day == 1
    assert result.hour == 9


def test_recurrence_id_to_value_preserves_instance_tzinfo() -> None:
    """Test that RecurrenceId.to_value preserves .tzinfo attached to a RecurrenceId instance."""
    ny_tz = zoneinfo.ZoneInfo("America/New_York")
    rid = RecurrenceId("20250511T020000", tzinfo=ny_tz)
    result = RecurrenceId.to_value(rid)
    assert result == datetime.datetime(2025, 5, 11, 2, 0, 0, tzinfo=ny_tz)
    assert isinstance(result, datetime.datetime)
    assert result.tzinfo == ny_tz


@pytest.mark.parametrize(
    ("raw", "expected_tz"),
    [
        ("20250511T020000Z", datetime.UTC),
        ("BADVALUET000000Z", None),
        ("123456789012345Z", None),
    ],
    ids=["valid_utc", "bad_16_char_z", "digits_16_char_z"],
)
def test_recurrence_id_parse_utc_suffix_requires_valid_datetime(
    raw: str, expected_tz: datetime.tzinfo | None
) -> None:
    """Only values matching the YYYYMMDDTHHMMSSZ pattern receive UTC tzinfo."""
    rid = RecurrenceId.__parse_property_value__(raw)
    assert rid == raw
    assert rid.tzinfo is expected_tz


def test_recurrence_id_to_value_keeps_datetime_under_allow_invalid_dates() -> None:
    """allow_invalid_dates does not truncate DATE-TIME strings in RecurrenceId.to_value."""
    with enable_allow_invalid_dates():
        result = RecurrenceId.to_value("20250511T020000")
    assert result == datetime.datetime(2025, 5, 11, 2, 0, 0)
    assert isinstance(result, datetime.datetime)


def test_recurrence_id_to_value_rejects_invalid_datetime_under_allow_invalid_dates() -> (
    None
):
    """allow_invalid_dates does not accept malformed DATE-TIME strings as dates."""
    with (
        enable_allow_invalid_dates(),
        pytest.raises(ValueError, match="DATE-TIME pattern"),
    ):
        RecurrenceId.to_value("20250511TINVALID")


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ("BADVALUET000000", "DATE-TIME pattern"),
        ("not-a-date", "DATE pattern"),
    ],
    ids=["invalid_datetime", "invalid_date"],
)
def test_recurrence_id_to_value_invalid_values(raw: str, match: str) -> None:
    """Invalid strings dispatch to the matching parser and raise ValueError."""
    with pytest.raises(ValueError, match=match):
        RecurrenceId.to_value(raw)


@pytest.mark.parametrize(
    ("raw", "expected_tz"),
    [
        ("RANGE=THISANDFUTURE:20250511T020000", "America/New_York"),
        ("TZID=America/Chicago:20250511T020000", "America/Chicago"),
    ],
    ids=["inline_range_keeps_instance_tz", "inline_tzid_wins"],
)
def test_recurrence_id_to_value_inline_params_tzinfo_precedence(
    raw: str, expected_tz: str
) -> None:
    """Inline TZID overrides instance tzinfo while parameter-only prefixes keep it."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    rid = RecurrenceId(raw, tzinfo=ny)
    result = RecurrenceId.to_value(rid)
    assert result == datetime.datetime(
        2025, 5, 11, 2, 0, 0, tzinfo=zoneinfo.ZoneInfo(expected_tz)
    )


def test_recurrence_id_to_value_inline_range_ignores_default_tzinfo() -> None:
    """Ambient X-WR-TIMEZONE does not override instance or naive tzinfo on inline prefixes."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    chicago = zoneinfo.ZoneInfo("America/Chicago")
    with with_timezones({}, default_tzinfo=ny):
        aware = RecurrenceId.to_value(
            RecurrenceId("RANGE=THISANDFUTURE:20250511T020000", tzinfo=chicago)
        )
        naive = RecurrenceId.to_value("RANGE=THISANDFUTURE:20250511T020000")
    assert aware == datetime.datetime(2025, 5, 11, 2, 0, 0, tzinfo=chicago)
    assert naive == datetime.datetime(2025, 5, 11, 2, 0, 0)
    assert isinstance(naive, datetime.datetime)
    assert naive.tzinfo is None


def test_recur_as_rrule_empty_bysetpos() -> None:
    """Empty by_setpos expands natively without restricting occurrences."""
    rule = Recur(freq=Frequency.DAILY, count=2).as_rrule(datetime.date(2025, 1, 1))
    assert list(rule) == [
        datetime.date(2025, 1, 1),
        datetime.date(2025, 1, 2),
    ]


@pytest.mark.parametrize(
    "start,end,rrule,expected",
    [
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(freq=Frequency.DAILY, until=datetime.date(2022, 8, 4)),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 2), datetime.date(2022, 8, 3)),
                (datetime.date(2022, 8, 3), datetime.date(2022, 8, 4)),
                (datetime.date(2022, 8, 4), datetime.date(2022, 8, 5)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(freq=Frequency.DAILY, until=datetime.date(2022, 8, 4), interval=2),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 3), datetime.date(2022, 8, 4)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(freq=Frequency.DAILY, count=3),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 2), datetime.date(2022, 8, 3)),
                (datetime.date(2022, 8, 3), datetime.date(2022, 8, 4)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(freq=Frequency.DAILY, interval=2, count=3),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 3), datetime.date(2022, 8, 4)),
                (datetime.date(2022, 8, 5), datetime.date(2022, 8, 6)),
            ],
        ),
        (
            datetime.datetime(2022, 8, 1, 9, 30, 0),
            datetime.datetime(2022, 8, 1, 10, 0, 0),
            Recur(freq=Frequency.DAILY, until=datetime.datetime(2022, 8, 4, 9, 30, 0)),
            [
                (
                    datetime.datetime(2022, 8, 1, 9, 30, 0),
                    datetime.datetime(2022, 8, 1, 10, 0, 0),
                ),
                (
                    datetime.datetime(2022, 8, 2, 9, 30, 0),
                    datetime.datetime(2022, 8, 2, 10, 0, 0),
                ),
                (
                    datetime.datetime(2022, 8, 3, 9, 30, 0),
                    datetime.datetime(2022, 8, 3, 10, 0, 0),
                ),
                (
                    datetime.datetime(2022, 8, 4, 9, 30, 0),
                    datetime.datetime(2022, 8, 4, 10, 0, 0),
                ),
            ],
        ),
    ],
)
def test_day_iteration(
    start: datetime.datetime | datetime.date,
    end: datetime.datetime | datetime.date,
    rrule: Recur,
    expected: list[tuple[datetime.date, datetime.date]],
) -> None:
    """Test recurrence rules for day frequency."""
    event = Event(
        summary="summary",
        start=start,
        end=end,
        rrule=rrule,
    )
    timeline = recur_timeline(event)
    assert [(e.start, e.end) for e in timeline] == expected


@pytest.mark.parametrize(
    "start,end,rrule,expected",
    [
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.WEEKLY,
                until=datetime.date(2022, 9, 6),
                byday=[WeekdayValue(Weekday.MONDAY)],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 8), datetime.date(2022, 8, 9)),
                (datetime.date(2022, 8, 15), datetime.date(2022, 8, 16)),
                (datetime.date(2022, 8, 22), datetime.date(2022, 8, 23)),
                (datetime.date(2022, 8, 29), datetime.date(2022, 8, 30)),
                (datetime.date(2022, 9, 5), datetime.date(2022, 9, 6)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.WEEKLY,
                until=datetime.date(2022, 9, 6),
                interval=2,
                byday=[WeekdayValue(Weekday.MONDAY)],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 15), datetime.date(2022, 8, 16)),
                (datetime.date(2022, 8, 29), datetime.date(2022, 8, 30)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.WEEKLY,
                count=3,
                byday=[WeekdayValue(Weekday.MONDAY)],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 8), datetime.date(2022, 8, 9)),
                (datetime.date(2022, 8, 15), datetime.date(2022, 8, 16)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.WEEKLY,
                interval=2,
                count=3,
                byday=[WeekdayValue(Weekday.MONDAY)],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 8, 15), datetime.date(2022, 8, 16)),
                (datetime.date(2022, 8, 29), datetime.date(2022, 8, 30)),
            ],
        ),
    ],
)
def test_weekly_iteration(
    start: datetime.date | datetime.date,
    end: datetime.date | datetime.date,
    rrule: Recur,
    expected: list[tuple[datetime.date, datetime.date]],
) -> None:
    """Test recurrence rules for weekly frequency."""
    event = Event(
        summary="summary",
        start=start,
        end=end,
        rrule=rrule,
    )
    timeline = recur_timeline(event)
    assert [(e.start, e.end) for e in timeline] == expected


@pytest.mark.parametrize(
    "start,end,rrule,expected",
    [
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.MONTHLY,
                until=datetime.date(2023, 1, 1),
                bymonthday=[1],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 9, 1), datetime.date(2022, 9, 2)),
                (datetime.date(2022, 10, 1), datetime.date(2022, 10, 2)),
                (datetime.date(2022, 11, 1), datetime.date(2022, 11, 2)),
                (datetime.date(2022, 12, 1), datetime.date(2022, 12, 2)),
                (datetime.date(2023, 1, 1), datetime.date(2023, 1, 2)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.MONTHLY,
                until=datetime.date(2023, 1, 1),
                interval=2,
                bymonthday=[1],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 10, 1), datetime.date(2022, 10, 2)),
                (datetime.date(2022, 12, 1), datetime.date(2022, 12, 2)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(freq=Frequency.MONTHLY, count=3, bymonthday=[1]),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 9, 1), datetime.date(2022, 9, 2)),
                (datetime.date(2022, 10, 1), datetime.date(2022, 10, 2)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur(
                freq=Frequency.MONTHLY,
                interval=2,
                count=3,
                bymonthday=[1],
            ),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 10, 1), datetime.date(2022, 10, 2)),
                (datetime.date(2022, 12, 1), datetime.date(2022, 12, 2)),
            ],
        ),
        (
            datetime.datetime(2022, 8, 2, 9, 0, 0),
            datetime.datetime(2022, 8, 2, 9, 30, 0),
            Recur(
                freq=Frequency.MONTHLY,
                until=datetime.datetime(2023, 1, 1, 0, 0, 0),
                bymonthday=[2],
            ),
            [
                (
                    datetime.datetime(2022, 8, 2, 9, 0, 0),
                    datetime.datetime(2022, 8, 2, 9, 30, 0),
                ),
                (
                    datetime.datetime(2022, 9, 2, 9, 0, 0),
                    datetime.datetime(2022, 9, 2, 9, 30, 0),
                ),
                (
                    datetime.datetime(2022, 10, 2, 9, 0, 0),
                    datetime.datetime(2022, 10, 2, 9, 30, 0),
                ),
                (
                    datetime.datetime(2022, 11, 2, 9, 0, 0),
                    datetime.datetime(2022, 11, 2, 9, 30, 0),
                ),
                (
                    datetime.datetime(2022, 12, 2, 9, 0, 0),
                    datetime.datetime(2022, 12, 2, 9, 30, 0),
                ),
            ],
        ),
        (
            datetime.date(2022, 8, 7),
            datetime.date(2022, 8, 8),
            Recur(
                freq=Frequency.MONTHLY,
                interval=2,
                count=3,
                byday=[WeekdayValue(weekday=Weekday.SUNDAY, occurrence=1)],
            ),
            [
                (datetime.date(2022, 8, 7), datetime.date(2022, 8, 8)),
                (datetime.date(2022, 10, 2), datetime.date(2022, 10, 3)),
                (datetime.date(2022, 12, 4), datetime.date(2022, 12, 5)),
            ],
        ),
        (
            datetime.date(2022, 8, 7),
            datetime.date(2022, 8, 8),
            Recur(
                freq=Frequency.MONTHLY,
                count=3,
                byday=[WeekdayValue(weekday=Weekday.SUNDAY, occurrence=-1)],
            ),
            [
                (datetime.date(2022, 8, 28), datetime.date(2022, 8, 29)),
                (datetime.date(2022, 9, 25), datetime.date(2022, 9, 26)),
                (datetime.date(2022, 10, 30), datetime.date(2022, 10, 31)),
            ],
        ),
        (
            datetime.date(2022, 8, 1),
            datetime.date(2022, 8, 2),
            Recur.from_rrule("FREQ=MONTHLY;INTERVAL=2;COUNT=3;BYMONTHDAY=1"),
            [
                (datetime.date(2022, 8, 1), datetime.date(2022, 8, 2)),
                (datetime.date(2022, 10, 1), datetime.date(2022, 10, 2)),
                (datetime.date(2022, 12, 1), datetime.date(2022, 12, 2)),
            ],
        ),
    ],
)
def test_monthly_iteration(
    start: datetime.date | datetime.date,
    end: datetime.date | datetime.date,
    rrule: Recur,
    expected: list[tuple[datetime.date, datetime.date]],
) -> None:
    """Test recurrency rules for monthly frequency."""
    event = Event(
        summary="summary",
        start=start,
        end=end,
        rrule=rrule,
    )
    timeline = recur_timeline(event)
    assert [(e.start, e.end) for e in timeline] == expected


def test_recur_no_bound() -> None:
    """Test a recurrence rule with no end date."""

    event = Event(
        summary="summary",
        start=datetime.date(2022, 8, 1),
        end=datetime.date(2022, 8, 2),
        rrule=Recur(freq=Frequency.DAILY, interval=2),
    )
    timeline = recur_timeline(event)

    def on_date(day: datetime.date) -> list[datetime.date]:
        return [e.start for e in timeline.on_date(day)]

    assert on_date(datetime.date(2022, 8, 1)) == [datetime.date(2022, 8, 1)]
    assert on_date(datetime.date(2022, 8, 2)) == []
    assert on_date(datetime.date(2022, 8, 3)) == [datetime.date(2022, 8, 3)]

    assert on_date(datetime.date(2025, 1, 1)) == [datetime.date(2025, 1, 1)]
    assert on_date(datetime.date(2025, 1, 2)) == []
    assert on_date(datetime.date(2025, 1, 3)) == [datetime.date(2025, 1, 3)]

    assert on_date(datetime.date(2035, 9, 1)) == []
    assert on_date(datetime.date(2035, 9, 2)) == [datetime.date(2035, 9, 2)]
    assert on_date(datetime.date(2035, 9, 3)) == []


def test_merged_recur_event_timeline() -> None:
    """Test merged recurring and events timeline."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Morning exercise",
                start=datetime.datetime(2022, 8, 2, 6, 0, 0),
                end=datetime.datetime(2022, 8, 2, 7, 0, 0),
                rrule=Recur(freq=Frequency.DAILY),
            ),
            Event(
                summary="Meeting",
                start=datetime.datetime(2022, 8, 2, 10, 0, 0),
                end=datetime.datetime(2022, 8, 2, 10, 30, 0),
            ),
            Event(
                summary="Trash day",
                start=datetime.date(2022, 8, 3),
                end=datetime.date(2022, 8, 4),
                rrule=Recur(
                    freq=Frequency.WEEKLY, byday=[WeekdayValue(Weekday.WEDNESDAY)]
                ),
            ),
            Event(
                summary="Appointment",
                start=datetime.datetime(2022, 8, 5, 8, 0, 0),
                end=datetime.datetime(2022, 8, 5, 8, 30, 0),
            ),
            Event(
                summary="Pay day",
                start=datetime.date(2022, 8, 15),
                end=datetime.date(2022, 8, 16),
                rrule=Recur(freq=Frequency.MONTHLY, bymonthday=[15]),
            ),
        ]
    )
    events = calendar.timeline.included(
        datetime.date(2022, 8, 1),
        datetime.date(2022, 9, 2),
    )
    assert [(event.start, event.summary) for event in events] == [
        (datetime.datetime(2022, 8, 2, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 2, 10, 0, 0), "Meeting"),
        (datetime.date(2022, 8, 3), "Trash day"),
        (datetime.datetime(2022, 8, 3, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 4, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 5, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 5, 8, 0, 0), "Appointment"),
        (datetime.datetime(2022, 8, 6, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 7, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 8, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 9, 6, 0, 0), "Morning exercise"),
        (datetime.date(2022, 8, 10), "Trash day"),
        (datetime.datetime(2022, 8, 10, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 11, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 12, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 13, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 14, 6, 0, 0), "Morning exercise"),
        (datetime.date(2022, 8, 15), "Pay day"),
        (datetime.datetime(2022, 8, 15, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 16, 6, 0, 0), "Morning exercise"),
        (datetime.date(2022, 8, 17), "Trash day"),
        (datetime.datetime(2022, 8, 17, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 18, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 19, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 20, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 21, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 22, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 23, 6, 0, 0), "Morning exercise"),
        (datetime.date(2022, 8, 24), "Trash day"),
        (datetime.datetime(2022, 8, 24, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 25, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 26, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 27, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 28, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 29, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 30, 6, 0, 0), "Morning exercise"),
        (datetime.date(2022, 8, 31), "Trash day"),
        (datetime.datetime(2022, 8, 31, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 9, 1, 6, 0, 0), "Morning exercise"),
    ]


def test_exclude_date() -> None:
    """Test recurrence rule with date exclusions."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Morning exercise",
                start=datetime.datetime(2022, 8, 2, 6, 0, 0),
                end=datetime.datetime(2022, 8, 2, 7, 0, 0),
                rrule=Recur(
                    freq=Frequency.DAILY, until=datetime.datetime(2022, 8, 10, 6, 0, 0)
                ),
                exdate=[
                    datetime.datetime(2022, 8, 3, 6, 0, 0),
                    datetime.datetime(2022, 8, 4, 6, 0, 0),
                    datetime.datetime(2022, 8, 6, 6, 0, 0),
                    datetime.datetime(2022, 8, 7, 6, 0, 0),
                ],
            ),
        ]
    )
    events = list(calendar.timeline)
    assert [(event.start, event.summary) for event in events] == [
        (datetime.datetime(2022, 8, 2, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 5, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 8, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 9, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 10, 6, 0, 0), "Morning exercise"),
    ]


def test_rdate() -> None:
    """Test recurrence rule with specific dates and exclusions."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Morning exercise",
                start=datetime.datetime(2022, 8, 2, 6, 0, 0),
                end=datetime.datetime(2022, 8, 2, 7, 0, 0),
                rdate=[
                    datetime.datetime(2022, 8, 2, 6, 0, 0),
                    datetime.datetime(2022, 8, 3, 6, 0, 0),
                    datetime.datetime(2022, 8, 4, 6, 0, 0),
                    datetime.datetime(2022, 8, 5, 6, 0, 0),
                    datetime.datetime(2022, 8, 6, 6, 0, 0),
                    datetime.datetime(2022, 8, 7, 6, 0, 0),
                    datetime.datetime(2022, 8, 8, 6, 0, 0),
                    datetime.datetime(2022, 8, 9, 6, 0, 0),
                    datetime.datetime(2022, 8, 10, 6, 0, 0),
                ],
                exdate=[
                    datetime.datetime(2022, 8, 3, 6, 0, 0),
                    datetime.datetime(2022, 8, 4, 6, 0, 0),
                    datetime.datetime(2022, 8, 6, 6, 0, 0),
                    datetime.datetime(2022, 8, 7, 6, 0, 0),
                ],
            ),
        ]
    )
    events = list(calendar.timeline)
    assert [(event.start, event.summary) for event in events] == [
        (datetime.datetime(2022, 8, 2, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 5, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 8, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 9, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 10, 6, 0, 0), "Morning exercise"),
    ]


def test_year_iteration() -> None:
    """Test iteration with a yearly frequency."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Bi-annual meeting",
                start=datetime.datetime(2022, 1, 2, 6, 0, 0),
                end=datetime.datetime(2022, 1, 2, 7, 0, 0),
                rrule=Recur(freq=Frequency.YEARLY, bymonth=[1, 6], count=4),
            ),
        ]
    )
    events = list(calendar.timeline)
    assert [(event.start, event.summary) for event in events] == [
        (datetime.datetime(2022, 1, 2, 6, 0, 0), "Bi-annual meeting"),
        (datetime.datetime(2022, 6, 2, 6, 0, 0), "Bi-annual meeting"),
        (datetime.datetime(2023, 1, 2, 6, 0, 0), "Bi-annual meeting"),
        (datetime.datetime(2023, 6, 2, 6, 0, 0), "Bi-annual meeting"),
    ]


@pytest.mark.parametrize(
    ("tzinfo", "until_tzinfo"),
    [
        (None, None),
        (zoneinfo.ZoneInfo("America/New_York"), datetime.UTC),
    ],
)
def test_until_time_valid(
    tzinfo: zoneinfo.ZoneInfo | None, until_tzinfo: zoneinfo.ZoneInfo | None
) -> None:
    """Test success cases where until has a valid date or time compared to dtstart."""

    Event(
        summary="Bi-annual meeting",
        start=datetime.datetime(2022, 1, 2, 6, 0, 0, tzinfo=tzinfo),
        end=datetime.datetime(2022, 1, 2, 7, 0, 0, tzinfo=tzinfo),
        rrule=Recur(
            freq=Frequency.DAILY,
            until=datetime.datetime(2022, 8, 4, 6, 0, 0, tzinfo=until_tzinfo),
        ),
    )


def test_until_time_mismatch() -> None:
    """Test cases where until has a different type or timezone than start."""

    # A DATE UNTIL under a floating DATE-TIME start is the end of that day
    event = Event(
        summary="Bi-annual meeting",
        start=datetime.datetime(2022, 1, 2, 6, 0, 0),
        end=datetime.datetime(2022, 1, 2, 7, 0, 0),
        rrule=Recur(
            freq=Frequency.DAILY,
            until=datetime.date(2022, 8, 4),
        ),
    )
    assert event.rrule is not None
    assert event.rrule.until == datetime.datetime(2022, 8, 4, 23, 59, 59)

    with pytest.raises(
        CalendarParseError, match="DTSTART is date local but UNTIL was not"
    ):
        Event(
            summary="Bi-annual meeting",
            start=datetime.datetime(2022, 1, 2, 6, 0, 0),
            end=datetime.datetime(2022, 1, 2, 7, 0, 0),
            rrule=Recur(
                freq=Frequency.DAILY,
                until=datetime.datetime(2022, 8, 4, 1, 0, 0, tzinfo=datetime.UTC),
            ),
        )

    with pytest.raises(
        CalendarParseError, match="DTSTART had UTC or local and UNTIL must be UTC"
    ):
        Event(
            summary="Bi-annual meeting",
            start=datetime.datetime(2022, 1, 2, 6, 0, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2022, 1, 2, 7, 0, 0),
            rrule=Recur(
                freq=Frequency.DAILY,
                until=datetime.datetime(
                    2022, 8, 4, 1, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
                ),
            ),
        )

    with pytest.raises(
        CalendarParseError, match="DTSTART had UTC or local and UNTIL must be UTC"
    ):
        Event(
            summary="Bi-annual meeting",
            start=datetime.datetime(
                2022, 1, 2, 6, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            end=datetime.datetime(2022, 1, 2, 7, 0, 0),
            rrule=Recur(
                freq=Frequency.DAILY,
                until=datetime.datetime(
                    2022, 8, 4, 1, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
                ),
            ),
        )


@pytest.mark.parametrize(
    "recur",
    [
        Recur(freq=Frequency.DAILY, interval=2),
        Recur.from_rrule("FREQ=DAILY;INTERVAL=2"),
    ],
)
def test_recur_as_string(recur: Recur) -> None:
    """Test converting a recurrence rule back to a string."""

    event = Event(
        summary="summary",
        start=datetime.date(2022, 8, 1),
        end=datetime.date(2022, 8, 2),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=DAILY;INTERVAL=2"


@pytest.mark.parametrize(
    "recur",
    [
        Recur(freq=Frequency.DAILY, interval=2),
        Recur.from_rrule("FREQ=DAILY;INTERVAL=2"),
    ],
)
def test_todo_recur_as_string(recur: Recur) -> None:
    """Test converting a recurrence rule back to a string."""

    event = Todo(
        summary="summary",
        due=datetime.date(2022, 8, 1),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=DAILY;INTERVAL=2"


@pytest.mark.parametrize(
    "recur",
    [
        Recur(freq=Frequency.DAILY, until=datetime.datetime(2022, 8, 10, 6, 0, 0)),
        Recur.from_rrule("FREQ=DAILY;UNTIL=20220810T060000"),
    ],
)
def test_recur_until_as_string(recur: Recur) -> None:
    """Test converting a recurrence rule with a date into a string."""

    event = Event(
        summary="summary",
        start=datetime.datetime(2022, 8, 1, 6, 0, 0),
        end=datetime.datetime(2022, 8, 2, 6, 30, 0),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=DAILY;UNTIL=20220810T060000"


@pytest.mark.parametrize(
    ("until", "expected_rrule", "expected_until"),
    [
        (
            datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=datetime.UTC),
            "FREQ=DAILY;UNTIL=20250510T090000Z",
            datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("UTC")),
            "FREQ=DAILY;UNTIL=20250510T090000Z",
            datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(
                2025, 5, 10, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            "FREQ=DAILY;UNTIL=20250510T130000Z",
            datetime.datetime(2025, 5, 10, 13, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(
                2025, 1, 10, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            "FREQ=DAILY;UNTIL=20250110T140000Z",
            datetime.datetime(2025, 1, 10, 14, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(
                2025,
                5,
                10,
                14,
                30,
                0,
                tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30)),
            ),
            "FREQ=DAILY;UNTIL=20250510T090000Z",
            datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(
                2024,
                11,
                3,
                1,
                30,
                0,
                fold=0,
                tzinfo=zoneinfo.ZoneInfo("America/New_York"),
            ),
            "FREQ=DAILY;UNTIL=20241103T053000Z",
            datetime.datetime(2024, 11, 3, 5, 30, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(
                2024,
                11,
                3,
                1,
                30,
                0,
                fold=1,
                tzinfo=zoneinfo.ZoneInfo("America/New_York"),
            ),
            "FREQ=DAILY;UNTIL=20241103T063000Z",
            datetime.datetime(2024, 11, 3, 6, 30, 0, tzinfo=datetime.UTC),
        ),
        (
            datetime.datetime(2025, 5, 10, 9, 0, 0),
            "FREQ=DAILY;UNTIL=20250510T090000",
            datetime.datetime(2025, 5, 10, 9, 0, 0),
        ),
        (
            datetime.date(2025, 5, 10),
            "FREQ=DAILY;UNTIL=20250510",
            datetime.date(2025, 5, 10),
        ),
    ],
    ids=[
        "utc",
        "zoneinfo_utc",
        "new_york_edt",
        "new_york_est",
        "fixed_offset",
        "fall_back_fold0",
        "fall_back_fold1",
        "naive_datetime",
        "date",
    ],
)
def test_recur_until_as_rrule_str_normalizes_aware_to_utc(
    until: datetime.date | datetime.datetime,
    expected_rrule: str,
    expected_until: datetime.date | datetime.datetime,
) -> None:
    """Aware UNTIL values serialize as UTC 'Z' while floating and DATE stay unchanged."""
    recur = Recur(freq=Frequency.DAILY, until=until)
    rrule_str = recur.as_rrule_str()
    assert rrule_str == expected_rrule
    parsed = Recur.from_rrule(rrule_str)
    assert parsed.until == expected_until
    assert type(parsed.until) is type(expected_until)


def test_event_zoneinfo_utc_until_ics_roundtrip() -> None:
    """Event with ZoneInfo('UTC') UNTIL serializes as UTC 'Z' and round-trips."""
    cal = Calendar(
        events=[
            Event(
                summary="UTC meeting",
                start=datetime.datetime(2025, 5, 1, 9, 0, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, 0, tzinfo=datetime.UTC),
                rrule=Recur(
                    freq=Frequency.DAILY,
                    until=datetime.datetime(
                        2025, 5, 10, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("UTC")
                    ),
                ),
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "RRULE:FREQ=DAILY;UNTIL=20250510T090000Z" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    assert parsed.events[0].rrule is not None
    parsed_until = parsed.events[0].rrule.until
    assert parsed_until == datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=datetime.UTC)
    assert isinstance(parsed_until, datetime.datetime)
    assert parsed_until.tzinfo is datetime.UTC


def test_observance_non_utc_until_ics_roundtrip() -> None:
    """Observance with non-UTC aware UNTIL serializes as UTC 'Z' and round-trips."""
    cal = Calendar(
        timezones=[
            Timezone(
                tzid="Custom/Test",
                standard=[
                    Observance(
                        dtstart=datetime.datetime(2020, 11, 1, 2, 0, 0),
                        tzoffsetfrom=UtcOffset(datetime.timedelta(hours=-4)),
                        tzoffsetto=UtcOffset(datetime.timedelta(hours=-5)),
                        rrule=Recur(
                            freq=Frequency.YEARLY,
                            until=datetime.datetime(
                                2025,
                                11,
                                2,
                                1,
                                0,
                                0,
                                tzinfo=zoneinfo.ZoneInfo("America/New_York"),
                            ),
                        ),
                    )
                ],
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "RRULE:FREQ=YEARLY;UNTIL=20251102T050000Z" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    assert parsed.timezones[0].standard[0].rrule is not None
    parsed_until = parsed.timezones[0].standard[0].rrule.until
    assert parsed_until == datetime.datetime(2025, 11, 2, 5, 0, 0, tzinfo=datetime.UTC)
    assert isinstance(parsed_until, datetime.datetime)
    assert parsed_until.tzinfo is datetime.UTC


def test_recur_model_dump_preserves_until_tzinfo_without_ics_context() -> None:
    """Non-ICS model_dump and as_rrule_str leave Recur.until's original tzinfo intact."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    until = datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=ny)
    recur = Recur(freq=Frequency.DAILY, until=until)
    assert recur.as_rrule_str() == "FREQ=DAILY;UNTIL=20250510T130000Z"
    assert recur.until == until
    assert isinstance(recur.until, datetime.datetime)
    assert recur.until.tzinfo == ny
    dumped_until = recur.model_dump()["until"]
    assert dumped_until == until
    assert dumped_until.tzinfo == ny


def test_recur_model_dump_ics_context_normalizes_until_to_utc() -> None:
    """ICS-context JSON dump normalizes timezone-aware Recur.until to UTC."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    until = datetime.datetime(2025, 5, 10, 9, 0, 0, tzinfo=ny)
    recur = Recur(freq=Frequency.DAILY, until=until)
    assert (
        recur.model_dump(mode="json", context={"ics": True})["until"]
        == "20250510T130000Z"
    )


@pytest.mark.parametrize(
    "recur",
    [
        Recur(freq=Frequency.WEEKLY, byday=[WeekdayValue(Weekday.TUESDAY)]),
        Recur.from_rrule("FREQ=WEEKLY;BYDAY=TU"),
    ],
)
def test_recur_by_weekday_as_string(recur: Recur) -> None:
    """Test converting a recurrence rule with a weekday repeat into a string."""
    event = Event(
        summary="summary",
        start=datetime.date(2022, 9, 6),
        end=datetime.date(2022, 9, 7),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=WEEKLY;BYDAY=TU"


@pytest.mark.parametrize(
    "recur",
    [
        Recur(freq=Frequency.MONTHLY, until=datetime.date(2023, 1, 1), bymonthday=[1]),
        Recur.from_rrule("FREQ=MONTHLY;UNTIL=20230101;BYMONTHDAY=1"),
    ],
)
def test_recur_by_monthday_as_string(recur: Recur) -> None:
    """Test converting a recurrence rule with a weekday reepat into a string."""
    event = Event(
        summary="summary",
        start=datetime.date(2022, 9, 6),
        end=datetime.date(2022, 9, 7),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=MONTHLY;UNTIL=20230101;BYMONTHDAY=1"


@pytest.mark.parametrize(
    "recur",
    [
        Recur(
            freq=Frequency.MONTHLY,
            byday=[WeekdayValue(weekday=Weekday.TUESDAY, occurrence=-1)],
        ),
        Recur.from_rrule("FREQ=MONTHLY;BYDAY=-1TU"),
    ],
)
def test_recur_by_last_day_as_string(recur: Recur) -> None:
    """Test converting a recurrence rule with a weekday repeat into a string."""
    event = Event(
        summary="summary",
        start=datetime.date(2022, 9, 6),
        end=datetime.date(2022, 9, 7),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=MONTHLY;BYDAY=-1TU"


@pytest.mark.parametrize(
    "recur",
    [
        Recur(freq=Frequency.DAILY, interval=2, wkst=Weekday.MONDAY),
        Recur.from_rrule("FREQ=DAILY;INTERVAL=2;WKST=MO"),
    ],
)
def test_wkst_rrule_as_str(recur: Recur) -> None:
    """Test converting a recurrence rule back to a string."""

    event = Event(
        summary="summary",
        start=datetime.date(2022, 8, 1),
        end=datetime.date(2022, 8, 2),
        rrule=recur,
    )
    assert event.rrule
    assert event.rrule.as_rrule_str() == "FREQ=DAILY;INTERVAL=2;WKST=MO"


def test_rdate_all_day() -> None:
    """Test how all day events are handled with RDATE."""

    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Monthly Event",
                start=datetime.date(2022, 8, 2),
                end=datetime.date(2022, 8, 2),
                rdate=[
                    datetime.date(2022, 8, 3),
                    datetime.date(2022, 8, 4),
                    datetime.date(2022, 10, 3),
                ],
                rrule=Recur.from_rrule("FREQ=MONTHLY;COUNT=3"),
            ),
        ]
    )
    events = list(calendar.timeline)
    assert [(event.start, event.summary) for event in events] == [
        (datetime.date(2022, 8, 2), "Monthly Event"),
        (datetime.date(2022, 8, 3), "Monthly Event"),
        (datetime.date(2022, 8, 4), "Monthly Event"),
        (datetime.date(2022, 9, 2), "Monthly Event"),
        (datetime.date(2022, 10, 2), "Monthly Event"),
        (datetime.date(2022, 10, 3), "Monthly Event"),
    ]


def test_rrule_exdate_mismatch() -> None:
    """Test a recurrence rule with mixed datetime and exdate values."""
    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Morning exercise",
                start=datetime.datetime(2022, 8, 2, 6, 0, 0),
                end=datetime.datetime(2022, 8, 2, 7, 0, 0),
                rrule=Recur(
                    freq=Frequency.WEEKLY, until=datetime.datetime(2022, 8, 10, 6, 0, 0)
                ),
                exdate=[
                    datetime.date(2022, 8, 3),
                    datetime.date(2022, 8, 4),
                    datetime.date(2022, 8, 5),
                ],
            ),
        ]
    )
    events = list(calendar.timeline)
    assert [(event.start, event.summary) for event in events] == [
        (datetime.datetime(2022, 8, 2, 6, 0, 0), "Morning exercise"),
        (datetime.datetime(2022, 8, 9, 6, 0, 0), "Morning exercise"),
    ]


# BYSETPOS


def test_bysetpos() -> None:
    """Test how all day events are handled with RDATE."""

    calendar = Calendar()
    calendar.events.extend(
        [
            Event(
                summary="Monthly Event",
                start=datetime.date(2023, 1, 31),
                end=datetime.date(2023, 2, 1),
                # Last work day of the month
                rrule=Recur.from_rrule(
                    "FREQ=MONTHLY;BYSETPOS=-1;BYDAY=MO,TU,WE,TH,FR;COUNT=5"
                ),
            ),
        ]
    )
    events = list(calendar.timeline)
    assert [(event.start, event.summary) for event in events] == [
        (datetime.date(2023, 1, 31), "Monthly Event"),
        (datetime.date(2023, 2, 28), "Monthly Event"),
        (datetime.date(2023, 3, 31), "Monthly Event"),
        (datetime.date(2023, 4, 28), "Monthly Event"),
        (datetime.date(2023, 5, 31), "Monthly Event"),
    ]


def test_recur_extra_fields_preservation() -> None:
    """Test unrecognized and extra recurrence rule properties are preserved."""
    # BYYEARDAY and BYWEEKNO used to arrive here as extras, since they were not
    # modelled; they are now parsed fields and applied to the expansion.
    recur = Recur.from_rrule("FREQ=DAILY;BYYEARDAY=1,2,3;BYWEEKNO=4;X-EXTRA=foo")
    assert recur.freq == Frequency.DAILY
    assert recur.by_year_day == [1, 2, 3]
    assert recur.by_week_no == [4]
    # An unrecognized field is still preserved as an extra property
    assert recur.model_dump().get("x-extra") == "foo"
    assert recur.as_rrule_str() == "FREQ=DAILY;BYYEARDAY=1,2,3;BYWEEKNO=4;X-EXTRA=foo"

    # Test serialization inside an event to ICS format
    calendar = Calendar()
    calendar.events.append(
        Event(
            summary="Preserved Event",
            start=datetime.datetime(2022, 8, 29, 9, 0, 0),
            end=datetime.datetime(2022, 8, 29, 10, 0, 0),
            rrule=recur,
        )
    )
    ics_output = IcsCalendarStream.calendar_to_ics(calendar)
    assert "RRULE:FREQ=DAILY;BYYEARDAY=1,2,3;BYWEEKNO=4;X-EXTRA=foo" in ics_output


def test_recur_freq_secondly() -> None:
    """Test secondly frequency is parsed and evaluated correctly."""
    recur_sec = Recur.from_rrule("FREQ=SECONDLY;COUNT=3;INTERVAL=10")
    assert recur_sec.freq == Frequency.SECONDLY
    assert recur_sec.as_rrule_str() == "FREQ=SECONDLY;COUNT=3;INTERVAL=10"
    occurrences_sec = list(recur_sec.as_rrule(datetime.datetime(2022, 8, 29, 9, 0, 0)))
    assert occurrences_sec == [
        datetime.datetime(2022, 8, 29, 9, 0, 0),
        datetime.datetime(2022, 8, 29, 9, 0, 10),
        datetime.datetime(2022, 8, 29, 9, 0, 20),
    ]


def test_recur_freq_minutely() -> None:
    """Test minutely frequency is parsed and evaluated correctly."""
    recur_min = Recur.from_rrule("FREQ=MINUTELY;COUNT=3;INTERVAL=5")
    assert recur_min.freq == Frequency.MINUTELY
    assert recur_min.as_rrule_str() == "FREQ=MINUTELY;COUNT=3;INTERVAL=5"
    occurrences_min = list(recur_min.as_rrule(datetime.datetime(2022, 8, 29, 9, 0, 0)))
    assert occurrences_min == [
        datetime.datetime(2022, 8, 29, 9, 0, 0),
        datetime.datetime(2022, 8, 29, 9, 5, 0),
        datetime.datetime(2022, 8, 29, 9, 10, 0),
    ]


def test_recur_freq_hourly() -> None:
    """Test hourly frequency is parsed and evaluated correctly."""
    recur_hr = Recur.from_rrule("FREQ=HOURLY;COUNT=3;INTERVAL=2")
    assert recur_hr.freq == Frequency.HOURLY
    assert recur_hr.as_rrule_str() == "FREQ=HOURLY;COUNT=3;INTERVAL=2"
    occurrences_hr = list(recur_hr.as_rrule(datetime.datetime(2022, 8, 29, 9, 0, 0)))
    assert occurrences_hr == [
        datetime.datetime(2022, 8, 29, 9, 0, 0),
        datetime.datetime(2022, 8, 29, 11, 0, 0),
        datetime.datetime(2022, 8, 29, 13, 0, 0),
    ]


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"interval": 0}, "Interval must be a positive integer"),
        ({"interval": -5}, "Interval must be a positive integer"),
        ({"count": 0}, "Count must be a positive integer"),
        ({"count": -1}, "Count must be a positive integer"),
        ({"bymonth": [0]}, "Month must be between 1 and 12"),
        ({"bymonth": [13]}, "Month must be between 1 and 12"),
        ({"bymonthday": [0]}, "Month day must be between -31 and 31"),
        ({"bymonthday": [32]}, "Month day must be between -31 and 31"),
        ({"bymonthday": [-32]}, "Month day must be between -31 and 31"),
        ({"bysetpos": [0]}, "Setpos must be between -366 and 366"),
        ({"bysetpos": [367]}, "Setpos must be between -366 and 366"),
        ({"bysetpos": [-367]}, "Setpos must be between -366 and 366"),
    ],
)
def test_recur_validation_errors(kwargs: dict[str, Any], match: str) -> None:
    """Test validations for recurrence rules constructor."""
    with pytest.raises(ValidationError, match=match):
        Recur(freq=Frequency.DAILY, **kwargs)


@pytest.mark.parametrize(
    "rrule_str,match",
    [
        ("FREQ=DAILY;INTERVAL=0", "Interval must be a positive integer"),
        ("FREQ=DAILY;COUNT=0", "Count must be a positive integer"),
        ("FREQ=YEARLY;BYMONTH=13", "Month must be between 1 and 12"),
        ("FREQ=MONTHLY;BYMONTHDAY=0", "Month day must be between -31 and 31"),
        ("FREQ=MONTHLY;BYMONTHDAY=32", "Month day must be between -31 and 31"),
        ("FREQ=MONTHLY;BYSETPOS=0", "Setpos must be between -366 and 366"),
        ("FREQ=MONTHLY;BYSETPOS=-367", "Setpos must be between -366 and 366"),
        ("FREQ=YEARLY;BYDAY=54MO", "Weekday occurrence must be between -53 and 53"),
        ("FREQ=YEARLY;BYDAY=-54MO", "Weekday occurrence must be between -53 and 53"),
        ("FREQ=DAILY=EXTRA", "Input should be"),
    ],
)
def test_recur_from_rrule_validation_errors(rrule_str: str, match: str) -> None:
    """Test validations for recurrence rules parsed from strings."""
    with pytest.raises(ValidationError, match=match):
        Recur.from_rrule(rrule_str)


@pytest.mark.parametrize(
    ("rrule_str", "match"),
    [
        ("INVALID", r"missing '=': INVALID"),
        ("FREQ=DAILY;BADPART", r"missing '=': FREQ=DAILY;BADPART"),
        (
            "FREQ=WEEKLY;BYDAY=123",
            r"Expected value to match BYDAY pattern: 123",
        ),
    ],
    ids=["missing_equals", "second_part_missing_equals", "invalid_byday"],
)
def test_recur_from_rrule_malformed_errors(rrule_str: str, match: str) -> None:
    """Test malformed RRULE string error reporting."""
    with pytest.raises(ValueError, match=match):
        Recur.from_rrule(rrule_str)


@pytest.mark.parametrize("occurrence", [0, 54, -54])
def test_weekday_value_validation_errors(occurrence: int) -> None:
    """Test validations for weekday occurrence range limits."""
    with pytest.raises(
        ValueError, match="Weekday occurrence must be between -53 and 53"
    ):
        WeekdayValue(Weekday.MONDAY, occurrence)


def test_recur_case_insensitive_enums() -> None:
    """Test case-insensitive parsing of RRULE Frequency, Weekday, and WKST."""
    recur = Recur.from_rrule("freq=weekly;byday=mo,-1Fr;wkst=su;count=2")
    assert recur.freq == Frequency.WEEKLY
    assert recur.by_weekday == [
        WeekdayValue(Weekday.MONDAY),
        WeekdayValue(Weekday.FRIDAY, occurrence=-1),
    ]
    assert recur.wkst == Weekday.SUNDAY
    assert Range("thisandfuture") == Range.THIS_AND_FUTURE
    assert Frequency._missing_(123) is None


def test_recurrence_id_parse_and_to_value() -> None:
    """RecurrenceId parses inline params and aligns naive values to tzinfo."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    rid = RecurrenceId.__parse_property_value__("TZID=America/New_York:20250511T090000")
    assert rid == "20250511T090000"
    assert rid.tzinfo == ny
    assert rid.range == Range.NONE
    assert RecurrenceId.to_value(rid) == datetime.datetime(2025, 5, 11, 9, 0, tzinfo=ny)
    assert RecurrenceId.to_value("20250511T090000", tzinfo=ny) == datetime.datetime(
        2025, 5, 11, 9, 0, tzinfo=ny
    )
    assert RecurrenceId.to_value("VALUE=DATE:20250511") == datetime.date(2025, 5, 11)
    assert RecurrenceId.to_value("RANGE=THISANDFUTURE:20250511") == datetime.date(
        2025, 5, 11
    )
    assert RecurrenceId.to_value(
        "RANGE=THISANDFUTURE:20250511T090000", tzinfo=ny
    ) == datetime.datetime(2025, 5, 11, 9, 0, tzinfo=ny)


def test_recurrence_id_ics_roundtrip_preserves_tzid_and_range() -> None:
    """RecurrenceId preserves TZID and RANGE on ICS serialization and re-parsing."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    cal = Calendar(
        events=[
            Event(
                uid="rid-rt-1",
                summary="Override",
                dtstart=datetime.datetime(2025, 5, 11, 10, 0, tzinfo=ny),
                dtend=datetime.datetime(2025, 5, 11, 11, 0, tzinfo=ny),
                recurrence_id=RecurrenceId(
                    "20250511T090000", tzinfo=ny, range=Range.THIS_AND_FUTURE
                ),
            ),
            Event(
                uid="rid-rt-2",
                summary="Plain Override",
                dtstart=datetime.date(2025, 5, 12),
                dtend=datetime.date(2025, 5, 13),
                recurrence_id=RecurrenceId("20250512"),
            ),
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert (
        "RECURRENCE-ID;TZID=America/New_York;RANGE=THISANDFUTURE:20250511T090000" in ics
    )
    assert "RECURRENCE-ID;VALUE=DATE:20250512" in ics
    parsed = IcsCalendarStream.calendar_from_ics(ics)
    parsed_rid = parsed.events[0].recurrence_id
    assert parsed_rid == "20250511T090000"
    assert parsed_rid is not None
    assert parsed_rid.tzinfo == ny
    assert parsed_rid.range == Range.THIS_AND_FUTURE


def test_recurrence_id_encode_omits_illegal_tzid() -> None:
    """Never emit illegal TZID on UTC Z or DATE values (RFC 5545 §3.2.19)."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    utc_z = RecurrenceId("20250511T130000Z", tzinfo=zoneinfo.ZoneInfo("UTC"))
    assert RecurrenceId.__encode_property_json__(utc_z) == "20250511T130000Z"
    date_rid = RecurrenceId("20250511", tzinfo=ny)
    assert RecurrenceId.__encode_property_json__(date_rid) == "20250511"


def test_recurrence_id_malformed_inline_params() -> None:
    """Malformed strings with '=' or broken inline params do not crash parsing."""
    assert RecurrenceId.__parse_property_value__("foo=bar") == "foo=bar"
    with pytest.raises(ValueError):
        RecurrenceId.to_value("foo=bar")

    broken = "bad=param;broken:20250511T090000"
    assert RecurrenceId.__parse_property_value__(broken) == broken
    with pytest.raises(ValueError, match="Unable to parse inline RECURRENCE-ID"):
        RecurrenceId.to_value(broken)


def _build_via_event_validation(value: datetime.datetime) -> RecurrenceId:
    event = Event.model_validate(
        {
            "uid": "rid-fold-1",
            "summary": "Override",
            "dtstart": datetime.datetime(2026, 11, 1, 7, 0, tzinfo=datetime.UTC),
            "dtend": datetime.datetime(2026, 11, 1, 8, 0, tzinfo=datetime.UTC),
            "recurrence_id": value,
        }
    )
    assert event.recurrence_id is not None
    return event.recurrence_id


@pytest.mark.parametrize(
    "build_rid",
    [RecurrenceId.from_value, _build_via_event_validation],
    ids=["from_value", "event_model_validate"],
)
def test_recurrence_id_ambiguous_fold1_normalizes_to_utc(
    build_rid: Callable[[datetime.datetime], RecurrenceId],
) -> None:
    """Ambiguous fold=1 datetimes normalize both text and tzinfo to UTC across entry points."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    expected_utc = datetime.datetime(2026, 11, 1, 6, 30, tzinfo=datetime.UTC)

    rid = build_rid(fold1)
    assert rid == "20261101T063000Z"
    assert rid.tzinfo is datetime.UTC
    assert RecurrenceId.to_value(rid) == expected_utc

    cal = Calendar(
        events=[
            Event(
                uid="rid-fold-1",
                summary="Override",
                dtstart=datetime.datetime(2026, 11, 1, 7, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2026, 11, 1, 8, 0, tzinfo=datetime.UTC),
                recurrence_id=rid,
            )
        ]
    )
    ics = IcsCalendarStream.calendar_to_ics(cal)
    assert "RECURRENCE-ID:20261101T063000Z" in ics
    parsed_rid = IcsCalendarStream.calendar_from_ics(ics).events[0].recurrence_id
    assert parsed_rid == "20261101T063000Z"
    assert parsed_rid is not None
    assert parsed_rid.tzinfo is datetime.UTC


@pytest.mark.parametrize(
    ("month", "day", "hour", "minute", "fold", "expected_str"),
    [
        (11, 1, 1, 30, 0, "20261101T013000"),
        (6, 1, 12, 0, 1, "20260601T120000"),
    ],
    ids=["ambiguous_fold0", "unambiguous_fold1"],
)
def test_recurrence_id_keeps_local_tzinfo_when_not_ambiguous_fold1(
    month: int, day: int, hour: int, minute: int, fold: int, expected_str: str
) -> None:
    """Ambiguous fold=0 and unambiguous fold=1 datetimes keep local TZID on validation."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    value = datetime.datetime(2026, month, day, hour, minute, tzinfo=ny, fold=fold)
    event = Event.model_validate(
        {
            "uid": "rid-fold-local",
            "summary": "Override",
            "dtstart": value,
            "dtend": value + datetime.timedelta(hours=1),
            "recurrence_id": value,
        }
    )
    rid = event.recurrence_id
    assert rid == expected_str
    assert rid is not None
    assert rid.tzinfo == ny
    round_tripped_value = RecurrenceId.to_value(rid)
    assert round_tripped_value == value
    assert isinstance(round_tripped_value, datetime.datetime)
    assert round_tripped_value.utcoffset() == value.utcoffset()

    ics = IcsCalendarStream.calendar_to_ics(Calendar(events=[event]))
    assert f"RECURRENCE-ID;TZID=America/New_York:{expected_str}" in ics
    parsed_rid = IcsCalendarStream.calendar_from_ics(ics).events[0].recurrence_id
    assert parsed_rid == expected_str
    assert parsed_rid is not None
    assert parsed_rid.tzinfo == ny


@pytest.mark.parametrize(
    ("rrule", "expected"),
    [
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=8;SKIP=FORWARD",
            "FREQ=YEARLY;BYMONTHDAY=8;BYMONTH=5L;RSCALE=HEBREW;SKIP=FORWARD",
        ),
        (
            "rscale=islamic-civil;FREQ=YEARLY;BYMONTH=9",
            "FREQ=YEARLY;BYMONTH=9;RSCALE=ISLAMIC-CIVIL",
        ),
        (
            "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5l",
            "FREQ=YEARLY;BYMONTH=5L;RSCALE=HEBREW",
        ),
        (
            "RSCALE=GREGORIAN;FREQ=YEARLY;SKIP=OMIT",
            "FREQ=YEARLY;RSCALE=GREGORIAN;SKIP=OMIT",
        ),
        (
            "RSCALE=gregory;FREQ=YEARLY",
            "FREQ=YEARLY;RSCALE=GREGORY",
        ),
    ],
    ids=[
        "hebrew-leap-month",
        "lowercase-name",
        "lowercase-leap-suffix",
        "gregorian-omit",
        "gregory-alias",
    ],
)
def test_rscale_round_trip(rrule: str, expected: str) -> None:
    """RSCALE, SKIP and leap months survive parsing and serializing."""
    assert Recur.from_rrule(rrule).as_rrule_str() == expected


def test_rscale_fields_are_typed() -> None:
    """RSCALE and SKIP are typed fields rather than extra values."""
    recur = Recur.from_rrule("RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;SKIP=BACKWARD")
    assert recur.rscale == "HEBREW"
    assert recur.skip is Skip.BACKWARD
    assert recur.by_month == [MonthValue(5, leap=True)]
    assert recur.model_extra == {}


def test_plain_by_month_stays_int() -> None:
    """A BYMONTH value without a leap marker is a plain int."""
    recur = Recur.from_rrule("FREQ=YEARLY;BYMONTH=4")
    assert recur.by_month == [4]
    assert type(recur.by_month[0]) is int


@pytest.mark.parametrize(
    ("rrule", "expected"),
    [
        ("FREQ=YEARLY;BYMONTH=+5", [5]),
        ("FREQ=YEARLY;BYMONTH=012", [12]),
    ],
    ids=["plus-sign", "leading-zeros"],
)
def test_by_month_lenient_integer_forms(rrule: str, expected: list[int]) -> None:
    """BYMONTH accepts a leading plus sign and leading zeros as integers."""
    assert Recur.from_rrule(rrule).by_month == expected


@pytest.mark.parametrize(
    "rrule",
    [
        "FREQ=YEARLY;SKIP=FORWARD",
        "FREQ=YEARLY;BYMONTH=5L",
        "FREQ=YEARLY;BYMONTH=13",
        "RSCALE=GREGORIAN;FREQ=YEARLY;BYMONTH=13",
        "RSCALE=GREGORY;FREQ=YEARLY;BYMONTH=13",
        "RSCALE=;FREQ=YEARLY",
        "RSCALE=HE BREW;FREQ=YEARLY",
        "RSCALE=HEBREW;FREQ=YEARLY;SKIP=SIDEWAYS",
        "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=0",
        "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=L",
    ],
    ids=[
        "skip-without-rscale",
        "leap-without-rscale",
        "month-13-without-rscale",
        "gregorian-month-13",
        "gregory-alias-month-13",
        "empty-rscale",
        "rscale-with-space",
        "bad-skip",
        "month-zero",
        "bare-leap",
    ],
)
def test_invalid_rscale_parts(rrule: str) -> None:
    """Invalid RSCALE related rule parts are rejected."""
    with pytest.raises(ValueError):
        Recur.from_rrule(rrule)


def test_rscale_relaxes_gregorian_month_range() -> None:
    """RSCALE lifts the Gregorian upper bound on BYMONTH."""
    assert Recur.from_rrule("RSCALE=ETHIOPIC;FREQ=YEARLY;BYMONTH=13").by_month == [13]


@pytest.mark.parametrize(
    "rrule",
    [
        "RSCALE=HEBREW;FREQ=DAILY;BYHOUR=99",
        "RSCALE=HEBREW;FREQ=DAILY;BYMINUTE=60",
    ],
    ids=["byhour", "byminute"],
)
def test_rscale_keeps_time_of_day_bounds(rrule: str) -> None:
    """Time-of-day parts do not depend on the calendar, so keep their bounds."""
    with pytest.raises(ValueError):
        Recur.from_rrule(rrule)


@pytest.mark.parametrize(
    ("rrule", "field", "expected"),
    [
        ("RSCALE=HEBREW;FREQ=YEARLY;BYYEARDAY=380", "by_year_day", [380]),
        ("RSCALE=HEBREW;FREQ=MONTHLY;BYMONTHDAY=35", "by_month_day", [35]),
    ],
    ids=["byyearday", "bymonthday"],
)
def test_rscale_relaxes_calendar_dependent_bounds(
    rrule: str, field: str, expected: list[int]
) -> None:
    """Calendar dependent parts accept values beyond the Gregorian range."""
    assert Recur.from_rrule(rrule).model_dump()[field] == expected


def test_as_rrule_handles_rscale() -> None:
    """Supported RSCALE rules expand directly; unsupported RSCALE raises ValueError."""
    hebrew = Recur.from_rrule("RSCALE=HEBREW;FREQ=YEARLY;COUNT=2").as_rrule(
        datetime.date(2024, 1, 1)
    )
    assert len(list(hebrew)) == 2
    with pytest.raises(ValueError, match="RSCALE=X-UNKNOWN"):
        Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY").as_rrule(
            datetime.datetime(2024, 1, 1)
        )


def test_explicit_none_rscale() -> None:
    """An explicit None RSCALE means the rule has no calendar system."""
    assert Recur(freq=Frequency.YEARLY, rscale=None).rscale is None


def test_month_value_rejects_zero() -> None:
    """A month value must be at least 1."""
    with pytest.raises(ValueError, match="at least 1"):
        MonthValue(0)


def test_skip_str() -> None:
    """Skip serializes as its RFC 7529 token."""
    assert str(Skip.BACKWARD) == "BACKWARD"


def test_by_month_accepts_dumped_leap_month() -> None:
    """A leap month dumped to a dict validates back into a MonthValue."""
    recur = Recur.model_validate(
        {"freq": "YEARLY", "rscale": "HEBREW", "by_month": [{"month": 5, "leap": True}]}
    )
    assert recur.by_month == [MonthValue(5, leap=True)]


def test_by_month_rejects_non_list() -> None:
    """BYMONTH must be a list of months."""
    with pytest.raises(ValidationError):
        Recur.model_validate({"freq": "YEARLY", "by_month": 5})


def test_non_leap_month_value_normalizes_to_int() -> None:
    """A MonthValue in by_month always names a leap month."""
    assert Recur(freq=Frequency.YEARLY, by_month=[MonthValue(5)]).by_month == [5]


def test_by_month_rejects_malformed_dict() -> None:
    """A dict that is not a month value fails validation, not with a TypeError."""
    with pytest.raises(ValidationError):
        Recur.model_validate({"freq": "YEARLY", "by_month": [{"bogus": 1}]})
