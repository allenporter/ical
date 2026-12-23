# Managing Events & To-Dos with Stores

This guide shows how to create, update, and delete events and to-dos with `EventStore` and `TodoStore`, and write the updated calendar back to `.ics`.

## When to use a Store vs. mutating `Calendar` directly

You can append directly to `calendar.events` or `calendar.todos`, or manage them through `EventStore` and `TodoStore`. Pick based on what your code does:

| Approach | Best for | What it handles |
| --- | --- | --- |
| `EventStore` / `TodoStore` | Apps that create, edit, complete, or delete items over time, especially recurring series | Populates `created`, `dtstamp`, `last_modified`, and `sequence`; injects missing `VTIMEZONE` blocks into `calendar.timezones`; splits recurring series and manages `RECURRENCE-ID` overrides and `EXDATE` exclusions; manages `Todo.completed` timestamps on status changes. |
| Direct `calendar.events.append(...)` | One-shot static `.ics` export built from scratch | Minimal overhead when you never edit or split recurring items after creation, but mutating the list directly can produce invalid `.ics` files (such as missing `VTIMEZONE` definitions, duplicate `UID`s, or inconsistent `RECURRENCE-ID` overrides) unless you maintain those RFC 5545 invariants yourself. |

Both `EventStore` and `TodoStore` mutate the `Calendar` object you pass to them in place.

## Managing events with `EventStore`

### Adding an event and serializing back to `.ics`

Pass a `Calendar` to `EventStore(cal)`, call `store.add(...)`, and serialize the mutated calendar with `IcsCalendarStream.calendar_to_ics(cal)`:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.store import EventStore

tz = ZoneInfo("America/Los_Angeles")
cal = Calendar()
store = EventStore(cal)

added = store.add(
    Event(
        summary="Architecture Review",
        start=datetime.datetime(2026, 6, 4, 14, 0, tzinfo=tz),
        end=datetime.datetime(2026, 6, 4, 15, 0, tzinfo=tz),
        location="Main Conference Room",
    )
)

print("Added UID:", added.uid, "| sequence:", added.sequence)
print("VTIMEZONEs injected:", [tz_comp.tz_id for tz_comp in cal.timezones])

ics_output = IcsCalendarStream.calendar_to_ics(cal)
print(ics_output.splitlines()[0], "...", ics_output.splitlines()[-1])
```

`store.add(...)` returns the validated `Event` stored in `cal.events`, with `uid`, `created`, `dtstamp`, and `sequence` populated and the `America/Los_Angeles` `VTIMEZONE` added to `cal.timezones`.

### Editing and deleting recurring events

When working with a recurring series, read `event.uid` and `event.recurrence_id` directly from `cal.timeline_tz(...)` (or `cal.timeline`) instead of constructing recurrence ID strings by hand. Every expanded occurrence carries the exact `uid` and `recurrence_id` that `EventStore` expects.

`EventStore.edit` and `EventStore.delete` support three scopes:

1. Single occurrence: pass `uid=occ.uid` and `recurrence_id=occ.recurrence_id` (the default `recurrence_range=Range.NONE`). Editing forks a `RECURRENCE-ID` override on the same `uid`; deleting adds an `EXDATE` to the master.
2. This and future occurrences: pass `uid=occ.uid`, `recurrence_id=occ.recurrence_id`, and `recurrence_range=Range.THIS_AND_FUTURE`. Editing truncates the original master and forks a new series linked with `RELATED-TO`; deleting truncates the original master before that occurrence.
3. Whole series: pass `uid=occ.uid` and omit `recurrence_id` (`recurrence_id=None`). Editing updates the master in place; deleting removes the entire series.

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore
from ical.types import Range, Recur

tz = ZoneInfo("America/Los_Angeles")
cal = Calendar()
store = EventStore(cal)

store.add(
    Event(
        summary="Weekly Sync",
        start=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=tz),
        end=datetime.datetime(2026, 6, 1, 9, 30, tzinfo=tz),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    )
)

window_start = datetime.date(2026, 6, 1)
window_end = datetime.date(2026, 7, 10)
occurrences = list(cal.timeline_tz(tz).overlapping(window_start, window_end))

# 1. Edit only the 2nd occurrence (June 8)
second = occurrences[1]
store.edit(
    second.uid,
    Event(summary="Weekly Sync (Q2 Demo)"),
    recurrence_id=second.recurrence_id,
)

# 2. Delete only the 3rd occurrence (June 15)
third = occurrences[2]
store.delete(third.uid, recurrence_id=third.recurrence_id)

# 3. Move the 4th occurrence (June 22) and all future ones to 10:00
fourth = occurrences[3]
store.edit(
    fourth.uid,
    Event(
        summary="Weekly Sync (New Time)",
        start=datetime.datetime(2026, 6, 22, 10, 0, tzinfo=tz),
    ),
    recurrence_id=fourth.recurrence_id,
    recurrence_range=Range.THIS_AND_FUTURE,
)

for occ in cal.timeline_tz(tz).overlapping(window_start, window_end):
    print(occ.start, "|", occ.summary)

# 4. Delete the entire remaining second segment by passing only uid
remaining = list(cal.timeline_tz(tz).overlapping(window_start, window_end))
split_uid = remaining[-1].uid
store.delete(split_uid)

print("After deleting split segment:")
for occ in cal.timeline_tz(tz).overlapping(window_start, window_end):
    print(occ.start, "|", occ.summary)
```

