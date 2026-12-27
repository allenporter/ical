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
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event, EventStatus
from ical.exceptions import EventStoreError, JournalStoreError
from ical.freebusy import FreeBusy
from ical.journal import Journal, JournalStatus
from ical.store import EventStore, JournalStore, TodoStore
from ical.timeline import generic_timeline
from ical.timespan import Timespan
from ical.todo import Todo, TodoStatus
from ical.types import Range, Recur

from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_NY = ZoneInfo("America/New_York")
_UTC = datetime.UTC
_FIXED_NOW = datetime.datetime(2026, 6, 1, 12, 0, tzinfo=_UTC)


def _fixed_dtstamp() -> datetime.datetime:
    return _FIXED_NOW


# ---------------------------------------------------------------------------
# JournalStore lifecycle & round-trip invariants
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-007", "I-W-010")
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

    ics = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    pair = WirePair(ics_after=ics)
    assert run_wire_check("I-W-007", pair) == []
    assert run_wire_check("I-W-010", pair) == []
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


# ---------------------------------------------------------------------------
# TodoStore lifecycle & EventStore recurrence-override mutation compliance
# ---------------------------------------------------------------------------


def test_todo_store_non_completed_transition_keeps_completed_none() -> None:
    """Transitioning a todo from NEEDS_ACTION to IN_PROCESS does not set `completed`."""
    cal = Calendar()
    store = TodoStore(cal, tzinfo=_UTC, dtstamp_fn=_fixed_dtstamp)
    added = store.add(
        Todo(
            summary="Draft report",
            status=TodoStatus.NEEDS_ACTION,
            dtstamp=_FIXED_NOW,
        )
    )
    assert added.uid is not None
    assert added.completed is None

    store.edit(added.uid, Todo(status=TodoStatus.IN_PROCESS, dtstamp=_FIXED_NOW))
    assert cal.todos[0].status == TodoStatus.IN_PROCESS
    assert cal.todos[0].completed is None


def test_todo_store_reopening_completed_todo_clears_completed() -> None:
    """Transitioning a todo from COMPLETED back to NEEDS_ACTION clears `completed`."""
    cal = Calendar()
    store = TodoStore(cal, tzinfo=_UTC, dtstamp_fn=_fixed_dtstamp)
    added = store.add(
        Todo(
            summary="Submit report",
            status=TodoStatus.COMPLETED,
            dtstamp=_FIXED_NOW,
        )
    )
    assert added.uid is not None
    assert added.completed == _FIXED_NOW

    store.edit(added.uid, Todo(status=TodoStatus.NEEDS_ACTION, dtstamp=_FIXED_NOW))
    assert cal.todos[0].status == TodoStatus.NEEDS_ACTION
    assert cal.todos[0].completed is None


def test_todo_store_synthesize_dtstart_sets_one_day_before_due() -> None:
    """`TodoStore(..., synthesize_dtstart=True)` synthesizes `dtstart == due - 1 day`."""
    cal = Calendar()
    store = TodoStore(
        cal, tzinfo=_UTC, dtstamp_fn=_fixed_dtstamp, synthesize_dtstart=True
    )
    due = datetime.datetime(2026, 6, 5, 17, 0, tzinfo=_UTC)
    added = store.add(Todo(summary="File taxes", due=due, dtstamp=_FIXED_NOW))
    assert isinstance(added.dtstart, datetime.datetime)
    assert added.dtstart == due - datetime.timedelta(days=1)
    assert added.dtstart <= due


