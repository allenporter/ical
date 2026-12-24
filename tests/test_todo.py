"""Tests for Todo component."""

from __future__ import annotations

import datetime
import zoneinfo
import textwrap
from typing import Any
from unittest.mock import patch

from freezegun import freeze_time
import pytest

from ical.calendar import Calendar
from ical.compat import enable_compat_mode
from ical.exceptions import CalendarParseError
from ical.parse_context import CompatOptions, with_compat_options
from ical.store import TodoStore
from ical.timeline import generic_timeline
from ical.todo import Todo, TodoStatus
from ical.types.recur import Frequency, Recur
from ical.calendar_stream import IcsCalendarStream
from ical.types import Period, Uri
from ical.recur_adapter import merge_and_expand_items
from ical.util import elapsed_duration
from pathlib import Path

_TEST_TZ = datetime.timezone(datetime.timedelta(hours=1))


def test_empty() -> None:
    """Test that in practice a Todo requires no fields."""
    todo = Todo()
    assert not todo.summary


def test_todo() -> None:
    """Test a valid Todo object."""
    todo = Todo(summary="Example", due=datetime.date(2022, 8, 7))
    assert todo.summary == "Example"
    assert todo.due == datetime.date(2022, 8, 7)


def test_duration() -> None:
    """Test relationship between the due and duration fields."""

    todo = Todo(start=datetime.date(2022, 8, 7), duration=datetime.timedelta(days=1))
    assert todo.start
    assert todo.duration

    # Both due and Duration can't be set
    with pytest.raises(
        CalendarParseError,
        match=r"The calendar is not valid: Failed to parse TODO component: Value error, Only one of due or duration may be set\.",
    ):
        Todo(
            start=datetime.date(2022, 8, 7),
            duration=datetime.timedelta(days=1),
            due=datetime.date(2022, 8, 8),
        )

    # Duration requires start date
    with pytest.raises(
        CalendarParseError,
        match=r"^The calendar is not valid: Failed to parse TODO component: Value error, Duration requires that dtstart is specified$",
    ):
        Todo(duration=datetime.timedelta(days=1))

    todo = Todo(start=datetime.date(2022, 8, 7), due=datetime.date(2022, 8, 8))
    assert todo.start
    assert todo.due
    assert todo.start_datetime

    with patch(
        "ical.util.local_timezone", return_value=zoneinfo.ZoneInfo("America/Regina")
    ):
        assert todo.start_datetime.isoformat() == "2022-08-07T06:00:00+00:00"


def test_dtstart_date_duration_hours_invalid():
    """Test that a Todo with datetime as dtstart and duration with seconds or microseconds
    (in practice anything smaller than days) fails to validate"""

    with pytest.raises(CalendarParseError):
        Todo(dtstart=datetime.date(2022, 8, 7), duration=datetime.timedelta(hours=1))


def test_computed_duration_no_start_duration():
    """Test that a Todo without start and due or duration takes a whole day"""
    todo = Todo()

    assert todo.computed_duration == datetime.timedelta(days=1)


@pytest.mark.parametrize(
    ("params"),
    [
        ({}),
        (
            {
                "due": datetime.datetime(2022, 9, 6, 6, 0, 0),
            }
        ),
        (
            {
                "duration": datetime.timedelta(hours=1),
            }
        ),
        (
            {
                "start": datetime.datetime(2022, 9, 6, 6, 0, 0),
                "due": datetime.datetime(
                    2022, 9, 7, 6, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Regina")
                ),
            }
        ),
        (
            {
                "start": datetime.datetime(
                    2022, 9, 6, 6, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Regina")
                ),
                "due": datetime.datetime(2022, 9, 7, 6, 0, 0),  # floating
            }
        ),
    ],
)
def test_validate_rrule_required_fields(params: dict[str, Any]) -> None:
    """Test that a Todo with an rrule requires a dtstart."""
    with pytest.raises(CalendarParseError):
        todo = Todo(
            summary="Todo 1",
            rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=WE,MO,TU,TH,FR;COUNT=3"),
            **params,
        )
        todo.as_rrule()


