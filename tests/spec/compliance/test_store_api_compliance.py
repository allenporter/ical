"""Behavioral & invariant compliance tests for Store, Journal, Todo, Event, and FreeBusy APIs.

Exercises `JournalStore`, `TodoStore.todo_list`, `Todo.is_due`, and component
temporal/recurrence properties (`start_datetime`, `end_datetime`, `timespan`,
`recurring`, `Timespan.of`, `JournalStatus`, `EventStatus`) with round-trip
and wire invariant verification.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event, EventStatus
from ical.exceptions import JournalStoreError
from ical.freebusy import FreeBusy
from ical.journal import Journal, JournalStatus
from ical.store import JournalStore, TodoStore
from ical.timeline import generic_timeline
from ical.timespan import Timespan
from ical.todo import Todo, TodoStatus
from ical.types import Range, Recur

from ..checks.wire import (
    WirePair,
    wire_vjournal_structural_validity,
    wire_vtimezone_internal_validity,
)

_NY = ZoneInfo("America/New_York")
_UTC = datetime.UTC
_FIXED_NOW = datetime.datetime(2026, 6, 1, 12, 0, tzinfo=_UTC)


def _fixed_dtstamp() -> datetime.datetime:
    return _FIXED_NOW


# ---------------------------------------------------------------------------
# JournalStore lifecycle & round-trip invariants
# ---------------------------------------------------------------------------


def test_journal_store_add_edit_delete_round_trip() -> None:
    """`JournalStore` manages timestamps, sequence, VTIMEZONEs, and `.ics` round-trip."""
    cal = Calendar()
    store = JournalStore(cal, dtstamp_fn=_fixed_dtstamp)

    added = store.add(
        Journal(
            summary="Daily log",
            start=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_NY),
            status=JournalStatus.DRAFT,
            dtstamp=_FIXED_NOW,
        )
    )
    assert added.uid is not None
    assert added.created == _FIXED_NOW
    assert added.sequence == 0
    assert any(tz.tz_id == "America/New_York" for tz in cal.timezones)

    ics = IcsCalendarStream.calendar_to_ics(cal)
    pair = WirePair(ics_before=ics, ics_after=ics)
    assert wire_vtimezone_internal_validity(pair) == []
    assert wire_vjournal_structural_validity(pair) == []
    reparsed = IcsCalendarStream.calendar_from_ics(ics)
    assert len(reparsed.journal) == 1
    assert reparsed.journal[0].summary == "Daily log"
    assert reparsed.journal[0].status == JournalStatus.DRAFT

    store.edit(
        added.uid,
        Journal(
            summary="Finalized log",
            status=JournalStatus.FINAL,
            dtstamp=_FIXED_NOW,
        ),
    )
    assert len(cal.journal) == 1
    edited = cal.journal[0]
    assert edited.uid == added.uid
    assert edited.summary == "Finalized log"
    assert edited.status == JournalStatus.FINAL
    assert edited.sequence == 1
    assert edited.last_modified == _FIXED_NOW

    store.delete(added.uid)
    assert cal.journal == []
    assert cal.timezones == []


def test_journal_store_recurring_override_and_delete() -> None:
    """`JournalStore` handles recurring series edits (Range.NONE) and single/future deletes."""
    cal = Calendar()
    store = JournalStore(cal, dtstamp_fn=_fixed_dtstamp)

    master = store.add(
        Journal(
            summary="Standup notes",
            start=datetime.date(2026, 6, 1),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
            status=JournalStatus.FINAL,
        )
    )
    assert master.recurring is True
    assert master.uid is not None
    assert [j.start for j in generic_timeline(cal.journal, _UTC)] == [
        datetime.date(2026, 6, 1),
        datetime.date(2026, 6, 2),
        datetime.date(2026, 6, 3),
        datetime.date(2026, 6, 4),
    ]

    # Single-instance override forks a RECURRENCE-ID component without mutating siblings.
    store.edit(
        master.uid,
        Journal(summary="Retro notes"),
        recurrence_id="20260602",
        recurrence_range=Range.NONE,
    )
    summaries_by_date = {
        j.start: j.summary for j in generic_timeline(cal.journal, _UTC)
    }
    assert summaries_by_date == {
        datetime.date(2026, 6, 1): "Standup notes",
        datetime.date(2026, 6, 2): "Retro notes",
        datetime.date(2026, 6, 3): "Standup notes",
        datetime.date(2026, 6, 4): "Standup notes",
    }

    # Delete a single instance (2026-06-03) and then THIS_AND_FUTURE from 2026-06-04.
    store.delete(master.uid, recurrence_id="20260603", recurrence_range=Range.NONE)
    assert [j.start for j in generic_timeline(cal.journal, _UTC)] == [
        datetime.date(2026, 6, 1),
        datetime.date(2026, 6, 2),
        datetime.date(2026, 6, 4),
    ]

    store.delete(
        master.uid,
        recurrence_id="20260604",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert [j.start for j in generic_timeline(cal.journal, _UTC)] == [
        datetime.date(2026, 6, 1),
        datetime.date(2026, 6, 2),
    ]


def test_journal_store_error_is_atomic() -> None:
    """Failed `JournalStore` edit/delete raises `JournalStoreError` without mutating state."""
    cal = Calendar()
    store = JournalStore(cal, dtstamp_fn=_fixed_dtstamp)
    added = store.add(
        Journal(
            summary="Immutable",
            start=datetime.date(2026, 6, 1),
            status=JournalStatus.CANCELLED,
        )
    )
    before = IcsCalendarStream.calendar_to_ics(cal)

    with pytest.raises(JournalStoreError):
        store.edit("nonexistent-uid", Journal(summary="Should fail"))
    with pytest.raises(JournalStoreError):
        store.delete("nonexistent-uid")

    assert IcsCalendarStream.calendar_to_ics(cal) == before
    assert cal.journal[0].uid == added.uid


# ---------------------------------------------------------------------------
# Journal temporal & recurrence properties
# ---------------------------------------------------------------------------


def test_journal_temporal_and_recurring_properties() -> None:
    """`Journal.start_datetime`, `timespan`, and `recurring` reflect start type and rules."""
    aware_start = datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_NY)
    dt_journal = Journal(summary="Timed", start=aware_start)
    assert dt_journal.start_datetime == datetime.datetime(
        2026, 6, 1, 13, 0, tzinfo=_UTC
    )
    assert dt_journal.timespan == Timespan.of(
        aware_start, aware_start + datetime.timedelta(hours=1), _NY
    )
    assert dt_journal.recurring is False

    date_journal = Journal(
        summary="All-day",
        start=datetime.date(2026, 6, 1),
        rdate=[datetime.date(2026, 6, 8)],
    )
    assert date_journal.recurring is True
    assert (
        date_journal.timespan.end - date_journal.timespan.start
        == datetime.timedelta(days=1)
    )

    undated = Journal(summary="No start")
    with pytest.raises(AttributeError):
        _ = undated.start_datetime


# ---------------------------------------------------------------------------
# TodoStore.todo_list & Todo.is_due & Todo temporal properties
# ---------------------------------------------------------------------------


def test_todo_store_todo_list_expands_recurring_and_overrides() -> None:
    """`TodoStore.todo_list(dtstart=...)` expands recurring todos and honors overrides/EXDATE."""
    cal = Calendar()
    store = TodoStore(cal, tzinfo=_UTC, dtstamp_fn=_fixed_dtstamp)

    master = store.add(
        Todo(
            summary="Pay bill",
            dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
            due=datetime.datetime(2026, 6, 1, 17, 0, tzinfo=_UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
            status=TodoStatus.NEEDS_ACTION,
        )
    )
    assert master.uid is not None
    assert master.recurring is True

    store.edit(
        master.uid,
        Todo(summary="Pay utility bill"),
        recurrence_id="20260602T090000Z",
        recurrence_range=Range.NONE,
    )
    store.delete(
        master.uid,
        recurrence_id="20260603T090000Z",
        recurrence_range=Range.NONE,
    )

    # TodoStore.todo_list(dtstart=...) yields the latest occurrence starting at
    # or before `dtstart` per UID, honoring RECURRENCE-ID overrides and EXDATEs.
    at_day1 = list(
        store.todo_list(dtstart=datetime.datetime(2026, 6, 1, 12, 0, tzinfo=_UTC))
    )
    assert [(t.dtstart, t.summary) for t in at_day1] == [
        (datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC), "Pay bill"),
    ]

    at_day2 = list(
        store.todo_list(dtstart=datetime.datetime(2026, 6, 2, 12, 0, tzinfo=_UTC))
    )
    assert [(t.dtstart, t.summary) for t in at_day2] == [
        (datetime.datetime(2026, 6, 2, 9, 0, tzinfo=_UTC), "Pay utility bill"),
    ]

    # Day 3 was deleted via EXDATE, so querying on Day 3 stays on Day 2's override.
    at_day3 = list(
        store.todo_list(dtstart=datetime.datetime(2026, 6, 3, 12, 0, tzinfo=_UTC))
    )
    assert [(t.dtstart, t.summary) for t in at_day3] == [
        (datetime.datetime(2026, 6, 2, 9, 0, tzinfo=_UTC), "Pay utility bill"),
    ]

    at_day4 = list(
        store.todo_list(dtstart=datetime.datetime(2026, 6, 4, 12, 0, tzinfo=_UTC))
    )
    assert [(t.dtstart, t.summary) for t in at_day4] == [
        (datetime.datetime(2026, 6, 4, 9, 0, tzinfo=_UTC), "Pay bill"),
    ]


def test_todo_is_due_respects_tzinfo_and_duration() -> None:
    """`Todo.is_due(tzinfo=...)` evaluates past/future, undated, duration, and floating boundary."""
    past_todo = Todo(
        summary="Overdue",
        due=datetime.datetime(2020, 1, 1, 0, 0, tzinfo=_UTC),
    )
    future_todo = Todo(
        summary="Far future",
        due=datetime.datetime(2099, 1, 1, 0, 0, tzinfo=_UTC),
    )
    undated_todo = Todo(summary="Undated")
    duration_past = Todo(
        summary="Duration past",
        dtstart=datetime.datetime(2020, 1, 1, 9, 0, tzinfo=_UTC),
        duration=datetime.timedelta(hours=2),
    )

    assert past_todo.is_due(tzinfo=_UTC) is True
    assert future_todo.is_due(tzinfo=_UTC) is False
    assert undated_todo.is_due(tzinfo=_UTC) is False
    assert duration_past.is_due(tzinfo=_UTC) is True

    # A floating wall-clock `due` equal to current UTC time is already in the past
    # in UTC+14 (Pacific/Kiritimati) and still in the future in UTC-11 (Pacific/Niue).
    utc_wall_now = datetime.datetime.now(tz=_UTC).replace(tzinfo=None)
    floating_todo = Todo(summary="Timezone-sensitive", due=utc_wall_now)
    assert floating_todo.is_due(tzinfo=ZoneInfo("Pacific/Kiritimati")) is True
    assert floating_todo.is_due(tzinfo=ZoneInfo("Pacific/Niue")) is False


def test_todo_temporal_and_recurring_properties() -> None:
    """`Todo.start_datetime`, `timespan`, and `recurring` behave consistently across variants."""
    start = datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_NY)
    due = datetime.datetime(2026, 6, 1, 11, 0, tzinfo=_NY)
    timed = Todo(summary="Timed", dtstart=start, due=due)

    assert timed.start_datetime == datetime.datetime(2026, 6, 1, 13, 0, tzinfo=_UTC)
    assert timed.timespan == Timespan.of(start, due, _NY)
    assert timed.recurring is False

    undated = Todo(summary="Undated")
    assert undated.start_datetime is None
    assert undated.timespan.end - undated.timespan.start == datetime.timedelta(days=1)


# ---------------------------------------------------------------------------
# Event & FreeBusy temporal properties
# ---------------------------------------------------------------------------


def test_event_temporal_status_and_recurring_properties() -> None:
    """`Event.start_datetime`, `end_datetime`, `timespan`, `recurring`, and `EventStatus`."""
    start = datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_NY)
    end = datetime.datetime(2026, 6, 1, 10, 30, tzinfo=_NY)
    event = Event(
        summary="Design review",
        start=start,
        end=end,
        status=EventStatus.CONFIRMED,
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=2"),
    )

    assert event.start_datetime == datetime.datetime(2026, 6, 1, 13, 0, tzinfo=_UTC)
    assert event.end_datetime == datetime.datetime(2026, 6, 1, 14, 30, tzinfo=_UTC)
    assert event.start_datetime < event.end_datetime
    assert event.timespan == Timespan.of(start, end, _NY)
    assert event.recurring is True
    assert event.status == EventStatus.CONFIRMED


def test_freebusy_start_and_end_datetime() -> None:
    """`FreeBusy.start_datetime` and `end_datetime` normalize to UTC or return None."""
    fb = FreeBusy(
        start=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
        end=datetime.datetime(2026, 6, 1, 17, 0, tzinfo=_UTC),
    )
    assert fb.start_datetime == datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC)
    assert fb.end_datetime == datetime.datetime(2026, 6, 1, 17, 0, tzinfo=_UTC)

    empty_fb = FreeBusy()
    assert empty_fb.start_datetime is None
    assert empty_fb.end_datetime is None
