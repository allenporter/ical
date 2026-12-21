# Recurrence Rules & Event Generation

If you parse an iCalendar file with a typical Python library, a recurring meeting shows up as a single `VEVENT` with a `DTSTART` and an `RRULE` string like `FREQ=WEEKLY;BYDAY=MO`. Turning that single record into "what is on my calendar this week?" is where most calendar code gets surprisingly complicated.

Recurring events can repeat forever with no end date. A calendar might hold a thousand one-off events alongside dozens of birthdays and weekly meetings that started ten years ago. Users cancel individual Tuesdays, reschedule one occurrence to Thursday, or edit "this and all following events." And all of those have to merge cleanly into one chronological timeline in the viewer's local timezone.

This guide walks through how `ical` solves these problems under the hood — from lazy `heapq` merging and incremental caching to `RECURRENCE-ID` overrides and `EventStore` series splitting.

---

## Why `dateutil.rrule` Alone Isn't Enough

Python's `dateutil.rrule` is a battle-tested implementation of RFC 5545 recurrence math, and `ical` builds on top of it rather than reimplementing rule evaluation from scratch. On its own, though, `dateutil.rrule` leaves several hard calendar problems to the caller:

- **All-day events (`DATE` values)**: `dateutil.rrule` always yields `datetime.datetime` objects, even when `DTSTART` is a calendar `datetime.date`. `ical` wraps the stream in `AllDayConverter` so all-day recurrences stay `date` objects and anchor cleanly to midnight-to-midnight in the viewer's timezone.
- **Combining `RRULE`, `RDATE`, and `EXDATE`**: A single RFC 5545 event can define a recurrence rule, add extra ad-hoc dates or `PERIOD` spans via `RDATE`, and punch holes in the series with `EXDATE`. `RulesetIterable` combines all three into a single sorted stream. For timezone-aware dates it compares UTC instants and keeps the original local times. When clocks fall back, the two occurrences of 01:30 remain distinct and an exclusion applies only to the matching instant.
- **Wall-clock vs. physical-interval DST rules**: `dateutil.rrule` always steps in local wall-clock time. That matches human expectations for daily or weekly rules ("09:00 every day" stays at 09:00 after a DST shift), but leaves three DST edge cases that any recurrence engine has to handle on top of `dateutil`:
  - *Pure sub-daily rules (`FREQ=HOURLY`, `MINUTELY`, `SECONDLY` without `BYHOUR`/`BYMINUTE`/`BYSECOND`)*: "Every 1 hour" means every 60 elapsed minutes, not wall-clock hours. Stepping in wall-clock time skips the repeated `fold=1` hour on fall-back (a 2-hour physical gap) and collides on the skipped hour at spring-forward (dropping an occurrence). Pure sub-daily DST rules need to be stepped in UTC and converted back to the series timezone (`_UtcToZoneIterable` in `ical/iter.py`).
  - *Spring-forward gaps*: When a wall-clock rule lands on a non-existent hour (e.g. `02:30` on spring-forward night), RFC 5545 §3.3.5 requires shifting it forward by the DST jump (`_DstGapConverter`).
  - *Explicit `dtstart.fold=1`*: `dateutil.rrule` strips `fold` from `dtstart`, so a series starting on the second occurrence of a fall-back hour (`fold=1`) has its first occurrence emitted an hour early (`fold=0`). You need to restore `dtstart`'s explicit `fold=1` while leaving *future* computed ambiguous fall-back occurrences at `fold=0` per RFC 5545 §3.3.5.
- **Merging multiple infinite streams**: A calendar is not one rule; it is a mix of non-recurring events and arbitrarily many recurring series, some unbounded. You cannot expand everything into a list and call `sorted()`.
- **Instance overrides (`RECURRENCE-ID`)**: Moving or renaming a single occurrence in RFC 5545 creates a second `VEVENT` with the same `UID`. The recurrence engine has to suppress the original slot from the parent rule so the event doesn't appear twice.

---

## Lazy Heap Merging: Sorting Infinite Streams