def test_is_recurring() -> None:
    """Test that a Todo with an rrule requires a dtstart."""
    todo = Todo(
        summary="Todo 1",
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        dtstart="2024-02-02",
        due="2024-02-03",
    )
    assert todo.recurring
    assert todo.computed_duration == datetime.timedelta(days=1)
    rrule = todo.as_rrule()
    assert rrule is not None
    assert list(rrule) == [
        datetime.date(2024, 2, 2),
        datetime.date(2024, 2, 3),
        datetime.date(2024, 2, 4),
    ]


def test_timestamp_start_due() -> None:
    """Test a timespan of a Todo with a start and due date."""
    todo = Todo(
        summary="Example",
        dtstart=datetime.date(2022, 8, 1),
        due=datetime.date(2022, 8, 7),
    )

    with patch("ical.todo.local_timezone", return_value=zoneinfo.ZoneInfo("CET")):
        ts = todo.timespan
    assert ts.start.isoformat() == "2022-08-01T00:00:00+02:00"
    assert ts.end.isoformat() == "2022-08-07T00:00:00+02:00"

    ts = todo.timespan_of(zoneinfo.ZoneInfo("America/Regina"))
    assert ts.start.isoformat() == "2022-08-01T00:00:00-06:00"
    assert ts.end.isoformat() == "2022-08-07T00:00:00-06:00"


def test_timespan_start_duration() -> None:
    """Test that duration is taken into account in timespan calculation"""

    duration = datetime.timedelta(hours=1)
    todo = Todo(
        dtstart=datetime.datetime(2025, 10, 27, 0, 0, 0, tzinfo=_TEST_TZ),
        duration=duration,
    )
    timespan = todo.timespan
    assert timespan.start.isoformat() == "2025-10-27T00:00:00+01:00"
    assert timespan.end.isoformat() == "2025-10-27T01:00:00+01:00"
    assert timespan.duration == duration


def test_timespan_start_date_duration() -> None:
    """Test that timestamp for todo with date-typed start and set due spans the whole day"""

    duration = datetime.timedelta(days=1)
    todo = Todo(
        dtstart=datetime.date(2025, 10, 27),
        duration=duration,
    )

    timespan = todo.timespan_of(_TEST_TZ)
    assert timespan.start.isoformat() == "2025-10-27T00:00:00+01:00"
    assert timespan.end.isoformat() == "2025-10-28T00:00:00+01:00"
    assert timespan.duration == duration


def test_timespan_missing_dtstart() -> None:
    """Test a timespan of a Todo without a dtstart."""
    todo = Todo(summary="Example", due=datetime.date(2022, 8, 7))

    with patch(
        "ical.todo.local_timezone", return_value=zoneinfo.ZoneInfo("Pacific/Honolulu")
    ):
        ts = todo.timespan
    assert ts.start.isoformat() == "2022-08-07T00:00:00-10:00"
    assert ts.end.isoformat() == "2022-08-07T00:00:00-10:00"

    ts = todo.timespan_of(zoneinfo.ZoneInfo("America/Regina"))
    assert ts.start.isoformat() == "2022-08-07T00:00:00-06:00"
    assert ts.end.isoformat() == "2022-08-07T00:00:00-06:00"


