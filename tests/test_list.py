"""Tests for list view of todo items."""

import datetime
from typing import Any
from unittest.mock import patch
import zoneinfo

import freezegun
import pytest

from ical.list import todo_list_view
from ical.todo import Todo
from ical.types.recur import Range, Recur, RecurrenceId


def test_empty_list() -> None:
    """Test an empty list."""
    view = todo_list_view([])
    assert list(view) == []


@pytest.mark.parametrize(
    ("status"),
    [
        ("NEEDS-ACTION"),
        ("IN-PROCESS"),
    ],
)
def test_daily_recurring_item_due_today_incomplete(status: str) -> None:
    """Test a daily recurring item that is due today ."""
    with freezegun.freeze_time("2024-01-10T10:05:00-05:00"):
        todo = Todo(
            dtstart=datetime.date.today() - datetime.timedelta(days=1),
            summary="Daily incomplete",
            due=datetime.date.today(),
            rrule=Recur.from_rrule("FREQ=DAILY"),
            status=status,
        )
        view = list(todo_list_view([todo]))

    assert len(view) == 1
    assert view[0].summary == todo.summary
    assert view[0].dtstart == datetime.date(2024, 1, 10)
    assert view[0].due == datetime.date(2024, 1, 11)
    assert view[0].recurrence_id == "20240110"


@pytest.mark.parametrize(
    ("status"),
    [
        ("NEEDS-ACTION"),
        ("IN-PROCESS"),
    ],
)
def test_daily_recurring_item_due_tomorrow(status: str) -> None:
    """Test a daily recurring item that is due tomorrow."""
    with freezegun.freeze_time("2024-01-10T10:05:00-05:00"):
        todo = Todo(
            dtstart=datetime.date.today(),
            summary="Daily incomplete",
            due=datetime.date.today() + datetime.timedelta(days=1),
            rrule=Recur.from_rrule("FREQ=DAILY"),
            status=status,
        )
        view = list(todo_list_view([todo]))

    assert len(view) == 1
    assert view[0].summary == todo.summary
    assert view[0].dtstart == datetime.date(2024, 1, 10)
    assert view[0].due == datetime.date(2024, 1, 11)
    assert view[0].recurrence_id == "20240110"


@pytest.mark.parametrize(
    ("status"),
    [
        ("NEEDS-ACTION"),
        ("IN-PROCESS"),
    ],
)
def test_daily_recurring_item_due_yesterday(status: str) -> None:
    """Test a daily recurring item that is due yesterday ."""

    with freezegun.freeze_time("2024-01-10T10:05:00-05:00"):
        todo = Todo(
            dtstart=datetime.date.today() - datetime.timedelta(days=1),
            summary="Daily incomplete",
            due=datetime.date.today(),
            rrule=Recur.from_rrule("FREQ=DAILY"),
            status=status,
        )
        view = list(todo_list_view([todo]))

    # The item should be returned with a recurrence_id of today
    assert len(view) == 1
    assert view[0].summary == todo.summary
    assert view[0].dtstart == datetime.date(2024, 1, 10)
    assert view[0].due == datetime.date(2024, 1, 11)
    assert view[0].recurrence_id == "20240110"
    assert view[0].status == status

    with freezegun.freeze_time("2024-01-11T08:05:00-05:00"):
        view = list(todo_list_view([todo]))

    assert len(view) == 1
    assert view[0].summary == todo.summary
    assert view[0].dtstart == datetime.date(2024, 1, 11)
    assert view[0].due == datetime.date(2024, 1, 12)
    assert view[0].recurrence_id == "20240111"
    assert view[0].status == status


def test_recurring_todo_all_occurrences_excluded() -> None:
    """Test that a recurring todo with all occurrences excluded via exdate does not raise StopIteration."""
    todo = Todo(
        uid="todo-exdate-all",
        dtstart=datetime.date(2024, 1, 10),
        summary="Excluded daily",
        due=datetime.date(2024, 1, 11),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
        exdate=[datetime.date(2024, 1, 10), datetime.date(2024, 1, 11)],
    )
    assert list(todo_list_view([todo])) == []


def test_todo_list_view_naive_dtstart() -> None:
    """Test passing a naive datetime as dtstart to todo_list_view."""
    todo = Todo(
        uid="todo-naive-dtstart",
        dtstart=datetime.date(2024, 1, 9),
        summary="Daily item",
        due=datetime.date(2024, 1, 10),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
    )
    view = list(todo_list_view([todo], dtstart=datetime.datetime(2024, 1, 10, 12, 0)))
    assert len(view) == 1
    assert view[0].recurrence_id == "20240110"


