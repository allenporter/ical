"""Tests for the event store."""

from __future__ import annotations

import datetime
import zoneinfo
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import patch
import pathlib

import pytest
from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
from syrupy import SnapshotAssertion

from ical._recur_range import active_this_and_future_override
from ical.alarm import Alarm
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal, JournalStatus
from ical.location import Location
from ical.timeline import generic_timeline
from ical.todo import Todo, TodoStatus
from ical.store import (
    EventStore,
    EventStoreError,
    JournalStore,
    JournalStoreError,
    StoreError,
    TodoStore,
    TodoStoreError,
)
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.timezone import IcsTimezoneInfo, Observance, Timezone
from ical.types.extra import ExtraComponent, ExtraProperty, ExtraPropertyParameter
from ical.types.recur import Range, Recur, RecurrenceId
from ical.types import Geo, Period, RelationshipType, RelatedTo, UtcOffset

TZ = zoneinfo.ZoneInfo("America/Los_Angeles")


@pytest.fixture(name="calendar")
def mock_calendar() -> Calendar:
    """Fixture to create a calendar."""
    return Calendar()


@pytest.fixture(name="store")
def mock_store(calendar: Calendar) -> EventStore:
    """Fixture to create an event store."""
    return EventStore(calendar)


@pytest.fixture(name="todo_store")
def mock_todo_store(calendar: Calendar) -> TodoStore:
    """Fixture to create an event store."""
    return TodoStore(calendar, tzinfo=TZ)


@pytest.fixture(name="_uid", autouse=True)
def mock_uid() -> Generator[None, None, None]:
    """Patch out uuid creation with a fixed value."""
    counter = 0

    def func() -> str:
        nonlocal counter
        counter += 1
        return f"mock-uid-{counter}"

    with (
        patch("ical.event.uid_factory", new=func),
        patch("ical.todo.uid_factory", new=func),
    ):
        yield


def compact_dict(data: dict[str, Any], keys: set[str] | None = None) -> dict[str, Any]:
    """Convert pydantic dict values to text."""
    for key, value in list(data.items()):
        if (
            value is None
            or (isinstance(value, list) and not value)
            or value == ""
            or (keys and key not in keys)
        ):
            del data[key]
        elif isinstance(value, datetime.date):
            data[key] = value.isoformat()
    return data


@pytest.fixture(name="fetch_events")
def mock_fetch_events(
    calendar: Calendar,
) -> Callable[..., list[dict[str, Any]]]:
    """Fixture to return events on the calendar."""

    def _func(keys: set[str] | None = None) -> list[dict[str, Any]]:
        return [compact_dict(event.model_dump(), keys) for event in calendar.timeline]

    return _func


@pytest.fixture(name="fetch_todos")
def mock_fetch_todos(
    todo_store: TodoStore,
) -> Callable[..., list[dict[str, Any]]]:
    """Fixture to return todos on the calendar."""

    def _func(keys: set[str] | None = None) -> list[dict[str, Any]]:
        return [
            compact_dict(todo.model_dump(), keys) for todo in todo_store.todo_list()
        ]

    return _func


@pytest.fixture(name="frozen_time", autouse=True)
def mock_frozen_time() -> Generator[Any, None, None]:
    """Fixture to freeze time to a specific point."""
    with (
        freeze_time("2022-09-03T09:38:05") as freeze,
        patch("ical.event.dtstamp_factory", new=freeze),
    ):
        yield freeze


def test_empty_store(fetch_events: Callable[..., list[dict[str, Any]]]) -> None:
    """Test iteration over an empty calendar."""
    assert fetch_events() == []


def test_add_and_delete_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding an event to the store and retrieval."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
        )
    )
    assert fetch_events() == snapshot
    store.delete("mock-uid-1")
    assert fetch_events() == []


def test_edit_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing an event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
        )
    )
    assert fetch_events() == snapshot

    frozen_time.tick(delta=datetime.timedelta(seconds=10))

    # Set event start time 5 minutes later
    store.edit(
        "mock-uid-1",
        Event(start="2022-08-29T09:05:00", summary="Monday meeting (Delayed)"),
    )
    assert fetch_events() == snapshot


def test_edit_event_invalid_uid(store: EventStore) -> None:
    """Edit an event that does not exist."""
    with pytest.raises(StoreError, match="No existing"):
        store.edit("mock-uid-1", Event(start="2022-08-29T09:05:00", summary="Delayed"))


@pytest.mark.parametrize(
    ("start", "end", "recur"),
    [
        (
            datetime.datetime(2022, 8, 29, 9, 0),
            datetime.datetime(2022, 8, 29, 9, 30),
            Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220926T090000"),
        ),
        (
            datetime.datetime(2022, 8, 29, 9, 0),
            datetime.datetime(2022, 8, 29, 9, 30),
            Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
        ),
        (
            datetime.datetime(
                2022, 8, 29, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            datetime.datetime(
                2022, 8, 29, 9, 30, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
        ),
    ],
)
def test_recurring_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    start: datetime.datetime,
    end: datetime.datetime,
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding a recurring event and deleting the entire series."""
    store.add(
        Event(
            summary="Monday meeting",
            start=start,
            end=end,
            rrule=recur,
        )
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot
    store.delete("mock-uid-1")
    assert fetch_events(None) == []


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220926T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    ],
)
def test_delete_partial_recurring_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding a recurring event and deleting part of the series."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=recur,
        )
    )
    store.delete(uid="mock-uid-1", recurrence_id="20220905T090000")
    store.delete(uid="mock-uid-1", recurrence_id="20220919T090000")
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220926T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    ],
)
def test_delete_this_and_future_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding a recurring event and deleting events after one event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=recur,
        )
    )
    store.delete(
        uid="mock-uid-1",
        recurrence_id="20220919T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220926"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    ],
)
def test_delete_this_and_future_all_day_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding a recurring event and deleting events after one event."""
    store.add(
        Event(
            summary="Mondays",
            start="2022-08-29",
            end="2022-08-30",
            rrule=recur,
        )
    )
    store.delete(
        uid="mock-uid-1",
        recurrence_id="20220919",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220926T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    ],
)
def test_delete_this_and_future_event_with_first_instance(
    calendar: Calendar,
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    recur: Recur,
) -> None:
    """Test deleting this and future for the first instance."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=recur,
        )
    )
    assert len(calendar.events) == 1
    store.delete(
        uid="mock-uid-1",
        recurrence_id="20220829T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == []
    assert len(calendar.events) == 0


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220926"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    ],
)
def test_delete_this_and_future_all_day_event_with_first_instance(
    calendar: Calendar,
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    recur: Recur,
) -> None:
    """Test deleting this and future for the first instance."""
    store.add(
        Event(
            summary="Mondays",
            start="2022-08-29",
            end="2022-08-29",
            rrule=recur,
        )
    )
    assert len(calendar.events) == 1
    store.delete(
        uid="mock-uid-1",
        recurrence_id="20220829",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == []
    assert len(calendar.events) == 0


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220913T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
    ],
)
def test_edit_recurring_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing all instances of a recurring event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=recur,
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(start="2022-08-30T09:00:00", summary="Tuesday meeting"),
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220912T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
    ],
)
def test_edit_recurring_all_day_event_instance(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing a single instance of a recurring all day event."""
    store.add(
        Event(
            summary="Monday event",
            start="2022-08-29",
            end="2022-08-30",
            rrule=recur,
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(start="2022-09-06", summary="Tuesday event"),
        recurrence_id="20220905",
    )

    assert (
        fetch_events({"uid", "recurrence_id", "sequence", "dtstart", "summary"})
        == snapshot
    )


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220912T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
    ],
)
def test_edit_recurring_event_instance(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing a single instance of a recurring event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=recur,
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(start="2022-09-06T09:00:00", summary="Tuesday meeting"),
        recurrence_id="20220905T090000",
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_edit_recurring_with_same_rrule(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that changing the rrule to the same value is a no-op."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=2"),
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(
            start="2022-08-30T09:00:00",
            summary="Tuesday meeting",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=2"),
        ),
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_cant_change_recurrence_for_event_instance(
    store: EventStore,
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test editing all instances of a recurring event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
        )
    )

    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    with pytest.raises(StoreError, match="single instance with rrule"):
        store.edit(
            "mock-uid-1",
            Event(
                start="2022-09-06T09:00:00",
                summary="Tuesday meeting",
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            ),
            recurrence_id="20220905T090000",
        )