def test_timespan_fallback() -> None:
    """Test a timespan of a Todo with no explicit dtstart and due date"""

    with (
        freeze_time("2022-09-03T09:38:05", tz_offset=10),
        patch(
            "ical.todo.local_timezone",
            return_value=zoneinfo.ZoneInfo("Pacific/Honolulu"),
        ),
    ):
        todo = Todo(summary="Example")
        ts = todo.timespan
    assert ts.start.isoformat() == "2022-09-03T00:00:00-10:00"
    assert ts.end.isoformat() == "2022-09-04T00:00:00-10:00"

    with (
        freeze_time("2022-09-03T09:38:05", tz_offset=10),
        patch(
            "ical.todo.local_timezone",
            return_value=zoneinfo.ZoneInfo("Pacific/Honolulu"),
        ),
    ):
        ts = todo.timespan_of(zoneinfo.ZoneInfo("America/Regina"))
    assert ts.start.isoformat() == "2022-09-03T00:00:00-06:00"
    assert ts.end.isoformat() == "2022-09-04T00:00:00-06:00"


@pytest.mark.parametrize(
    ("due", "expected"),
    [
        (datetime.date(2022, 9, 6), True),
        (datetime.date(2022, 9, 7), True),
        (datetime.date(2022, 9, 8), False),
        (datetime.date(2022, 9, 9), False),
        (datetime.datetime(2022, 9, 7, 6, 0, 0, tzinfo=_TEST_TZ), True),
        (datetime.datetime(2022, 9, 7, 12, 0, 0, tzinfo=_TEST_TZ), False),
        (datetime.datetime(2022, 9, 8, 6, 0, 0, tzinfo=_TEST_TZ), False),
    ],
)
@freeze_time("2022-09-07T09:38:05", tz_offset=1)
def test_is_due(due: datetime.date | datetime.datetime, expected: bool) -> None:
    """Test that a Todo is due."""
    todo = Todo(
        summary="Example",
        due=due,
    )
    assert todo.is_due(tzinfo=_TEST_TZ) == expected


def test_is_due_default_timezone() -> None:
    """Test a Todo is due with the default timezone."""
    todo = Todo(
        summary="Example",
        due=datetime.date(2022, 9, 6),
    )
    assert todo.is_due()


def test_repair_mismatched_due_date_and_dtstart() -> None:
    """The calendar store has a bug when the due date changes type without updating the start date."""
    calendar = IcsCalendarStream.calendar_from_ics(
        textwrap.dedent(
            """\
                BEGIN:VCALENDAR
                PRODID:-//example.io//todo 2.0//EN
                VERSION:2.0
                BEGIN:VTODO
                DTSTAMP:20240310T151256
                UID:85cce364-def0-11ee-a2a9-6045bde93490
                CREATED:20240310T151156
                DESCRIPTION:Modify
                DTSTART:20240310T151151Z
                DUE:20240318
                LAST-MODIFIED:20240310T151256
                SEQUENCE:2
                STATUS:NEEDS-ACTION
                SUMMARY:Example
                END:VTODO
                END:VCALENDAR
            """
        )
    )
    assert len(calendar.todos) == 1
    assert calendar.todos[0].due == datetime.date(2024, 3, 18)
    assert calendar.todos[0].dtstart == datetime.date(2024, 3, 10)


def test_repair_mismatched_due_datetime_and_dtstart() -> None:
    """The calendar store has a bug when the due date changes type without updating the start date."""
    calendar = IcsCalendarStream.calendar_from_ics(
        textwrap.dedent(
            """\
                BEGIN:VCALENDAR
                PRODID:-//example.io//todo 2.0//EN
                VERSION:2.0
                BEGIN:VTODO
                DTSTAMP:20240310T151256
                UID:85cce364-def0-11ee-a2a9-6045bde93490
                CREATED:20240310T151156
                DESCRIPTION:Modify
                DTSTART:20240310
                DUE:20240318T151151Z
                LAST-MODIFIED:20240310T151256
                SEQUENCE:2
                STATUS:NEEDS-ACTION
                SUMMARY:Example
                END:VTODO
                END:VCALENDAR
            """
        )
    )
    assert len(calendar.todos) == 1
    assert calendar.todos[0].due == datetime.datetime(
        2024, 3, 18, 15, 11, 51, tzinfo=datetime.UTC
    )
    assert calendar.todos[0].dtstart == datetime.datetime(
        2024, 3, 10, 0, 0, 0, tzinfo=datetime.UTC
    )