def test_event_store_single_edit_under_taf_override_uses_max_sequence() -> None:
    """Single-instance edit under a RANGE=THISANDFUTURE override advances sequence past max."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:taf-seq-1\r\n"
        "DTSTAMP:20260601T120000Z\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DTEND:20260601T100000Z\r\n"
        "RRULE:FREQ=DAILY;COUNT=5\r\n"
        "SEQUENCE:1\r\n"
        "SUMMARY:Master\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:taf-seq-1\r\n"
        "DTSTAMP:20260601T120000Z\r\n"
        "RECURRENCE-ID;RANGE=THISANDFUTURE:20260603T090000Z\r\n"
        "DTSTART:20260603T090000Z\r\n"
        "DTEND:20260603T100000Z\r\n"
        "SEQUENCE:5\r\n"
        "SUMMARY:TAF Override\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    store = EventStore(cal, dtstamp_fn=_fixed_dtstamp)
    store.edit(
        "taf-seq-1",
        Event(summary="Single edit"),
        recurrence_id="20260604T090000Z",
        recurrence_range=Range.NONE,
    )
    single_override = next(
        ev for ev in cal.events if ev.recurrence_id == "20260604T090000Z"
    )
    assert single_override.sequence == 6


def test_event_store_taf_split_rejects_duplicate_uid() -> None:
    """`THIS_AND_FUTURE` split passing an already-existing UID raises `EventStoreError`."""
    cal = Calendar()
    store = EventStore(cal, dtstamp_fn=_fixed_dtstamp)
    master = store.add(
        Event(
            uid="series-1",
            summary="Daily standup",
            dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
            dtend=datetime.datetime(2026, 6, 1, 9, 30, tzinfo=_UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    store.add(
        Event(
            uid="existing-uid",
            summary="Other event",
            dtstart=datetime.datetime(2026, 6, 10, 9, 0, tzinfo=_UTC),
            dtend=datetime.datetime(2026, 6, 10, 10, 0, tzinfo=_UTC),
        )
    )
    assert master.uid == "series-1"
    with pytest.raises(EventStoreError):
        store.edit(
            "series-1",
            Event(uid="existing-uid", summary="Conflicting split"),
            recurrence_id="20260603T090000Z",
            recurrence_range=Range.THIS_AND_FUTURE,
        )


def test_event_store_taf_edit_removes_override_on_exact_split_slot() -> None:
    """`THIS_AND_FUTURE` edit removes a standalone override sitting on the exact split slot."""
    cal = Calendar()
    store = EventStore(cal, dtstamp_fn=_fixed_dtstamp)
    master = store.add(
        Event(
            uid="boundary-ov-1",
            summary="Daily sync",
            dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
            dtend=datetime.datetime(2026, 6, 1, 10, 0, tzinfo=_UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    assert master.uid is not None
    store.edit(
        master.uid,
        Event(summary="Custom day 3"),
        recurrence_id="20260603T090000Z",
        recurrence_range=Range.NONE,
    )
    store.edit(
        master.uid,
        Event(summary="Updated future"),
        recurrence_id="20260603T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert all(ev.recurrence_id is None for ev in cal.events)
    assert [(ev.start, ev.summary) for ev in cal.timeline_tz(_UTC)] == [
        (datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC), "Daily sync"),
        (datetime.datetime(2026, 6, 2, 9, 0, tzinfo=_UTC), "Daily sync"),
        (datetime.datetime(2026, 6, 3, 9, 0, tzinfo=_UTC), "Updated future"),
        (datetime.datetime(2026, 6, 4, 9, 0, tzinfo=_UTC), "Updated future"),
    ]


def test_event_store_taf_delete_preserves_rrule_without_spurious_rdate() -> None:
    """Truncating an RRULE-only master with a prior override does not inject a spurious RDATE."""
    cal = Calendar()
    store = EventStore(cal, dtstamp_fn=_fixed_dtstamp)
    master = store.add(
        Event(
            uid="rrule-no-rdate-1",
            summary="Daily check-in",
            dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
            dtend=datetime.datetime(2026, 6, 1, 10, 0, tzinfo=_UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=5"),
        )
    )
    assert master.uid is not None
    store.edit(
        master.uid,
        Event(summary="Day 2 custom"),
        recurrence_id="20260602T090000Z",
        recurrence_range=Range.NONE,
    )
    store.delete(
        master.uid,
        recurrence_id="20260604T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    updated_master = next(ev for ev in cal.events if ev.recurrence_id is None)
    assert updated_master.rrule is not None
    assert updated_master.rdate == []
    assert [(ev.start, ev.summary) for ev in cal.timeline_tz(_UTC)] == [
        (datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC), "Daily check-in"),
        (datetime.datetime(2026, 6, 2, 9, 0, tzinfo=_UTC), "Day 2 custom"),
        (datetime.datetime(2026, 6, 3, 9, 0, tzinfo=_UTC), "Daily check-in"),
    ]


def test_event_store_first_instance_taf_edit_discards_standalone_override() -> None:
    """First-instance `THIS_AND_FUTURE` edit discards a still-valid standalone override."""
    cal = Calendar()
    store = EventStore(cal, dtstamp_fn=_fixed_dtstamp)
    master = store.add(
        Event(
            uid="first-taf-1",
            summary="Original series",
            dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=_UTC),
            dtend=datetime.datetime(2026, 6, 1, 10, 0, tzinfo=_UTC),
            rrule=Recur.from_rrule("FREQ=DAILY;COUNT=4"),
        )
    )
    assert master.uid is not None
    store.edit(
        master.uid,
        Event(summary="Day 2 custom"),
        recurrence_id="20260602T090000Z",
        recurrence_range=Range.NONE,
    )
    store.edit(
        master.uid,
        Event(summary="Updated series"),
        recurrence_id="20260601T090000Z",
        recurrence_range=Range.THIS_AND_FUTURE,
    )
    assert len(cal.events) == 1
    assert [ev.summary for ev in cal.timeline_tz(_UTC)] == ["Updated series"] * 4