def test_convert_single_instance_to_recurring(
    store: EventStore,
    frozen_time: FrozenDateTimeFactory,
    fetch_events: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing all instances of a recurring event."""
    store.add(
        Event(
            summary="Daily meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
        )
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot

    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            summary="Daily meeting",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        ),
    )

    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220912T090000"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
    ],
)
def test_edit_recurring_event_this_and_future(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing future instance of a recurring event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=recur,
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(summary="Team meeting"),
        recurrence_id="20220905T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


@pytest.mark.parametrize(
    "recur",
    [
        Recur.from_rrule("FREQ=WEEKLY;UNTIL=20220912"),
        Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
    ],
)
def test_edit_recurring_all_day_event_this_and_future(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    recur: Recur,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing future instance of a recurring event."""
    store.add(
        Event(
            summary="Monday",
            start="2022-08-29",
            end="2022-08-30",
            rrule=recur,
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(summary="Mondays [edit]"),
        recurrence_id="20220905",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_delete_all_day_event(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test deleting a single all day event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29",
            end="2022-08-29",
        )
    )
    assert fetch_events() == snapshot
    store.delete("mock-uid-1")
    assert fetch_events() == []


def test_delete_all_day_recurring(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test deleting all instances of a recurring all day event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29",
            end="2022-08-29",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
        )
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot

    store.delete("mock-uid-1", recurrence_id="20220905")
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_edit_recurrence_rule_this_and_future(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing future instances of a recurring event."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(
            summary="Team meeting",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3;INTERVAL=2"),
        ),
        recurrence_id="20220905T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_edit_recurrence_rule_this_and_future_all_day_first_instance(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing future instances starting at the first instance."""
    store.add(
        Event(
            summary="Monday",
            start="2022-08-29",
            end="2022-08-30",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(
            summary="Mondays [edit]",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3;INTERVAL=2"),
        ),
        recurrence_id="20220829",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_edit_recurrence_rule_this_and_future_first_instance(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing future instances starting at the first instance."""
    store.add(
        Event(
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3"),
        )
    )
    frozen_time.tick(delta=datetime.timedelta(seconds=10))
    store.edit(
        "mock-uid-1",
        Event(
            summary="Team meeting",
            rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3;INTERVAL=2"),
        ),
        recurrence_id="20220829T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert fetch_events({"uid", "recurrence_id", "dtstart", "summary"}) == snapshot


def test_invalid_uid(
    store: EventStore,
) -> None:
    """Test iteration over an empty calendar."""
    with pytest.raises(StoreError, match=r"No existing item with uid"):
        store.edit("invalid", Event(summary="example summary"))

    with pytest.raises(StoreError, match=r"No existing item with uid"):
        store.delete("invalid")


def test_invalid_recurrence_id(
    store: EventStore,
) -> None:
    """Test adding an event to the store and retrieval."""
    store.add(
        Event(
            uid="mock-uid-1",
            summary="Monday meeting",
            start="2022-08-29T09:00:00",
            end="2022-08-29T09:30:00",
        )
    )

    with pytest.raises(StoreError, match=r"No existing item"):
        store.delete("mock-uid-1", recurrence_id="20220828T090000")

    with pytest.raises(StoreError, match=r"No existing item with"):
        store.edit("mock-uid-1", Event(summary="tuesday"), recurrence_id="20210828")


def test_no_timezone_for_floating(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test adding an event to the store and retrieval."""
    store.add(
        Event(
            summary="Monday meeting",
            start=datetime.datetime(2022, 8, 29, 9, 0, 0),
            end=datetime.datetime(2022, 8, 29, 9, 30, 0),
        )
    )
    assert len(calendar.events) == 1
    assert not calendar.timezones


def test_no_timezone_for_utc(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test adding an event to the store and retrieval."""
    store.add(
        Event(
            summary="Monday meeting",
            start=datetime.datetime(2022, 8, 29, 9, 0, 0, tzinfo=datetime.UTC),
            end=datetime.datetime(2022, 8, 29, 9, 30, 0, tzinfo=datetime.UTC),
        )
    )
    assert len(calendar.events) == 1
    assert not calendar.timezones


def test_timezone_for_datetime(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test adding an event to the store and retrieval."""
    store.add(
        Event(
            summary="Monday meeting",
            start=datetime.datetime(
                2022, 8, 29, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            end=datetime.datetime(
                2022, 8, 29, 9, 30, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
        )
    )
    assert len(calendar.events) == 1
    assert len(calendar.timezones) == 1
    assert calendar.timezones[0].tz_id == "America/Los_Angeles"

    store.add(
        Event(
            summary="Tuesday meeting",
            start=datetime.datetime(
                2022, 8, 30, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            end=datetime.datetime(
                2022, 8, 30, 9, 30, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
        )
    )
    # Timezone already exists
    assert len(calendar.timezones) == 1

    store.add(
        Event(
            summary="Wednesday meeting",
            start=datetime.datetime(
                2022, 8, 31, 12, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            end=datetime.datetime(
                2022, 8, 31, 12, 30, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
        )
    )
    assert len(calendar.timezones) == 2
    assert calendar.timezones[0].tz_id == "America/Los_Angeles"
    assert calendar.timezones[1].tz_id == "America/New_York"


def test_timezone_for_dtend(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test adding an event to the store and retrieval."""
    store.add(
        Event(
            uid="mock-uid-1",
            summary="Monday meeting",
            start=datetime.datetime(
                2022, 8, 29, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            end=datetime.datetime(
                2022, 8, 29, 12, 30, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
        )
    )
    assert len(calendar.events) == 1
    assert len(calendar.timezones) == 2
    assert calendar.timezones[0].tz_id == "America/Los_Angeles"
    assert calendar.timezones[1].tz_id == "America/New_York"

    store.edit(
        "mock-uid-1",
        Event(
            end=datetime.datetime(
                2022, 8, 29, 10, 30, 0, tzinfo=zoneinfo.ZoneInfo("America/Denver")
            ),
        ),
    )
    assert len(calendar.events) == 1
    assert [tz.tz_id for tz in calendar.timezones] == [
        "America/Los_Angeles",
        "America/Denver",
    ]


def test_edit_rejects_inverted_dtend_atomically(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Editing dtend earlier than dtstart fails without mutating the stored event."""
    orig_start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    orig_end = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)
    store.add(Event(uid="uid-1", summary="Meeting", start=orig_start, end=orig_end))

    with pytest.raises(CalendarParseError, match="must not be earlier than start time"):
        store.edit(
            "uid-1",
            Event(end=datetime.datetime(2025, 5, 1, 8, 0, tzinfo=datetime.UTC)),
        )

    assert calendar.events[0].dtstart == orig_start
    assert calendar.events[0].dtend == orig_end


def test_timezone_offset_not_supported(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test adding a datetime for a timestamp that does not have a valid timezone."""
    offset = datetime.timedelta(hours=-8)
    tzinfo = datetime.timezone(offset=offset)
    event = Event(
        summary="Monday meeting",
        start=datetime.datetime(2022, 8, 29, 9, 0, 0, tzinfo=tzinfo),
        end=datetime.datetime(2022, 8, 29, 9, 30, 0, tzinfo=tzinfo),
    )
    with pytest.raises(
        StoreError, match=r"No timezone information available for event: UTC-08:00"
    ):
        store.add(event)
    assert not calendar.events
    assert not calendar.timezones


def test_delete_event_parent_cascade_to_children(
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test deleting a parent event object deletes the children."""
    event1 = store.add(
        Event(
            summary="Submit IRS documents",
            start="2022-08-29T09:00:00",
            duration=datetime.timedelta(minutes=30),
        )
    )
    assert event1.uid == "mock-uid-1"

    event2 = store.add(
        Event(
            summary="Lookup website",
            start="2022-08-29T10:00:00",
            duration=datetime.timedelta(minutes=30),
            related_to=[RelatedTo(uid="mock-uid-1", reltype=RelationshipType.PARENT)],
        )
    )
    assert event2.uid == "mock-uid-2"

    event3 = store.add(
        Event(
            summary="Download forms",
            start="2022-08-29T11:00:00",
            duration=datetime.timedelta(minutes=30),
            related_to=[RelatedTo(uid="mock-uid-1", reltype=RelationshipType.PARENT)],
        )
    )
    assert event3.uid == "mock-uid-3"

    store.add(
        Event(
            summary="Milk",
            start="2022-08-29T12:00:00",
            duration=datetime.timedelta(minutes=30),
        )
    )
    assert [item["uid"] for item in fetch_events()] == snapshot

    # Delete parent and cascade to children
    store.delete("mock-uid-1")
    assert [item["uid"] for item in fetch_events()] == snapshot


@pytest.mark.parametrize(
    "reltype",
    [
        RelationshipType.SIBLING,
        RelationshipType.CHILD,
        RelationshipType.NEXT,
        RelationshipType.FIRST,
    ],
)
def test_non_parent_event_reltype_accepted(
    calendar: Calendar,
    store: EventStore,
    reltype: RelationshipType,
) -> None:
    """Non-PARENT relationship types are accepted and do not cascade-delete."""
    event1 = store.add(Event(summary="Peer"))
    event2 = store.add(
        Event(
            summary="Linked",
            related_to=[RelatedTo(uid=event1.uid, reltype=reltype)],
        )
    )
    store.edit(
        event2.uid,
        Event(
            summary="Linked Updated",
            related_to=[RelatedTo(uid=event1.uid, reltype=reltype)],
        ),
    )
    store.delete(event1.uid)
    assert [e.uid for e in calendar.events] == [event2.uid]


def test_add_and_delete_todo(
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding a todo to the store and retrieval."""
    todo_store.add(
        Todo(
            summary="Monday meeting",
            due="2022-08-29T09:00:00",
        )
    )
    assert fetch_todos() == snapshot
    todo_store.delete("mock-uid-1")
    assert fetch_todos() == []


@pytest.mark.parametrize(
    "status",
    [
        {"status": "NEEDS-ACTION"},
        {"status": "COMPLETED"},
        {"status": "COMPLETED", "completed": "2020-01-01T00:00:00+00:00"},
    ],
    ids=["needs_action", "completed", "completed_with_timestamp"],
)
def test_add_todo_with_status(
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
    status: dict[str, Any],
) -> None:
    """Test adding a todo to the store with a status."""
    todo_store.add(
        Todo(
            summary="Do chores",
            due="2022-08-29T09:00:00",
            **status,
        )
    )
    assert fetch_todos() == snapshot


def test_edit_todo(
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing a todo preserves order."""
    todo_store.add(
        Todo(
            summary="Monday morning items",
            due="2022-08-29T09:00:00",
        )
    )
    todo_store.add(
        Todo(
            summary="Tuesday morning items",
            due="2022-08-30T09:00:00",
        )
    )
    assert fetch_todos() == snapshot

    frozen_time.tick(delta=datetime.timedelta(seconds=10))

    # Set event start time 5 minutes later
    todo_store.edit(
        "mock-uid-1",
        Todo(due="2022-08-29T09:05:00", summary="Monday morning items (Delayed)"),
    )
    assert fetch_todos() == snapshot


def test_edit_todo_status(
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test changing todo status updates completed timestamp."""
    todo_store.add(
        Todo(
            summary="Monday morning items",
            due="2022-08-29T09:00:00",
        )
    )
    assert fetch_todos() == snapshot(name="initial")

    frozen_time.tick(delta=datetime.timedelta(seconds=10))

    todo_store.edit(
        "mock-uid-1",
        Todo(status="COMPLETED"),
    )

    assert fetch_todos() == snapshot(name="completed")

    frozen_time.tick(delta=datetime.timedelta(seconds=20))
    # Test that modifying other fields does not change the completion time
    todo_store.edit(
        "mock-uid-1",
        Todo(due="2022-08-29T09:05:00", summary="Monday morning items (Delayed)"),
    )

    assert fetch_todos() == snapshot(name="edit_summary")

    frozen_time.tick(delta=datetime.timedelta(seconds=30))
    # Test that setting status again does not change the completion time
    todo_store.edit(
        "mock-uid-1",
        Todo(status="COMPLETED"),
    )

    assert fetch_todos() == snapshot(name="completed_again")

    frozen_time.tick(delta=datetime.timedelta(seconds=40))

    todo_store.edit(
        "mock-uid-1",
        Todo(status="NEEDS-ACTION"),
    )

    assert fetch_todos() == snapshot(name="needs_action")


def test_todo_store_invalid_uid(todo_store: TodoStore) -> None:
    """Edit a todo that does not exist."""
    with pytest.raises(StoreError, match="No existing"):
        todo_store.edit(
            "mock-uid-1", Todo(due="2022-08-29T09:05:00", summary="Delayed")
        )
    with pytest.raises(StoreError, match="No existing"):
        todo_store.delete("mock-uid-1")


def test_todo_timezone_for_datetime(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Test adding an event to the store and retrieval."""
    todo_store.add(
        Todo(
            summary="Monday meeting",
            dtstart=datetime.datetime(
                2022, 8, 29, 8, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            due=datetime.datetime(
                2022, 8, 29, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
        )
    )
    assert len(calendar.todos) == 1
    assert len(calendar.timezones) == 1
    assert calendar.timezones[0].tz_id == "America/Los_Angeles"

    todo_store.add(
        Todo(
            summary="Tuesday meeting",
            dtstart=datetime.datetime(
                2022, 8, 30, 8, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            due=datetime.datetime(
                2022, 8, 30, 9, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
        )
    )
    # Timezone already exists
    assert len(calendar.timezones) == 1

    todo_store.add(
        Todo(
            summary="Wednesday meeting",
            dtstart=datetime.datetime(
                2022, 8, 31, 11, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            due=datetime.datetime(
                2022, 8, 31, 12, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
        )
    )
    assert len(calendar.timezones) == 2
    assert calendar.timezones[0].tz_id == "America/Los_Angeles"
    assert calendar.timezones[1].tz_id == "America/New_York"


def test_todo_timezone_offset_not_supported(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Test adding a datetime for a timestamp that does not have a valid timezone."""
    offset = datetime.timedelta(hours=-8)
    tzinfo = datetime.timezone(offset=offset)
    event = Todo(
        summary="Monday meeting",
        dtstart=datetime.datetime(2022, 8, 29, 9, 0, 0, tzinfo=tzinfo),
        due=datetime.datetime(2022, 8, 30, 9, 0, 0, tzinfo=tzinfo),
    )
    with pytest.raises(StoreError, match=r"No timezone information"):
        todo_store.add(event)
    assert not calendar.todos
    assert not calendar.timezones


def test_delete_parent_todo_cascade_to_children(
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test deleting a parent todo object deletes the children."""
    todo1 = todo_store.add(
        Todo(
            summary="Submit IRS documents",
            due="2022-08-29T09:00:00",
        )
    )
    assert todo1.uid == "mock-uid-1"

    todo2 = todo_store.add(
        Todo(
            summary="Lookup website",
            related_to=[RelatedTo(uid="mock-uid-1", reltype=RelationshipType.PARENT)],
        )
    )
    assert todo2.uid == "mock-uid-2"

    todo3 = todo_store.add(
        Todo(
            summary="Download forms",
            related_to=[RelatedTo(uid="mock-uid-1", reltype=RelationshipType.PARENT)],
        )
    )
    assert todo3.uid == "mock-uid-3"

    todo_store.add(
        Todo(
            summary="Milk",
        )
    )
    assert [item["uid"] for item in fetch_todos()] == snapshot

    # Delete parent and cascade to children
    todo_store.delete("mock-uid-1")
    assert [item["uid"] for item in fetch_todos()] == snapshot


@pytest.mark.parametrize(
    "reltype",
    [
        RelationshipType.SIBLING,
        RelationshipType.CHILD,
        RelationshipType.NEXT,
        RelationshipType.FIRST,
    ],
)
def test_non_parent_todo_reltype_accepted(
    calendar: Calendar,
    todo_store: TodoStore,
    reltype: RelationshipType,
) -> None:
    """Non-PARENT relationship types are accepted on todos and do not cascade-delete."""
    todo1 = todo_store.add(Todo(summary="Peer"))
    todo2 = todo_store.add(
        Todo(
            summary="Linked",
            related_to=[RelatedTo(uid=todo1.uid, reltype=reltype)],
        )
    )
    todo_store.edit(
        todo2.uid,
        Todo(
            summary="Linked Updated",
            related_to=[RelatedTo(uid=todo1.uid, reltype=reltype)],
        ),
    )
    todo_store.delete(todo1.uid)
    assert [t.uid for t in calendar.todos] == [todo2.uid]


def test_recurring_todo_item_edit_series(
    calendar: Calendar,
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing an item that affects the entire series."""

    frozen_time.move_to("2024-01-09T10:00:05")

    # Create a recurring to-do item
    todo_store.add(
        Todo(
            summary="Walk dog",
            dtstart="2024-01-09",
            due="2024-01-10",
            status="NEEDS-ACTION",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=10"),
        )
    )
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="initial")

    # Mark the entire series as completed
    todo_store.edit("mock-uid-1", Todo(status="COMPLETED"))
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="completed")

    # Advance to the next day.
    frozen_time.move_to("2024-01-10T10:00:00")

    # All instances are completed
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="next_instance")

    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot


def test_recurring_todo_item_edit_single(
    calendar: Calendar,
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test editing a single recurring item."""

    frozen_time.move_to("2024-01-09T10:00:05")

    # Create a recurring to-do item
    todo_store.add(
        Todo(
            summary="Walk dog",
            dtstart="2024-01-09",
            due="2024-01-10",
            status="NEEDS-ACTION",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=10"),
        )
    )
    # There is a single underlying instance
    assert len(calendar.todos) == 1
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="initial")

    # Mark a single instance as completed
    todo_store.edit("mock-uid-1", Todo(status="COMPLETED"), recurrence_id="20240109")
    # There are now two underlying instances
    assert len(calendar.todos) == 2

    # Collapsed view of a single item
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="completed")

    # Advance to the next day and a new incomplete instance appears
    frozen_time.move_to("2024-01-10T10:00:00")
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="next_instance")

    # Mark the new instance as completed
    todo_store.edit("mock-uid-1", Todo(status="COMPLETED"), recurrence_id="20240110")
    assert len(calendar.todos) == 3
    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot(name="result_ics")

    # Also edit the instance summary and verify that it can be modified again
    todo_store.edit("mock-uid-1", Todo(summary="Walk cat"), recurrence_id="20240110")
    assert len(calendar.todos) == 3
    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot(
        name="result_ics_modified"
    )

    # Collapsed view of the same item
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="next_instance_completed")

    # Delete a single instance and the following days instance appears. This is
    # not really a common operation, but still worth exercsing the behavior.
    todo_store.delete("mock-uid-1", recurrence_id="20240110")

    # Now only two underlying objects
    # The prior instance is the latest on the list
    assert fetch_todos(
        ["uid", "recurrence_id", "due", "summary", "status"]
    ) == snapshot(name="next_instance_deleted")

    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot(
        name="next_instance_deleted_ics"
    )

    # Delete the entire series
    todo_store.delete("mock-uid-1")
    assert not calendar.todos
    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot(
        name="deleted_series_ics"
    )


def test_delete_todo_series(
    calendar: Calendar,
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
) -> None:
    """Test deleting a recurring todo item with edits applied."""
    # Create a recurring to-do item
    todo_store.add(
        Todo(
            summary="Walk dog",
            dtstart="2024-01-09",
            due="2024-01-10",
            status="NEEDS-ACTION",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=10"),
        )
    )
    # Mark instances as completed
    todo_store.edit("mock-uid-1", Todo(status="COMPLETED"), recurrence_id="20240109")
    # Delete all the items
    todo_store.delete("mock-uid-1")
    assert not calendar.todos


def test_delete_instance_in_todo_series(
    calendar: Calendar,
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test deleting a single instance of a recurring todo item."""
    # Create a recurring to-do item
    todo_store.add(
        Todo(
            summary="Walk dog",
            dtstart="2024-01-09",
            due="2024-01-10",
            status="NEEDS-ACTION",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=10"),
        )
    )
    raw_ids = [
        (item.dtstart.isoformat(), item.recurrence_id, item.rrule)
        for item in calendar.todos
        if item.dtstart is not None
    ]
    assert raw_ids == snapshot

    # Mark instances as completed
    todo_store.edit("mock-uid-1", Todo(status="COMPLETED"), recurrence_id="20240109")
    raw_ids = [
        (item.dtstart.isoformat(), item.recurrence_id, item.rrule, item.exdate)
        for item in calendar.todos
        if item.dtstart is not None
    ]
    assert raw_ids == snapshot

    # Delete an instance
    todo_store.delete("mock-uid-1", recurrence_id="20240110")

    raw_ids = [
        (item.dtstart.isoformat(), item.recurrence_id, item.rrule, item.exdate)
        for item in calendar.todos
        if item.dtstart is not None
    ]
    assert raw_ids == snapshot

    # Advance to the next day.
    frozen_time.move_to("2024-01-10T10:00:00")

    # Previous item is still marked completed and new item has not started yet
    assert fetch_todos(["uid", "recurrence_id", "due", "summary", "status"]) == snapshot

    # Advance to the next day and New item appears.
    frozen_time.move_to("2024-01-11T10:00:00")
    assert fetch_todos(["uid", "recurrence_id", "due", "summary", "status"]) == snapshot

    # Advance to the next day and New item appears.
    frozen_time.move_to("2024-01-12T10:00:00")
    assert fetch_todos(["uid", "recurrence_id", "due", "summary", "status"]) == snapshot


def test_modify_todo_rrule_for_this_and_future(
    calendar: Calendar,
    todo_store: TodoStore,
    fetch_todos: Callable[..., list[dict[str, Any]]],
    frozen_time: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test modify an rrule in the middle of the series."""
    # Create a recurring to-do item to wash the card every Saturday
    todo_store.add(
        Todo(
            summary="Wash car (Sa)",
            dtstart="2024-01-06",
            due="2024-01-07",
            status="NEEDS-ACTION",
            rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=SA;COUNT=10"),
        )
    )

    # Move the item to Sunday going forward
    todo_store.edit(
        "mock-uid-1",
        Todo(
            summary="Wash car (Su)",
            dtstart="2024-01-21",
            due="2024-01-22",
            rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=SU;COUNT=10"),
        ),
        recurrence_id="20240120",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot(name="ics")

    for date in ("2024-01-05", "2024-01-12", "2024-01-19", "2024-01-26"):
        frozen_time.move_to(date)
        assert fetch_todos(
            ["uid", "recurrence_id", "due", "summary", "status"]
        ) == snapshot(name=date)


def test_modify_todo_due_without_dtstart(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Validate that a due date modification without updating dtstart will be repaired."""
    # Create a recurring to-do item to wash the card every Saturday
    todo_store.add(
        Todo(
            summary="Wash car",
            dtstart="2024-01-06",
            due="2024-01-07",
        )
    )

    # Move the due date to be before the dtstart and change to a datetime.
    todo_store.edit(
        "mock-uid-1",
        Todo(
            summary="Wash car",
            due="2024-01-01T10:00:00Z",
        ),
    )

    todos = list(todo_store.todo_list())
    assert len(todos) == 1
    todo = todos[0]
    assert todo.due == datetime.datetime(2024, 1, 1, 10, 0, 0, tzinfo=datetime.UTC)
    assert isinstance(todo.dtstart, datetime.datetime)
    assert isinstance(todo.due, datetime.datetime)
    assert todo.dtstart < todo.due


@pytest.mark.parametrize(
    ("due", "expected_tz"),
    [
        (None, TZ),
        (datetime.datetime(2024, 1, 7, 10, tzinfo=datetime.UTC), datetime.UTC),
        (
            datetime.datetime(
                2024, 1, 7, 10, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            zoneinfo.ZoneInfo("America/New_York"),
        ),
    ],
    ids=["store", "utc-due", "zoned-due"],
)
def test_dtstart_timezone(
    todo_store: TodoStore,
    due: datetime.datetime | None,
    expected_tz: datetime.tzinfo,
) -> None:
    """A synthesized start uses the due timezone, defaulting to the store timezone."""
    todo_store.add(Todo(summary="Wash car", due=due))
    (todo,) = todo_store.todo_list()
    assert todo.due == due
    assert isinstance(todo.dtstart, datetime.datetime)
    assert todo.dtstart.tzinfo == expected_tz


def test_todo_start_in_dst_gap(todo_store: TodoStore) -> None:
    """A synthesized start in the spring-forward gap moves to the valid local time."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    due = datetime.datetime(2026, 3, 9, 2, 30, tzinfo=ny)
    todo_store.add(Todo(summary="Wash car", due=due))

    (todo,) = todo_store.todo_list()
    assert todo.dtstart == datetime.datetime(2026, 3, 8, 3, 30, tzinfo=ny)
    assert todo.due == due


def test_todo_list_uses_store_timezone_for_naive_time(
    calendar: Calendar, todo_store: TodoStore
) -> None:
    """At 09:00 in Los Angeles the 15:00 UTC occurrence has already started."""
    start = datetime.datetime(2024, 1, 6, 15, tzinfo=datetime.UTC)
    todo_store.add(
        Todo(
            summary="Wash car",
            dtstart=start,
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
        )
    )
    as_of = datetime.datetime(2024, 1, 7, 9)
    (pacific,) = todo_store.todo_list(as_of)
    (utc,) = TodoStore(calendar, tzinfo=datetime.UTC).todo_list(as_of)

    assert pacific.dtstart == start + datetime.timedelta(days=1)
    assert utc.dtstart == start


@pytest.mark.parametrize(
    ("calendar"),
    [
        IcsCalendarStream.calendar_from_ics(
            pathlib.Path("tests/examples/testdata/store_edit_bugs.ics").read_text(
                encoding="utf-8"
            )
        ),
    ],
)
def test_store_edit_year_overrun_edit_once(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Exercise a bug where the year gets overrun when editing an event.

    The bug was caused by not properly handling the timezone when editing a recurring event.
    """

    assert len(calendar.events) == 1

    viewer_tz = zoneinfo.ZoneInfo("America/New_York")
    calendar_tz = zoneinfo.ZoneInfo("Europe/Amsterdam")

    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    # Pick an arbitrary event in the series
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(
        2024, 10, 12, 11, 0, 0, tzinfo=calendar_tz
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T110000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 11, 0, 0, tzinfo=calendar_tz
    )

    assert isinstance(event2.dtstart, datetime.datetime)
    # Move event2 one hour earlier (9am in calendar tz)
    update_dtstart = event2.dtstart.astimezone(viewer_tz)
    assert update_dtstart == datetime.datetime(2024, 10, 12, 5, 0, 0, tzinfo=viewer_tz)
    update_dtstart -= datetime.timedelta(hours=1)

    store.edit(
        event2.uid,
        Event(
            dtstart=update_dtstart,
            end=update_dtstart + datetime.timedelta(hours=1),
        ),
        recurrence_id=event2.recurrence_id,
        recurrence_range=Range.NONE,
    )

    # The edited event has its own entry in the calendar
    assert len(calendar.events) == 2

    # Verify that event2 was updated to begin 1 hour earlier.
    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(
        2024, 10, 12, 10, 0, 0, tzinfo=calendar_tz
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T110000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 11, 0, 0, tzinfo=calendar_tz
    )
    event4 = next(iter)
    assert event4.recurrence_id == "20241026T110000"
    assert event4.dtstart == datetime.datetime(
        2024, 10, 26, 11, 0, 0, tzinfo=calendar_tz
    )

    # Edit all events after event3
    assert isinstance(event3.dtstart, datetime.datetime)
    update_dtstart = event3.dtstart.astimezone(viewer_tz)
    update_dtstart -= datetime.timedelta(minutes=30)

    store.edit(
        event3.uid,
        Event(
            dtstart=update_dtstart,
            end=update_dtstart + datetime.timedelta(hours=1),
        ),
        recurrence_id=event3.recurrence_id,
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    # The edited event has its own entry in the calendar
    assert len(calendar.events) == 3

    # Verify event3 and beyond are now updated.
    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(
        2024, 10, 12, 10, 0, 0, tzinfo=calendar_tz
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T043000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 10, 30, 0, tzinfo=calendar_tz
    )
    event4 = next(iter)
    assert event4.recurrence_id == "20241026T043000"
    assert event4.dtstart == datetime.datetime(
        2024, 10, 26, 10, 30, 0, tzinfo=calendar_tz
    )


@pytest.mark.parametrize(
    ("calendar"),
    [
        IcsCalendarStream.calendar_from_ics(
            pathlib.Path("tests/examples/testdata/store_edit_bugs.ics").read_text(
                encoding="utf-8"
            )
        ),
    ],
)
def test_store_edit_year_overrun_edit_this_and_future(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Exercise a bug where the year gets overrun when editing an event.

    The bug was caused by not properly handling the timezone when editing a recurring event.
    """

    assert len(calendar.events) == 1

    viewer_tz = zoneinfo.ZoneInfo("America/New_York")
    calendar_tz = zoneinfo.ZoneInfo("Europe/Amsterdam")

    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    # Pick an arbitrary event in the series
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(
        2024, 10, 12, 11, 0, 0, tzinfo=calendar_tz
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T110000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 11, 0, 0, tzinfo=calendar_tz
    )

    assert isinstance(event2.dtstart, datetime.datetime)
    # Move event2 one hour earlier (9am in calendar tz)
    update_dtstart = event2.dtstart.astimezone(viewer_tz)
    assert update_dtstart == datetime.datetime(2024, 10, 12, 5, 0, 0, tzinfo=viewer_tz)
    update_dtstart -= datetime.timedelta(hours=1)

    store.edit(
        event2.uid,
        Event(
            dtstart=update_dtstart,
            end=update_dtstart + datetime.timedelta(hours=1),
        ),
        recurrence_id=event2.recurrence_id,
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    store = EventStore(calendar)
    # The edited event has its own entry in the calendar
    assert len(calendar.events) == 2

    # Verify that event2 was updated to begin 1 hour earlier.
    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T040000"
    assert event2.dtstart == datetime.datetime(
        2024, 10, 12, 10, 0, 0, tzinfo=calendar_tz
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T040000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 10, 0, 0, tzinfo=calendar_tz
    )


@pytest.mark.parametrize(
    ("calendar"),
    [
        IcsCalendarStream.calendar_from_ics(
            pathlib.Path("tests/examples/testdata/store_edit_bugs.ics").read_text(
                encoding="utf-8"
            )
        ),
    ],
)
def test_store_edit_year_override_set_floating_dates(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Exercise a bug where the year gets overrun when editing an event.

    This makes the edits using floating dates.
    """

    assert len(calendar.events) == 1

    viewer_tz = zoneinfo.ZoneInfo("America/New_York")
    calendar_tz = zoneinfo.ZoneInfo("Europe/Amsterdam")

    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    # Pick an arbitrary event in the series
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(
        2024, 10, 12, 11, 0, 0, tzinfo=calendar_tz
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T110000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 11, 0, 0, tzinfo=calendar_tz
    )
    assert isinstance(event2.dtstart, datetime.datetime)

    # Move event2 one hour earlier (9am in calendar tz)
    update_dtstart = event2.dtstart.astimezone(viewer_tz)
    assert update_dtstart == datetime.datetime(
        2024, 10, 12, 11, 0, 0, tzinfo=calendar_tz
    )
    assert update_dtstart == datetime.datetime(2024, 10, 12, 5, 0, 0, tzinfo=viewer_tz)
    update_dtstart -= datetime.timedelta(hours=1)
    update_dtstart = update_dtstart.replace(tzinfo=None)
    assert update_dtstart == datetime.datetime(2024, 10, 12, 4, 0, 0)

    store.edit(
        event2.uid,
        Event(
            dtstart=update_dtstart,
            end=update_dtstart + datetime.timedelta(hours=1),
        ),
        recurrence_id=event2.recurrence_id,
        recurrence_range=Range.NONE,
    )

    # The edited event has its own entry in the calendar
    assert len(calendar.events) == 2

    # Verify that event2 was updated to begin 1 hour earlier.
    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(
        2024,
        10,
        12,
        4,
        0,
        0,
    )
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T110000"
    assert event3.dtstart == datetime.datetime(
        2024, 10, 19, 11, 0, 0, tzinfo=calendar_tz
    )
    event4 = next(iter)
    assert event4.recurrence_id == "20241026T110000"
    assert event4.dtstart == datetime.datetime(
        2024, 10, 26, 11, 0, 0, tzinfo=calendar_tz
    )

    # Edit all events after event3
    assert isinstance(event3.dtstart, datetime.datetime)
    update_dtstart = event3.dtstart.astimezone(viewer_tz)
    update_dtstart -= datetime.timedelta(minutes=30)
    update_dtstart = update_dtstart.replace(tzinfo=None)

    store.edit(
        event3.uid,
        Event(
            dtstart=update_dtstart,
            end=update_dtstart + datetime.timedelta(hours=1),
        ),
        recurrence_id=event3.recurrence_id,
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    # The edited event has its own entry in the calendar
    assert len(calendar.events) == 3

    # Verify event3 and beyond are now updated.
    timeline = calendar.timeline_tz(tzinfo=viewer_tz)
    iter = timeline.active_after(datetime.datetime(2024, 10, 1, tzinfo=viewer_tz))
    event1 = next(iter)
    assert event1.recurrence_id == "20241005T110000"
    assert event1.dtstart == datetime.datetime(
        2024, 10, 5, 11, 0, 0, tzinfo=calendar_tz
    )
    event2 = next(iter)
    assert event2.recurrence_id == "20241012T110000"
    assert event2.dtstart == datetime.datetime(2024, 10, 12, 4, 0, 0)
    event3 = next(iter)
    assert event3.recurrence_id == "20241019T043000"
    assert event3.dtstart == datetime.datetime(2024, 10, 19, 4, 30, 0)
    event4 = next(iter)
    assert event4.recurrence_id == "20241026T043000"
    assert event4.dtstart == datetime.datetime(2024, 10, 26, 4, 30, 0)


def test_control_characters(
    calendar: Calendar,
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding an event to the store and retrieval."""
    event = Event(
        summary="Hello, you are seeing an invalid character \x08 here",
        start="2022-08-29T09:00:00",
        end="2022-08-29T09:30:00",
    )
    store.add(event)
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    new_calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert len(new_calendar.events) == 1
    persisted_event = new_calendar.events[0]
    assert persisted_event.summary == "Hello, you are seeing an invalid character  here"


def test_edit_recurring_event_with_exception_cleanup(
    calendar: Calendar,
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
) -> None:
    """Test that editing/moving a recurring event cleans up invalid EXDATEs."""
    # Add a recurring event starting on 2025-05-23 repeating daily for 10 days
    store.add(
        Event(
            summary="Daily meeting",
            start="2025-05-23T09:00:00",
            end="2025-05-23T09:30:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=10"),
        )
    )

    # Edit a single instance (2025-05-27) to create an exception
    # This automatically adds 2025-05-27 to the exdate of the primary event
    store.edit(
        "mock-uid-1",
        Event(start="2025-05-27T10:00:00", summary="Daily meeting exception"),
        recurrence_id="20250527T090000",
    )

    # Verification: Validate external behavior (the override was created, timeline has it)
    events_external = fetch_events({"uid", "recurrence_id", "dtstart", "summary"})
    assert (
        len(events_external) == 10
    )  # 9 occurrences of primary, plus 1 exception override

    # Under RFC_OVERRIDE_ONLY, single-instance edit does not add EXDATE to master.
    events_internal = list(store._items)
    primary_event = next(e for e in events_internal if not e.recurrence_id)
    assert primary_event.exdate == []

    # Move the primary event series to start on 2025-06-01
    store.edit(
        "mock-uid-1",
        Event(start="2025-06-01T09:00:00", summary="Daily meeting moved"),
    )

    # Verification: Validate external behavior after moving the series
    # The exception on 2025-05-27 should be gone since that date is no longer in the series
    events_external_after = fetch_events({"uid", "recurrence_id", "dtstart", "summary"})
    assert (
        len(events_external_after) == 10
    )  # All 10 occurrences of the moved series are generated

    # Verification: Validate internal bookkeeping details after moving the series
    # The primary event's EXDATE should be completely cleaned up because 2025-05-27 is no longer a valid occurrence
    events_internal_after = list(store._items)
    assert len(events_internal_after) == 1
    assert not events_internal_after[0].recurrence_id
    assert not events_internal_after[0].exdate


def test_edit_recurring_all_day_event_with_exception_cleanup(
    calendar: Calendar,
    store: EventStore,
    fetch_events: Callable[..., list[dict[str, Any]]],
) -> None:
    """Test that editing/moving an all-day recurring event cleans up invalid EXDATEs."""
    # Add an all-day recurring event starting on 2025-05-23 repeating daily for 10 days
    store.add(
        Event(
            summary="Daily event",
            start="2025-05-23",
            end="2025-05-24",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=10"),
        )
    )

    # Edit a single instance (2025-05-27) to create an exception
    # This automatically adds 2025-05-27 to the exdate of the primary event
    store.edit(
        "mock-uid-1",
        Event(start="2025-05-27", summary="Daily event exception"),
        recurrence_id="20250527",
    )

    # Verification: Validate external behavior (the override was created, timeline has it)
    events_external = fetch_events({"uid", "recurrence_id", "dtstart", "summary"})
    assert (
        len(events_external) == 10
    )  # 9 occurrences of primary, plus 1 exception override

    # Under RFC_OVERRIDE_ONLY, single-instance edit does not add EXDATE to master.
    events_internal = list(store._items)
    primary_event = next(e for e in events_internal if not e.recurrence_id)
    assert primary_event.exdate == []

    # Move the primary event series to start on 2025-06-01
    store.edit(
        "mock-uid-1",
        Event(start="2025-06-01", summary="Daily event moved"),
    )

    # Verification: Validate external behavior after moving the series
    # The exception on 2025-05-27 should be gone since that date is no longer in the series
    events_external_after = fetch_events({"uid", "recurrence_id", "dtstart", "summary"})
    assert (
        len(events_external_after) == 10
    )  # All 10 occurrences of the moved series are generated

    # Verification: Validate internal bookkeeping details after moving the series
    # The primary event's EXDATE should be completely cleaned up because 2025-05-27 is no longer a valid occurrence
    events_internal_after = list(store._items)
    assert len(events_internal_after) == 1
    assert not events_internal_after[0].recurrence_id
    assert not events_internal_after[0].exdate


# ---------------------------------------------------------------------------
# Issue #480 — RecurrenceId TZID parameter support
# ---------------------------------------------------------------------------

NY_TZ = zoneinfo.ZoneInfo("America/New_York")


def _make_recurring_tz_event(uid: str, tzinfo: zoneinfo.ZoneInfo) -> Event:
    """Create a simple weekly recurring event anchored in a specific timezone."""
    return Event(
        uid=uid,
        summary="Weekly meeting",
        start=datetime.datetime(2025, 5, 5, 10, 0, 0, tzinfo=tzinfo),
        end=datetime.datetime(2025, 5, 5, 11, 0, 0, tzinfo=tzinfo),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    )


def test_edit_recurring_event_with_tzid_recurrence_id(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Edit a single tz-aware recurring instance using an inline TZID recurrence_id.

    Reproduces the failure from issue #480: `store.edit` raises because
    `RecurrenceId.to_value` could not parse the TZID-prefixed string.
    """
    uid = "tz-meeting-uid"
    store.add(_make_recurring_tz_event(uid, NY_TZ))

    # Pass recurrence_id in the inline "TZID=tz:DATETIME" format from #480
    recurrence_id = "TZID=America/New_York:20250512T100000"
    store.edit(
        uid=uid,
        item=Event(summary="Weekly meeting (rescheduled)"),
        recurrence_id=recurrence_id,
    )

    events = sorted(calendar.timeline, key=lambda e: e.dtstart)
    summaries = [e.summary for e in events]
    assert "Weekly meeting (rescheduled)" in summaries
    assert summaries.count("Weekly meeting") == 4


def test_delete_recurring_event_with_tzid_recurrence_id(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Delete a single tz-aware recurring instance using an inline TZID recurrence_id.

    Reproduces the failure from issue #480 for the delete path.
    """
    uid = "tz-delete-uid"
    store.add(_make_recurring_tz_event(uid, NY_TZ))

    recurrence_id = "TZID=America/New_York:20250519T100000"
    store.delete(uid=uid, recurrence_id=recurrence_id)

    events = sorted(calendar.timeline, key=lambda e: e.dtstart)
    assert len(events) == 4
    starts = [e.dtstart for e in events]
    deleted_dt = datetime.datetime(2025, 5, 19, 10, 0, 0, tzinfo=NY_TZ)
    assert deleted_dt not in starts


def test_edit_recurring_event_with_parsed_tzid_property(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Edit a recurring instance using a RecurrenceId parsed from a ParsedProperty with TZID.

    Verifies the store correctly handles the `RecurrenceId` object enriched
    with `.tzinfo` metadata (the path taken when reading from an .ics file).
    """
    uid = "tz-property-uid"
    store.add(_make_recurring_tz_event(uid, NY_TZ))

    # Simulate a RecurrenceId parsed from an ICS property with a TZID param.
    rid_prop = ParsedProperty(
        name="RECURRENCE-ID",
        value="20250526T100000",
        params=[ParsedPropertyParameter(name="TZID", values=["America/New_York"])],
    )
    rid = RecurrenceId.__parse_property_value__(rid_prop)
    assert rid.tzinfo == NY_TZ

    store.edit(
        uid=uid,
        item=Event(summary="Last instance updated"),
        recurrence_id=rid,
    )

    events = sorted(calendar.timeline, key=lambda e: e.dtstart)
    assert any(e.summary == "Last instance updated" for e in events)


def test_recurrence_id_naive_fallback_still_works(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Verify that a naive recurrence_id string still matches a tz-aware series.

    This is the pre-existing behaviour that must not regress: when the caller
    does NOT supply a TZID, the item's own timezone is used for the comparison.
    """
    uid = "tz-naive-rid-uid"
    store.add(_make_recurring_tz_event(uid, NY_TZ))

    # Plain naive string — should still work via the fallback path
    store.delete(uid=uid, recurrence_id="20250505T100000")

    events = sorted(calendar.timeline, key=lambda e: e.dtstart)
    assert len(events) == 4
    first_dt = datetime.datetime(2025, 5, 5, 10, 0, 0, tzinfo=NY_TZ)
    assert first_dt not in [e.dtstart for e in events]


def test_todo_store_escaping_roundtrip(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Test end-to-end that todo characters requiring escaping survive serialize/reload."""
    original_summary = r"old\new"
    original_description = (
        "Multi-line:\n"
        r"- Path C:\notes\todo.txt" + "\n"
        r"- Escaped delimiters: \; and \," + "\n"
        r"- Literal double backslash: \\" + "\n"
        r"- Semicolon ; and comma ,"
    )

    todo_store.add(
        Todo(
            summary=original_summary,
            description=original_description,
        )
    )

    # Serialize to ICS string
    ics_text = IcsCalendarStream.calendar_to_ics(calendar)

    # Reload into a completely new Calendar and TodoStore
    reloaded_calendar = IcsCalendarStream.calendar_from_ics(ics_text)
    reloaded_store = TodoStore(reloaded_calendar, tzinfo=TZ)

    todos = list(reloaded_store.todo_list())
    assert len(todos) == 1
    assert todos[0].summary == original_summary
    assert todos[0].description == original_description

    # Test editing with escaping characters and roundtripping again
    updated_summary = r"edited\new summary with ; and ,"
    updated_description = r"edited\new description with \;"
    reloaded_store.edit(
        uid=todos[0].uid,
        item=Todo(
            summary=updated_summary,
            description=updated_description,
        ),
    )

    ics_text_2 = IcsCalendarStream.calendar_to_ics(reloaded_calendar)
    reloaded_calendar_2 = IcsCalendarStream.calendar_from_ics(ics_text_2)
    reloaded_store_2 = TodoStore(reloaded_calendar_2, tzinfo=TZ)

    todos_2 = list(reloaded_store_2.todo_list())
    assert len(todos_2) == 1
    assert todos_2[0].summary == updated_summary
    assert todos_2[0].description == updated_description


def test_event_store_escaping_roundtrip(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test end-to-end that event characters requiring escaping survive serialize/reload."""
    original_summary = r"Meeting: Review old\new designs"
    original_description = (
        r"Notes: C:\docs\review.pdf; check items (a, b) and \n literal"
    )
    original_location = r"Room 101\; Building \B"

    store.add(
        Event(
            summary=original_summary,
            description=original_description,
            location=original_location,
            start=datetime.datetime(2025, 5, 5, 10, 0, 0, tzinfo=TZ),
            end=datetime.datetime(2025, 5, 5, 11, 0, 0, tzinfo=TZ),
        )
    )

    ics_text = IcsCalendarStream.calendar_to_ics(calendar)

    reloaded_calendar = IcsCalendarStream.calendar_from_ics(ics_text)
    EventStore(reloaded_calendar)

    events = list(reloaded_calendar.timeline)
    assert len(events) == 1
    assert events[0].summary == original_summary
    assert events[0].description == original_description
    assert events[0].location == original_location


def test_add_event_utc_zero_offset_iana_timezone(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test that adding an event in Europe/London during winter (UTC+0) creates VTIMEZONE and preserves TZID."""
    london_tz = zoneinfo.ZoneInfo("Europe/London")
    store.add(
        Event(
            summary="London Winter Meeting",
            start=datetime.datetime(2025, 1, 15, 10, 0, 0, tzinfo=london_tz),
            end=datetime.datetime(2025, 1, 15, 11, 0, 0, tzinfo=london_tz),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Europe/London"]
    ics_text = IcsCalendarStream.calendar_to_ics(calendar)
    assert "DTSTART;TZID=Europe/London:20250115T100000" in ics_text
    assert "TZID:Europe/London" in ics_text
    reloaded = IcsCalendarStream.calendar_from_ics(ics_text)
    assert len(reloaded.events) == 1
    assert isinstance(reloaded.events[0].dtstart, datetime.datetime)
    assert str(reloaded.events[0].dtstart.tzinfo) == "Europe/London"


def test_edit_parent_and_partial_delete_preserve_children(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test that editing a parent or deleting a single occurrence preserves RelatedTo children."""
    parent = store.add(
        Event(
            uid="parent-uid",
            summary="Parent series",
            start="2025-05-01T09:00:00",
            end="2025-05-01T09:30:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    child = store.add(
        Event(
            uid="child-uid",
            summary="Child event",
            start="2025-05-01T10:00:00",
            end="2025-05-01T10:30:00",
            related_to=[
                RelatedTo(uid=parent.uid, reltype=RelationshipType.PARENT),
            ],
        )
    )
    calendar.events[:] = [child, parent]

    # 1. Editing the parent series should NOT delete the child
    store.edit("parent-uid", Event(summary="Parent series (renamed)"))
    assert any(e.uid == "child-uid" for e in calendar.events)
    assert any(
        e.uid == "parent-uid" and e.summary == "Parent series (renamed)"
        for e in calendar.events
    )

    # 2. Deleting a single occurrence should NOT delete the child
    store.delete("parent-uid", recurrence_id="20250502T090000")
    assert any(e.uid == "child-uid" for e in calendar.events)

    # 3. Deleting the parent series completely deletes the child
    store.delete("parent-uid")
    assert calendar.events == []


def test_edit_single_occurrence_updates_dtstart_dtend_and_clears_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test Range.NONE edit without explicit dtstart/dtend sets instance dates and clears exdate/rdate."""
    store.add(
        Event(
            uid="rec-uid",
            summary="Recurring",
            start="2025-05-01T09:00:00",
            end="2025-05-01T10:00:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
            rdate=[datetime.datetime(2025, 5, 10, 9, 0)],
        )
    )
    store.delete("rec-uid", recurrence_id="20250502T090000")

    store.edit(
        "rec-uid",
        Event(summary="May 3 special"),
        recurrence_id="20250503T090000",
        recurrence_range=Range.NONE,
    )
    override = next(e for e in calendar.events if e.recurrence_id == "20250503T090000")
    assert override.dtstart == datetime.datetime(2025, 5, 3, 9, 0)
    assert override.dtend == datetime.datetime(2025, 5, 3, 10, 0)
    assert override.exdate == []
    assert override.rdate == []


def test_edit_todo_this_and_future_updates_due(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Test Range.THIS_AND_FUTURE edit on a Todo without explicit due updates due properly."""
    todo_store.add(
        Todo(
            uid="todo-rec-uid",
            summary="Daily chore",
            dtstart="2025-05-01",
            due="2025-05-02",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    todo_store.edit(
        "todo-rec-uid",
        Todo(summary="Updated daily chore"),
        recurrence_id="20250503",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    forked = next(t for t in calendar.todos if t.uid != "todo-rec-uid")
    assert forked.recurrence_id is None
    assert forked.dtstart == datetime.date(2025, 5, 3)
    assert forked.due == datetime.date(2025, 5, 4)
    assert forked.rrule is not None
    assert forked.rrule.count == 3


def test_this_and_future_timezone_aware(
    calendar: Calendar,
    store: EventStore,
    todo_store: TodoStore,
) -> None:
    """Test Range.THIS_AND_FUTURE on tz-aware events and TodoStore timezone error."""
    store.add(
        Event(
            uid="tz-count-uid",
            summary="Morning sync",
            start=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            end=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.edit(
        "tz-count-uid",
        Event(
            summary="Later sync",
            start=datetime.datetime(2025, 5, 6, 11, 0, tzinfo=NY_TZ),
        ),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    events = list(calendar.timeline)
    assert [e.dtstart for e in events] == [
        datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
        datetime.datetime(2025, 5, 6, 11, 0, tzinfo=NY_TZ),
        datetime.datetime(2025, 5, 7, 11, 0, tzinfo=NY_TZ),
    ]

    bad_tz = datetime.timezone(datetime.timedelta(hours=3))
    with pytest.raises(TodoStoreError):
        todo_store.add(
            Todo(
                summary="Bad tz todo",
                due=datetime.datetime(2025, 1, 15, 10, 0, tzinfo=bad_tz),
            )
        )


def test_edit_entire_series_after_override_preserves_components(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test that editing a series (recurrence_id=None) after a single-instance override does not lose occurrences."""
    # Case 1: [override, master] order (produced by store.edit(..., Range.NONE))
    store.add(
        Event(
            uid="series-uid-1",
            summary="Daily standup",
            start="2025-05-01T09:00:00",
            end="2025-05-01T09:30:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.edit(
        "series-uid-1",
        Event(
            summary="Rescheduled standup",
            start="2025-05-03T10:00:00",
            end="2025-05-03T10:30:00",
        ),
        recurrence_id="20250503T090000",
        recurrence_range=Range.NONE,
    )
    assert len([e for e in calendar.timeline if e.uid == "series-uid-1"]) == 5

    store.edit("series-uid-1", Event(summary="Renamed standup"))
    assert len([e for e in calendar.timeline if e.uid == "series-uid-1"]) == 5

    # Case 2: [master, override] order (standard order when parsed from an .ics stream)
    master = store.add(
        Event(
            uid="series-uid-2",
            summary="Daily standup",
            start="2025-05-01T09:00:00",
            end="2025-05-01T09:30:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.edit(
        "series-uid-2",
        Event(
            summary="Rescheduled standup",
            start="2025-05-03T10:00:00",
            end="2025-05-03T10:30:00",
        ),
        recurrence_id="20250503T090000",
        recurrence_range=Range.NONE,
    )
    override = next(
        e
        for e in calendar.events
        if e.uid == "series-uid-2" and e.recurrence_id is not None
    )
    # Place master before override for series-uid-2 (as in a parsed .ics file)
    calendar.events[:] = [e for e in calendar.events if e.uid != "series-uid-2"] + [
        master,
        override,
    ]

    store.edit("series-uid-2", Event(summary="Renamed standup"))
    assert len([e for e in calendar.timeline if e.uid == "series-uid-2"]) == 5


def test_edit_single_occurrence_without_rdate_leaks_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test that Range.NONE edit on a series without rdate clears inherited exdate on the override."""
    store.add(
        Event(
            uid="exdate-leak-uid",
            summary="Daily sync",
            start="2025-05-01T09:00:00",
            end="2025-05-01T10:00:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    store.delete("exdate-leak-uid", recurrence_id="20250502T090000")

    store.edit(
        "exdate-leak-uid",
        Event(
            summary="May 3 override",
            start="2025-05-03T09:00:00",
            end="2025-05-03T10:00:00",
        ),
        recurrence_id="20250503T090000",
        recurrence_range=Range.NONE,
    )
    override = next(e for e in calendar.events if e.recurrence_id == "20250503T090000")
    assert override.exdate == []


def test_this_and_future_timezone_aware_without_explicit_start(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test Range.THIS_AND_FUTURE edit on tz-aware events without explicit start in patch."""
    store.add(
        Event(
            uid="tz-no-start-count",
            summary="Morning sync (COUNT)",
            start=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            end=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.edit(
        "tz-no-start-count",
        Event(summary="Renamed sync"),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert [(e.dtstart, e.summary) for e in calendar.timeline] == [
        (datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ), "Morning sync (COUNT)"),
        (datetime.datetime(2025, 5, 6, 9, 0, tzinfo=NY_TZ), "Renamed sync"),
        (datetime.datetime(2025, 5, 7, 9, 0, tzinfo=NY_TZ), "Renamed sync"),
    ]

    cal_until = Calendar()
    store_until = EventStore(cal_until)
    store_until.add(
        Event(
            uid="tz-no-start-until",
            summary="Morning sync (UNTIL)",
            start=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            end=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250507T130000Z"),
        )
    )
    store_until.edit(
        "tz-no-start-until",
        Event(summary="Renamed sync"),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert [(e.dtstart, e.summary) for e in cal_until.timeline] == [
        (datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ), "Morning sync (UNTIL)"),
        (datetime.datetime(2025, 5, 6, 9, 0, tzinfo=NY_TZ), "Renamed sync"),
        (datetime.datetime(2025, 5, 7, 9, 0, tzinfo=NY_TZ), "Renamed sync"),
    ]


def test_this_and_future_first_instance_timezone_aware(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test Range.THIS_AND_FUTURE edit and delete on the first instance of a tz-aware series."""
    store.add(
        Event(
            uid="tz-first-uid",
            summary="Original series",
            start=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            end=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.edit(
        "tz-first-uid",
        Event(
            summary="Edited from first instance",
            start=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
        ),
        recurrence_id="20250505T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert len(calendar.events) == 1
    assert calendar.events[0].recurrence_id is None
    assert calendar.events[0].summary == "Edited from first instance"

    store.add(
        Event(
            uid="tz-first-delete-uid",
            summary="To be deleted from first instance",
            start=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            end=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.delete(
        "tz-first-delete-uid",
        recurrence_id="20250505T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert [e for e in calendar.events if e.uid == "tz-first-delete-uid"] == []


def test_this_and_future_delete_with_single_instance_overrides(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test Range.THIS_AND_FUTURE delete interaction with existing Range.NONE overrides."""
    # Case 1: Deleting THIS_AND_FUTURE targeting an occurrence that was previously overridden
    store.add(
        Event(
            uid="override-target-uid",
            summary="Daily series",
            start="2025-05-01T09:00:00",
            end="2025-05-01T09:30:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.edit(
        "override-target-uid",
        Event(
            summary="May 3 override",
            start="2025-05-03T10:00:00",
            end="2025-05-03T10:30:00",
        ),
        recurrence_id="20250503T090000",
        recurrence_range=Range.NONE,
    )
    # Re-editing the same single instance with Range.NONE must update the existing override
    # in place without matching the master series a second time (which would fork a duplicate).
    store.edit(
        "override-target-uid",
        Event(
            summary="May 3 override (updated)",
            start="2025-05-03T10:30:00",
            end="2025-05-03T11:00:00",
        ),
        recurrence_id="20250503T090000",
        recurrence_range=Range.NONE,
    )
    assert len([e for e in calendar.events if e.uid == "override-target-uid"]) == 2

    store.delete(
        "override-target-uid",
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    remaining_case1 = [
        e.dtstart for e in calendar.timeline if e.uid == "override-target-uid"
    ]
    assert remaining_case1 == [
        datetime.datetime(2025, 5, 1, 9, 0),
        datetime.datetime(2025, 5, 2, 9, 0),
    ]

    # Case 2: Deleting THIS_AND_FUTURE at an earlier date when a future Range.NONE override exists
    store.add(
        Event(
            uid="future-override-uid",
            summary="Daily series",
            start="2025-05-01T09:00:00",
            end="2025-05-01T09:30:00",
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.edit(
        "future-override-uid",
        Event(
            summary="May 4 override",
            start="2025-05-04T11:00:00",
            end="2025-05-04T11:30:00",
        ),
        recurrence_id="20250504T090000",
        recurrence_range=Range.NONE,
    )
    store.delete(
        "future-override-uid",
        recurrence_id="20250502T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    remaining_case2 = [
        e.dtstart for e in calendar.timeline if e.uid == "future-override-uid"
    ]
    assert remaining_case2 == [
        datetime.datetime(2025, 5, 1, 9, 0),
    ]


def test_this_and_future_until_truncation_dst_and_subdaily(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test Range.THIS_AND_FUTURE delete across spring-forward DST and sub-daily rules (#744)."""
    # 1. FREQ=DAILY across spring-forward DST transition (America/New_York on 2025-03-09)
    # Using an explicit TZID in recurrence_id isolates the UNTIL - timedelta(days=1) bug
    # from the naive recurrence_id parsing bug.
    store.add(
        Event(
            uid="dst-daily-uid",
            summary="Morning standup",
            start=datetime.datetime(2025, 3, 8, 9, 0, tzinfo=NY_TZ),
            end=datetime.datetime(2025, 3, 8, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.delete(
        "dst-daily-uid",
        recurrence_id="TZID=America/New_York:20250309T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    remaining_dst = [e.dtstart for e in calendar.timeline if e.uid == "dst-daily-uid"]
    assert remaining_dst == [
        datetime.datetime(2025, 3, 8, 9, 0, tzinfo=NY_TZ),
    ]

    # 2. Sub-daily (FREQ=HOURLY) recurrence on the same day
    store.add(
        Event(
            uid="hourly-uid",
            summary="Hourly check-in",
            start="2025-05-01T09:00:00",
            end="2025-05-01T09:15:00",
            rrule=Recur.from_rrule("FREQ=HOURLY;COUNT=4"),
        )
    )
    store.delete(
        "hourly-uid",
        recurrence_id="20250501T110000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    remaining_hourly = [e.dtstart for e in calendar.timeline if e.uid == "hourly-uid"]
    assert remaining_hourly == [
        datetime.datetime(2025, 5, 1, 9, 0),
        datetime.datetime(2025, 5, 1, 10, 0),
    ]


def test_edit_rdate_only_series_keeps_exdate_of_dtstart(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Test that editing an RDATE only series keeps an EXDATE of its DTSTART.

    DTSTART is an instance of the series, so excluding it stays valid and it
    doesn't come back after the edit.
    """
    store.add(
        Event(
            summary="Series",
            start=datetime.date(2026, 9, 22),
            end=datetime.date(2026, 9, 23),
            rdate=[datetime.date(2026, 9, 24), datetime.date(2026, 9, 26)],
            exdate=[datetime.date(2026, 9, 22)],
        )
    )
    uid = calendar.events[0].uid
    assert uid is not None

    store.edit(uid, Event(summary="Renamed series"))

    assert calendar.events[0].exdate == [datetime.date(2026, 9, 22)]
    assert [(e.summary, e.start) for e in calendar.timeline] == [
        ("Renamed series", datetime.date(2026, 9, 24)),
        ("Renamed series", datetime.date(2026, 9, 26)),
    ]


def test_edit_preserves_created_across_multiple_edits(calendar: Calendar) -> None:
    """Multiple edits increment sequence while preserving original created timestamp."""
    t0 = datetime.datetime(2025, 5, 1, 8, 0, tzinfo=datetime.UTC)
    t1 = datetime.datetime(2025, 5, 2, 8, 0, tzinfo=datetime.UTC)
    t2 = datetime.datetime(2025, 5, 3, 8, 0, tzinfo=datetime.UTC)
    store = EventStore(calendar, dtstamp_fn=lambda: t0)
    added = store.add(
        Event(
            uid="evt-created",
            summary="v0",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 10, 0),
            dtstamp=t0,
        )
    )
    assert added.created == t0
    assert added.sequence == 0

    store.edit("evt-created", Event(summary="v1", dtstamp=t1))
    store.edit("evt-created", Event(summary="v2", dtstamp=t2))

    event = calendar.events[0]
    assert event.created == t0
    assert event.dtstamp == t2
    assert event.last_modified == t2
    assert event.sequence == 2


@pytest.mark.parametrize(
    "recurrence_range",
    [Range.NONE, Range.THIS_AND_FUTURE],
    ids=["single_instance", "this_and_future"],
)
def test_partial_delete_updates_metadata_and_sequence(
    calendar: Calendar,
    recurrence_range: Range,
) -> None:
    """Partial deletes update dtstamp, last_modified, and increment sequence."""
    t0 = datetime.datetime(2025, 5, 1, 8, 0, tzinfo=datetime.UTC)
    t1 = datetime.datetime(2025, 5, 2, 12, 0, tzinfo=datetime.UTC)
    store = EventStore(calendar, dtstamp_fn=lambda: t1)
    store.add(
        Event(
            uid="rec-meta",
            summary="Daily",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 10, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            dtstamp=t0,
        )
    )

    store.delete(
        "rec-meta",
        recurrence_id="20250502T090000",
        recurrence_range=recurrence_range,
    )

    event = calendar.events[0]
    assert event.dtstamp == t1
    assert event.last_modified == t1
    assert event.sequence == 1


def test_single_instance_edit_uses_override_only_and_re_edits_in_place(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Single-instance edit forks an override without adding EXDATE and re-edits in place."""
    store.add(
        Event(
            uid="series-ov",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )

    store.edit(
        "series-ov",
        Event(
            summary="Extended Standup",
            dtstart=datetime.datetime(2025, 5, 2, 10, 0),
            dtend=datetime.datetime(2025, 5, 2, 11, 0),
        ),
        recurrence_id="20250502T090000",
    )

    master = next(e for e in calendar.events if e.recurrence_id is None)
    assert master.exdate == []
    assert len(calendar.events) == 2

    # Re-editing dtstart only updates the override in place and preserves its 1h duration.
    store.edit(
        "series-ov",
        Event(dtstart=datetime.datetime(2025, 5, 2, 14, 0)),
        recurrence_id="20250502T090000",
    )

    assert len(calendar.events) == 2
    override = next(e for e in calendar.events if e.recurrence_id == "20250502T090000")
    assert override.dtstart == datetime.datetime(2025, 5, 2, 14, 0)
    assert override.dtend == datetime.datetime(2025, 5, 2, 15, 0)
    assert override.sequence == 2


def test_single_instance_edits_follow_master_in_edit_order(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Forked overrides follow their master in edit order, ahead of later events."""
    store.add(
        Event(
            uid="series-order",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.add(
        Event(
            uid="other-event",
            summary="Lunch",
            dtstart=datetime.datetime(2025, 5, 1, 12, 0),
            dtend=datetime.datetime(2025, 5, 1, 13, 0),
        )
    )

    store.edit("series-order", Event(summary="Day 2"), recurrence_id="20250502T090000")
    store.edit("series-order", Event(summary="Day 3"), recurrence_id="20250503T090000")

    summaries = [
        line
        for line in IcsCalendarStream.calendar_to_ics(calendar).splitlines()
        if line.startswith("SUMMARY")
    ]
    assert summaries == [
        "SUMMARY:Standup",
        "SUMMARY:Day 2",
        "SUMMARY:Day 3",
        "SUMMARY:Lunch",
    ]


def test_this_and_future_split_inserts_after_original_series(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A THIS_AND_FUTURE split places the new future series after the original UID group."""
    store.add(
        Event(
            uid="series-a",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.add(
        Event(
            uid="other-b",
            summary="Lunch",
            dtstart=datetime.datetime(2025, 5, 1, 12, 0),
            dtend=datetime.datetime(2025, 5, 1, 13, 0),
        )
    )
    store.edit("series-a", Event(summary="Day 2"), recurrence_id="20250502T090000")

    store.edit(
        "series-a",
        Event(summary="New Standup"),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    summaries = [
        line
        for line in IcsCalendarStream.calendar_to_ics(calendar).splitlines()
        if line.startswith("SUMMARY")
    ]
    assert summaries == [
        "SUMMARY:Standup",
        "SUMMARY:Day 2",
        "SUMMARY:New Standup",
        "SUMMARY:Lunch",
    ]


def test_add_override_groups_after_matching_uid(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Adding an override directly groups it after existing items with the same UID."""
    store.add(
        Event(
            uid="series-a",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.add(
        Event(
            uid="other-b",
            summary="Lunch",
            dtstart=datetime.datetime(2025, 5, 1, 12, 0),
            dtend=datetime.datetime(2025, 5, 1, 13, 0),
        )
    )

    store.add(
        Event(
            uid="series-a",
            recurrence_id="20250502T090000",
            summary="Day 2",
            dtstart=datetime.datetime(2025, 5, 2, 10, 0),
            dtend=datetime.datetime(2025, 5, 2, 10, 30),
        )
    )

    summaries = [
        line
        for line in IcsCalendarStream.calendar_to_ics(calendar).splitlines()
        if line.startswith("SUMMARY")
    ]
    assert summaries == ["SUMMARY:Standup", "SUMMARY:Day 2", "SUMMARY:Lunch"]


def test_delete_single_instance_on_rdate_only_event(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Deleting one occurrence of an RDATE-only event adds EXDATE instead of deleting all."""
    store.add(
        Event(
            uid="rdate-only",
            summary="Ad-hoc",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 10, 0),
            rdate=[
                datetime.datetime(2025, 5, 1, 9, 0),
                datetime.datetime(2025, 5, 3, 9, 0),
            ],
        )
    )

    store.delete("rdate-only", recurrence_id="20250503T090000")

    assert len(calendar.events) == 1
    assert calendar.events[0].exdate == [datetime.datetime(2025, 5, 3, 9, 0)]
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 1, 9, 0)
    ]


@pytest.mark.parametrize(
    ("dtstart", "dtend", "override_rid", "query_rid"),
    [
        (
            datetime.date(2025, 5, 1),
            datetime.date(2025, 5, 2),
            "20250502",
            "20250502T090000",
        ),
        (
            datetime.datetime(2025, 5, 1, 9, 0),
            datetime.datetime(2025, 5, 1, 10, 0),
            "20250502T090000",
            "20250502T090000Z",
        ),
    ],
    ids=["date_vs_datetime", "floating_vs_utc"],
)
def test_mismatched_recurrence_id_does_not_match_override(
    store: EventStore,
    dtstart: datetime.date | datetime.datetime,
    dtend: datetime.date | datetime.datetime,
    override_rid: str,
    query_rid: str,
) -> None:
    """Mismatched value type or awareness must not match an existing override."""
    store.add(
        Event(
            uid="mismatch-rid",
            summary="Series",
            dtstart=dtstart,
            dtend=dtend,
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.edit(
        "mismatch-rid",
        Event(summary="Edited"),
        recurrence_id=override_rid,
    )
    with pytest.raises(StoreError):
        store.edit(
            "mismatch-rid",
            Event(summary="Should fail"),
            recurrence_id=query_rid,
        )


def test_re_edit_todo_override_dtstart_preserves_due_duration(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Re-editing a Todo override's dtstart shifts due by the override's duration."""
    todo_store.add(
        Todo(
            uid="todo-ov",
            summary="Chore",
            dtstart=datetime.date(2025, 5, 1),
            due=datetime.date(2025, 5, 2),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    todo_store.edit(
        "todo-ov",
        Todo(
            dtstart=datetime.date(2025, 5, 2),
            due=datetime.date(2025, 5, 5),
        ),
        recurrence_id="20250502",
    )
    todo_store.edit(
        "todo-ov",
        Todo(dtstart=datetime.date(2025, 5, 10)),
        recurrence_id="20250502",
    )
    override = next(t for t in calendar.todos if t.recurrence_id == "20250502")
    assert override.dtstart == datetime.date(2025, 5, 10)
    assert override.due == datetime.date(2025, 5, 13)


@pytest.mark.parametrize(
    ("init_start", "init_end", "init_rrule", "new_start", "new_end", "expected_until"),
    [
        (
            datetime.datetime(2025, 5, 1, 9, 0),
            datetime.datetime(2025, 5, 1, 10, 0),
            "FREQ=DAILY;UNTIL=20250505T090000",
            datetime.date(2025, 5, 1),
            datetime.date(2025, 5, 2),
            datetime.date(2025, 5, 5),
        ),
        (
            datetime.date(2025, 5, 1),
            datetime.date(2025, 5, 2),
            "FREQ=DAILY;UNTIL=20250505",
            datetime.datetime(2025, 5, 1, 9, 0),
            datetime.datetime(2025, 5, 1, 10, 0),
            datetime.datetime(2025, 5, 5, 23, 59, 59),
        ),
        (
            datetime.date(2025, 5, 1),
            datetime.date(2025, 5, 2),
            "FREQ=DAILY;UNTIL=20250505",
            datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            datetime.datetime(2025, 5, 5, 23, 59, 59, tzinfo=datetime.UTC),
        ),
        (
            datetime.date(2025, 5, 1),
            datetime.date(2025, 5, 2),
            "FREQ=DAILY;UNTIL=20250505",
            datetime.datetime(
                2025, 5, 1, 18, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            datetime.datetime(
                2025, 5, 1, 19, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            datetime.datetime(2025, 5, 6, 6, 59, 59, tzinfo=datetime.UTC),
        ),
    ],
    ids=["datetime_to_date", "date_to_floating", "date_to_utc", "date_to_zoned"],
)
def test_whole_series_dtstart_type_transition_realigns_until(
    calendar: Calendar,
    store: EventStore,
    init_start: datetime.date | datetime.datetime,
    init_end: datetime.date | datetime.datetime,
    init_rrule: str,
    new_start: datetime.date | datetime.datetime,
    new_end: datetime.date | datetime.datetime,
    expected_until: datetime.date | datetime.datetime,
) -> None:
    """Changing DTSTART value/timezone class realigns RRULE UNTIL accordingly."""
    store.add(
        Event(
            uid="until-align",
            summary="Series",
            dtstart=init_start,
            dtend=init_end,
            rrule=Recur.from_rrule(init_rrule),
        )
    )
    store.edit("until-align", Event(dtstart=new_start, dtend=new_end))
    assert calendar.events[0].rrule is not None
    assert calendar.events[0].rrule.until == expected_until


def test_store_match_subdaily_uses_seekable_lookup(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Looking up a non-matching recurrence_id on a long minutely series stays fast."""
    store.add(
        Event(
            uid="minutely-1",
            summary="Tick",
            dtstart=datetime.datetime(2020, 1, 1, 0, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2020, 1, 1, 0, 1, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=MINUTELY"),
        )
    )
    with pytest.raises(EventStoreError):
        store.delete("minutely-1", recurrence_id="20250601T000030Z")


def test_edit_this_and_future_is_atomic_on_error(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A failed THIS_AND_FUTURE edit leaves the original series untouched."""
    store.add(
        Event(
            uid="atomic-split",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 9, 30, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    before_events = list(calendar.events)
    bad_tz = datetime.timezone(datetime.timedelta(hours=5, minutes=45), name="Not/ATz")
    with pytest.raises(EventStoreError):
        store.edit(
            "atomic-split",
            Event(
                dtstart=datetime.datetime(2025, 5, 3, 10, 0, tzinfo=bad_tz),
                dtend=datetime.datetime(2025, 5, 3, 10, 30, tzinfo=bad_tz),
            ),
            recurrence_id="20250503T090000Z",
            recurrence_range=Range.THIS_AND_FUTURE,
        )
    assert calendar.events == before_events


def test_edit_this_and_future_does_not_duplicate_missing_vtimezone(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Splitting a zoned series with no existing VTIMEZONE adds only one VTIMEZONE."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    calendar.events.append(
        Event(
            uid="no-vtz-split",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=ny),
            dtend=datetime.datetime(2025, 5, 1, 9, 30, tzinfo=ny),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    assert calendar.timezones == []

    store.edit(
        "no-vtz-split",
        Event(summary="Updated"),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]


def test_whole_series_edit_master_only_leaves_valid_override_untouched(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Whole-series metadata edit updates master only and leaves valid overrides intact."""
    store.add(
        Event(
            uid="master-only",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.edit(
        "master-only",
        Event(summary="Custom Day 2"),
        recurrence_id="20250502T090000",
    )

    store.edit("master-only", Event(summary="Renamed Standup"))

    master = next(e for e in calendar.events if e.recurrence_id is None)
    override = next(e for e in calendar.events if e.recurrence_id == "20250502T090000")
    assert master.summary == "Renamed Standup"
    assert override.summary == "Custom Day 2"
    assert override.sequence == 1


@pytest.fixture(name="off_schedule_series")
def fixture_off_schedule_series(calendar: Calendar) -> Event:
    """Add an all-day series whose override has a DATE-TIME RECURRENCE-ID, and return its master."""
    master = Event(
        uid="off-schedule",
        summary="Cleaning",
        dtstart=datetime.date(2025, 5, 1),
        dtend=datetime.date(2025, 5, 2),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
    )
    override = Event(
        uid="off-schedule",
        summary="Cleaning with Bob",
        recurrence_id="20250502T000000Z",
        dtstart=datetime.date(2025, 5, 2),
        dtend=datetime.date(2025, 5, 3),
    )
    calendar.events.extend([master, override])
    return master


@pytest.mark.parametrize(
    "include_fields",
    [
        pytest.param(set(), id="metadata-only"),
        pytest.param({"dtstart", "dtend", "rrule"}, id="resend-schedule"),
    ],
)
def test_whole_series_edit_keeps_off_schedule_override(
    calendar: Calendar,
    store: EventStore,
    off_schedule_series: Event,
    include_fields: set[str],
) -> None:
    """An edit that leaves the schedule alone keeps an override that matches no occurrence."""
    update = off_schedule_series.model_dump(include=include_fields)

    store.edit("off-schedule", Event(**update, summary="Renamed"))

    assert [e.summary for e in calendar.events] == ["Renamed", "Cleaning with Bob"]


def _repeated_hour_in_custom_timezone() -> datetime.datetime:
    """Return 01:30 on a day when a custom time zone repeats it, with a new tzinfo object."""
    standard = UtcOffset(offset=datetime.timedelta(hours=-5))
    daylight = UtcOffset(offset=datetime.timedelta(hours=-4))
    timezone = Timezone(
        tzid="Custom",
        daylight=[
            Observance(
                dtstart=datetime.datetime(2025, 3, 9, 2, 0),
                tzoffsetfrom=standard,
                tzoffsetto=daylight,
            )
        ],
        standard=[
            Observance(
                dtstart=datetime.datetime(2025, 11, 2, 2, 0),
                tzoffsetfrom=daylight,
                tzoffsetto=standard,
            )
        ],
    )
    tzinfo = IcsTimezoneInfo.from_timezone(timezone)
    return datetime.datetime(2025, 11, 2, 1, 30, tzinfo=tzinfo)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            {"dtstart": datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)},
            {
                "dtstart": datetime.datetime(
                    2025, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("UTC")
                )
            },
            id="other-utc-object",
        ),
        pytest.param(
            {"dtstart": _repeated_hour_in_custom_timezone()},
            {"dtstart": _repeated_hour_in_custom_timezone()},
            id="custom-timezone-parsed-again",
        ),
        pytest.param(
            {
                "dtstart": datetime.datetime(2025, 5, 1, 9, 0),
                "rdate": [
                    Period(
                        start=datetime.datetime(2025, 5, 10, 9, 0),
                        duration=datetime.timedelta(hours=1),
                    )
                ],
            },
            {
                "rdate": [
                    Period(
                        start=datetime.datetime(2025, 5, 10, 9, 0),
                        duration=datetime.timedelta(hours=2),
                    )
                ]
            },
            id="rdate-period-length",
        ),
    ],
)
def test_whole_series_edit_ignores_equal_schedule(
    calendar: Calendar,
    store: EventStore,
    old: dict[str, Any],
    new: dict[str, Any],
) -> None:
    """A schedule that is written differently but has the same times isn't a reschedule."""
    rrule = Recur.from_rrule("FREQ=DAILY;COUNT=20")
    calendar.events.append(Event(uid="equal", summary="Standup", rrule=rrule, **old))
    calendar.events.append(
        Event(
            uid="equal",
            summary="Standup with Bob",
            recurrence_id="20260101T090000",
            dtstart=old["dtstart"].replace(year=2026, month=1),
        )
    )

    store.edit("equal", Event(**new))

    assert [e.summary for e in calendar.events] == ["Standup", "Standup with Bob"]


def test_edit_event_at_end_of_datetime_range(
    calendar: Calendar, store: EventStore
) -> None:
    """A start that is out of range in UTC, such as a placeholder date, can be edited."""
    start = datetime.datetime(9999, 12, 31, 23, 0, tzinfo=NY_TZ)
    calendar.events.append(Event(uid="far", summary="Someday", dtstart=start))

    store.edit("far", Event(summary="Renamed"))

    assert [e.summary for e in calendar.events] == ["Renamed"]


@pytest.mark.parametrize(
    "update",
    [
        pytest.param({"dtstart": datetime.date(2025, 5, 8)}, id="dtstart"),
        pytest.param({"rrule": Recur.from_rrule("FREQ=DAILY;COUNT=5")}, id="rrule"),
        pytest.param({"rdate": [datetime.date(2025, 5, 9)]}, id="rdate"),
    ],
)
@pytest.mark.usefixtures("off_schedule_series")
def test_whole_series_reschedule_prunes_off_schedule_override(
    calendar: Calendar,
    store: EventStore,
    update: dict[str, Any],
) -> None:
    """A reschedule still prunes an override that matches no occurrence."""
    store.edit("off-schedule", Event(**update))

    assert [e.summary for e in calendar.events] == ["Cleaning"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            {
                "dtstart": datetime.datetime(
                    2025, 3, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("Europe/London")
                )
            },
            {"dtstart": datetime.datetime(2025, 3, 1, 9, 0, tzinfo=datetime.UTC)},
            id="same-wall-clock-time-in-other-time-zone",
        ),
        pytest.param(
            {"dtstart": datetime.datetime(2025, 3, 9, 2, 30, tzinfo=NY_TZ)},
            {"dtstart": datetime.datetime(2025, 3, 9, 3, 30, tzinfo=NY_TZ)},
            id="out-of-dst-gap",
        ),
        pytest.param(
            {
                "dtstart": datetime.datetime(2025, 11, 1, 9, 0, tzinfo=NY_TZ),
                "rdate": [datetime.datetime(2025, 11, 2, 1, 30, tzinfo=NY_TZ)],
            },
            {"rdate": [datetime.datetime(2025, 11, 2, 1, 30, tzinfo=NY_TZ, fold=1)]},
            id="rdate-fold",
        ),
    ],
)
def test_whole_series_edit_detects_subtle_reschedule(
    calendar: Calendar,
    store: EventStore,
    old: dict[str, Any],
    new: dict[str, Any],
) -> None:
    """A schedule change that keeps the same instant or wall-clock time counts as a reschedule."""
    rrule = Recur.from_rrule("FREQ=DAILY;COUNT=20")
    calendar.events.append(Event(uid="subtle", summary="Standup", rrule=rrule, **old))
    calendar.events.append(
        Event(
            uid="subtle",
            summary="Stale",
            recurrence_id="20250601T090000",
            dtstart=datetime.datetime(2025, 6, 1, 11, 0, tzinfo=NY_TZ),
        )
    )

    store.edit("subtle", Event(**new))

    assert [e.summary for e in calendar.events] == ["Standup"]


def test_whole_series_edit_preserves_legacy_dual_exdate_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A reschedule preserves a still valid override with legacy master EXDATE."""
    calendar.events.append(
        Event(
            uid="legacy-dual",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            exdate=[datetime.datetime(2025, 5, 2, 9, 0)],
        )
    )
    calendar.events.append(
        Event(
            uid="legacy-dual",
            recurrence_id="20250502T090000",
            summary="Legacy Override",
            dtstart=datetime.datetime(2025, 5, 2, 10, 0),
            dtend=datetime.datetime(2025, 5, 2, 10, 30),
        )
    )

    store.edit("legacy-dual", Event(rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5")))

    assert len(calendar.events) == 2
    override = next(e for e in calendar.events if e.recurrence_id == "20250502T090000")
    assert override.summary == "Legacy Override"


def test_this_and_future_delete_clears_rrule_when_only_earlier_rdate_survives(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE delete at DTSTART promotes surviving earlier RDATE."""
    store.add(
        Event(
            uid="early-rdate",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 3, 9, 0),
            dtend=datetime.datetime(2025, 5, 3, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[
                datetime.datetime(2025, 5, 1, 9, 0),
                datetime.datetime(2025, 5, 6, 9, 0),
            ],
        )
    )

    store.delete(
        "early-rdate",
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert calendar.events[0].dtstart == datetime.datetime(2025, 5, 1, 9, 0)
    assert calendar.events[0].dtend == datetime.datetime(2025, 5, 1, 9, 30)
    assert calendar.events[0].rrule is None
    assert calendar.events[0].rdate == []
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 1, 9, 0),
    ]


def test_this_and_future_delete_todo_promotes_earlier_rdate(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """THIS_AND_FUTURE delete on a Todo promotes surviving earlier RDATE and due."""
    todo_store.add(
        Todo(
            uid="todo-early-rdate",
            summary="Chores",
            dtstart=datetime.datetime(2025, 5, 3, 9, 0),
            due=datetime.datetime(2025, 5, 3, 10, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[datetime.datetime(2025, 5, 1, 9, 0)],
        )
    )

    todo_store.delete(
        "todo-early-rdate",
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.todos) == 1
    assert calendar.todos[0].dtstart == datetime.datetime(2025, 5, 1, 9, 0)
    assert calendar.todos[0].due == datetime.datetime(2025, 5, 1, 10, 0)
    assert calendar.todos[0].rrule is None
    assert calendar.todos[0].rdate == []


def test_this_and_future_delete_at_rdate_preserves_earlier_rrule(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE delete at a later RDATE leaves earlier RRULE intact."""
    store.add(
        Event(
            uid="late-rdate",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[
                datetime.datetime(2025, 5, 5, 9, 0),
                datetime.datetime(2025, 5, 6, 9, 0),
            ],
        )
    )

    store.delete(
        "late-rdate",
        recurrence_id="20250505T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert calendar.events[0].rrule == Recur.from_rrule("FREQ=DAILY;COUNT=2")
    assert calendar.events[0].rdate == []
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 1, 9, 0),
        datetime.datetime(2025, 5, 2, 9, 0),
    ]


def test_this_and_future_delete_clears_exdate_when_no_longer_recurring(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE delete on RDATE-only series clears EXDATE if non-recurring."""
    store.add(
        Event(
            uid="rdate-only-exdate",
            summary="Ad-hoc",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rdate=[
                datetime.datetime(2025, 5, 2, 9, 0),
                datetime.datetime(2025, 5, 3, 9, 0),
            ],
            exdate=[datetime.datetime(2025, 5, 3, 9, 0)],
        )
    )

    store.delete(
        "rdate-only-exdate",
        recurrence_id="20250502T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert calendar.events[0].rdate == []
    assert calendar.events[0].exdate == []
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 1, 9, 0),
    ]


def test_this_and_future_delete_at_legacy_dual_exdate_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE delete at legacy dual-EXDATE override truncates master."""
    calendar.events.append(
        Event(
            uid="legacy-taf",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
            exdate=[datetime.datetime(2025, 5, 3, 9, 0)],
        )
    )
    calendar.events.append(
        Event(
            uid="legacy-taf",
            recurrence_id="20250503T090000",
            summary="Moved Day 3",
            dtstart=datetime.datetime(2025, 5, 3, 11, 0),
            dtend=datetime.datetime(2025, 5, 3, 11, 30),
        )
    )

    store.delete(
        "legacy-taf",
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert calendar.events[0].exdate == []
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 1, 9, 0),
        datetime.datetime(2025, 5, 2, 9, 0),
    ]


def test_this_and_future_delete_preserves_prior_override_and_purges_future(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE delete keeps overrides before split and purges at/after."""
    store.add(
        Event(
            uid="mixed-overrides",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.edit(
        "mixed-overrides",
        Event(summary="Early Override", dtstart=datetime.datetime(2025, 5, 2, 10, 0)),
        recurrence_id="20250502T090000",
        recurrence_range=Range.NONE,
    )
    store.edit(
        "mixed-overrides",
        Event(summary="Late Override", dtstart=datetime.datetime(2025, 5, 1, 8, 0)),
        recurrence_id="20250504T090000",
        recurrence_range=Range.NONE,
    )

    store.delete(
        "mixed-overrides",
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 2
    assert {e.recurrence_id for e in calendar.events} == {None, "20250502T090000"}
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Standup", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Early Override", datetime.datetime(2025, 5, 2, 10, 0)),
    ]


def test_this_and_future_delete_first_instance_of_non_master_segment(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE delete at first instance of a legacy split segment removes it."""
    calendar.events.append(
        Event(
            uid="split-seg",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250503T085959"),
        )
    )
    calendar.events.append(
        Event(
            uid="split-seg",
            recurrence_id="20250503T090000",
            summary="New Standup",
            dtstart=datetime.datetime(2025, 5, 3, 9, 0),
            dtend=datetime.datetime(2025, 5, 3, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )

    store.delete(
        "split-seg",
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Standup", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Standup", datetime.datetime(2025, 5, 2, 9, 0)),
    ]


def test_this_and_future_delete_rdate_only_with_prior_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Truncating RDATE-only master keeps it recurring while a prior override exists."""
    store.add(
        Event(
            uid="rdate-ov",
            summary="Ad-hoc",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rdate=[
                datetime.datetime(2025, 5, 2, 9, 0),
                datetime.datetime(2025, 5, 3, 9, 0),
            ],
        )
    )
    store.edit(
        "rdate-ov",
        Event(summary="Override Day 1", dtstart=datetime.datetime(2025, 5, 1, 11, 0)),
        recurrence_id="20250501T090000",
        recurrence_range=Range.NONE,
    )

    store.delete(
        "rdate-ov",
        recurrence_id="20250502T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Override Day 1", datetime.datetime(2025, 5, 1, 11, 0)),
    ]


def test_this_and_future_delete_is_atomic_on_validation_error(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Failed master validation during THIS_AND_FUTURE delete leaves overrides intact."""
    store.add(
        Event(
            uid="atomic-del",
            summary="Ad-hoc",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rdate=[
                datetime.datetime(2025, 5, 2, 9, 0),
                datetime.datetime(2025, 5, 3, 9, 0),
            ],
        )
    )
    store.edit(
        "atomic-del",
        Event(summary="Override Day 1", dtstart=datetime.datetime(2025, 5, 1, 11, 0)),
        recurrence_id="20250501T090000",
        recurrence_range=Range.NONE,
    )
    store.edit(
        "atomic-del",
        Event(summary="Override Day 2", dtstart=datetime.datetime(2025, 5, 2, 11, 0)),
        recurrence_id="20250502T090000",
        recurrence_range=Range.NONE,
    )
    # Overrides first so a non-atomic delete removes one before the master fails.
    calendar.events.reverse()
    master_idx = next(
        idx for idx, ev in enumerate(calendar.events) if ev.recurrence_id is None
    )
    master = calendar.events[master_idx]
    calendar.events[master_idx] = master.model_copy(
        update={"dtend": datetime.datetime(2025, 5, 1, 8, 0)}
    )
    before_events = list(calendar.events)
    before_timezones = list(calendar.timezones)
    before_timeline = [(e.summary, e.dtstart) for e in calendar.timeline]

    with pytest.raises(CalendarParseError, match="must not be earlier than start time"):
        store.delete(
            "atomic-del",
            recurrence_id="20250502T090000",
            recurrence_range=Range.THIS_AND_FUTURE,
        )

    assert calendar.events == before_events
    assert calendar.timezones == before_timezones
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == before_timeline


def test_this_and_future_delete_aborts_after_prior_item_validates(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A later validation failure aborts delete without committing earlier valid updates."""
    valid_seg = Event(
        uid="atomic-del-multi",
        summary="Segment",
        recurrence_id="20250501T090000",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0),
        dtend=datetime.datetime(2025, 5, 1, 9, 30),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
    )
    bad_master = Event(
        uid="atomic-del-multi",
        summary="Master",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0),
        dtend=datetime.datetime(2025, 5, 1, 9, 30),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
    ).model_copy(update={"dtend": datetime.datetime(2025, 5, 1, 8, 0)})
    day3_override = Event(
        uid="atomic-del-multi",
        summary="Override Day 3",
        recurrence_id="20250503T090000",
        dtstart=datetime.datetime(2025, 5, 3, 11, 0),
        dtend=datetime.datetime(2025, 5, 3, 11, 30),
    )
    calendar.events.extend([day3_override, valid_seg, bad_master])
    before_events = list(calendar.events)
    before_timezones = list(calendar.timezones)
    before_timeline = [(e.summary, e.dtstart) for e in calendar.timeline]

    with pytest.raises(CalendarParseError, match="must not be earlier than start time"):
        store.delete(
            "atomic-del-multi",
            recurrence_id="20250503T090000",
            recurrence_range=Range.THIS_AND_FUTURE,
        )

    assert calendar.events == before_events
    assert calendar.timezones == before_timezones
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == before_timeline


def test_this_and_future_delete_fallback_dst_distinguishes_fold(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Fall-back DST fold=0 and fold=1 instants are distinguished on delete."""
    fold0 = datetime.datetime(2025, 11, 2, 1, 30, tzinfo=NY_TZ, fold=0)
    fold1 = datetime.datetime(2025, 11, 2, 1, 30, tzinfo=NY_TZ, fold=1)
    store.add(
        Event(
            uid="fallback-rdate",
            summary="Fall-back",
            dtstart=fold0,
            dtend=fold0 + datetime.timedelta(minutes=30),
            rdate=[fold1],
        )
    )

    store.delete(
        "fallback-rdate",
        recurrence_id="20251102T063000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert calendar.events[0].rdate == []
    timeline = list(calendar.timeline)
    assert len(timeline) == 1
    assert isinstance(timeline[0].dtstart, datetime.datetime)
    assert timeline[0].dtstart.astimezone(datetime.UTC) == datetime.datetime(
        2025, 11, 2, 5, 30, tzinfo=datetime.UTC
    )


def test_this_and_future_split_chain_and_resplit_middle(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE splits build and insert into a NEXT/FIRST UID chain."""
    store.add(
        Event(
            uid="seg-1",
            summary="Phase 1",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=6"),
        )
    )
    store.edit(
        "seg-1",
        Event(uid="seg-2", summary="Phase 2"),
        recurrence_id="20250504T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    store.edit(
        "seg-2",
        Event(uid="seg-3", summary="Phase 3"),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    # Re-split seg-1 at Day 2: inserts seg-mid between seg-1 and seg-2.
    store.edit(
        "seg-1",
        Event(uid="seg-mid", summary="Phase Mid"),
        recurrence_id="20250502T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    by_uid = {e.uid: e for e in calendar.events}
    assert set(by_uid) == {"seg-1", "seg-mid", "seg-2", "seg-3"}
    assert all(e.recurrence_id is None for e in calendar.events)
    assert by_uid["seg-1"].related_to == [
        RelatedTo(uid="seg-mid", reltype=RelationshipType.NEXT)
    ]
    assert by_uid["seg-mid"].related_to == [
        RelatedTo(uid="seg-2", reltype=RelationshipType.NEXT),
        RelatedTo(uid="seg-1", reltype=RelationshipType.FIRST),
    ]
    assert by_uid["seg-2"].related_to == [
        RelatedTo(uid="seg-1", reltype=RelationshipType.FIRST),
        RelatedTo(uid="seg-3", reltype=RelationshipType.NEXT),
    ]
    assert by_uid["seg-3"].related_to == [
        RelatedTo(uid="seg-1", reltype=RelationshipType.FIRST)
    ]
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Phase 1", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Phase Mid", datetime.datetime(2025, 5, 2, 9, 0)),
        ("Phase Mid", datetime.datetime(2025, 5, 3, 9, 0)),
        ("Phase 2", datetime.datetime(2025, 5, 4, 9, 0)),
        ("Phase 2", datetime.datetime(2025, 5, 5, 9, 0)),
        ("Phase 3", datetime.datetime(2025, 5, 6, 9, 0)),
    ]


def test_this_and_future_split_rejects_colliding_uid(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Split rejects a patch UID that already exists on the calendar."""
    store.add(
        Event(
            uid="orig-uid",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    with pytest.raises(StoreError, match="already exists"):
        store.edit(
            "orig-uid",
            Event(uid="orig-uid", summary="Renamed"),
            recurrence_id="20250502T090000",
            recurrence_range=Range.THIS_AND_FUTURE,
        )


def test_this_and_future_split_partitions_rdate_and_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE split keeps past RDATE/EXDATE on original and future on new."""
    store.add(
        Event(
            uid="part-uid",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
            rdate=[
                datetime.datetime(2025, 5, 1, 15, 0),
                datetime.datetime(2025, 5, 4, 15, 0),
            ],
            exdate=[
                datetime.datetime(2025, 5, 2, 9, 0),
                datetime.datetime(2025, 5, 4, 9, 0),
            ],
        )
    )

    store.edit(
        "part-uid",
        Event(summary="Updated"),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    orig = next(e for e in calendar.events if e.uid == "part-uid")
    forked = next(e for e in calendar.events if e.uid != "part-uid")
    assert orig.rdate == [datetime.datetime(2025, 5, 1, 15, 0)]
    assert orig.exdate == [datetime.datetime(2025, 5, 2, 9, 0)]
    assert forked.rdate == [datetime.datetime(2025, 5, 4, 15, 0)]
    assert forked.exdate == [datetime.datetime(2025, 5, 4, 9, 0)]
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Standup", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Standup", datetime.datetime(2025, 5, 1, 15, 0)),
        ("Updated", datetime.datetime(2025, 5, 3, 9, 0)),
        ("Updated", datetime.datetime(2025, 5, 4, 15, 0)),
        ("Updated", datetime.datetime(2025, 5, 5, 9, 0)),
    ]


def test_this_and_future_split_discards_future_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE split keeps prior overrides and discards overrides at/after."""
    store.add(
        Event(
            uid="disc-uid",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    store.edit(
        "disc-uid",
        Event(summary="Day 2 Custom"),
        recurrence_id="20250502T090000",
        recurrence_range=Range.NONE,
    )
    store.edit(
        "disc-uid",
        Event(summary="Day 4 Custom"),
        recurrence_id="20250504T090000",
        recurrence_range=Range.NONE,
    )

    store.edit(
        "disc-uid",
        Event(summary="New Phase"),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Standup", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Day 2 Custom", datetime.datetime(2025, 5, 2, 9, 0)),
        ("New Phase", datetime.datetime(2025, 5, 3, 9, 0)),
        ("New Phase", datetime.datetime(2025, 5, 4, 9, 0)),
        ("New Phase", datetime.datetime(2025, 5, 5, 9, 0)),
    ]


def test_this_and_future_split_strips_legacy_dual_exdate_for_discarded_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Splitting strips legacy EXDATE for discarded overrides so dates aren't lost."""
    calendar.events.append(
        Event(
            uid="legacy-split",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
            exdate=[datetime.datetime(2025, 5, 3, 9, 0)],
        )
    )
    calendar.events.append(
        Event(
            uid="legacy-split",
            recurrence_id="20250503T090000",
            summary="Legacy Day 3",
            dtstart=datetime.datetime(2025, 5, 3, 10, 0),
            dtend=datetime.datetime(2025, 5, 3, 10, 30),
        )
    )

    store.edit(
        "legacy-split",
        Event(summary="New Phase"),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Standup", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Standup", datetime.datetime(2025, 5, 2, 9, 0)),
        ("New Phase", datetime.datetime(2025, 5, 3, 9, 0)),
        ("New Phase", datetime.datetime(2025, 5, 4, 9, 0)),
    ]


def test_this_and_future_split_at_post_rrule_rdate_clears_dead_rrule(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Splitting at an RDATE after RRULE ended clears the dead RRULE on new segment."""
    store.add(
        Event(
            uid="post-rrule-rdate",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[
                datetime.datetime(2025, 5, 5, 9, 0),
                datetime.datetime(2025, 5, 6, 9, 0),
            ],
        )
    )

    store.edit(
        "post-rrule-rdate",
        Event(summary="Follow-up"),
        recurrence_id="20250505T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "post-rrule-rdate")
    assert forked.rrule is None
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Standup", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Standup", datetime.datetime(2025, 5, 2, 9, 0)),
        ("Follow-up", datetime.datetime(2025, 5, 5, 9, 0)),
        ("Follow-up", datetime.datetime(2025, 5, 6, 9, 0)),
    ]


def test_this_and_future_split_preserves_explicit_count(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Explicit COUNT in a THIS_AND_FUTURE patch is not decremented by prior slots."""
    store.add(
        Event(
            uid="explicit-count",
            summary="Daily",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )

    store.edit(
        "explicit-count",
        Event(summary="Weekly", rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=3")),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "explicit-count")
    assert forked.rrule == Recur.from_rrule("FREQ=WEEKLY;COUNT=3")
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Daily", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Daily", datetime.datetime(2025, 5, 2, 9, 0)),
        ("Weekly", datetime.datetime(2025, 5, 3, 9, 0)),
        ("Weekly", datetime.datetime(2025, 5, 10, 9, 0)),
        ("Weekly", datetime.datetime(2025, 5, 17, 9, 0)),
    ]


def test_this_and_future_shift_realigns_until_exdate_and_rdate_all_day(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Shifting an all-day series with THIS_AND_FUTURE shifts UNTIL, EXDATE, RDATE."""
    store.add(
        Event(
            uid="all-day-shift",
            summary="Sprint",
            dtstart=datetime.date(2025, 5, 1),
            dtend=datetime.date(2025, 5, 2),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250504"),
            rdate=[datetime.date(2025, 5, 6)],
            exdate=[datetime.date(2025, 5, 3)],
        )
    )

    store.edit(
        "all-day-shift",
        Event(dtstart=datetime.date(2025, 5, 3)),
        recurrence_id="20250502",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "all-day-shift")
    assert forked.rrule == Recur.from_rrule("FREQ=DAILY;UNTIL=20250505")
    assert forked.rdate == [datetime.date(2025, 5, 7)]
    assert forked.exdate == [datetime.date(2025, 5, 4)]
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.date(2025, 5, 1),
        datetime.date(2025, 5, 3),
        datetime.date(2025, 5, 5),
        datetime.date(2025, 5, 7),
    ]


def test_this_and_future_shift_realigns_tz_aware_until_exdate_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Shifting a TZ-aware series with THIS_AND_FUTURE realigns UNTIL/EXDATE/RDATE."""
    store.add(
        Event(
            uid="tz-shift",
            summary="Morning sync",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250508T130000Z"),
            rdate=[datetime.datetime(2025, 5, 10, 9, 0, tzinfo=NY_TZ)],
            exdate=[datetime.datetime(2025, 5, 7, 9, 0, tzinfo=NY_TZ)],
        )
    )

    store.edit(
        "tz-shift",
        Event(
            summary="Late sync",
            dtstart=datetime.datetime(2025, 5, 6, 11, 0, tzinfo=NY_TZ),
        ),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "tz-shift")
    assert forked.rrule == Recur.from_rrule("FREQ=DAILY;UNTIL=20250508T150000Z")
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Morning sync", datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ)),
        ("Late sync", datetime.datetime(2025, 5, 6, 11, 0, tzinfo=NY_TZ)),
        ("Late sync", datetime.datetime(2025, 5, 8, 11, 0, tzinfo=NY_TZ)),
        ("Late sync", datetime.datetime(2025, 5, 10, 11, 0, tzinfo=NY_TZ)),
    ]


def test_first_instance_this_and_future_shift_realigns_until_and_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """First-instance THIS_AND_FUTURE shift realigns UNTIL and EXDATE in place."""
    store.add(
        Event(
            uid="first-shift",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250503T090000"),
            exdate=[datetime.datetime(2025, 5, 2, 9, 0)],
        )
    )

    store.edit(
        "first-shift",
        Event(dtstart=datetime.datetime(2025, 5, 1, 11, 0)),
        recurrence_id="20250501T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert calendar.events[0].rrule == Recur.from_rrule(
        "FREQ=DAILY;UNTIL=20250503T110000"
    )
    assert calendar.events[0].exdate == [datetime.datetime(2025, 5, 2, 11, 0)]
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 1, 11, 0),
        datetime.datetime(2025, 5, 3, 11, 0),
    ]


@pytest.mark.parametrize(
    ("rrule", "expected_rrule", "expected_days"),
    [
        pytest.param(
            "FREQ=DAILY;UNTIL=20250509T130000Z",
            "FREQ=DAILY;UNTIL=20250509T150000Z",
            [6, 8, 9],
            id="unchanged",
        ),
        pytest.param(
            "FREQ=DAILY;UNTIL=20250508T150000Z",
            "FREQ=DAILY;UNTIL=20250508T150000Z",
            [6, 7, 8],
            id="changed",
        ),
    ],
)
def test_this_and_future_shift_with_rrule(
    calendar: Calendar,
    store: EventStore,
    rrule: str,
    expected_rrule: str,
    expected_days: list[int],
) -> None:
    """Resending the same RRULE shifts UNTIL and EXDATE, a changed one is used as given."""
    store.add(
        Event(
            uid="resent-rrule",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250509T130000Z"),
            exdate=[datetime.datetime(2025, 5, 7, 9, 0, tzinfo=NY_TZ)],
        )
    )

    store.edit(
        "resent-rrule",
        Event(
            dtstart=datetime.datetime(2025, 5, 6, 11, 0, tzinfo=NY_TZ),
            rrule=Recur.from_rrule(rrule),
        ),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "resent-rrule")
    assert forked.rrule == Recur.from_rrule(expected_rrule)
    assert [e.dtstart for e in calendar.timeline if e.uid == forked.uid] == [
        datetime.datetime(2025, 5, day, 11, 0, tzinfo=NY_TZ) for day in expected_days
    ]


def test_this_and_future_timezone_change_same_wall_clock_realigns_until(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Changing timezone at same wall-clock time realigns UNTIL, EXDATE, and RDATE."""
    store.add(
        Event(
            uid="tz-rezoning",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2025, 5, 5, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250508T130000Z"),
            exdate=[datetime.datetime(2025, 5, 7, 9, 0, tzinfo=NY_TZ)],
        )
    )

    store.edit(
        "tz-rezoning",
        Event(dtstart=datetime.datetime(2025, 5, 6, 9, 0, tzinfo=TZ)),
        recurrence_id="20250506T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "tz-rezoning")
    assert forked.rrule == Recur.from_rrule("FREQ=DAILY;UNTIL=20250508T160000Z")
    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
        datetime.datetime(2025, 5, 6, 9, 0, tzinfo=TZ),
        datetime.datetime(2025, 5, 8, 9, 0, tzinfo=TZ),
    ]


def test_this_and_future_aware_to_floating_realigns_until(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE edit from aware to floating realigns UNTIL and clears EXDATE."""
    store.add(
        Event(
            uid="a2f-split",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2025, 5, 1, 9, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;UNTIL=20250503T130000Z"),
            exdate=[datetime.datetime(2025, 5, 3, 9, 0, tzinfo=NY_TZ)],
        )
    )

    store.edit(
        "a2f-split",
        Event(
            dtstart=datetime.datetime(2025, 5, 2, 9, 0),
            dtend=datetime.datetime(2025, 5, 2, 9, 30),
        ),
        recurrence_id="20250502T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "a2f-split")
    assert forked.rrule == Recur.from_rrule("FREQ=DAILY;UNTIL=20250503T090000")
    assert forked.exdate == []


def test_this_and_future_shift_preserves_period_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Shifting a series preserves Period RDATE start and end."""
    store.add(
        Event(
            uid="period-shift",
            summary="Sync",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[
                Period(
                    start=datetime.datetime(2025, 5, 5, 9, 0),
                    end=datetime.datetime(2025, 5, 5, 11, 0),
                )
            ],
        )
    )

    store.edit(
        "period-shift",
        Event(dtstart=datetime.datetime(2025, 5, 2, 11, 0)),
        recurrence_id="20250502T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "period-shift")
    assert forked.rdate == [
        Period(
            start=datetime.datetime(2025, 5, 5, 11, 0),
            end=datetime.datetime(2025, 5, 5, 13, 0),
        )
    ]


def test_first_instance_this_and_future_discards_overrides(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """First-instance THIS_AND_FUTURE edit discards existing standalone overrides."""
    store.add(
        Event(
            uid="first-taf-discard",
            summary="Base",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 10, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )
    store.edit(
        "first-taf-discard",
        Event(summary="Day 1 Custom", dtstart=datetime.datetime(2025, 5, 1, 11, 0)),
        recurrence_id="20250501T090000",
    )

    store.edit(
        "first-taf-discard",
        Event(summary="Updated Series"),
        recurrence_id="20250501T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert [(e.dtstart, e.summary) for e in calendar.timeline] == [
        (datetime.datetime(2025, 5, 1, 9, 0), "Updated Series"),
        (datetime.datetime(2025, 5, 2, 9, 0), "Updated Series"),
        (datetime.datetime(2025, 5, 3, 9, 0), "Updated Series"),
    ]


def test_first_instance_this_and_future_strips_legacy_dual_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """First-instance THIS_AND_FUTURE strips legacy EXDATEs of discarded overrides."""
    calendar.events.append(
        Event(
            uid="first-taf-legacy",
            summary="Base",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 10, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            exdate=[datetime.datetime(2025, 5, 2, 9, 0)],
        )
    )
    calendar.events.append(
        Event(
            uid="first-taf-legacy",
            recurrence_id="20250502T090000",
            summary="Legacy Day 2",
            dtstart=datetime.datetime(2025, 5, 2, 11, 0),
            dtend=datetime.datetime(2025, 5, 2, 12, 0),
        )
    )

    store.edit(
        "first-taf-legacy",
        Event(summary="Updated Series"),
        recurrence_id="20250501T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert len(calendar.events) == 1
    assert calendar.events[0].exdate == []
    assert [(e.dtstart, e.summary) for e in calendar.timeline] == [
        (datetime.datetime(2025, 5, 1, 9, 0), "Updated Series"),
        (datetime.datetime(2025, 5, 2, 9, 0), "Updated Series"),
        (datetime.datetime(2025, 5, 3, 9, 0), "Updated Series"),
    ]


def test_this_and_future_split_across_spring_forward_dst_preserves_elapsed_duration(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Splitting across spring-forward DST keeps 1h elapsed duration (no gap time)."""
    store.add(
        Event(
            uid="dst-split",
            summary="DST Series",
            dtstart=datetime.datetime(2026, 3, 7, 1, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 3, 7, 2, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )

    store.edit(
        "dst-split",
        Event(summary="Split Segment"),
        recurrence_id="20260308T013000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    forked = next(e for e in calendar.events if e.uid != "dst-split")
    assert forked.dtstart == datetime.datetime(2026, 3, 8, 1, 30, tzinfo=NY_TZ)
    assert isinstance(forked.dtend, datetime.datetime)
    assert forked.dtend == datetime.datetime(2026, 3, 8, 3, 30, tzinfo=NY_TZ)
    assert forked.dtend.utcoffset() == datetime.timedelta(hours=-4)

    assert forked.uid is not None
    store.edit(
        forked.uid,
        Event(dtstart=datetime.datetime(2026, 3, 8, 3, 30, tzinfo=NY_TZ)),
    )

    shifted = next(e for e in calendar.events if e.uid == forked.uid)
    assert shifted.dtstart == datetime.datetime(2026, 3, 8, 3, 30, tzinfo=NY_TZ)
    assert shifted.dtend == datetime.datetime(2026, 3, 8, 4, 30, tzinfo=NY_TZ)
    assert [(e.dtstart, e.dtend) for e in calendar.timeline] == [
        (
            datetime.datetime(2026, 3, 7, 1, 30, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 7, 2, 30, tzinfo=NY_TZ),
        ),
        (
            datetime.datetime(2026, 3, 8, 3, 30, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 8, 4, 30, tzinfo=NY_TZ),
        ),
        (
            datetime.datetime(2026, 3, 9, 3, 30, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 9, 4, 30, tzinfo=NY_TZ),
        ),
    ]


@pytest.mark.parametrize(
    "query_rid",
    ["20260308T033000", "20260308T023000"],
    ids=["resolved-0330", "gap-alias-0230"],
)
def test_edit_spring_forward_dst_gap_occurrence(
    calendar: Calendar,
    store: EventStore,
    query_rid: str,
) -> None:
    """Editing a spring-forward gap occurrence matches its resolved post-gap slot."""
    store.add(
        Event(
            uid="dst-gap",
            summary="Daily 02:30",
            dtstart=datetime.datetime(2026, 3, 7, 2, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 3, 7, 3, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
        )
    )

    store.edit("dst-gap", Event(summary="Gap Override"), recurrence_id=query_rid)

    assert [
        (
            e.summary,
            e.dtstart.isoformat() if isinstance(e.dtstart, datetime.datetime) else "",
            e.dtend.isoformat() if isinstance(e.dtend, datetime.datetime) else "",
        )
        for e in calendar.timeline
    ] == [
        ("Daily 02:30", "2026-03-07T02:30:00-05:00", "2026-03-07T03:30:00-05:00"),
        ("Gap Override", "2026-03-08T03:30:00-04:00", "2026-03-08T04:30:00-04:00"),
        ("Daily 02:30", "2026-03-09T02:30:00-04:00", "2026-03-09T03:30:00-04:00"),
    ]


def test_this_and_future_shift_exdate_into_spring_forward_dst_gap(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Shifting a series +1h resolves an inherited EXDATE landing in a DST gap."""
    store.add(
        Event(
            uid="dst-exdate",
            summary="Daily 01:30",
            dtstart=datetime.datetime(2026, 3, 7, 1, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 3, 7, 2, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    store.delete("dst-exdate", recurrence_id="20260308T013000")
    store.edit(
        "dst-exdate",
        Event(
            dtstart=datetime.datetime(2026, 3, 7, 2, 30, tzinfo=NY_TZ),
            summary="Shifted 02:30",
        ),
        recurrence_id="20260307T013000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [
        e.dtstart.isoformat()
        for e in calendar.timeline
        if isinstance(e.dtstart, datetime.datetime)
    ] == [
        "2026-03-07T02:30:00-05:00",
        "2026-03-09T02:30:00-04:00",
        "2026-03-10T02:30:00-04:00",
    ]


def test_failed_add_does_not_leak_vtimezone(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A failed add() with an unresolvable dtend timezone leaves calendar.timezones intact."""
    fixed_tz = datetime.timezone(datetime.timedelta(hours=-5))
    with pytest.raises(EventStoreError, match="No timezone information available"):
        store.add(
            Event(
                uid="atomic-tz-add",
                summary="Mixed TZ",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=NY_TZ),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=fixed_tz),
            )
        )
    assert calendar.events == []
    assert calendar.timezones == []


def test_add_registers_vtimezones_for_rdate_and_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """add() registers VTIMEZONEs for TZIDs referenced on RDATE and EXDATE."""
    london_tz = zoneinfo.ZoneInfo("Europe/London")
    store.add(
        Event(
            uid="rdate-exdate-tz",
            summary="Multi-TZ",
            dtstart=datetime.datetime(2025, 5, 1, 13, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 14, 0, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ)],
            exdate=[datetime.datetime(2025, 5, 2, 14, 0, tzinfo=london_tz)],
        )
    )
    assert {tz.tz_id for tz in calendar.timezones} == {
        "America/New_York",
        "Europe/London",
    }
    roundtripped = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar)
    )
    assert {tz.tz_id for tz in roundtripped.timezones} == {
        "America/New_York",
        "Europe/London",
    }


@pytest.mark.parametrize("frozen_time", [None])
def test_edit_dst_fallback_fold1_rdate_preserves_utc_recurrence_id(
    frozen_time: None,
) -> None:
    """Editing an ambiguous fold=1 occurrence stores a UTC RECURRENCE-ID."""
    # Disable autouse freezegun: FakeDatetime.astimezone drops PEP 495 fold=1.
    del frozen_time
    calendar = Calendar()
    store = EventStore(calendar)
    store.add(
        Event(
            uid="dst-fb",
            summary="FallBack",
            dtstart=datetime.datetime(2026, 10, 31, 1, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 10, 31, 2, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[datetime.datetime(2026, 11, 1, 1, 30, tzinfo=NY_TZ, fold=1)],
        )
    )

    store.edit(
        "dst-fb",
        Event(summary="Fold1 Edited"),
        recurrence_id="20261101T063000Z",
    )

    overrides = [e for e in calendar.events if e.recurrence_id is not None]
    assert len(overrides) == 1
    assert overrides[0].recurrence_id == "20261101T063000Z"
    assert [
        (
            e.summary,
            e.dtstart.isoformat() if isinstance(e.dtstart, datetime.datetime) else "",
        )
        for e in calendar.timeline
    ] == [
        ("FallBack", "2026-10-31T01:30:00-04:00"),
        ("FallBack", "2026-11-01T01:30:00-04:00"),
        ("Fold1 Edited", "2026-11-01T01:30:00-05:00"),
        ("FallBack", "2026-11-02T01:30:00-05:00"),
    ]


def test_whole_series_shift_prunes_fold0_override_when_only_fold1_remains() -> None:
    """Whole-series shift prunes a fold=0 override even if a fold=1 RDATE exists."""
    calendar = Calendar()
    store = EventStore(calendar)
    store.add(
        Event(
            uid="dst-fb-prune",
            summary="FallBack",
            dtstart=datetime.datetime(2026, 10, 31, 1, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 10, 31, 2, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[datetime.datetime(2026, 11, 1, 1, 30, tzinfo=NY_TZ, fold=1)],
        )
    )
    store.edit(
        "dst-fb-prune",
        Event(summary="Fold0 Override"),
        recurrence_id="20261101T013000",
    )
    store.edit(
        "dst-fb-prune",
        Event(
            dtstart=datetime.datetime(2026, 10, 31, 2, 30, tzinfo=NY_TZ),
            summary="Shifted",
        ),
    )

    assert [e for e in calendar.events if e.recurrence_id is not None] == []
    assert [
        (
            e.summary,
            e.dtstart.isoformat() if isinstance(e.dtstart, datetime.datetime) else "",
        )
        for e in calendar.timeline
    ] == [
        ("Shifted", "2026-10-31T02:30:00-04:00"),
        ("Shifted", "2026-11-01T01:30:00-05:00"),
        ("Shifted", "2026-11-01T02:30:00-05:00"),
        ("Shifted", "2026-11-02T02:30:00-05:00"),
    ]


def test_whole_series_shift_prunes_fold0_exdate_when_only_fold1_remains() -> None:
    """Whole-series shift prunes a fold=0 EXDATE without colliding with fold=1 RDATE."""
    calendar = Calendar()
    store = EventStore(calendar)
    store.add(
        Event(
            uid="dst-fb-exdate",
            summary="FallBack",
            dtstart=datetime.datetime(2026, 10, 31, 1, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 10, 31, 2, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[datetime.datetime(2026, 11, 1, 1, 30, tzinfo=NY_TZ, fold=1)],
        )
    )
    store.delete("dst-fb-exdate", recurrence_id="20261101T013000")
    store.edit(
        "dst-fb-exdate",
        Event(
            dtstart=datetime.datetime(2026, 10, 31, 2, 30, tzinfo=NY_TZ),
            summary="Shifted",
        ),
    )

    assert calendar.events[0].exdate == []
    assert [
        e.dtstart.isoformat()
        for e in calendar.timeline
        if isinstance(e.dtstart, datetime.datetime)
    ] == [
        "2026-10-31T02:30:00-04:00",
        "2026-11-01T01:30:00-05:00",
        "2026-11-01T02:30:00-05:00",
        "2026-11-02T02:30:00-05:00",
    ]


def test_first_instance_this_and_future_shift_on_pre_dtstart_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Shifting a first-instance RDATE before DTSTART shifts DTSTART by the same delta."""
    store.add(
        Event(
            uid="pre-rdate",
            summary="Series",
            dtstart=datetime.datetime(2026, 10, 31, 1, 30, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 10, 31, 2, 30, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2026, 4, 10, 10, 0, tzinfo=NY_TZ)],
        )
    )

    store.edit(
        "pre-rdate",
        Event(
            dtstart=datetime.datetime(2026, 4, 10, 11, 0, tzinfo=NY_TZ),
            summary="Shifted",
        ),
        recurrence_id="20260410T100000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert calendar.events[0].dtstart == datetime.datetime(
        2026, 10, 31, 2, 30, tzinfo=NY_TZ
    )
    assert [
        e.dtstart.isoformat()
        for e in calendar.timeline
        if isinstance(e.dtstart, datetime.datetime)
    ] == [
        "2026-04-10T11:00:00-04:00",
        "2026-10-31T02:30:00-04:00",
        "2026-11-01T02:30:00-05:00",
    ]


@pytest.mark.parametrize(
    ("dtstart", "recurrence_id", "new_start", "new_end", "expected"),
    [
        pytest.param(
            datetime.datetime(2025, 5, 5, 9, 0),
            "20250506T090000",
            datetime.datetime(2025, 5, 6, 10, 0),
            datetime.datetime(2025, 5, 6, 11, 0),
            [
                (
                    datetime.datetime(2025, 5, day, 10, 0),
                    datetime.datetime(2025, 5, day, 11, 0),
                )
                for day in (6, 8, 13)
            ],
            id="new-time",
        ),
        pytest.param(
            datetime.datetime(2025, 5, 5, 9, 0),
            "20250506T090000",
            datetime.datetime(2025, 5, 8, 9, 0),
            datetime.datetime(2025, 5, 8, 10, 0),
            [
                (
                    datetime.datetime(2025, 5, day, 9, 0),
                    datetime.datetime(2025, 5, day, 10, 0),
                )
                for day in (8, 13, 15)
            ],
            id="new-day",
        ),
        pytest.param(
            datetime.date(2025, 5, 5),
            "20250506",
            datetime.date(2025, 5, 6),
            datetime.date(2025, 5, 8),
            [
                (datetime.date(2025, 5, day), datetime.date(2025, 5, day + 2))
                for day in (6, 8, 13)
            ],
            id="all-day",
        ),
    ],
)
def test_first_instance_this_and_future_shift_on_dtstart_not_in_rrule(
    calendar: Calendar,
    store: EventStore,
    dtstart: datetime.date | datetime.datetime,
    recurrence_id: str,
    new_start: datetime.date | datetime.datetime,
    new_end: datetime.date | datetime.datetime,
    expected: list[tuple[datetime.date, datetime.date]],
) -> None:
    """The edited instance becomes DTSTART when the old DTSTART isn't an instance."""
    store.add(
        Event(
            uid="monday-start",
            summary="Series",
            dtstart=dtstart,
            rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=TU,TH;COUNT=3"),
        )
    )

    store.edit(
        "monday-start",
        Event(dtstart=new_start, dtend=new_end),
        recurrence_id=recurrence_id,
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert calendar.events[0].dtstart == new_start
    assert [(e.dtstart, e.dtend) for e in calendar.timeline] == expected


def test_first_instance_shift_into_dst_gap_on_dtstart_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A DTSTART that is only an RDATE becomes the given start, not the resolved one."""
    dtstart = datetime.datetime(2026, 3, 9, 1, 30, tzinfo=NY_TZ)
    store.add(
        Event(
            uid="dtstart-rdate",
            summary="Series",
            dtstart=dtstart,
            rrule=Recur.from_rrule("FREQ=WEEKLY;BYDAY=TU,TH;COUNT=2"),
            rdate=[dtstart],
        )
    )

    store.edit(
        "dtstart-rdate",
        Event(dtstart=datetime.datetime(2026, 3, 8, 2, 30, tzinfo=NY_TZ)),
        recurrence_id="20260309T013000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [str(e.dtstart) for e in calendar.timeline] == [
        "2026-03-08 03:30:00-04:00",
        "2026-03-10 02:30:00-04:00",
        "2026-03-12 02:30:00-04:00",
    ]


def test_first_instance_shift_to_new_timezone_on_pre_dtstart_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """The shifted DTSTART takes the time zone of the edited RDATE."""
    store.add(
        Event(
            uid="pre-rdate-timezone",
            summary="Series",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2025, 5, 1, 9, 0, tzinfo=NY_TZ)],
        )
    )

    store.edit(
        "pre-rdate-timezone",
        Event(
            dtstart=datetime.datetime(
                2025, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin")
            )
        ),
        recurrence_id="20250501T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [str(e.dtstart) for e in calendar.timeline] == [
        "2025-05-01 09:00:00+02:00",
        "2025-05-05 09:00:00+02:00",
        "2025-05-06 09:00:00+02:00",
    ]


def test_first_instance_shift_strips_dual_exdate_of_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """The EXDATE of a discarded override isn't shifted along with DTSTART."""
    calendar.events.extend(
        [
            Event(
                uid="dual-exdate-shift",
                summary="Series",
                dtstart=datetime.datetime(2025, 5, 5, 9, 0),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
                exdate=[datetime.datetime(2025, 5, 6, 9, 0)],
            ),
            Event(
                uid="dual-exdate-shift",
                summary="Moved",
                dtstart=datetime.datetime(2025, 5, 6, 15, 0),
                recurrence_id="20250506T090000",
            ),
        ]
    )

    store.edit(
        "dual-exdate-shift",
        Event(dtstart=datetime.datetime(2025, 5, 5, 11, 0)),
        recurrence_id="20250505T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, day, 11, 0) for day in (5, 6, 7)
    ]


def test_first_instance_shift_with_rrule_starts_at_pre_dtstart_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """With an rrule in the edit, the edited RDATE becomes DTSTART."""
    store.add(
        Event(
            uid="pre-rdate-rrule",
            summary="Series",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0),
            dtend=datetime.datetime(2025, 5, 5, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2025, 5, 1, 9, 0)],
        )
    )

    store.edit(
        "pre-rdate-rrule",
        Event(
            dtstart=datetime.datetime(2025, 5, 1, 11, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            rdate=[],
        ),
        recurrence_id="20250501T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [e.dtstart for e in calendar.timeline] == [
        datetime.datetime(2025, 5, day, 11, 0) for day in (1, 2, 3)
    ]


def test_first_instance_shift_to_all_day_on_pre_dtstart_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Changing the value type makes the edited RDATE the new DTSTART."""
    store.add(
        Event(
            uid="pre-rdate-all-day",
            summary="Series",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0),
            dtend=datetime.datetime(2025, 5, 5, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2025, 5, 1, 9, 0)],
        )
    )

    store.edit(
        "pre-rdate-all-day",
        Event(dtstart=datetime.date(2025, 5, 1), dtend=datetime.date(2025, 5, 2)),
        recurrence_id="20250501T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert [e.dtstart for e in calendar.timeline] == [
        datetime.date(2025, 5, 1),
        datetime.date(2025, 5, 2),
    ]


def test_first_instance_shift_with_all_day_end_on_pre_dtstart_rdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """An end with another value type than the start is rejected."""
    store.add(
        Event(
            uid="pre-rdate-mixed",
            summary="Series",
            dtstart=datetime.datetime(2025, 5, 5, 9, 0),
            dtend=datetime.datetime(2025, 5, 5, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2025, 5, 1, 9, 0)],
        )
    )

    with pytest.raises(CalendarParseError):
        store.edit(
            "pre-rdate-mixed",
            Event.model_construct(
                _fields_set={"dtstart", "dtend"},
                dtstart=datetime.datetime(2025, 5, 1, 11, 0),
                dtend=datetime.date(2025, 5, 2),
            ),
            recurrence_id="20250501T090000",
            recurrence_range=Range.THIS_AND_FUTURE,
        )


@pytest.mark.parametrize(
    ("dtstart", "rdate", "new_start", "new_due", "expected_start", "expected_due"),
    [
        pytest.param(
            datetime.datetime(2026, 3, 7, 20, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 1, 20, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 1, 22, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 2, 6, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 7, 22, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 8, 7, 0, tzinfo=NY_TZ),
            id="dst-change-at-dtstart",
        ),
        pytest.param(
            datetime.datetime(2026, 3, 14, 20, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 7, 20, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 7, 22, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 8, 6, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 14, 22, 0, tzinfo=NY_TZ),
            datetime.datetime(2026, 3, 15, 5, 0, tzinfo=NY_TZ),
            id="dst-change-at-rdate",
        ),
    ],
)
def test_first_instance_this_and_future_due_on_pre_dtstart_rdate(
    dtstart: datetime.datetime,
    rdate: datetime.datetime,
    new_start: datetime.datetime,
    new_due: datetime.datetime,
    expected_start: datetime.datetime,
    expected_due: datetime.datetime,
) -> None:
    """The due date moves with DTSTART and keeps its duration across DST."""
    calendar = Calendar()
    store = TodoStore(calendar)
    store.add(
        Todo(
            uid="pre-rdate",
            summary="Series",
            dtstart=dtstart,
            due=dtstart + datetime.timedelta(hours=1),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[rdate],
        )
    )

    store.edit(
        "pre-rdate",
        Todo(dtstart=new_start, due=new_due),
        recurrence_id=f"{rdate:%Y%m%dT%H%M%S}",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    assert calendar.todos[0].dtstart == expected_start
    assert calendar.todos[0].due == expected_due


def test_edit_event_switches_dtend_and_duration(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Partial edits switching between dtend and duration clear the old field."""
    store.add(
        Event(
            uid="switch-dur",
            summary="Meeting",
            dtstart=datetime.datetime(2026, 4, 1, 10, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2026, 4, 1, 11, 0, tzinfo=datetime.UTC),
        )
    )
    store.edit("switch-dur", Event(duration=datetime.timedelta(hours=2)))
    assert calendar.events[0].dtend is None
    assert calendar.events[0].duration == datetime.timedelta(hours=2)
    assert [(e.start, e.end) for e in calendar.timeline] == [
        (
            datetime.datetime(2026, 4, 1, 10, 0, tzinfo=datetime.UTC),
            datetime.datetime(2026, 4, 1, 12, 0, tzinfo=datetime.UTC),
        )
    ]

    store.edit(
        "switch-dur",
        Event(dtend=datetime.datetime(2026, 4, 1, 13, 0, tzinfo=datetime.UTC)),
    )
    assert calendar.events[0].duration is None
    assert calendar.events[0].dtend == datetime.datetime(
        2026, 4, 1, 13, 0, tzinfo=datetime.UTC
    )
    assert [(e.start, e.end) for e in calendar.timeline] == [
        (
            datetime.datetime(2026, 4, 1, 10, 0, tzinfo=datetime.UTC),
            datetime.datetime(2026, 4, 1, 13, 0, tzinfo=datetime.UTC),
        )
    ]


def test_edit_todo_switches_due_and_duration(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Partial Todo edits switching between due and duration clear the old field."""
    dtstart = datetime.datetime(2026, 4, 1, 9, 0, tzinfo=datetime.UTC)
    todo_store.add(
        Todo(
            uid="todo-dur",
            summary="Task",
            dtstart=dtstart,
            due=datetime.datetime(2026, 4, 1, 10, 0, tzinfo=datetime.UTC),
        )
    )
    todo_store.edit(
        "todo-dur",
        Todo(dtstart=dtstart, duration=datetime.timedelta(hours=2)),
    )
    assert calendar.todos[0].due is None
    assert calendar.todos[0].duration == datetime.timedelta(hours=2)

    todo_store.edit(
        "todo-dur",
        Todo(due=datetime.datetime(2026, 4, 1, 12, 0, tzinfo=datetime.UTC)),
    )
    assert calendar.todos[0].duration is None
    assert calendar.todos[0].due == datetime.datetime(
        2026, 4, 1, 12, 0, tzinfo=datetime.UTC
    )


def test_edit_temporal_class_clears_unpatched_rdate_and_exdate(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Changing DTSTART temporal class clears unpatched RDATE and EXDATE."""
    store.add(
        Event(
            uid="cls-rrule",
            summary="Series",
            dtstart=datetime.datetime(2026, 4, 1, 10, 0),
            dtend=datetime.datetime(2026, 4, 1, 11, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2026, 4, 6, 10, 0)],
            exdate=[datetime.datetime(2026, 4, 2, 10, 0)],
        )
    )
    store.edit(
        "cls-rrule",
        Event(
            dtstart=datetime.datetime(2026, 4, 1, 10, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 4, 1, 11, 0, tzinfo=NY_TZ),
        ),
    )
    assert calendar.events[0].rdate == []
    assert calendar.events[0].exdate == []
    assert [
        e.dtstart.isoformat()
        for e in calendar.timeline
        if isinstance(e.dtstart, datetime.datetime)
    ] == [
        "2026-04-01T10:00:00-04:00",
        "2026-04-02T10:00:00-04:00",
    ]


def test_edit_temporal_class_clears_rdate_without_rrule(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Changing DTSTART temporal class clears unpatched RDATE even without RRULE."""
    store.add(
        Event(
            uid="cls-rdate-only",
            summary="AdHoc",
            dtstart=datetime.datetime(2026, 4, 1, 10, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2026, 4, 1, 11, 0, tzinfo=datetime.UTC),
            rdate=[datetime.datetime(2026, 4, 10, 15, 0, tzinfo=NY_TZ)],
        )
    )
    store.edit(
        "cls-rdate-only",
        Event(
            dtstart=datetime.date(2026, 4, 1),
            dtend=datetime.date(2026, 4, 2),
        ),
    )
    assert calendar.events[0].rdate == []
    assert [e.start for e in calendar.timeline] == [datetime.date(2026, 4, 1)]


def test_edit_non_matching_recurrence_id_on_unbounded_minutely_rule(
    store: EventStore,
) -> None:
    """Non-matching recurrence_id stops scanning once occurrences pass the target."""
    store.add(
        Event(
            uid="minutely-unbounded",
            summary="Tick",
            dtstart=datetime.datetime(2026, 4, 1, 10, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2026, 4, 1, 10, 1, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=MINUTELY"),
        )
    )
    with pytest.raises(EventStoreError, match="No existing item with uid"):
        store.edit(
            "minutely-unbounded",
            Event(summary="Updated"),
            recurrence_id="20260401T100030Z",
        )


def test_edit_mismatched_temporal_class_recurrence_id_on_unbounded_date_rule(
    store: EventStore,
) -> None:
    """Mismatched temporal class recurrence_id stops scanning once past target date."""
    store.add(
        Event(
            uid="daily-date-unbounded",
            summary="All Day",
            dtstart=datetime.date(2026, 4, 1),
            dtend=datetime.date(2026, 4, 2),
            rrule=Recur.from_rrule("FREQ=DAILY"),
        )
    )
    with pytest.raises(EventStoreError, match="No existing item with uid"):
        store.edit(
            "daily-date-unbounded",
            Event(summary="Updated"),
            recurrence_id="20260402T100000Z",
        )


def test_edit_far_future_recurrence_id_seeks_directly(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Editing a far-future occurrence succeeds via seekable lookup without full scan."""
    start = datetime.datetime(2025, 1, 1, 10, 0, tzinfo=datetime.UTC)
    store.add(
        Event(
            uid="far-future-seek",
            summary="Daily",
            dtstart=start,
            dtend=start + datetime.timedelta(hours=1),
            rrule=Recur.from_rrule("FREQ=DAILY"),
        )
    )
    far_future = "21500615T100000Z"
    store.edit(
        "far-future-seek",
        Event(summary="Updated"),
        recurrence_id=far_future,
    )
    override = next(e for e in calendar.events if e.recurrence_id == far_future)
    assert override.summary == "Updated"


def test_single_edit_and_delete_preserve_this_and_future_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Range.NONE edit/delete at a RANGE=THISANDFUTURE boundary preserves future instances."""
    calendar.events.append(
        Event(
            uid="taf-store",
            summary="Master",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    calendar.events.append(
        Event(
            uid="taf-store",
            summary="Future Series",
            recurrence_id=RecurrenceId(
                "20250502T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
            ),
            dtstart=datetime.datetime(2025, 5, 2, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
        )
    )

    store.edit(
        "taf-store",
        Event(summary="Day 2 Only"),
        recurrence_id="20250502T090000Z",
        recurrence_range=Range.NONE,
    )
    assert [
        (ev.start.day, ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        (1, "Master"),
        (2, "Day 2 Only"),
        (3, "Future Series"),
        (4, "Future Series"),
    ]

    assert calendar.events[0].recurrence_id is None

    store.delete(
        "taf-store",
        recurrence_id="20250502T090000Z",
        recurrence_range=Range.NONE,
    )
    assert [
        (ev.start.day, ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        (1, "Master"),
        (3, "Future Series"),
        (4, "Future Series"),
    ]


def test_single_edit_rejects_rrule_on_rdate_only_master(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Adding an RRULE on a Range.NONE edit of an RDATE-only series raises."""
    store.add(
        Event(
            uid="rdate-only-edit",
            summary="Standup",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            rdate=[datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC)],
        )
    )
    with pytest.raises(
        EventStoreError, match="Can't update single instance with rrule"
    ):
        store.edit(
            "rdate-only-edit",
            Event(rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2")),
            recurrence_id="20250503T090000Z",
            recurrence_range=Range.NONE,
        )


def test_orphaned_override_this_and_future_dtstart_edit_shifts_dtend(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Editing dtstart on an orphaned override with THIS_AND_FUTURE shifts dtend."""
    calendar.events.append(
        Event(
            uid="orphan-taf",
            summary="Orphan",
            recurrence_id=RecurrenceId("20250502T090000Z", tzinfo=datetime.UTC),
            dtstart=datetime.datetime(2025, 5, 2, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
        )
    )
    store.edit(
        "orphan-taf",
        Event(dtstart=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC)),
        recurrence_id="20250502T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert calendar.events[0].dtstart == datetime.datetime(
        2025, 5, 2, 11, 0, tzinfo=datetime.UTC
    )
    assert calendar.events[0].dtend == datetime.datetime(
        2025, 5, 2, 12, 0, tzinfo=datetime.UTC
    )


def test_single_edit_before_and_on_last_this_and_future_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Editing before a THISANDFUTURE bound ignores it; editing on the last occurrence replaces it."""
    calendar.events.append(
        Event(
            uid="taf-last",
            summary="Master",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
        )
    )
    calendar.events.append(
        Event(
            uid="taf-last",
            summary="Future Last",
            recurrence_id=RecurrenceId(
                "20250502T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
            ),
            dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
        )
    )

    store.edit(
        "taf-last",
        Event(summary="Day 1 Edited"),
        recurrence_id="20250501T090000Z",
        recurrence_range=Range.NONE,
    )
    store.edit(
        "taf-last",
        Event(summary="Day 2 Final"),
        recurrence_id="20250502T090000Z",
        recurrence_range=Range.NONE,
    )
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2025-05-01T09:00:00+00:00", "Day 1 Edited"),
        ("2025-05-02T10:00:00+00:00", "Day 2 Final"),
    ]


def _custom_timezone(tz_id: str = "Custom/Zone") -> Timezone:
    """Build a minimal non-IANA Timezone with a fixed +03:00 STANDARD observance."""
    offset = UtcOffset(offset=datetime.timedelta(hours=3))
    return Timezone(
        tzid=tz_id,
        standard=[
            Observance(
                dtstart=datetime.datetime(2020, 1, 1, 0, 0, 0),
                tzoffsetfrom=offset,
                tzoffsetto=offset,
                tzname=["CST3"],
            )
        ],
    )


def test_add_event_preserves_custom_ics_timezone(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Adding an event with IcsTimezoneInfo registers one isolated VTIMEZONE."""
    custom_tz = _custom_timezone()
    ics_tz = IcsTimezoneInfo.from_timezone(custom_tz)
    store.add(
        Event(
            uid="custom-tz-ev",
            summary="Custom TZ Event",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=ics_tz),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=ics_tz),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2"),
            rdate=[datetime.datetime(2026, 5, 5, 9, 0, tzinfo=ics_tz)],
            exdate=[datetime.datetime(2026, 5, 2, 9, 0, tzinfo=ics_tz)],
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Custom/Zone"]

    # Mutating the caller's Timezone must not poison the stored VTIMEZONE cache.
    custom_tz.standard[0].tz_offset_to = UtcOffset(offset=datetime.timedelta(hours=9))
    obs_info = calendar.timezones[0].get_observance(datetime.datetime(2026, 5, 1, 9, 0))
    assert obs_info is not None
    assert obs_info.observance.tz_offset_to.offset == datetime.timedelta(hours=3)

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "TZID=Custom/Zone:20260501T090000" in ics
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert [tz.tz_id for tz in roundtripped.timezones] == ["Custom/Zone"]
    assert [ev.start_datetime for ev in roundtripped.timeline_tz(datetime.UTC)] == [
        datetime.datetime(2026, 5, 1, 6, 0, tzinfo=datetime.UTC),
        datetime.datetime(2026, 5, 5, 6, 0, tzinfo=datetime.UTC),
    ]


def test_edit_event_with_custom_ics_timezone(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Editing an event to IcsTimezoneInfo registers its VTIMEZONE without duplicates."""
    store.add(
        Event(
            uid="edit-custom-tz",
            summary="Meeting",
            dtstart=datetime.datetime(2026, 5, 1, 6, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2026, 5, 1, 7, 0, tzinfo=datetime.UTC),
        )
    )
    ics_tz = IcsTimezoneInfo.from_timezone(_custom_timezone())
    store.edit(
        "edit-custom-tz",
        Event(
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=ics_tz),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=ics_tz),
        ),
    )
    store.add(
        Event(
            uid="second-custom-tz",
            summary="Second",
            dtstart=datetime.datetime(2026, 5, 2, 9, 0, tzinfo=ics_tz),
            dtend=datetime.datetime(2026, 5, 2, 10, 0, tzinfo=ics_tz),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Custom/Zone"]
    roundtripped = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar)
    )
    assert [ev.start_datetime for ev in roundtripped.timeline_tz(datetime.UTC)] == [
        datetime.datetime(2026, 5, 1, 6, 0, tzinfo=datetime.UTC),
        datetime.datetime(2026, 5, 2, 6, 0, tzinfo=datetime.UTC),
    ]


def test_add_todo_with_custom_ics_timezone(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Adding a due-only todo with IcsTimezoneInfo registers one isolated VTIMEZONE."""
    custom_tz = _custom_timezone()
    ics_tz = IcsTimezoneInfo.from_timezone(custom_tz)
    todo_store.add(
        Todo(
            uid="custom-tz-todo",
            summary="Task",
            due=datetime.datetime(2026, 5, 2, 12, 0, tzinfo=ics_tz),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Custom/Zone"]
    assert calendar.timezones[0] is not custom_tz
    roundtripped = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar)
    )
    due = roundtripped.todos[0].due
    assert isinstance(due, datetime.datetime)
    assert due.utcoffset() == datetime.timedelta(hours=3)


def test_edit_todo_with_custom_ics_timezone(
    calendar: Calendar,
    todo_store: TodoStore,
) -> None:
    """Editing a todo to IcsTimezoneInfo registers its VTIMEZONE."""
    todo_store.add(
        Todo(
            uid="edit-custom-tz-todo",
            summary="Task",
            dtstart=datetime.datetime(2026, 5, 1, 6, 0, tzinfo=datetime.UTC),
            due=datetime.datetime(2026, 5, 2, 6, 0, tzinfo=datetime.UTC),
        )
    )
    ics_tz = IcsTimezoneInfo.from_timezone(_custom_timezone())
    todo_store.edit(
        "edit-custom-tz-todo",
        Todo(
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=ics_tz),
            due=datetime.datetime(2026, 5, 2, 9, 0, tzinfo=ics_tz),
        ),
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Custom/Zone"]
    roundtripped = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar)
    )
    due = roundtripped.todos[0].due
    assert isinstance(due, datetime.datetime)
    assert due.utcoffset() == datetime.timedelta(hours=3)


@pytest.mark.parametrize(
    ("fixed_tz", "expected_label"),
    [
        (datetime.timezone(datetime.timedelta(hours=-5)), "UTC-05:00"),
        (datetime.timezone(datetime.timedelta(hours=-5), name="EST"), "EST"),
        (
            datetime.timezone(datetime.timedelta(hours=-5), name="America/New_York"),
            "America/New_York",
        ),
    ],
    ids=["unnamed_minus5", "named_est", "iana_collision"],
)
def test_fixed_offset_timezone_rejected(
    calendar: Calendar,
    store: EventStore,
    todo_store: TodoStore,
    fixed_tz: datetime.timezone,
    expected_label: str,
) -> None:
    """Non-UTC fixed-offset datetime.timezone is rejected even if its name matches a TZID."""
    calendar.timezones.append(Timezone.from_tzif("America/New_York"))
    pattern = (
        rf"No timezone information available for event: {expected_label}: "
        rf"Fixed-offset datetime\.timezone \({expected_label}\) is not supported; "
        r"convert to datetime\.UTC or an IANA zoneinfo\.ZoneInfo\."
    )
    with pytest.raises(EventStoreError, match=pattern):
        store.add(
            Event(
                uid="fixed-offset-ev",
                summary="Fixed offset",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=fixed_tz),
                dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=fixed_tz),
            )
        )
    with pytest.raises(TodoStoreError, match=pattern):
        todo_store.add(
            Todo(
                uid="fixed-offset-todo",
                summary="Fixed offset",
                due=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=fixed_tz),
            )
        )
    assert not calendar.events
    assert not calendar.todos
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]


@freeze_time("2026-12-26T17:00:00Z")
@pytest.mark.parametrize(
    "fixed_tz",
    [
        datetime.timezone(datetime.timedelta(hours=-5)),
        datetime.timezone(datetime.timedelta(hours=-5), name="EST"),
        datetime.timezone(datetime.timedelta(hours=-5), name="America/New_York"),
        datetime.timezone(datetime.timedelta(0), name="GMT"),
    ],
    ids=["unnamed_minus5", "named_est", "iana_name", "zero_offset_gmt"],
)
def test_todo_store_undated_fixed_offset_tzinfo(
    calendar: Calendar,
    fixed_tz: datetime.timezone,
) -> None:
    """Undated todo synthesis normalizes fixed-offset TodoStore tzinfo to UTC.

    The zero-offset GMT case already compared equal to datetime.UTC and checks
    canonicalization to the datetime.UTC singleton rather than a crash fix.
    """
    todo_store = TodoStore(calendar, tzinfo=fixed_tz)
    added = todo_store.add(Todo(summary="Undated"))
    expected = datetime.datetime(2026, 12, 26, 17, 0, tzinfo=datetime.UTC)
    assert added.dtstart == expected
    assert isinstance(added.dtstart, datetime.datetime)
    assert added.dtstart.tzinfo is datetime.UTC
    assert not calendar.timezones

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "DTSTART:20261226T170000Z" in ics
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert roundtripped.todos[0].dtstart == expected
    listed = list(todo_store.todo_list())
    assert [item.uid for item in listed] == [added.uid]
    assert listed[0].dtstart == expected


@freeze_time("2026-12-26T17:00:00Z")
def test_todo_store_default_local_timezone_fixed_offset(calendar: Calendar) -> None:
    """TodoStore(calendar) succeeds when local_timezone() returns a fixed offset."""
    fixed_local = datetime.timezone(datetime.timedelta(hours=-5), name="EST")
    with patch("ical.store.local_timezone", return_value=fixed_local):
        todo_store = TodoStore(calendar)
    added = todo_store.add(Todo(summary="Undated"))
    expected = datetime.datetime(2026, 12, 26, 17, 0, tzinfo=datetime.UTC)
    assert added.dtstart == expected
    assert isinstance(added.dtstart, datetime.datetime)
    assert added.dtstart.tzinfo is datetime.UTC
    assert not calendar.timezones

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "DTSTART:20261226T170000Z" in ics
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert roundtripped.todos[0].dtstart == expected


def test_todo_store_fixed_offset_tzinfo_still_rejects_item_due(
    calendar: Calendar,
) -> None:
    """Caller-supplied fixed-offset Todo.due is still rejected atomically."""
    fixed_tz = datetime.timezone(datetime.timedelta(hours=-5))
    todo_store = TodoStore(calendar, tzinfo=fixed_tz)
    with pytest.raises(
        TodoStoreError,
        match=r"Fixed-offset datetime\.timezone \(UTC-05:00\) is not supported",
    ):
        todo_store.add(
            Todo(
                uid="fixed-due-todo",
                summary="Bad due",
                due=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=fixed_tz),
            )
        )
    assert not calendar.todos
    assert not calendar.timezones


def test_rdate_period_end_fixed_offset_rejected(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A colliding fixed-offset timezone on RDATE Period.end is rejected atomically."""
    colliding_tz = datetime.timezone(
        datetime.timedelta(hours=-5), name="America/New_York"
    )
    with pytest.raises(
        EventStoreError,
        match=r"Fixed-offset datetime\.timezone \(America/New_York\) is not supported",
    ):
        store.add(
            Event(
                uid="period-end-fixed",
                summary="Period End Fixed",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
                dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=NY_TZ),
                rdate=[
                    Period(
                        start=datetime.datetime(2026, 5, 3, 9, 0, tzinfo=NY_TZ),
                        end=datetime.datetime(2026, 5, 3, 10, 0, tzinfo=colliding_tz),
                    )
                ],
            )
        )
    assert not calendar.events
    assert not calendar.timezones


@pytest.mark.parametrize(
    "tz_id",
    ["", "   ", "Bad\r\nSUMMARY:INJECTED"],
    ids=["empty", "whitespace", "control_chars"],
)
def test_invalid_tzid_ics_timezone_rejected(
    calendar: Calendar,
    store: EventStore,
    tz_id: str,
) -> None:
    """An IcsTimezoneInfo with an empty, blank, or control-char TZID raises EventStoreError."""
    ics_tz = IcsTimezoneInfo.from_timezone(_custom_timezone(tz_id=tz_id))
    with pytest.raises(
        EventStoreError,
        match=r"TZID cannot be empty or contain control characters",
    ):
        store.add(
            Event(
                uid="invalid-tzid",
                summary="Invalid TZID",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=ics_tz),
                dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=ics_tz),
            )
        )
    assert not calendar.events
    assert not calendar.timezones


def test_unknown_tzinfo_rejected_with_store_error(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """A non-fixed-offset tzinfo missing from TZif raises EventStoreError."""

    class _UnknownTz(datetime.tzinfo):
        def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta:
            return datetime.timedelta(hours=2)

        def dst(self, dt: datetime.datetime | None) -> datetime.timedelta:
            return datetime.timedelta(0)

        def tzname(self, dt: datetime.datetime | None) -> str:
            return "Unknown/Zone"

        def __str__(self) -> str:
            return "Unknown/Zone"

    tz = _UnknownTz()
    with pytest.raises(
        EventStoreError,
        match=r"No timezone information available for event: Unknown/Zone",
    ):
        store.add(
            Event(
                uid="unknown-tz",
                summary="Unknown TZ",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=tz),
                dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=tz),
            )
        )
    assert not calendar.events
    assert not calendar.timezones


def test_single_edit_after_recurring_this_and_future_segment_does_not_inherit_earlier_override(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """Editing a recurring THISANDFUTURE segment does not inherit an earlier override."""
    calendar.events.extend(
        [
            Event(
                uid="taf-recurring-seg",
                summary="Master",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            ),
            Event(
                uid="taf-recurring-seg",
                summary="Override 1",
                recurrence_id=RecurrenceId(
                    "20250502T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
                ),
                dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
            ),
            Event(
                uid="taf-recurring-seg",
                summary="Segment 2",
                recurrence_id=RecurrenceId(
                    "20250504T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
                ),
                dtstart=datetime.datetime(2025, 5, 4, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 4, 10, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            ),
        ]
    )

    store.edit(
        "taf-recurring-seg",
        Event(description="Updated day 5"),
        recurrence_id="20250505T090000Z",
        recurrence_range=Range.NONE,
    )

    assert [
        (ev.start_datetime.day, ev.start_datetime.hour, ev.summary, ev.description)
        for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        (1, 9, "Master", None),
        (2, 10, "Override 1", None),
        (3, 10, "Override 1", None),
        (4, 9, "Segment 2", None),
        (5, 9, "Segment 2", "Updated day 5"),
        (6, 9, "Segment 2", None),
    ]


def test_active_this_and_future_override_stops_at_intervening_recurring_segment() -> (
    None
):
    """A recurring THISANDFUTURE segment supersedes earlier non-recurring overrides."""
    master = Event(
        uid="taf-intervening",
        summary="Master",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=6"),
    )
    override = Event(
        uid="taf-intervening",
        summary="Override 1",
        recurrence_id=RecurrenceId(
            "20250502T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
        ),
        dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
    )
    recurring_seg = Event(
        uid="taf-intervening",
        summary="Segment 2",
        recurrence_id=RecurrenceId(
            "20250504T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
        ),
        dtstart=datetime.datetime(2025, 5, 4, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 4, 10, 0, tzinfo=datetime.UTC),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
    )
    items = [master, override, recurring_seg]

    before_seg = active_this_and_future_override(
        items, master, datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC)
    )
    assert before_seg is not None
    assert before_seg[0] is override
    assert (
        active_this_and_future_override(
            items, master, datetime.datetime(2025, 5, 4, 9, 0, tzinfo=datetime.UTC)
        )
        is None
    )
    assert (
        active_this_and_future_override(
            items, master, datetime.datetime(2025, 5, 5, 9, 0, tzinfo=datetime.UTC)
        )
        is None
    )


def test_active_this_and_future_override_respects_recurring_sequence_tiebreak() -> None:
    """A higher-SEQUENCE recurring THISANDFUTURE segment wins over a same-bound override."""
    master = Event(
        uid="taf-seq-tie",
        summary="Master",
        dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
    )
    override = Event(
        uid="taf-seq-tie",
        summary="Stale Override",
        sequence=1,
        recurrence_id=RecurrenceId(
            "20250503T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
        ),
        dtstart=datetime.datetime(2025, 5, 3, 10, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 3, 11, 0, tzinfo=datetime.UTC),
    )
    recurring_seg = Event(
        uid="taf-seq-tie",
        summary="Newer Segment",
        sequence=2,
        recurrence_id=RecurrenceId(
            "20250503T090000Z", tzinfo=datetime.UTC, range=Range.THIS_AND_FUTURE
        ),
        dtstart=datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC),
        dtend=datetime.datetime(2025, 5, 3, 10, 0, tzinfo=datetime.UTC),
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
    )
    items = [master, override, recurring_seg]

    assert (
        active_this_and_future_override(
            items, master, datetime.datetime(2025, 5, 3, 9, 0, tzinfo=datetime.UTC)
        )
        is None
    )
    assert (
        active_this_and_future_override(
            items, master, datetime.datetime(2025, 5, 4, 9, 0, tzinfo=datetime.UTC)
        )
        is None
    )


@pytest.mark.parametrize(
    ("master_start", "rid", "ov_start", "before", "at", "after"),
    [
        (
            datetime.date(2025, 5, 1),
            RecurrenceId("20250503", range=Range.THIS_AND_FUTURE),
            datetime.date(2025, 5, 3),
            datetime.date(2025, 5, 2),
            datetime.date(2025, 5, 3),
            datetime.date(2025, 5, 4),
        ),
        (
            datetime.datetime(2025, 5, 1, 9, 0),
            RecurrenceId("20250503T090000", range=Range.THIS_AND_FUTURE),
            datetime.datetime(2025, 5, 3, 9, 0),
            datetime.datetime(2025, 5, 2, 9, 0),
            datetime.datetime(2025, 5, 3, 9, 0),
            datetime.datetime(2025, 5, 4, 9, 0),
        ),
        (
            datetime.datetime(
                2025, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            RecurrenceId(
                "20250503T090000",
                tzinfo=zoneinfo.ZoneInfo("America/New_York"),
                range=Range.THIS_AND_FUTURE,
            ),
            datetime.datetime(2025, 5, 3, 13, 0, tzinfo=datetime.UTC),
            datetime.datetime(2025, 5, 3, 12, 59, tzinfo=datetime.UTC),
            datetime.datetime(2025, 5, 3, 13, 0, tzinfo=datetime.UTC),
            datetime.datetime(2025, 5, 3, 13, 1, tzinfo=datetime.UTC),
        ),
    ],
    ids=["date", "floating", "zoned"],
)
def test_active_this_and_future_override_bound_comparison_kinds(
    master_start: datetime.date | datetime.datetime,
    rid: RecurrenceId,
    ov_start: datetime.date | datetime.datetime,
    before: datetime.date | datetime.datetime,
    at: datetime.date | datetime.datetime,
    after: datetime.date | datetime.datetime,
) -> None:
    """Active THISANDFUTURE lookup compares resolved bounds across date, floating, and zoned series."""
    master = Event(
        uid="taf-kinds",
        summary="Master",
        dtstart=master_start,
        rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
    )
    override = Event(
        uid="taf-kinds",
        summary="Override",
        recurrence_id=rid,
        dtstart=ov_start,
    )
    items = [master, override]

    assert active_this_and_future_override(items, master, before) is None
    at_result = active_this_and_future_override(items, master, at)
    assert at_result is not None
    assert at_result[0] is override
    after_result = active_this_and_future_override(items, master, after)
    assert after_result is not None
    assert after_result[0] is override


def test_this_and_future_split_preserves_patch_related_to(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE edit with related_to keeps typed RelatedTo instances."""
    store.add(
        Event(
            uid="seg-1",
            summary="Phase 1",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 9, 30),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    store.edit(
        "seg-1",
        Event(
            uid="seg-2",
            summary="Phase 2",
            related_to=[RelatedTo(uid="parent-1", reltype=RelationshipType.PARENT)],
        ),
        recurrence_id="20250503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    by_uid = {e.uid: e for e in calendar.events}
    assert by_uid["seg-1"].related_to == [
        RelatedTo(uid="seg-2", reltype=RelationshipType.NEXT)
    ]
    assert by_uid["seg-2"].related_to == [
        RelatedTo(uid="parent-1", reltype=RelationshipType.PARENT),
        RelatedTo(uid="seg-1", reltype=RelationshipType.FIRST),
    ]
    assert [(e.summary, e.dtstart) for e in calendar.timeline] == [
        ("Phase 1", datetime.datetime(2025, 5, 1, 9, 0)),
        ("Phase 1", datetime.datetime(2025, 5, 2, 9, 0)),
        ("Phase 2", datetime.datetime(2025, 5, 3, 9, 0)),
        ("Phase 2", datetime.datetime(2025, 5, 4, 9, 0)),
    ]


def test_this_and_future_split_inherits_override_nested_models(
    calendar: Calendar,
    store: EventStore,
) -> None:
    """THIS_AND_FUTURE split after a THISANDFUTURE override inherits nested models."""
    alarm = Alarm(
        action="DISPLAY",
        description="Reminder",
        trigger=datetime.timedelta(minutes=-15),
    )
    geo = Geo(lat=37.0, lng=-122.0)
    calendar.events.extend(
        [
            Event(
                uid="taf-nested",
                summary="Master",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
            ),
            Event(
                uid="taf-nested",
                summary="Override",
                recurrence_id=RecurrenceId(
                    "20250502T090000Z",
                    tzinfo=datetime.UTC,
                    range=Range.THIS_AND_FUTURE,
                ),
                dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
                alarm=[alarm],
                geo=geo,
            ),
        ]
    )

    store.edit(
        "taf-nested",
        Event(uid="taf-split", summary="Split"),
        recurrence_id="20250503T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    split = next(e for e in calendar.events if e.uid == "taf-split")
    assert split.alarm == [alarm]
    assert split.geo == geo
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2025-05-01T09:00:00+00:00", "Master"),
        ("2025-05-02T10:00:00+00:00", "Override"),
        ("2025-05-03T10:00:00+00:00", "Split"),
        ("2025-05-04T10:00:00+00:00", "Split"),
    ]


@pytest.mark.parametrize(
    (
        "master_timing",
        "override_timing",
        "expected_split_dtend",
        "expected_split_duration",
        "expected_timeline",
    ),
    [
        pytest.param(
            {"dtend": datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)},
            {"duration": datetime.timedelta(hours=2)},
            None,
            datetime.timedelta(hours=2),
            [
                ("2025-05-01T09:00:00+00:00", "2025-05-01T10:00:00+00:00", "Master"),
                ("2025-05-02T10:00:00+00:00", "2025-05-02T12:00:00+00:00", "Override"),
                ("2025-05-03T10:00:00+00:00", "2025-05-03T12:00:00+00:00", "Split"),
                ("2025-05-04T10:00:00+00:00", "2025-05-04T12:00:00+00:00", "Split"),
            ],
            id="dtend_to_duration",
        ),
        pytest.param(
            {"duration": datetime.timedelta(hours=1)},
            {"dtend": datetime.datetime(2025, 5, 2, 11, 30, tzinfo=datetime.UTC)},
            datetime.datetime(2025, 5, 3, 11, 30, tzinfo=datetime.UTC),
            None,
            [
                ("2025-05-01T09:00:00+00:00", "2025-05-01T10:00:00+00:00", "Master"),
                ("2025-05-02T10:00:00+00:00", "2025-05-02T11:30:00+00:00", "Override"),
                ("2025-05-03T10:00:00+00:00", "2025-05-03T11:30:00+00:00", "Split"),
                ("2025-05-04T10:00:00+00:00", "2025-05-04T11:30:00+00:00", "Split"),
            ],
            id="duration_to_dtend",
        ),
        pytest.param(
            {"duration": datetime.timedelta(hours=1)},
            {"duration": datetime.timedelta(minutes=30)},
            None,
            datetime.timedelta(minutes=30),
            [
                ("2025-05-01T09:00:00+00:00", "2025-05-01T10:00:00+00:00", "Master"),
                ("2025-05-02T10:00:00+00:00", "2025-05-02T10:30:00+00:00", "Override"),
                ("2025-05-03T10:00:00+00:00", "2025-05-03T10:30:00+00:00", "Split"),
                ("2025-05-04T10:00:00+00:00", "2025-05-04T10:30:00+00:00", "Split"),
            ],
            id="duration_to_duration",
        ),
        pytest.param(
            {"dtend": datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)},
            {},
            None,
            None,
            [
                ("2025-05-01T09:00:00+00:00", "2025-05-01T10:00:00+00:00", "Master"),
                ("2025-05-02T10:00:00+00:00", "2025-05-02T10:00:00+00:00", "Override"),
                ("2025-05-03T10:00:00+00:00", "2025-05-03T10:00:00+00:00", "Split"),
                ("2025-05-04T10:00:00+00:00", "2025-05-04T10:00:00+00:00", "Split"),
            ],
            id="dtend_to_implicit_instant",
        ),
    ],
)
def test_this_and_future_split_inherits_event_timing_mode(
    calendar: Calendar,
    store: EventStore,
    master_timing: dict[str, Any],
    override_timing: dict[str, Any],
    expected_split_dtend: datetime.datetime | None,
    expected_split_duration: datetime.timedelta | None,
    expected_timeline: list[tuple[str, str, str]],
) -> None:
    """THIS_AND_FUTURE split preserves an active override's timing field without leaking master's."""
    calendar.events.extend(
        [
            Event(
                uid="taf-timing",
                summary="Master",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
                **master_timing,
            ),
            Event(
                uid="taf-timing",
                summary="Override",
                recurrence_id=RecurrenceId(
                    "20250502T090000Z",
                    tzinfo=datetime.UTC,
                    range=Range.THIS_AND_FUTURE,
                ),
                dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
                **override_timing,
            ),
        ]
    )

    store.edit(
        "taf-timing",
        Event(uid="taf-timing-split", summary="Split"),
        recurrence_id="20250503T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    split = next(e for e in calendar.events if e.uid == "taf-timing-split")
    assert split.dtend == expected_split_dtend
    assert split.duration == expected_split_duration
    assert [
        (ev.start.isoformat(), ev.end.isoformat(), ev.summary)
        for ev in calendar.timeline_tz(datetime.UTC)
    ] == expected_timeline


@pytest.mark.parametrize(
    (
        "master_timing",
        "override_timing",
        "expected_split_due",
        "expected_split_duration",
        "expected_end_iso",
    ),
    [
        pytest.param(
            {"due": datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)},
            {"duration": datetime.timedelta(hours=2)},
            None,
            datetime.timedelta(hours=2),
            "2025-05-03T12:00:00+00:00",
            id="due_to_duration",
        ),
        pytest.param(
            {"duration": datetime.timedelta(hours=1)},
            {"due": datetime.datetime(2025, 5, 2, 11, 30, tzinfo=datetime.UTC)},
            datetime.datetime(2025, 5, 3, 11, 30, tzinfo=datetime.UTC),
            None,
            "2025-05-03T11:30:00+00:00",
            id="duration_to_due",
        ),
    ],
)
def test_this_and_future_split_inherits_todo_timing_mode(
    calendar: Calendar,
    todo_store: TodoStore,
    master_timing: dict[str, Any],
    override_timing: dict[str, Any],
    expected_split_due: datetime.datetime | None,
    expected_split_duration: datetime.timedelta | None,
    expected_end_iso: str,
) -> None:
    """THIS_AND_FUTURE split preserves an active Todo override's due/duration field."""
    calendar.todos.extend(
        [
            Todo(
                uid="taf-todo-timing",
                summary="Master",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
                **master_timing,
            ),
            Todo(
                uid="taf-todo-timing",
                summary="Override",
                recurrence_id=RecurrenceId(
                    "20250502T090000Z",
                    tzinfo=datetime.UTC,
                    range=Range.THIS_AND_FUTURE,
                ),
                dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
                **override_timing,
            ),
        ]
    )

    todo_store.edit(
        "taf-todo-timing",
        Todo(uid="taf-todo-split", summary="Split"),
        recurrence_id="20250503T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )

    split = next(t for t in calendar.todos if t.uid == "taf-todo-split")
    assert split.due == expected_split_due
    assert split.duration == expected_split_duration
    assert split.end is not None
    assert split.end.isoformat() == expected_end_iso
    visible = {
        t.uid: (t.start, t.end)
        for t in todo_store.todo_list(
            datetime.datetime(2025, 5, 3, 12, 0, tzinfo=datetime.UTC)
        )
    }
    start, end = visible["taf-todo-split"]
    assert start is not None
    assert end is not None
    assert (start.isoformat(), end.isoformat()) == (
        "2025-05-03T10:00:00+00:00",
        expected_end_iso,
    )


@pytest.mark.parametrize(
    (
        "master_status",
        "master_completed",
        "override_status",
        "override_completed",
        "patch_status",
        "expected_completed",
    ),
    [
        pytest.param(
            TodoStatus.NEEDS_ACTION,
            None,
            TodoStatus.COMPLETED,
            datetime.datetime(2025, 5, 2, 12, 0, tzinfo=datetime.UTC),
            TodoStatus.IN_PROCESS,
            None,
            id="completed_override_reopened_clears_completed",
        ),
        pytest.param(
            TodoStatus.COMPLETED,
            datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC),
            TodoStatus.NEEDS_ACTION,
            None,
            TodoStatus.COMPLETED,
            datetime.datetime(2025, 5, 3, 15, 0, tzinfo=datetime.UTC),
            id="needs_action_override_completed_sets_timestamp",
        ),
        pytest.param(
            TodoStatus.NEEDS_ACTION,
            None,
            TodoStatus.COMPLETED,
            datetime.datetime(2025, 5, 2, 12, 0, tzinfo=datetime.UTC),
            TodoStatus.COMPLETED,
            datetime.datetime(2025, 5, 2, 12, 0, tzinfo=datetime.UTC),
            id="completed_override_keeps_existing_timestamp",
        ),
    ],
)
def test_single_edit_after_taf_override_todo_status_transitions(
    calendar: Calendar,
    todo_store: TodoStore,
    master_status: TodoStatus,
    master_completed: datetime.datetime | None,
    override_status: TodoStatus,
    override_completed: datetime.datetime | None,
    patch_status: TodoStatus,
    expected_completed: datetime.datetime | None,
) -> None:
    """Range.NONE Todo edit computes status/completed transitions from the active THISANDFUTURE override."""
    calendar.todos.extend(
        [
            Todo(
                uid="taf-todo-status",
                summary="Master",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                due=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
                status=master_status,
                completed=master_completed,
            ),
            Todo(
                uid="taf-todo-status",
                summary="Override",
                recurrence_id=RecurrenceId(
                    "20250502T090000Z",
                    tzinfo=datetime.UTC,
                    range=Range.THIS_AND_FUTURE,
                ),
                dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
                due=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
                status=override_status,
                completed=override_completed,
            ),
        ]
    )
    edit_stamp = datetime.datetime(2025, 5, 3, 15, 0, tzinfo=datetime.UTC)
    todo_store.edit(
        "taf-todo-status",
        Todo(status=patch_status, dtstamp=edit_stamp),
        recurrence_id="20250503T090000Z",
        recurrence_range=Range.NONE,
    )

    single = next(
        t
        for t in calendar.todos
        if t.recurrence_id == "20250503T090000Z"
        and t.recurrence_id.range != Range.THIS_AND_FUTURE
    )
    assert single.status == patch_status
    assert single.completed == expected_completed
    visible = {
        t.start: (t.status, t.completed)
        for t in todo_store.todo_list(
            datetime.datetime(2025, 5, 3, 12, 0, tzinfo=datetime.UTC)
        )
    }
    assert visible[datetime.datetime(2025, 5, 3, 10, 0, tzinfo=datetime.UTC)] == (
        patch_status,
        expected_completed,
    )


@pytest.mark.parametrize(
    (
        "master_sequence",
        "master_created",
        "override_sequence",
        "override_created",
        "expected_sequence",
        "expected_created",
    ),
    [
        pytest.param(
            2,
            datetime.datetime(2025, 4, 1, 8, 0, tzinfo=datetime.UTC),
            5,
            datetime.datetime(2025, 4, 15, 8, 0, tzinfo=datetime.UTC),
            6,
            datetime.datetime(2025, 4, 15, 8, 0, tzinfo=datetime.UTC),
            id="override_higher_sequence_and_created",
        ),
        pytest.param(
            3,
            datetime.datetime(2025, 4, 1, 8, 0, tzinfo=datetime.UTC),
            None,
            None,
            4,
            datetime.datetime(2025, 4, 1, 8, 0, tzinfo=datetime.UTC),
            id="override_missing_sequence_and_created_falls_back_to_master",
        ),
    ],
)
def test_single_edit_after_taf_override_revision_metadata(
    calendar: Calendar,
    store: EventStore,
    master_sequence: int,
    master_created: datetime.datetime,
    override_sequence: int | None,
    override_created: datetime.datetime | None,
    expected_sequence: int,
    expected_created: datetime.datetime,
) -> None:
    """Range.NONE edit keeps CREATED fallback and monotonic SEQUENCE across master and active override."""
    calendar.events.extend(
        [
            Event(
                uid="taf-rev",
                summary="Master",
                dtstart=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
                sequence=master_sequence,
                created=master_created,
            ),
            Event(
                uid="taf-rev",
                summary="Override",
                recurrence_id=RecurrenceId(
                    "20250502T090000Z",
                    tzinfo=datetime.UTC,
                    range=Range.THIS_AND_FUTURE,
                ),
                dtstart=datetime.datetime(2025, 5, 2, 10, 0, tzinfo=datetime.UTC),
                dtend=datetime.datetime(2025, 5, 2, 11, 0, tzinfo=datetime.UTC),
                sequence=override_sequence,
                created=override_created,
            ),
        ]
    )

    store.edit(
        "taf-rev",
        Event(summary="Day 3 Only"),
        recurrence_id="20250503T090000Z",
        recurrence_range=Range.NONE,
    )

    single = next(
        e
        for e in calendar.events
        if e.recurrence_id == "20250503T090000Z"
        and e.recurrence_id.range != Range.THIS_AND_FUTURE
    )
    assert single.sequence == expected_sequence
    assert single.created == expected_created
    assert [
        (ev.start.isoformat(), ev.summary) for ev in calendar.timeline_tz(datetime.UTC)
    ] == [
        ("2025-05-01T09:00:00+00:00", "Master"),
        ("2025-05-02T10:00:00+00:00", "Override"),
        ("2025-05-03T10:00:00+00:00", "Day 3 Only"),
        ("2025-05-04T10:00:00+00:00", "Override"),
    ]


def test_store_dtstamp_factory_monkeypatch(
    calendar: Calendar, store: EventStore
) -> None:
    """Default dtstamp_fn resolves ical.store.dtstamp_factory at revision time."""
    t0 = datetime.datetime(2025, 5, 1, 8, 0, tzinfo=datetime.UTC)
    patched = datetime.datetime(2025, 5, 9, 12, 0, tzinfo=datetime.UTC)
    store.add(
        Event(
            uid="rec-patch",
            summary="Daily",
            dtstart=datetime.datetime(2025, 5, 1, 9, 0),
            dtend=datetime.datetime(2025, 5, 1, 10, 0),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=3"),
            dtstamp=t0,
        )
    )

    with patch("ical.store.dtstamp_factory", return_value=patched):
        store.delete("rec-patch", recurrence_id="20250502T090000")

    event = calendar.events[0]
    assert event.dtstamp == patched
    assert event.last_modified == patched
    assert event.sequence == 1
    assert [ev.start.isoformat() for ev in calendar.timeline] == [
        "2025-05-01T09:00:00",
        "2025-05-03T09:00:00",
    ]
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "DTSTAMP:20250509T120000Z" in ics
    assert "LAST-MODIFIED:20250509T120000Z" in ics


def test_edit_instance_of_unknown_rscale_raises(store: EventStore) -> None:
    """Editing one instance of a series that can't be expanded is an error."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
        )
    )
    with pytest.raises(EventStoreError, match="X-UNKNOWN"):
        store.edit("series", Event(summary="Moved"), recurrence_id="20250324")


def test_delete_instance_of_unknown_rscale_raises(store: EventStore) -> None:
    """Deleting one instance of a series that can't be expanded is an error."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
        )
    )
    with pytest.raises(EventStoreError, match="X-UNKNOWN"):
        store.delete("series", recurrence_id="20250324")


def test_edit_instance_of_hebrew_rscale(calendar: Calendar, store: EventStore) -> None:
    """An instance of a series a calendar system can expand can be edited."""
    store.add(
        Event(
            uid="series",
            summary="Purim",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=HEBREW;FREQ=YEARLY;COUNT=2"),
        )
    )
    store.edit("series", Event(summary="Moved"), recurrence_id="20250314")
    assert [(event.dtstart, event.summary) for event in calendar.timeline] == [
        (datetime.date(2024, 3, 24), "Purim"),
        (datetime.date(2025, 3, 14), "Moved"),
    ]


def test_edit_whole_series_keeps_rscale(calendar: Calendar, store: EventStore) -> None:
    """A whole-series edit keeps the RSCALE rule with its leap month and SKIP."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule(
                "RSCALE=HEBREW;FREQ=YEARLY;BYMONTH=5L;BYMONTHDAY=8;SKIP=FORWARD"
            ),
        )
    )
    store.edit("series", Event(summary="Renamed"))
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "RRULE:FREQ=YEARLY;BYMONTHDAY=8;BYMONTH=5L;RSCALE=HEBREW;SKIP=FORWARD" in ics
    assert "SUMMARY:Renamed" in ics


def test_edit_first_instance_this_and_future_of_unknown_rscale(
    calendar: Calendar, store: EventStore
) -> None:
    """Editing from the first instance onward edits the whole series."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
        )
    )
    store.edit(
        "series",
        Event(summary="Renamed"),
        recurrence_id="20240324",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "SUMMARY:Renamed" in ics
    assert "RRULE:FREQ=YEARLY;RSCALE=X-UNKNOWN" in ics
    assert ics.count("BEGIN:VEVENT") == 1


def test_delete_first_instance_this_and_future_of_unknown_rscale(
    calendar: Calendar, store: EventStore
) -> None:
    """Deleting from the first instance onward deletes the whole series."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
        )
    )
    store.delete(
        "series",
        recurrence_id="20240324",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert "BEGIN:VEVENT" not in IcsCalendarStream.calendar_to_ics(calendar)


def test_edit_later_instance_this_and_future_of_unknown_rscale_raises(
    store: EventStore,
) -> None:
    """A later THISANDFUTURE edit needs expansion, so it is an error."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
        )
    )
    with pytest.raises(EventStoreError, match="X-UNKNOWN"):
        store.edit(
            "series",
            Event(summary="Moved"),
            recurrence_id="20250324",
            recurrence_range=Range.THIS_AND_FUTURE,
        )


UNKNOWN_RSCALE_WITH_EXDATE_ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//EN
BEGIN:VEVENT
UID:series
DTSTAMP:20240101T000000Z
SUMMARY:Yearly
DTSTART;VALUE=DATE:20240324
RRULE:RSCALE=X-UNKNOWN;FREQ=YEARLY
EXDATE;VALUE=DATE:20250324
END:VEVENT
END:VCALENDAR
"""


@pytest.mark.parametrize(
    "calendar",
    [IcsCalendarStream.calendar_from_ics(UNKNOWN_RSCALE_WITH_EXDATE_ICS)],
)
def test_edit_whole_series_of_unknown_rscale_keeps_exdates(
    calendar: Calendar, store: EventStore
) -> None:
    """A series that can't be expanded keeps EXDATE values the store can't judge."""
    store.edit("series", Event(summary="Renamed"))
    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "RRULE:FREQ=YEARLY;RSCALE=X-UNKNOWN" in ics
    assert "EXDATE;VALUE=DATE:20250324" in ics
    assert len(calendar.events) == 1
    assert [(e.dtstart, e.summary) for e in calendar.timeline] == [
        (datetime.date(2024, 3, 24), "Renamed")
    ]


def test_add_override_for_unknown_rscale_master_raises(store: EventStore) -> None:
    """Adding a RECURRENCE-ID override for an unexpandable RSCALE master raises."""
    store.add(
        Event(
            uid="series",
            summary="Yearly",
            dtstart=datetime.date(2024, 3, 24),
            rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
        )
    )
    with pytest.raises(EventStoreError, match="X-UNKNOWN"):
        store.add(
            Event(
                uid="series",
                summary="Moved",
                dtstart=datetime.date(2025, 3, 25),
                recurrence_id=datetime.date(2025, 3, 24),
            )
        )


def test_add_unknown_rscale_master_when_override_exists_raises(
    store: EventStore,
) -> None:
    """Adding an unexpandable RSCALE master when a same-UID override exists raises."""
    store.add(
        Event(
            uid="series",
            summary="Moved",
            dtstart=datetime.date(2025, 3, 25),
            recurrence_id=datetime.date(2025, 3, 24),
        )
    )
    with pytest.raises(EventStoreError, match="X-UNKNOWN"):
        store.add(
            Event(
                uid="series",
                summary="Yearly",
                dtstart=datetime.date(2024, 3, 24),
                rrule=Recur.from_rrule("RSCALE=X-UNKNOWN;FREQ=YEARLY"),
            )
        )


def test_journal_store_add_edit_delete(calendar: Calendar) -> None:
    """JournalStore manages add/edit/delete without synthesizing dtstart."""
    journal_store = JournalStore(calendar)
    added = journal_store.add(
        Journal(uid="j-1", summary="Initial", description=["Line 1"])
    )
    assert added.dtstart is None
    assert added.created == added.dtstamp
    assert added.sequence == 0
    assert not calendar.timezones

    journal_store.edit(
        "j-1",
        Journal(
            summary="Updated",
            description=["Line 1", "Line 2"],
            status=JournalStatus.FINAL,
        ),
    )
    updated = calendar.journal[0]
    assert updated.summary == "Updated"
    assert updated.description == ["Line 1", "Line 2"]
    assert updated.status == JournalStatus.FINAL
    assert updated.sequence == 1

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert roundtripped.journal[0].summary == "Updated"
    assert roundtripped.journal[0].description == ["Line 1", "Line 2"]
    assert roundtripped.journal[0].dtstart is None

    journal_store.delete("j-1")
    assert calendar.journal == []


def test_journal_store_missing_uid_raises(calendar: Calendar) -> None:
    """JournalStore raises JournalStoreError when editing or deleting an unknown UID."""
    journal_store = JournalStore(calendar)
    with pytest.raises(JournalStoreError, match="No existing"):
        journal_store.edit("missing", Journal(summary="Nope"))
    with pytest.raises(JournalStoreError, match="No existing"):
        journal_store.delete("missing")


def test_journal_store_timezone_collection(calendar: Calendar) -> None:
    """JournalStore collects TZIDs from dtstart, rdate, exdate, and custom IcsTimezoneInfo."""
    chi = zoneinfo.ZoneInfo("America/Chicago")
    ics_tz = IcsTimezoneInfo.from_timezone(_custom_timezone(tz_id="Custom/Journal"))
    journal_store = JournalStore(calendar)
    journal_store.add(
        Journal(
            uid="j-tz",
            summary="Zoned note",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            rdate=[
                Period(
                    start=datetime.datetime(2026, 5, 3, 9, 0, tzinfo=TZ),
                    end=datetime.datetime(2026, 5, 3, 10, 0, tzinfo=TZ),
                )
            ],
            exdate=[datetime.datetime(2026, 5, 2, 9, 0, tzinfo=chi)],
        )
    )
    journal_store.add(
        Journal(
            uid="j-custom",
            summary="Custom TZ note",
            dtstart=datetime.datetime(2026, 5, 4, 9, 0, tzinfo=ics_tz),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == [
        "America/New_York",
        "America/Los_Angeles",
        "America/Chicago",
        "Custom/Journal",
    ]


def test_journal_store_rejects_fixed_offset_atomically(calendar: Calendar) -> None:
    """JournalStore rejects non-UTC fixed-offset datetime.timezone without mutating calendar."""
    fixed_tz = datetime.timezone(datetime.timedelta(hours=-5))
    journal_store = JournalStore(calendar)
    with pytest.raises(
        JournalStoreError,
        match=r"Fixed-offset datetime\.timezone \(UTC-05:00\) is not supported",
    ):
        journal_store.add(
            Journal(
                uid="j-fixed",
                summary="Bad",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=fixed_tz),
            )
        )
    assert calendar.journal == []
    assert calendar.timezones == []


def test_journal_store_recurring_edits_and_delete(calendar: Calendar) -> None:
    """JournalStore supports single-instance, THIS_AND_FUTURE, and whole-series operations."""
    journal_store = JournalStore(calendar)
    journal_store.add(
        Journal(
            uid="j-rec",
            summary="Daily log",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    journal_store.edit(
        "j-rec",
        Journal(
            summary="Day 2 special",
            dtstart=datetime.datetime(2026, 5, 2, 11, 0, tzinfo=NY_TZ),
        ),
        recurrence_id="TZID=America/New_York:20260502T090000",
        recurrence_range=Range.NONE,
    )
    journal_store.edit(
        "j-rec",
        Journal(
            uid="j-rec-part2",
            summary="Later log",
            dtstart=datetime.datetime(2026, 5, 3, 10, 0, tzinfo=NY_TZ),
        ),
        recurrence_id="TZID=America/New_York:20260503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    entries = list(generic_timeline(calendar.journal, NY_TZ))
    assert [(e.dtstart, e.summary) for e in entries] == [
        (datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ), "Daily log"),
        (datetime.datetime(2026, 5, 2, 11, 0, tzinfo=NY_TZ), "Day 2 special"),
        (datetime.datetime(2026, 5, 3, 10, 0, tzinfo=NY_TZ), "Later log"),
        (datetime.datetime(2026, 5, 4, 10, 0, tzinfo=NY_TZ), "Later log"),
    ]
    journal_store.delete("j-rec")
    assert [j.uid for j in calendar.journal] == ["j-rec-part2"]
    journal_store.delete("j-rec-part2")
    assert calendar.journal == []


def test_journal_store_delete_single_and_this_and_future(calendar: Calendar) -> None:
    """JournalStore supports single-instance and THIS_AND_FUTURE deletes."""
    journal_store = JournalStore(calendar)
    journal_store.add(
        Journal(
            uid="j-del",
            summary="Daily log",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    journal_store.delete(
        "j-del",
        recurrence_id="TZID=America/New_York:20260502T090000",
        recurrence_range=Range.NONE,
    )
    journal_store.delete(
        "j-del",
        recurrence_id="TZID=America/New_York:20260503T090000",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    entries = list(generic_timeline(calendar.journal, NY_TZ))
    assert [e.dtstart for e in entries] == [
        datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ)
    ]


def test_store_edit_prunes_unused_vtimezone_to_utc(
    calendar: Calendar, store: EventStore
) -> None:
    """Editing an event from America/New_York to UTC prunes the orphaned VTIMEZONE."""
    ev = store.add(
        Event(
            uid="ev-ny",
            summary="Meeting",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=NY_TZ),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]

    store.edit(
        ev.uid,
        Event(
            dtstart=datetime.datetime(2026, 5, 1, 13, 0, tzinfo=datetime.UTC),
            dtend=datetime.datetime(2026, 5, 1, 14, 0, tzinfo=datetime.UTC),
        ),
    )
    assert calendar.timezones == []
    assert "VTIMEZONE" not in IcsCalendarStream.calendar_to_ics(calendar)


def test_store_delete_prunes_unused_vtimezone(
    calendar: Calendar, store: EventStore
) -> None:
    """Deleting the last event referencing a TZID prunes its VTIMEZONE."""
    ev = store.add(
        Event(
            uid="ev-del",
            summary="Temp",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=NY_TZ),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]
    store.delete(ev.uid)
    assert calendar.timezones == []


def test_store_delete_keeps_vtimezone_referenced_by_journal_or_todo(
    calendar: Calendar, store: EventStore, todo_store: TodoStore
) -> None:
    """Deleting an event keeps a VTIMEZONE still referenced by a Todo or Journal."""
    ev = store.add(
        Event(
            uid="ev-shared-tz",
            summary="Shared",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=NY_TZ),
        )
    )
    calendar.journal.append(
        Journal(
            uid="jr-shared-tz",
            summary="Note",
            dtstart=datetime.datetime(2026, 5, 2, 9, 0, tzinfo=NY_TZ),
        )
    )
    store.delete(ev.uid)
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]

    td = todo_store.add(
        Todo(
            uid="td-shared-tz",
            summary="Task",
            due=datetime.datetime(2026, 5, 3, 9, 0, tzinfo=NY_TZ),
        )
    )
    calendar.journal.clear()
    todo_store.edit(td.uid, Todo(summary="Updated task"))
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]

    todo_store.delete(td.uid)
    assert calendar.timezones == []


def test_store_pruning_keeps_all_referenced_component_and_extra_tzids(
    calendar: Calendar, store: EventStore
) -> None:
    """Pruning on delete keeps TZIDs across Event/Todo/Journal fields, X-WR-TIMEZONE, and extras."""

    def _tz_extra(name: str, tzid: str) -> ExtraProperty:
        return ExtraProperty(
            name=name,
            value="20260501T090000",
            params=[ExtraPropertyParameter(name="TZID", values=[tzid])],
        )

    ny, la, chi, den, phx, london, paris = (
        zoneinfo.ZoneInfo(z)
        for z in (
            "America/New_York",
            "America/Los_Angeles",
            "America/Chicago",
            "America/Denver",
            "America/Phoenix",
            "Europe/London",
            "Europe/Paris",
        )
    )
    custom_tz = _custom_timezone(tz_id="Custom/Keep")
    calendar.x_wr_timezone = "America/New_York"
    calendar.timezones.extend(
        [
            *(
                Timezone.from_tzif(z)
                for z in (
                    "America/New_York",
                    "America/Los_Angeles",
                    "America/Chicago",
                    "America/Denver",
                    "America/Phoenix",
                    "Europe/London",
                    "Europe/Paris",
                    "Europe/Berlin",
                    "Europe/Rome",
                    "Europe/Madrid",
                    "Asia/Tokyo",
                    "Australia/Sydney",
                    "Pacific/Auckland",
                )
            ),
            custom_tz,
        ]
    )
    calendar.extras.append(_tz_extra("x-cal", "Europe/Berlin"))
    calendar.extra_components.append(
        ExtraComponent(
            name="x-custom",
            components=[
                ExtraComponent(
                    name="x-nested",
                    properties=[_tz_extra("dtstart", "Europe/Rome")],
                )
            ],
        )
    )
    calendar.events.extend(
        [
            Event(
                uid="ev-del-trigger",
                dtstart=datetime.datetime(
                    2026, 5, 1, 9, 0, tzinfo=zoneinfo.ZoneInfo("Pacific/Auckland")
                ),
                rdate=[
                    datetime.datetime(
                        2026, 5, idx + 2, 9, 0, tzinfo=zoneinfo.ZoneInfo(z)
                    )
                    for idx, z in enumerate(
                        (
                            "America/New_York",
                            "America/Los_Angeles",
                            "America/Chicago",
                            "America/Denver",
                            "America/Phoenix",
                            "Europe/London",
                            "Europe/Paris",
                            "Europe/Berlin",
                            "Europe/Rome",
                            "Europe/Madrid",
                            "Asia/Tokyo",
                            "Australia/Sydney",
                        )
                    )
                ]
                + [
                    datetime.datetime(
                        2026,
                        5,
                        20,
                        9,
                        0,
                        tzinfo=IcsTimezoneInfo.from_timezone(custom_tz),
                    )
                ],
            ),
            Event(
                uid="ev-keep",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=la),
                dtend=datetime.datetime(2026, 5, 1, 12, 0, tzinfo=chi),
                rdate=[
                    Period(
                        start=datetime.datetime(2026, 5, 2, 9, 0, tzinfo=den),
                        end=datetime.datetime(2026, 5, 2, 10, 0, tzinfo=den),
                    )
                ],
                exdate=[datetime.datetime(2026, 5, 3, 9, 0, tzinfo=phx)],
                alarm=[
                    Alarm(
                        action="DISPLAY",
                        description="Ping",
                        trigger=datetime.timedelta(minutes=-5),
                        extras=[_tz_extra("x-ev-alarm", "Europe/Madrid")],
                    )
                ],
                locations=[
                    Location(
                        uid="loc-1",
                        extras=[_tz_extra("x-loc", "Asia/Tokyo")],
                    )
                ],
            ),
        ]
    )
    calendar.todos.append(
        Todo(
            uid="td-keep",
            due=datetime.datetime(2026, 5, 5, 9, 0, tzinfo=london),
            alarms=[
                Alarm(
                    action="DISPLAY",
                    description="Due",
                    trigger=datetime.timedelta(minutes=-5),
                    extras=[_tz_extra("x-td-alarm", "Australia/Sydney")],
                )
            ],
        )
    )
    calendar.journal.append(
        Journal(
            uid="jr-keep",
            dtstart=datetime.datetime(
                2026, 5, 6, 9, 0, tzinfo=IcsTimezoneInfo.from_timezone(custom_tz)
            ),
            recurrence_id=RecurrenceId.from_value(
                datetime.datetime(2026, 5, 6, 9, 0, tzinfo=paris)
            ),
            rdate=[datetime.datetime(2026, 5, 7, 9, 0, tzinfo=ny)],
            extras=[_tz_extra("x-jr", "Europe/Berlin")],
        )
    )
    calendar.freebusy.append(
        FreeBusy(
            uid="fb-keep",
            extras=[_tz_extra("x-fb", "Europe/Rome")],
            locations=[
                Location(
                    uid="loc-2",
                    extras=[_tz_extra("x-fb-loc", "Asia/Tokyo")],
                )
            ],
        )
    )
    store.delete("ev-del-trigger")
    assert [tz.tz_id for tz in calendar.timezones] == [
        "America/New_York",
        "America/Los_Angeles",
        "America/Chicago",
        "America/Denver",
        "America/Phoenix",
        "Europe/London",
        "Europe/Paris",
        "Europe/Berlin",
        "Europe/Rome",
        "Europe/Madrid",
        "Asia/Tokyo",
        "Australia/Sydney",
        "Custom/Keep",
    ]


def test_store_pruning_ignores_utc_naive_and_colliding_fixed_offset(
    calendar: Calendar, store: EventStore
) -> None:
    """Pruning does not treat UTC, naive, or colliding fixed-offset tzinfo as TZID refs."""
    colliding = datetime.timezone(datetime.timedelta(hours=-5), name="America/New_York")
    store.add(
        Event(
            uid="ev-del-ny",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
        )
    )
    calendar.events.extend(
        [
            Event(
                uid="ev-utc",
                dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC),
            ),
            Event(uid="ev-naive", dtstart=datetime.datetime(2026, 5, 1, 10, 0)),
            Event(
                uid="ev-fixed",
                dtstart=datetime.datetime(2026, 5, 1, 11, 0, tzinfo=colliding),
            ),
        ]
    )
    store.delete("ev-del-ny")
    assert calendar.timezones == []


def test_store_edit_and_delete_preserve_unrelated_preexisting_vtimezone(
    calendar: Calendar, store: EventStore
) -> None:
    """Scoped pruning does not remove unrelated pre-existing VTIMEZONEs."""
    calendar.timezones.append(Timezone.from_tzif("Europe/London"))
    ev = store.add(
        Event(
            uid="ev-ny-only",
            summary="Before",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=NY_TZ),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=NY_TZ),
        )
    )
    store.edit(ev.uid, Event(summary="After"))
    assert [tz.tz_id for tz in calendar.timezones] == [
        "Europe/London",
        "America/New_York",
    ]
    store.delete(ev.uid)
    assert [tz.tz_id for tz in calendar.timezones] == ["Europe/London"]


def test_store_delete_cascade_prunes_child_only_vtimezone(
    calendar: Calendar, todo_store: TodoStore
) -> None:
    """Cascade-deleting a child todo prunes a VTIMEZONE referenced only by that child."""
    parent = todo_store.add(
        Todo(uid="parent-tz", summary="Parent", due=datetime.datetime(2026, 5, 1, 9, 0))
    )
    todo_store.add(
        Todo(
            uid="child-tz",
            summary="Child",
            due=datetime.datetime(2026, 5, 2, 9, 0, tzinfo=NY_TZ),
            related_to=[RelatedTo(uid=parent.uid, reltype=RelationshipType.PARENT)],
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]
    todo_store.delete(parent.uid)
    assert calendar.todos == []
    assert calendar.timezones == []


def test_store_failed_edit_and_delete_do_not_prune_timezones(
    calendar: Calendar, store: EventStore
) -> None:
    """Failed edit/delete operations leave pre-existing calendar.timezones untouched."""
    calendar.timezones.append(Timezone.from_tzif("Europe/London"))
    with pytest.raises(EventStoreError, match="No existing"):
        store.edit("missing", Event(summary="Nope"))
    with pytest.raises(EventStoreError, match="No existing"):
        store.delete("missing")
    assert [tz.tz_id for tz in calendar.timezones] == ["Europe/London"]


def test_store_add_does_not_prune_existing_timezones(
    calendar: Calendar, store: EventStore
) -> None:
    """Adding an item preserves pre-existing unrelated VTIMEZONEs."""
    calendar.timezones.append(Timezone.from_tzif("Europe/London"))
    store.add(
        Event(
            uid="ev-utc-add",
            summary="UTC event",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=datetime.UTC),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Europe/London"]


def test_store_tracks_reassigned_calendar_timezones(
    calendar: Calendar, store: EventStore
) -> None:
    """Store reads calendar.timezones dynamically even if the list is reassigned."""
    calendar.timezones = []
    ics_tz = IcsTimezoneInfo.from_timezone(_custom_timezone(tz_id="Custom/Reassigned"))
    store.add(
        Event(
            uid="ev-reassigned",
            summary="Custom TZ",
            dtstart=datetime.datetime(2026, 5, 1, 9, 0, tzinfo=ics_tz),
            dtend=datetime.datetime(2026, 5, 1, 10, 0, tzinfo=ics_tz),
        )
    )
    assert [tz.tz_id for tz in calendar.timezones] == ["Custom/Reassigned"]
    store.delete("ev-reassigned")
    assert calendar.timezones == []


def test_todo_store_synthesize_dtstart_false_undated(calendar: Calendar) -> None:
    """synthesize_dtstart=False preserves undated VTODOs without synthesizing DTSTART."""
    fixed_tz = datetime.timezone(datetime.timedelta(hours=-5))
    todo_store = TodoStore(calendar, tzinfo=fixed_tz, synthesize_dtstart=False)
    added = todo_store.add(Todo(summary="Buy milk"))
    assert added.dtstart is None
    assert added.due is None
    assert added.created == added.dtstamp
    assert added.sequence == 0
    assert not calendar.timezones

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "DTSTART" not in ics
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert roundtripped.todos[0].dtstart is None
    listed = list(todo_store.todo_list())
    assert [t.uid for t in listed] == [added.uid]
    assert listed[0].dtstart is None


def test_todo_store_synthesize_dtstart_false_due_only(calendar: Calendar) -> None:
    """synthesize_dtstart=False preserves DUE-only VTODOs and still registers due TZID."""
    due = datetime.datetime(2026, 5, 10, 17, 0, tzinfo=NY_TZ)
    todo_store = TodoStore(calendar, synthesize_dtstart=False)
    added = todo_store.add(Todo(summary="File report", due=due))
    assert added.dtstart is None
    assert added.due == due
    assert [tz.tz_id for tz in calendar.timezones] == ["America/New_York"]

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    vtodo_block = ics.split("BEGIN:VTODO", 1)[1].split("END:VTODO", 1)[0]
    assert "DTSTART" not in vtodo_block
    assert "DUE;TZID=America/New_York:20260510T170000" in vtodo_block
    roundtripped = IcsCalendarStream.calendar_from_ics(ics)
    assert roundtripped.todos[0].dtstart is None
    assert roundtripped.todos[0].due == due


def test_todo_store_synthesize_dtstart_default_synthesizes_from_due(
    calendar: Calendar,
) -> None:
    """Default TodoStore still synthesizes dtstart = due - 1 day for DUE-only todos."""
    due = datetime.datetime(2026, 5, 10, 17, 0, tzinfo=NY_TZ)
    todo_store = TodoStore(calendar)
    added = todo_store.add(Todo(summary="File report", due=due))
    assert added.dtstart == datetime.datetime(2026, 5, 9, 17, 0, tzinfo=NY_TZ)


def test_todo_store_synthesize_dtstart_false_completed_sets_completed(
    calendar: Calendar,
) -> None:
    """synthesize_dtstart=False still assigns completed timestamp for completed todos."""
    todo_store = TodoStore(calendar, synthesize_dtstart=False)
    added = todo_store.add(Todo(summary="Done task", status=TodoStatus.COMPLETED))
    assert added.dtstart is None
    assert added.completed == added.dtstamp