def test_repair_out_of_order_due_and_dtstart() -> None:
    """The calendar store has a bug when the due date changes type without updating the start date."""
    calendar = IcsCalendarStream.calendar_from_ics(
        textwrap.dedent(
            """\
                BEGIN:VCALENDAR
                PRODID:-//example.io//todo 2.0//EN
                VERSION:2.0
                BEGIN:VTODO
                DTSTAMP:20240310T151256
                UID:85cce364-def0-11ee-a2a9-6045bde93490
                CREATED:20240310T151156
                DESCRIPTION:Modify
                DTSTART:20240410
                DUE:20240318
                LAST-MODIFIED:20240310T151256
                SEQUENCE:2
                STATUS:NEEDS-ACTION
                SUMMARY:Example
                END:VTODO
                END:VCALENDAR
            """
        )
    )
    assert len(calendar.todos) == 1
    assert calendar.todos[0].due == datetime.date(2024, 3, 18)
    assert calendar.todos[0].dtstart == datetime.date(2024, 3, 17)


@pytest.mark.parametrize(
    "dtstart, duration",
    (
        (
            datetime.datetime(2025, 10, 27, 0, 0, 0, tzinfo=_TEST_TZ),
            datetime.timedelta(hours=1),
        ),
        (
            datetime.datetime(2025, 10, 27, 0, 0, 0, tzinfo=_TEST_TZ),
            datetime.timedelta(days=1),
        ),
        (datetime.date(2025, 10, 27), datetime.timedelta(days=1)),
    ),
)
def test_computed_duration(
    dtstart: datetime.datetime | datetime.date, duration: datetime.timedelta
) -> None:
    """Test that computed_duration is the same as duration when set"""

    todo = Todo(
        dtstart=dtstart,
        duration=duration,
    )

    assert todo.computed_duration == duration


@pytest.mark.parametrize(
    "start, end",
    (
        (datetime.date(2025, 10, 27), None),
        (None, datetime.date(2025, 10, 27)),
        (None, None),
    ),
)
def test_default_computed_duration(
    start: datetime.datetime | datetime.date | None,
    end: datetime.datetime | datetime.date | None,
) -> None:
    """Test that computed_duration is no duration or start & end are defined"""

    todo = Todo(
        dtstart=start,
        due=end,
    )
    assert todo.computed_duration == datetime.timedelta(days=1)


def test_default_computed_duration_zero() -> None:
    """Test the default duration when no due or end time are set."""
    start = datetime.datetime(2025, 10, 27, 0, 0, 0, tzinfo=_TEST_TZ)
    todo = Todo(
        dtstart=start,
    )

    assert todo.end == start

    assert todo.computed_duration == datetime.timedelta()


def test_default_end_date() -> None:
    """Test that when only start is set and it's a date, end is the next day"""
    start = datetime.date(2025, 10, 27)
    todo = Todo(
        dtstart=start,
    )

    assert todo.end == start + datetime.timedelta(days=1)


def test_todo_serialization_date_value() -> None:
    """Test serializing a Todo with a datetime.date value matches the expected output with VALUE=DATE."""
    calendar = Calendar(
        prodid="test",
        version="1",
        vtodo=[
            Todo(
                dtstart=datetime.date(2025, 10, 16),
            )
        ],
    )
    ics_content = IcsCalendarStream.calendar_to_ics(calendar)
    assert "DTSTART;VALUE=DATE:20251016" in ics_content