Notice that when you move `start` on a `THIS_AND_FUTURE` edit without passing `end`, `EventStore` preserves the event's original 30-minute duration automatically.

### Partial vs. full updates in `store.edit`

`store.edit(uid, item, ...)` applies a **partial update** using Pydantic's `exclude_unset=True`:

- Only fields you explicitly pass to `Event(...)` are changed; unset fields on the stored event stay untouched.
- Passing `None` explicitly (for example, `Event(location=None)`) clears that field on the stored event.
- Passing `end` clears any existing `duration` (and passing `duration` clears `end`), keeping the result valid under RFC 5545.
- Revision fields (`dtstamp`, `sequence`, `created`, `last_modified`) are managed by the store on every edit.

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore

tz = ZoneInfo("America/Los_Angeles")
cal = Calendar()
store = EventStore(cal)

added = store.add(
    Event(
        summary="1:1 Check-in",
        start=datetime.datetime(2026, 6, 4, 11, 0, tzinfo=tz),
        end=datetime.datetime(2026, 6, 4, 11, 30, tzinfo=tz),
        location="Cafe",
        description="Bring roadmap notes",
    )
)

# Partial edit: update summary and clear location, leaving description intact
store.edit(added.uid, Event(summary="1:1 Check-in (Remote)", location=None))

updated = cal.events[0]
print(updated.summary, "| location:", updated.location, "| description:", updated.description)
```

### Handling `StoreError`

`EventStore` raises `EventStoreError` and `TodoStore` raises `TodoStoreError`; both inherit from `StoreError` (`ical.exceptions.StoreError`). Catch `StoreError` when handling missing UIDs, invalid recurrence IDs, disallowed edits (such as changing `rrule` on a single instance), or unresolvable timezones:

```python
from ical.calendar import Calendar
from ical.event import Event
from ical.exceptions import StoreError
from ical.store import EventStore

cal = Calendar()
store = EventStore(cal)

try:
    store.edit("does-not-exist", Event(summary="Nope"))
except StoreError as err:
    print("Store operation failed:", err)
```

## Managing to-dos with `TodoStore`

`TodoStore` shares the same `add`, `edit`, and `delete` lifecycle as `EventStore`, plus two to-do-specific behaviors:

- When you edit a to-do's `status` to `TodoStatus.COMPLETED` without providing `completed`, `TodoStore` sets `completed` automatically. Reopening it (setting `status` to `TodoStatus.NEEDS_ACTION`) clears `completed`.
- `store.todo_list(dtstart=...)` returns a deduplicated view of the calendar's to-dos where each recurring to-do appears once (its active/next occurrence as of `dtstart`, defaulting to the current time) rather than repeating forever.

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.store import TodoStore
from ical.todo import Todo, TodoStatus
from ical.types import Recur

tz = ZoneInfo("America/Los_Angeles")
cal = Calendar()
store = TodoStore(cal, tzinfo=tz)

# Add a one-off to-do and a weekly recurring to-do
one_off = store.add(
    Todo(
        summary="Order monitor stand",
        due=datetime.datetime(2026, 6, 3, 17, 0, tzinfo=tz),
        status=TodoStatus.NEEDS_ACTION,
    )
)
store.add(
    Todo(
        summary="Water plants",
        start=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=tz),
        due=datetime.datetime(2026, 6, 1, 18, 0, tzinfo=tz),
        rrule=Recur.from_rrule("FREQ=WEEKLY"),
        status=TodoStatus.NEEDS_ACTION,
    )
)

# Complete the one-off to-do (TodoStore sets `completed` automatically)
store.edit(one_off.uid, Todo(status=TodoStatus.COMPLETED))

# Inspect the active list as of June 8, 2026
as_of = datetime.datetime(2026, 6, 8, 12, 0, tzinfo=tz)
active_todos = list(store.todo_list(dtstart=as_of))
for item in active_todos:
    print(item.summary, "| due:", item.due, "| status:", item.status, "| completed:", item.completed is not None)

# Complete just the June 8 occurrence of the recurring to-do
plants = next(item for item in active_todos if item.summary == "Water plants")
store.edit(
    plants.uid,
    Todo(status=TodoStatus.COMPLETED),
    recurrence_id=plants.recurrence_id,
)

# Delete the one-off to-do completely
store.delete(one_off.uid)

print("Remaining after completing June 8 plants and deleting one-off:")
for item in store.todo_list(dtstart=as_of):
    print(item.summary, "| due:", item.due, "| status:", item.status)
```

Just like `EventStore`, `TodoStore` mutates `cal` in place, so `IcsCalendarStream.calendar_to_ics(cal)` serializes all changes back to `.ics`.

## Where to go next

- [Querying Calendars, Timelines & Components](timelines.md) for reading `.ics` files, querying timelines, and working with other RFC 5545 components.
- [Recurrence Rules & Event Generation](recurrence.md) for how recurrence sets, overrides, and `THIS_AND_FUTURE` splits behave on the timeline.
- [RECURRENCE-ID, RANGE=THISANDFUTURE, and Why Calendar Editing Is Hard](recurrence-editing.md) for before/after `.ics` examples, DST-safe `UNTIL` truncation, and recurring edit edge cases.
- [Timezones and DST Folds in iCalendar](timezone.md) for how `VTIMEZONE` injection and DST transitions work.
