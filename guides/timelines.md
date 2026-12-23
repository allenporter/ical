# Querying Calendars, Timelines & Components

This guide walks through reading `.ics` calendars, querying events in a date range with a viewer timezone, and working with the RFC 5545 components `ical` exposes.

## Reading a calendar

Use `IcsCalendarStream.calendar_from_ics` to parse a single calendar from a string. When reading from disk, pass `encoding="utf-8"` explicitly so non-ASCII text decodes reliably across platforms:

```python
from pathlib import Path
from ical.calendar_stream import IcsCalendarStream

ics_content = Path("calendar.ics").read_text(encoding="utf-8")
calendar = IcsCalendarStream.calendar_from_ics(ics_content)
print(f"Loaded {len(calendar.events)} event(s)")
```

If you already have an `.ics` string in memory, pass it straight to `calendar_from_ics`. Invalid input or a stream containing multiple `VCALENDAR` blocks raises `CalendarParseError`:

```python
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError

bad_ics = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:not-a-date\nEND:VEVENT\nEND:VCALENDAR"

try:
    calendar = IcsCalendarStream.calendar_from_ics(bad_ics)
except CalendarParseError as err:
    print("Parse failed:", err.message)
    if err.detailed_error:
        print("Details:", err.detailed_error)
```

### Parsing non-compliant external feeds

`ical` validates against RFC 5545 strictly by default. Real-world feeds from Microsoft Exchange, Google Calendar, Apple iCloud, or municipal webcal servers occasionally break the spec (for example, by using Windows timezone names, same-day `DTEND` on all-day events, or omitting `DESCRIPTION` on a `DISPLAY` alarm).

When reading feeds you do not control, wrap parsing in `enable_compat_mode`:

```python
from ical.calendar_stream import IcsCalendarStream
from ical.compat import enable_compat_mode

quirky_ics = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Feed//EN
BEGIN:VEVENT
UID:all-day-1
DTSTAMP:20260601T000000Z
DTSTART;VALUE=DATE:20260615
DTEND;VALUE=DATE:20260615
SUMMARY:Company Holiday
END:VEVENT
END:VCALENDAR
"""

with enable_compat_mode(quirky_ics) as compat_ics:
    calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

event = calendar.events[0]
print(event.summary, event.start, "to", event.end)
```

`enable_compat_mode` is scoped to the current context (safe for threads and `asyncio`) and turns on targeted fixups, including provider-specific ones detected from `PRODID`. See the [Compatibility guide](compatibility.md) for the full list of handled patterns.

### Fetching remote calendars asynchronously

To fetch a remote `.ics` URL without blocking an `asyncio` event loop, install the optional async extra:

```bash
pip install "ical[async]"
```

Then call `IcsCalendarStream.calendar_from_url`. Pass an existing `aiohttp.ClientSession` when fetching repeatedly so connections are pooled, and use `username` and `password` for HTTP Basic Authentication when required:

```python
import asyncio
import aiohttp
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarFetchError, CalendarParseError


async def fetch_calendar(url: str) -> None:
    async with aiohttp.ClientSession() as session:
        try:
            calendar = await IcsCalendarStream.calendar_from_url(
                url,
                session=session,
                username="user",
                password="secret",
            )
        except CalendarFetchError as err:
            print("HTTP request failed:", err)
            return
        except CalendarParseError as err:
            print("Invalid ICS payload:", err.message)
            return

    print(f"Fetched {len(calendar.events)} event(s)")


# asyncio.run(fetch_calendar("https://example.com/calendar.ics"))
```

If you omit `session`, `calendar_from_url` creates and closes a one-off `aiohttp.ClientSession` for that request.

## Querying a date range with a viewer timezone

A raw `calendar.events` list contains unexpanded recurring rules (`RRULE` and `RDATE`), exclusions (`EXDATE`), and single-occurrence overrides (`RECURRENCE-ID`). To see what actually happens during a time window, query a timeline instead:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar_stream import IcsCalendarStream