def test_todo_recurrence_expansion_period() -> None:
    """Test that todo recurrence expansion uses the period's duration for due times."""
    todo = Todo(
        summary="Test Todo",
        dtstart=datetime.datetime(2022, 8, 7, 9, 0, 0),
        due=datetime.datetime(2022, 8, 7, 10, 0, 0),  # 1 hour default duration
        rdate=[
            Period(
                start=datetime.datetime(2022, 8, 8, 10, 0, 0),
                end=datetime.datetime(2022, 8, 8, 12, 0, 0),
            )
        ],
    )

    todos = [item.item for item in merge_and_expand_items([todo], datetime.UTC)]
    assert len(todos) == 2

    assert todos[0].dtstart == datetime.datetime(2022, 8, 7, 9, 0, 0)
    assert todos[0].due == datetime.datetime(2022, 8, 7, 10, 0, 0)

    assert todos[1].dtstart == datetime.datetime(2022, 8, 8, 10, 0, 0)
    assert todos[1].due == datetime.datetime(2022, 8, 8, 12, 0, 0)


def test_rfc7986_todo_properties() -> None:
    """Test parsing and serialization of todo-level RFC 7986 properties."""
    ics_path = (
        Path(__file__).parent / "parsing/testdata/valid/params_rfc7986_component.ics"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics_path.read_text())

    assert len(calendar.todos) == 1
    todo = calendar.todos[0]
    assert todo.color == "red"
    assert len(todo.image) == 1
    assert todo.image[0].uri == Uri("http://example.com/todo.jpg")
    assert todo.image[0].display == "FULLSIZE"
    assert len(todo.conference) == 1
    assert todo.conference[0].uri == Uri("https://slack.com/123")
    assert todo.conference[0].feature == ["CHAT"]
    assert todo.conference[0].label == "Slack Channel"

    # Verify serialization
    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "COLOR:red" in output_ics
    assert (
        "IMAGE;DISPLAY=FULLSIZE:http://example.com/todo.jpg" in output_ics
        or "IMAGE;DISPLAY=FULLSIZE:http://example.com/todo.jpg" in output_ics
    )
    assert (
        "CONFERENCE;VALUE=URI;FEATURE=CHAT;LABEL=Slack Channel:https://slack.com/123"
        in output_ics
        or "CONFERENCE;VALUE=URI;LABEL=Slack Channel;FEATURE=CHAT:https://slack.com/123"
        in output_ics
    )


def test_todo_zero_duration_validation() -> None:
    """Test that duration=timedelta(0) is validated properly in Todo."""
    with pytest.raises(
        CalendarParseError,
        match="Duration requires that dtstart is specified",
    ):
        Todo(duration=datetime.timedelta(0))

    with pytest.raises(
        CalendarParseError,
        match=r"Only one of due or duration may be set\.",
    ):
        Todo(
            dtstart=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            due=datetime.datetime(2025, 5, 1, 11, 0, tzinfo=datetime.UTC),
            duration=datetime.timedelta(0),
        )

    todo = Todo(
        dtstart=datetime.date(2025, 5, 1),
        duration=datetime.timedelta(0),
    )
    assert todo.end == datetime.date(2025, 5, 1)
    assert todo.computed_duration == datetime.timedelta(0)


def test_todo_due_equal_dtstart_preserved() -> None:
    """Test that a zero-duration task where due == dtstart does not shift dtstart backward."""
    dt = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)
    todo = Todo(dtstart=dt, due=dt)
    assert todo.dtstart == dt
    assert todo.due == dt
    assert todo.computed_duration == datetime.timedelta(0)


def test_todo_validator_ordering_with_until_and_date_repair() -> None:
    """Test that dtstart type repair happens before rrule.until validation."""
    todo = Todo(
        dtstart=datetime.date(2025, 5, 1),
        due=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
        rrule=Recur(
            freq=Frequency.DAILY,
            until=datetime.datetime(2025, 5, 5, 10, 0, tzinfo=datetime.UTC),
        ),
    )
    assert todo.dtstart == datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC)
    assert todo.rrule is not None
    assert todo.rrule.until == datetime.datetime(2025, 5, 5, 10, 0, tzinfo=datetime.UTC)