@pytest.mark.parametrize(
    (
        "item_dtstart",
        "item_due",
        "query_dtstart",
        "query_tzinfo",
        "expected_dtstart",
        "expected_recurrence_id",
    ),
    [
        pytest.param(
            datetime.date(2024, 1, 9),
            datetime.date(2024, 1, 10),
            datetime.datetime(
                2024, 1, 10, 2, 0, tzinfo=zoneinfo.ZoneInfo("Asia/Tokyo")
            ),
            None,
            datetime.date(2024, 1, 10),
            "20240110",
            id="all_day_asia_tokyo",
        ),
        pytest.param(
            datetime.datetime(2024, 1, 9, 0, 0),
            datetime.datetime(2024, 1, 9, 1, 0),
            datetime.datetime(
                2024, 1, 10, 2, 0, tzinfo=zoneinfo.ZoneInfo("Asia/Tokyo")
            ),
            None,
            datetime.datetime(2024, 1, 10, 0, 0),
            "20240110T000000",
            id="floating_asia_tokyo",
        ),
        pytest.param(
            datetime.date(2024, 1, 9),
            datetime.date(2024, 1, 10),
            datetime.datetime(
                2024, 1, 10, 20, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            None,
            datetime.date(2024, 1, 10),
            "20240110",
            id="all_day_america_la",
        ),
        pytest.param(
            datetime.datetime(2024, 1, 9, 0, 0),
            datetime.datetime(2024, 1, 9, 1, 0),
            datetime.datetime(
                2024, 1, 10, 20, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            None,
            datetime.datetime(2024, 1, 10, 0, 0),
            "20240110T000000",
            id="floating_america_la",
        ),
        pytest.param(
            datetime.date(2024, 1, 9),
            datetime.date(2024, 1, 10),
            datetime.datetime(2024, 1, 10, 2, 0),
            zoneinfo.ZoneInfo("Asia/Tokyo"),
            datetime.date(2024, 1, 10),
            "20240110",
            id="naive_dtstart_tzinfo_asia_tokyo",
        ),
        pytest.param(
            datetime.date(2024, 1, 9),
            datetime.date(2024, 1, 10),
            datetime.datetime(2024, 1, 10, 20, 0),
            zoneinfo.ZoneInfo("America/Los_Angeles"),
            datetime.date(2024, 1, 10),
            "20240110",
            id="naive_dtstart_tzinfo_america_la",
        ),
    ],
)
def test_todo_list_view_viewer_timezone(
    item_dtstart: datetime.date | datetime.datetime,
    item_due: datetime.date | datetime.datetime,
    query_dtstart: datetime.datetime,
    query_tzinfo: datetime.tzinfo | None,
    expected_dtstart: datetime.date | datetime.datetime,
    expected_recurrence_id: str,
) -> None:
    """All-day and floating todos are compared in the viewer timezone, not host local time."""
    todo = Todo(
        uid="todo-viewer-tz",
        dtstart=item_dtstart,
        due=item_due,
        summary="Daily item",
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
    )
    view = list(todo_list_view([todo], dtstart=query_dtstart, tzinfo=query_tzinfo))
    assert len(view) == 1
    assert view[0].dtstart == expected_dtstart
    assert view[0].recurrence_id == expected_recurrence_id


def test_recurring_todo_materializes_single_copy() -> None:
    """Scanning a recurring todo up to dtstart copies only the selected instance."""
    todo = Todo(
        uid="todo-single-copy",
        dtstart=datetime.date(2024, 1, 1),
        due=datetime.date(2024, 1, 2),
        summary="Daily item",
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=20"),
    )
    with patch.object(
        Todo, "model_copy", autospec=True, side_effect=Todo.model_copy
    ) as mock_copy:
        view = list(
            todo_list_view(
                [todo],
                dtstart=datetime.datetime(2024, 1, 10, 12, 0, tzinfo=datetime.UTC),
            )
        )
    assert len(view) == 1
    assert view[0].dtstart == datetime.date(2024, 1, 10)
    assert view[0].recurrence_id == "20240110"
    assert mock_copy.call_count == 1


def test_recurring_todo_exact_dtstart_boundary() -> None:
    """An occurrence starting exactly at dtstart is selected."""
    todo = Todo(
        uid="todo-exact-boundary",
        dtstart=datetime.datetime(2024, 1, 9, 9, 0, tzinfo=datetime.UTC),
        due=datetime.datetime(2024, 1, 9, 10, 0, tzinfo=datetime.UTC),
        summary="Daily item",
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
    )
    view = list(
        todo_list_view(
            [todo],
            dtstart=datetime.datetime(2024, 1, 10, 9, 0, tzinfo=datetime.UTC),
        )
    )
    assert len(view) == 1
    assert view[0].dtstart == datetime.datetime(2024, 1, 10, 9, 0, tzinfo=datetime.UTC)
    assert view[0].recurrence_id == "20240110T090000Z"


def test_single_dateless_todo() -> None:
    """A single todo without dtstart or due is returned as-is."""
    todo = Todo(uid="todo-dateless", summary="Unscheduled")
    view = list(
        todo_list_view(
            [todo],
            dtstart=datetime.datetime(2024, 1, 10, 12, 0, tzinfo=datetime.UTC),
        )
    )
    assert view == [todo]


def test_due_only_todo_sorted_by_due_date() -> None:
    """A due-only todo sharing a UID is selected based on its due date timespan."""
    earlier = Todo(
        uid="todo-due-only",
        dtstart=datetime.date(2024, 1, 1),
        summary="Earlier",
    )
    due_only = Todo(
        uid="todo-due-only",
        due=datetime.date(2024, 1, 5),
        summary="Due only",
    )
    view = list(
        todo_list_view(
            [earlier, due_only],
            dtstart=datetime.datetime(2024, 1, 10, 12, 0, tzinfo=datetime.UTC),
        )
    )
    assert [item.summary for item in view] == ["Due only"]


@pytest.mark.parametrize(
    ("query_dtstart", "expected_summary"),
    [
        pytest.param(
            datetime.datetime(2024, 1, 10, 12, 0, tzinfo=datetime.UTC),
            "Dateless",
            id="at_or_after_today_picks_dateless",
        ),
        pytest.param(
            datetime.datetime(2024, 1, 9, 12, 0, tzinfo=datetime.UTC),
            "Earlier",
            id="before_today_keeps_earlier",
        ),
    ],
)
def test_dateless_todo_with_earlier_todo_same_uid(
    query_dtstart: datetime.datetime,
    expected_summary: str,
) -> None:
    """A dateless todo sharing a UID is placed on today's date via timespan_of."""
    with freezegun.freeze_time("2024-01-10T12:00:00Z"):
        earlier = Todo(
            uid="todo-dateless-same-uid",
            dtstart=datetime.date(2024, 1, 1),
            summary="Earlier",
        )
        dateless = Todo(uid="todo-dateless-same-uid", summary="Dateless")
        view = list(todo_list_view([earlier, dateless], dtstart=query_dtstart))
    assert [item.summary for item in view] == [expected_summary]


@pytest.mark.parametrize(
    ("query_fold", "expected_summary"),
    [
        pytest.param(0, "First pass", id="fold_0"),
        pytest.param(1, "Second pass", id="fold_1"),
    ],
)
def test_todo_list_view_dst_fallback_fold(
    query_fold: int,
    expected_summary: str,
) -> None:
    """Comparing in UTC distinguishes ambiguous DST fall-back fold=0 and fold=1 instants."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    first = Todo(
        uid="todo-fold",
        dtstart=datetime.datetime(2024, 11, 3, 1, 30, fold=0, tzinfo=ny),
        summary="First pass",
    )
    second = Todo(
        uid="todo-fold",
        dtstart=datetime.datetime(2024, 11, 3, 1, 30, fold=1, tzinfo=ny),
        summary="Second pass",
    )
    view = list(
        todo_list_view(
            [first, second],
            dtstart=datetime.datetime(2024, 11, 3, 1, 30, fold=query_fold, tzinfo=ny),
        )
    )
    assert [item.summary for item in view] == [expected_summary]


@pytest.mark.parametrize(
    "recurrence",
    [
        {"rrule": Recur.from_rrule("FREQ=DAILY;INTERVAL=3")},
        {"rdate": [datetime.date(2027, 1, 21)]},
    ],
)
def test_recurring_todo_without_dtstart(recurrence: dict[str, Any]) -> None:
    """A recurring todo without dtstart is listed once and does not hide others."""
    todos = [
        Todo(summary="Water the plants", due=datetime.date(2027, 1, 18), **recurrence),
        Todo(summary="Buy milk"),
    ]

    view = todo_list_view(todos, datetime.datetime(2027, 2, 1))

    assert [(todo.summary, todo.due) for todo in view] == [
        ("Water the plants", datetime.date(2027, 1, 18)),
        ("Buy milk", None),
    ]


def test_recurring_todo_without_dtstart_with_this_and_future_override() -> None:
    """A RANGE=THISANDFUTURE override of a todo without dtstart does not raise."""
    todos = [
        Todo(
            uid="a",
            summary="Water the plants",
            due=datetime.date(2027, 1, 18),
            rrule=Recur.from_rrule("FREQ=DAILY"),
        ),
        Todo(
            uid="a",
            summary="Water them less",
            due=datetime.date(2027, 1, 20),
            recurrence_id=RecurrenceId("20270119", range=Range.THIS_AND_FUTURE),
        ),
    ]

    assert len(list(todo_list_view(todos, datetime.datetime(2027, 2, 1)))) == 1