Rather than materializing all events upfront, `ical` treats a calendar's timeline as a merge of sorted iterators.

In `ical/recur_adapter.py`, `merge_and_expand_items()` splits a calendar's events into:

1. One pre-sorted stream (`SortedItemIterable`) holding all non-recurring events and standalone edited instances.
2. One lazy stream (`RecurIterable`) per recurring series.

`MergedIterator` (in `ical/iter.py`) pulls just the *next* item from each stream and places it into a Python `heapq` min-heap. Each step pops the earliest item, yields it, and advances only that single underlying iterator by one step. Even if a calendar contains fifty unbounded `FREQ=DAILY` rules, memory stays proportional to the number of series rather than the number of occurrences.

### Deferring `Event` Construction

Constructing a full Pydantic `Event` model for every occurrence a timeline scans past would be expensive. Instead, every entry in the heap is a lightweight `SortableItem` keyed by a `Timespan` (just normalized start and end timestamps).

For recurring series, `RecurAdapter.get()` wraps each occurrence in a `LazySortableItem` holding the `Timespan` and a `build()` closure. While the timeline scans past occurrences outside your query window, it compares only `Timespan` keys. The closure only runs `model_copy(update=...)` to allocate the flattened `Event` (with its updated `dtstart`, `dtend`, and `recurrence_id`) when an occurrence actually matches your query.

---

## Incremental Caching & Seekable Fast-Forwarding

Lazy merging solves memory for infinite rules, but it still leaves a real-world CPU bottleneck: **repeated queries on long-lived calendars**.

Consider a home automation server like Home Assistant polling "what events are active today?" every minute. If your calendar has a weekly standup or birthday that started in 2015, a naive lazy iterator has to walk through ten years of past occurrences from `DTSTART` on every single query just to reach today.

`ical` solves this in two layers:

### 1. Incremental Caching (`LazyCachedIterable`)

`RulesetIterable` wraps the underlying `dateutil.rrule` generator in `LazyCachedIterable`. The first time a query expands a rule up to 2026, those generated timestamps are kept in an internal list. On the next query, `LazyCachedIterable` uses binary search (`bisect`) over the cached prefix to jump straight to the requested date, only advancing the underlying `dateutil` generator if a query asks for dates further in the future than anything seen before.

### 2. Seekable Fast-Forwarding (`SeekableIterable`)

Range queries on `Timeline` — such as `overlapping()`, `on_date()`, `today()`, and `active_after()` — know a lower bound before iteration starts. They pass that cutoff down through `SeekableIterable.iter_after(cutoff)`:

- `MergedIterable` forwards the cutoff to every child stream.
- `SortedItemIterable` skips non-recurring events that end before the cutoff.
- `RecurIterable` subtracts the event's `computed_duration` from the cutoff before asking `RulesetIterable` to seek, ensuring that a multi-day or ongoing event that started *before* the window but overlaps into it is never skipped.

In benchmarks on a calendar with 1,000 recurring series, the first (cold) range query takes ~2,370 ms as the rules expand and populate the cache; subsequent (warm) queries on the same calendar drop to ~28 ms — roughly an 80× speedup with no change to the calling API.

---

## Instance Overrides (`RECURRENCE-ID`) and Exclusions (`EXDATE`)

In RFC 5545, modifying a single occurrence of a recurring event does not rewrite the `RRULE`. Instead, the calendar stores a second `VEVENT` with the same `UID` and a `RECURRENCE-ID` identifying the original start time of the occurrence it replaces.

When `merge_and_expand_items()` builds a timeline:

1. It groups all components in the calendar by `UID`.
2. For each `UID`, it collects the `recurrence_id` of every edited single instance (components that have a `recurrence_id` and no `rrule`) into a `frozenset`.
3. It wraps the parent series' recurrence iterable in `FilteredRecurrenceIterable`, which suppresses any generated timestamp matching an overridden `recurrence_id`.
4. The edited `VEVENT` itself enters the non-recurring stream at its new start time, so it sorts into the timeline at the rescheduled slot without duplicating the original occurrence.