@pytest.mark.parametrize(
    ("raw_status", "expected"),
    [
        ("NEEDS-ACTION", TodoStatus.NEEDS_ACTION),
        ("Needs-Action", TodoStatus.NEEDS_ACTION),
        ("needs-action", TodoStatus.NEEDS_ACTION),
        ("Completed", TodoStatus.COMPLETED),
        ("In-Process", TodoStatus.IN_PROCESS),
        ("cancelled", TodoStatus.CANCELLED),
    ],
)
def test_todo_status_case_insensitive(raw_status: str, expected: TodoStatus) -> None:
    """Test that Todo STATUS values are parsed case-insensitively per RFC 5545."""
    todo = Todo.model_validate({"status": raw_status})
    assert todo.status == expected


def test_todo_computed_duration_across_dst() -> None:
    """Todo.computed_duration computes elapsed UTC duration across DST transitions."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    todo = Todo(
        summary="DST",
        dtstart=datetime.datetime(2026, 3, 8, 1, 30, tzinfo=ny),
        due=datetime.datetime(2026, 3, 8, 3, 30, tzinfo=ny),
    )
    assert todo.computed_duration == datetime.timedelta(hours=1)


def test_todo_end_from_duration_across_dst() -> None:
    """Todo.end adds elapsed UTC duration across DST transitions."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    todo = Todo(
        summary="DST",
        dtstart=datetime.datetime(2026, 3, 8, 1, 30, tzinfo=ny),
        duration=datetime.timedelta(hours=1),
    )
    assert isinstance(todo.end, datetime.datetime)
    assert todo.end.isoformat() == "2026-03-08T03:30:00-04:00"


def test_todo_end_and_computed_duration_without_dtstart() -> None:
    """Todo.end and computed_duration handle missing dtstart without assert."""
    todo = Todo.model_construct(duration=datetime.timedelta(hours=1))
    assert todo.end is None
    assert todo.computed_duration == datetime.timedelta(hours=1)


def test_todo_dst_fallback_due_disambiguation_and_fold1_preserved() -> None:
    """Todo across DST fall-back disambiguates due to fold=1 and preserves dtstart (#769)."""
    la = zoneinfo.ZoneInfo("America/Los_Angeles")
    # Ambiguous fold=0 inputs (as parsed from ICS) disambiguate due -> fold=1
    from_fold0 = Todo(
        summary="Fall-Back Todo",
        dtstart=datetime.datetime(2023, 11, 5, 1, 45, tzinfo=la, fold=0),
        due=datetime.datetime(2023, 11, 5, 1, 15, tzinfo=la, fold=0),
    )
    assert isinstance(from_fold0.dtstart, datetime.datetime)
    assert isinstance(from_fold0.due, datetime.datetime)
    assert from_fold0.dtstart == datetime.datetime(
        2023, 11, 5, 1, 45, tzinfo=la, fold=0
    )
    assert from_fold0.due.fold == 1
    assert from_fold0.computed_duration == datetime.timedelta(minutes=30)

    # Explicit fold=1 due must not be treated as due < dtstart (wall-clock bug)
    explicit_fold1 = Todo(
        summary="Explicit fold=1 Todo",
        dtstart=datetime.datetime(2023, 11, 5, 1, 45, tzinfo=la, fold=0),
        due=datetime.datetime(2023, 11, 5, 1, 15, tzinfo=la, fold=1),
    )
    assert explicit_fold1.dtstart == datetime.datetime(
        2023, 11, 5, 1, 45, tzinfo=la, fold=0
    )
    assert explicit_fold1.computed_duration == datetime.timedelta(minutes=30)


