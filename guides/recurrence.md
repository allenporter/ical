# Recurrence Rules & Event Generation

If you parse an iCalendar file with a typical Python library, a recurring meeting shows up as a single `VEVENT` with a `DTSTART` and an `RRULE` string like `FREQ=WEEKLY;BYDAY=MO`. Turning that single record into "what is on my calendar this week?" is where most calendar code gets surprisingly complicated.

Recurring events can repeat forever with no end date. A calendar might hold a thousand one-off events alongside dozens of birthdays and weekly meetings that started ten years ago. Users cancel individual Tuesdays, reschedule one occurrence to Thursday, or edit "this and all following events." And all of those have to merge cleanly into one chronological timeline in the viewer's local timezone.

This guide walks through how `ical` solves these problems under the hood — from lazy `heapq` merging and incremental caching to `RECURRENCE-ID` overrides and `EventStore` series splitting.

---

## Why `dateutil.rrule` Alone Isn't Enough

Python's `dateutil.rrule` is a battle-tested implementation of RFC 5545 recurrence math, and `ical` builds on top of it rather than reimplementing rule evaluation from scratch. On its own, though, `dateutil.rrule` leaves several hard calendar problems to the caller:

- **All-day events (`DATE` values)**: `dateutil.rrule` always yields `datetime.datetime` objects, even when `DTSTART` is a calendar `datetime.date`. `ical` wraps the stream in `AllDayConverter` so all-day recurrences stay `date` objects and anchor cleanly to midnight-to-midnight in the viewer's timezone.
- **Combining `RRULE`, `RDATE`, and `EXDATE`**: A single RFC 5545 event can define a recurrence rule, add extra ad-hoc dates or `PERIOD` spans via `RDATE`, and punch holes in the series with `EXDATE`. `RulesetIterable` combines all three into a single sorted stream. For timezone-aware dates it compares UTC instants and keeps the original local times. When clocks fall back, the two occurrences of 01:30 remain distinct and an exclusion applies only to the matching instant.
- **DST edge cases**: `dateutil.rrule` always steps in local wall-clock time. That is what you want for daily or weekly rules ("9:00 AM every day" stays at 9:00 AM after a clock change), but it breaks in three cases. First, rules that repeat every N hours, minutes, or seconds without `BYHOUR`/`BYMINUTE`/`BYSECOND` represent fixed elapsed intervals, so stepping in wall-clock time skips the repeated hour on fall-back and drops an occurrence on spring-forward; those rules have to be stepped in UTC and converted back to the local zone. Second, when a daily or weekly rule lands in a spring-forward gap (like 2:30 AM on the night clocks jump from 2:00 to 3:00), RFC 5545 says to shift it forward by the size of the jump. Third, `dateutil.rrule` drops `fold=1` from `dtstart`, so a series starting on the second 1:30 AM of fall-back night gets its first occurrence shifted an hour early unless you restore `fold=1` for `dtstart` while leaving later fall-back days at `fold=0`.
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

In RFC 5545, modifying a single occurrence of a recurring event does not rewrite the `RRULE`. Instead, the calendar stores a second `VEVENT` with the same `UID` and a `RECURRENCE-ID` identifying the original start time of the occurrence it replaces. External calendars and iTIP feeds may also include `RECURRENCE-ID;RANGE=THISANDFUTURE` components that override and shift an occurrence and all subsequent occurrences of the same `UID`.

When `merge_and_expand_items()` builds a timeline:

1. It groups all components in the calendar by `UID`.
2. For each `UID`, it collects single-instance overrides (components with `recurrence_id`, `range == Range.NONE`, and neither `rrule` nor `rdate`).
3. It wraps each recurring series in `FilteredRecurrenceIterable`, which suppresses any generated timestamp matching an overridden `recurrence_id` (comparing zoned timestamps by UTC instant and floating timestamps by wall time).
4. If the `UID` also contains `RECURRENCE-ID;RANGE=THISANDFUTURE` components (RFC 5545 §3.8.4.4), it resolves each boundary into the series's coordinate space and splits the series into separate sorted streams per slice:
   - Occurrences strictly before the first `THISANDFUTURE` boundary expand from the master.
   - Each non-recurring `THISANDFUTURE` slice applies the override's properties, duration, and wall-clock/date start shift (preserving DST wall time and PEP 495 `fold=1`) while keeping each occurrence's original unshifted `RECURRENCE-ID`. Because each slice is its own sorted stream, `MergedIterable` keeps the timeline chronologically ordered even when a `THISANDFUTURE` override shifts occurrences earlier.
   - Separate single-instance (`Range.NONE`) overrides remain unaffected by `THISANDFUTURE` overlays.
   - If a legacy `THISANDFUTURE` component carries its own `RRULE`/`RDATE`, it truncates the master before its boundary and expands its own rule.
5. Non-recurring items (including single-instance overrides) enter a single `SortedItemIterable` at their scheduled start times so they merge cleanly into the timeline without duplicating original occurrences.

Deleting a single occurrence is simpler: the parent `VEVENT` records the cancelled date in its `EXDATE` list, which `RulesetIterable` excludes during expansion.

---

## Editing Recurring Series Safely with `EventStore`

Mutating `cal.events` directly works for read-only scripts or simple creations, but editing a recurring event in an interactive calendar app requires keeping `UID`, `RECURRENCE-ID`, `EXDATE`, `UNTIL`, `SEQUENCE`, `RELATED-TO`, and `DTSTAMP` consistent. `EventStore` handles those transitions for you across three scopes:

- **Single occurrence (`recurrence_id` + `Range.NONE`)**: Deleting adds the date to the parent's `EXDATE`. Editing inserts a separate override `VEVENT` with that `RECURRENCE-ID`, leaving the parent's `EXDATE` untouched so timeline expansion suppresses the original slot in favor of the override.
- **This and all future occurrences (`recurrence_id` + `Range.THIS_AND_FUTURE`)**: Truncates the original series by clearing `COUNT` and setting an inclusive `UNTIL` bound strictly before the split point (converting to UTC for zoned series and pruning any `RDATE`/`EXDATE` beyond the bound). For edits, it creates a **new recurring component with a fresh `UID`** starting at the split point and links the two segments via `RELATED-TO` (`RELTYPE=NEXT` on the truncated prior series, `RELTYPE=FIRST` on the new series) per RFC 8984 §4.1.3.
- **Entire series (omit `recurrence_id`)**: Updates or deletes the parent `VEVENT` along with any single-instance overrides sharing that `UID`.

### Write Side vs. Read Side: Why Both Exist

`ical` deliberately separates **how recurring edits are written** (`EventStore` / `TodoStore`) from **how calendars are expanded at query time** (`Calendar.timeline` / `merge_and_expand_items`):

| Concern | Write Side (`EventStore` / `TodoStore`) | Read / Query Side (`merge_and_expand_items`) |
| --- | --- | --- |
| **Role** | Mutates stored components safely (`add`, `edit`, `delete`) | Pure, lazy stream expansion over `SeekableIterable`s |
| **Split model** | RFC 8984 / CalExt: truncates old master + mints a **new `UID`** linked via `RELATED-TO` (`NEXT`/`FIRST`) | Supports **both** new-UID splits and imported RFC 5545 `RECURRENCE-ID;RANGE=THISANDFUTURE` overlays |
| **Why** | New-UID splits support arbitrary `RRULE` changes and avoid stacked `RANGE=THISANDFUTURE` ambiguity | External CalDAV/Exchange/iTIP feeds still emit `RECURRENCE-ID;RANGE=THISANDFUTURE` and legacy shared-UID splits on the wire |

In short: the store always writes clean, unambiguous RFC 8984 splits, while the timeline query engine stays strictly read-only and faithfully expands whatever valid RFC 5545 or RFC 8984 recurrence representation it receives.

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