ics_content = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Schedule//EN
BEGIN:VEVENT
UID:standup-1
DTSTAMP:20260601T000000Z
DTSTART;TZID=America/New_York:20260601T120000
DTEND;TZID=America/New_York:20260601T123000
RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR
SUMMARY:Team Standup
END:VEVENT
BEGIN:VEVENT
UID:holiday-1
DTSTAMP:20260601T000000Z
DTSTART;VALUE=DATE:20260603
DTEND;VALUE=DATE:20260604
SUMMARY:Offsite Day
END:VEVENT
END:VCALENDAR
"""

cal = IcsCalendarStream.calendar_from_ics(ics_content)
viewer_tz = ZoneInfo("America/Los_Angeles")
timeline = cal.timeline_tz(viewer_tz)

start = datetime.datetime(2026, 6, 1, 0, 0, tzinfo=viewer_tz)
end = datetime.datetime(2026, 6, 8, 0, 0, tzinfo=viewer_tz)

for event in timeline.overlapping(start, end):
    print(event.start, "->", event.end, "|", event.summary)
```

> **Warning:** Never iterate `for event in cal.timeline:` without bounds on calendars you do not control. Any `RRULE` without `COUNT` or `UNTIL` (such as `FREQ=WEEKLY` above) expands forever and will loop indefinitely. Always use a bounded query like `overlapping(start, end)`, `included(start, end)`, or `on_date(day)`, or cap unbounded iterators with `itertools.islice`.

### `cal.timeline` vs. `cal.timeline_tz(tz)`

`cal.timeline` uses the machine's local timezone as the viewer timezone. `cal.timeline_tz(tz)` lets you specify the viewer timezone explicitly.

The viewer timezone controls how floating (naive) datetimes and all-day `DATE` events are positioned and ordered relative to timed events. On servers or in multi-user apps, prefer `cal.timeline_tz(tz)` so results do not depend on the host's system clock settings.

Each access to `cal.timeline` or call to `cal.timeline_tz(tz)` builds a fresh `Timeline`. If you plan to run several queries against an unchanged calendar, save the returned `timeline` in a variable and reuse it.

### Timeline query methods

All methods below are available on the `Timeline` (`SortableItemTimeline`) returned by `cal.timeline` and `cal.timeline_tz(tz)`:

| Method | Bounded? | Returns |
| --- | --- | --- |
| `overlapping(start, end)` | Yes | Events that intersect `[start, end)` (end is exclusive). |
| `included(start, end)` | Yes | Events that both start and end within `[start, end)` (end is exclusive). |
| `on_date(day)` | Yes | Events active on a single `datetime.date` (same as `overlapping(day, day + 1 day)`). |
| `today()` | Yes | Events active today in the timeline's timezone. |
| `at_instant(instant)` | Yes | Events active at a specific `date` or `datetime`. |
| `now(tz=None)` | Yes | Events active at the current instant (defaults to the timeline's timezone). |
| `start_after(instant)` | No | Events starting strictly after `instant`. Pair with `itertools.islice` or `break`. |
| `active_after(instant)` | No | Events active at or starting after `instant`. Pair with `itertools.islice` or `break`. |

If you need to cache or repeatedly scan a slice of a calendar with expensive recurrence rules, `materialize_timeline(timeline, start, stop=...)` (or `max_number_of_events=...`) in `ical.timeline` expands that window once into an in-memory `Timeline`.

## Working with `Event` fields

Each item yielded by a timeline is an `Event` model with its occurrence-specific `start`, `end`, and `recurrence_id`.

Timed events store `datetime.datetime` in `event.start` and `event.end`, while all-day events store `datetime.date`. Because `datetime.datetime` is a subclass of `datetime.date` in Python, check `not isinstance(event.start, datetime.datetime)` to detect an all-day event:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.event import Event

tz = ZoneInfo("America/Los_Angeles")
cal = Calendar()
cal.events.extend(
    [
        Event(
            summary="Design Review",
            start=datetime.datetime(2026, 6, 2, 10, 0, tzinfo=tz),
            end=datetime.datetime(2026, 6, 2, 11, 0, tzinfo=tz),
            location="Room 4B",
            description="Walk through API changes",
        ),
        Event(
            summary="Release Day",
            start=datetime.date(2026, 6, 3),
            end=datetime.date(2026, 6, 4),
        ),
    ]
)

for event in cal.timeline_tz(tz).overlapping(
    datetime.date(2026, 6, 1), datetime.date(2026, 6, 5)
):
    is_all_day = not isinstance(event.start, datetime.datetime)
    print(
        f"{event.summary} | uid={event.uid} | recurrence_id={event.recurrence_id} "
        f"| all_day={is_all_day} | start={event.start} | end={event.end} "
        f"| location={event.location} | description={event.description}"
    )
```

For non-recurring events, `event.recurrence_id` is `None`. For expanded occurrences of a recurring event, `event.recurrence_id` holds the occurrence identifier that you can pass to `EventStore.edit` or `EventStore.delete`.

## Other RFC 5545 components

Besides `cal.events`, `Calendar` parses `VTODO`, `VJOURNAL`, `VFREEBUSY`, and nested `VALARM` components.

### To-dos (`cal.todos`)

Raw `VTODO` components live on `cal.todos`. You can inspect them directly, build a date-range timeline with `generic_timeline(cal.todos, tz)`, or use `TodoStore(cal).todo_list()` when you want recurring to-dos collapsed to their current occurrence (see [Managing Events & To-Dos with Stores](store.md)):

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.timeline import generic_timeline
from ical.todo import Todo, TodoStatus

tz = ZoneInfo("America/Los_Angeles")
cal = Calendar()
cal.todos.append(
    Todo(
        summary="Submit expense report",
        due=datetime.datetime(2026, 6, 5, 17, 0, tzinfo=tz),
        status=TodoStatus.NEEDS_ACTION,
    )
)

todo_timeline = generic_timeline(cal.todos, tz)
for todo in todo_timeline.overlapping(
    datetime.date(2026, 6, 1), datetime.date(2026, 6, 10)
):
    print(todo.summary, "| due:", todo.due, "| status:", todo.status)
```

### Journals (`cal.journal`)

`VJOURNAL` entries are text notes attached to a date or datetime on `cal.journal`:

```python
import datetime
from ical.calendar import Calendar
from ical.journal import Journal, JournalStatus

cal = Calendar()
cal.journal.append(
    Journal(
        summary="Sprint 12 Retrospective",
        start=datetime.date(2026, 6, 5),
        description="Cut release latency in half.",
        status=JournalStatus.FINAL,
    )
)

for entry in cal.journal:
    print(entry.start, "|", entry.summary, "|", entry.status)
```

### Alarms (`event.alarm` and `todo.alarms`)

`VALARM` reminders are attached to `event.alarm` on an `Event` (or `todo.alarms` on a `Todo`). Call `event.alarm_trigger_times()` to resolve relative or repeating triggers into sorted absolute `datetime` values:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.alarm import Action, Alarm
from ical.event import Event

tz = ZoneInfo("America/Los_Angeles")
event = Event(
    summary="Flight to NYC",
    start=datetime.datetime(2026, 6, 10, 8, 30, tzinfo=tz),
    end=datetime.datetime(2026, 6, 10, 17, 0, tzinfo=tz),
    alarm=[
        Alarm(
            action=Action.DISPLAY,
            trigger=datetime.timedelta(minutes=-30),
            description="Head to the gate",
        )
    ],
)

for item in event.alarm_trigger_times():
    print(item.time, "|", item.alarm.action, "|", item.alarm.description)
```

### Free/busy blocks (`cal.freebusy`)

`VFREEBUSY` entries on `cal.freebusy` describe busy intervals in UTC using `Period` objects:

```python
import datetime
from ical.calendar import Calendar
from ical.freebusy import FreeBusy
from ical.types import Period

cal = Calendar()
cal.freebusy.append(
    FreeBusy(
        start=datetime.datetime(2026, 6, 1, 0, 0, tzinfo=datetime.UTC),
        end=datetime.datetime(2026, 6, 2, 0, 0, tzinfo=datetime.UTC),
        freebusy=[
            Period(
                start=datetime.datetime(2026, 6, 1, 15, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2026, 6, 1, 16, 0, tzinfo=datetime.UTC),
            )
        ],
    )
)

for fb in cal.freebusy:
    for period in fb.freebusy:
        print("Busy:", period.start, "to", period.end)
```

## Where to go next

- [Managing Events & To-Dos with Stores](store.md) for adding, editing, and deleting events and to-dos safely.
- [Recurrence Rules & Event Generation](recurrence.md) for how `RRULE`, `RDATE`, `EXDATE`, and `RECURRENCE-ID` overrides expand under the hood.
- [Timezones, DST Folds, and TZif in iCalendar](timezone.md) for DST transitions, viewer timezones, and `VTIMEZONE` handling.
- [Calendar Compatibility Layer](compatibility.md) for details on `enable_compat_mode` and provider-specific quirks.