@pytest.mark.parametrize(
    ("dtstart", "expected"),
    [
        pytest.param(
            datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            [
                datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                datetime.datetime(2025, 5, 2, 9, 0, tzinfo=datetime.UTC),
                datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC),
            ],
            id="datetime-dtstart",
        ),
        pytest.param(
            datetime.date(2025, 5, 1),
            [
                datetime.date(2025, 5, 1),
                datetime.date(2025, 5, 2),
                datetime.date(2025, 5, 3),
            ],
            id="date-dtstart",
        ),
    ],
)
def test_recurring_todo_without_due_or_duration(
    dtstart: datetime.date | datetime.datetime,
    expected: list[datetime.date | datetime.datetime],
) -> None:
    """Recurring Todo with dtstart and no due/duration expands via as_rrule (#705)."""
    todo = Todo(
        summary="Daily check-in",
        dtstart=dtstart,
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
    )
    rrule = todo.as_rrule()
    assert rrule is not None
    assert list(rrule) == expected
    expanded = list(generic_timeline([todo], tzinfo=datetime.UTC))
    assert [item.dtstart for item in expanded] == expected
    assert all(item.due is None for item in expanded)


def test_recurring_todo_without_due_via_store_and_rdate() -> None:
    """TodoStore.todo_list() and RDATE-only recurring Todo work without due/duration."""
    cal = Calendar()
    store = TodoStore(cal)
    store.add(
        Todo(
            uid="rrule-no-due",
            summary="Daily check-in",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    items = list(store.todo_list())
    assert len(items) == 1
    assert items[0].dtstart == datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC)
    assert items[0].due is None

    rdate_todo = Todo(
        summary="RDATE-only todo",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        rdate=[datetime.datetime(2025, 5, 4, 9, 0, tzinfo=datetime.UTC)],
    )
    expanded = list(generic_timeline([rdate_todo], tzinfo=datetime.UTC))
    assert [item.dtstart for item in expanded] == [
        datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        datetime.datetime(2025, 5, 4, 9, 0, tzinfo=datetime.UTC),
    ]


def test_todo_dtstamp_factory_monkeypatch() -> None:
    """Todo.dtstamp default factory looks up ical.todo.dtstamp_factory dynamically."""
    fixed = datetime.datetime(2024, 6, 1, 12, 0, 0, tzinfo=datetime.UTC)
    with patch("ical.todo.dtstamp_factory", return_value=fixed):
        todo = Todo(summary="Patched timestamp")
    assert todo.dtstamp == fixed


def test_todo_dtstamp_parses_iso_strings() -> None:
    """Todo.dtstamp uses parse_date_and_datetime like Event, Journal, and FreeBusy."""
    dt_todo = Todo(dtstamp="2024-01-01T12:00:00Z")
    assert dt_todo.dtstamp == datetime.datetime(2024, 1, 1, 12, 0, tzinfo=datetime.UTC)
    assert isinstance(dt_todo.dtstamp, datetime.datetime)
    assert dt_todo.dtstamp.tzinfo is datetime.UTC

    date_todo = Todo(dtstamp="2024-01-01")
    assert date_todo.dtstamp == datetime.date(2024, 1, 1)
    assert type(date_todo.dtstamp) is datetime.date


def test_todo_after_validator_repair_does_not_revalidate_recursively() -> None:
    """Repairing dtstart inside mode='after' validators must not trigger recursive validation."""
    with patch("ical.todo.elapsed_duration", wraps=elapsed_duration) as mock_elapsed:
        todo = Todo(
            dtstart=datetime.date(2025, 5, 1),
            due=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
        )
    assert todo.dtstart == datetime.datetime(2025, 5, 1, 0, 0, tzinfo=datetime.UTC)
    assert mock_elapsed.call_count == 1


def test_todo_ics_due_and_duration_strict_vs_compat() -> None:
    """ICS VTODO with both DUE and DURATION fails strictly and keeps DUE in compat mode."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:due-and-duration@example.com\r\n"
        "DTSTAMP:20260920T000000Z\r\n"
        "DTSTART:20260920T080000Z\r\n"
        "DUE:20260920T093000Z\r\n"
        "DURATION:PT1H\r\n"
        "SUMMARY:Conflicting DUE and DURATION\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(
        CalendarParseError, match=r"Only one of due or duration may be set\."
    ):
        IcsCalendarStream.calendar_from_ics(ics)

    with enable_compat_mode(ics) as compat_ics:
        calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

    assert len(calendar.todos) == 1
    todo = calendar.todos[0]
    assert todo.duration is None
    assert todo.due == datetime.datetime(2026, 9, 20, 9, 30, tzinfo=datetime.UTC)
    assert todo.computed_duration == datetime.timedelta(hours=1, minutes=30)

    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "\nDURATION:" not in output_ics
    reparsed = IcsCalendarStream.calendar_from_ics(output_ics)
    assert reparsed.todos[0].due == datetime.datetime(
        2026, 9, 20, 9, 30, tzinfo=datetime.UTC
    )
    assert reparsed.todos[0].duration is None


@pytest.mark.parametrize(
    ("body_lines", "expected_dtstart", "expected_due"),
    [
        pytest.param(
            "DTSTART;VALUE=DATE:20260920\r\n"
            "DUE;VALUE=DATE:20260922\r\n"
            "DURATION:PT1H\r\n",
            datetime.date(2026, 9, 20),
            datetime.date(2026, 9, 22),
            id="date-with-subday-duration",
        ),
        pytest.param(
            "DTSTART;VALUE=DATE:20260920\r\n"
            "DUE;VALUE=DATE:20260922\r\n"
            "DURATION:-PT1H\r\n",
            datetime.date(2026, 9, 20),
            datetime.date(2026, 9, 22),
            id="date-with-negative-duration",
        ),
        pytest.param(
            "DUE:20260920T090000Z\r\nDURATION:PT1H\r\n",
            None,
            datetime.datetime(2026, 9, 20, 9, 0, tzinfo=datetime.UTC),
            id="missing-dtstart",
        ),
        pytest.param(
            "DTSTART:20260920T080000Z\r\nDUE:20260920T090000Z\r\nDURATION:PT0S\r\n",
            datetime.datetime(2026, 9, 20, 8, 0, tzinfo=datetime.UTC),
            datetime.datetime(2026, 9, 20, 9, 0, tzinfo=datetime.UTC),
            id="zero-duration",
        ),
    ],
)
def test_todo_ics_due_and_duration_edge_cases_compat(
    body_lines: str,
    expected_dtstart: datetime.date | datetime.datetime | None,
    expected_due: datetime.date | datetime.datetime,
) -> None:
    """Compat mode drops conflicting DURATION before unit, sign, or dtstart checks."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:due-duration-edge@example.com\r\n"
        "DTSTAMP:20260920T000000Z\r\n"
        f"{body_lines}"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with with_compat_options(CompatOptions(duration_dtend=True)):
        calendar = IcsCalendarStream.calendar_from_ics(ics)

    todo = calendar.todos[0]
    assert todo.dtstart == expected_dtstart
    assert todo.due == expected_due
    assert todo.duration is None

    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "\nDURATION:" not in output_ics
    reparsed = IcsCalendarStream.calendar_from_ics(output_ics)
    assert reparsed.todos[0].dtstart == expected_dtstart
    assert reparsed.todos[0].due == expected_due
    assert reparsed.todos[0].duration is None


def test_todo_strict_date_due_and_subday_duration_reports_conflict() -> None:
    """Strict mode reports the DUE/DURATION conflict before duration unit validation."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:due-date-subday@example.com\r\n"
        "DTSTAMP:20260920T000000Z\r\n"
        "DTSTART;VALUE=DATE:20260920\r\n"
        "DUE;VALUE=DATE:20260922\r\n"
        "DURATION:PT1H\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(
        CalendarParseError, match=r"Only one of due or duration may be set\."
    ):
        IcsCalendarStream.calendar_from_ics(ics)