Deleting a single occurrence is simpler: the parent `VEVENT` records the cancelled date in its `EXDATE` list, which `RulesetIterable` excludes during expansion.

---

## Editing Recurring Series Safely with `EventStore`

Mutating `cal.events` directly works for read-only scripts or simple creations, but editing a recurring event in an interactive calendar app requires keeping `UID`, `RECURRENCE-ID`, `EXDATE`, `UNTIL`, `SEQUENCE`, and `DTSTAMP` consistent. `EventStore` handles those transitions for you across three scopes:

- **Single occurrence (`recurrence_id` + `Range.NONE`)**: Deleting adds the date to the parent's `EXDATE`. Editing inserts a separate override `VEVENT` with that `RECURRENCE-ID` (and `FilteredRecurrenceIterable` suppresses the original slot during timeline expansion).
- **This and all future occurrences (`recurrence_id` + `Range.THIS_AND_FUTURE`)**: Truncates the original series by clearing `COUNT` and setting `UNTIL` to the day before the split point. For edits, it also creates a new recurring series starting at the split point with the updated fields.
- **Entire series (omit `recurrence_id`)**: Updates or deletes the parent `VEVENT` along with any child/override instances linked to it.

```python
from datetime import date
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore
from ical.types import Range, Recur

cal = Calendar()
store = EventStore(cal)

added = store.add(
    Event(
        summary="Weekly standup",
        start=date(2026, 1, 5),
        end=date(2026, 1, 6),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    )
)

# Cancel a single occurrence (adds EXDATE to the parent series)
store.delete(uid=added.uid, recurrence_id="20260112")

# Rename a single occurrence (creates a RECURRENCE-ID override)
store.edit(
    uid=added.uid,
    item=Event(summary="Standup + Retro"),
    recurrence_id="20260119",
)

# Stop the series from Jan 26 onward (truncates UNTIL)
store.delete(
    uid=added.uid,
    recurrence_id="20260126",
    recurrence_range=Range.THIS_AND_FUTURE,
)
```

One pragmatic safeguard in `EventStore`: when looking up a `recurrence_id` against an unbounded rule, the scan stops at 100 years from today so an invalid or distant `recurrence_id` cannot send the store into an infinite loop.

---

## Querying Timelines & Materializing Slices

In application code, you rarely want to iterate over `cal.timeline` unboundedly because any calendar with an infinite `RRULE` will never terminate. Instead, use a bounded range method on `cal.timeline` (or `cal.timeline_tz(tz)` to specify an explicit viewer timezone):

```python
from datetime import datetime
from zoneinfo import ZoneInfo
from ical.timeline import materialize_timeline

tz = ZoneInfo("America/New_York")
timeline = cal.timeline_tz(tz)

start = datetime(2026, 1, 1, tzinfo=tz)
end = datetime(2026, 2, 1, tzinfo=tz)

for event in timeline.overlapping(start, end):
    print(event.start, event.summary)

# Or snapshot a bounded window for repeated scans
january = materialize_timeline(timeline, start=start, stop=end)
```

`materialize_timeline()` requires either `stop` or `max_number_of_events` so infinite rules cannot exhaust memory.

If you only need to parse and expand raw `DTSTART`, `RRULE`, `RDATE`, and `EXDATE` contentlines without a full `Calendar` or `VEVENT` model, `ical.recurrence.Recurrences` exposes the same `RulesetIterable` machinery directly:

```python
from ical.recurrence import Recurrences

recurrences = Recurrences.from_basic_contentlines(
    [
        "DTSTART:20260105T090000Z",
        "RRULE:FREQ=WEEKLY;COUNT=3",
    ]
)
for dt in recurrences.as_rrule():
    print(dt)
```

For how recurring events interact with Daylight Saving Time transitions and viewer timezones, see the [Timezones guide](timezone.html). For handling non-compliant `UNTIL` values from external feeds like Google Calendar, see the [Compatibility guide](compatibility.html).
