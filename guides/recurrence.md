# Recurrence Rules & Event Generation

If you parse an iCalendar file with a typical Python library, a recurring meeting shows up as a single `VEVENT` with a `DTSTART` and an `RRULE` string like `FREQ=WEEKLY;BYDAY=MO`. Turning that single record into "what is on my calendar this week?" is where most calendar code gets surprisingly complicated.

Recurring events can repeat forever with no end date. A calendar might hold a thousand one-off events alongside dozens of birthdays and weekly meetings that started ten years ago. Users cancel individual Tuesdays, reschedule one occurrence to Thursday, or edit "this and all following events." All of those have to merge cleanly into one chronological timeline in the viewer's local timezone.

This article is a deep dive into how `ical`'s recurrence engine works under the hood, from lazy heap merging and incremental caching to `RECURRENCE-ID` overrides and `EventStore` series splitting. If you just want quick runnable recipes, head to the [Timelines guide](timelines.md) for date-range queries or the [Store guide](store.md) for editing events and to-dos.

---

## Why `dateutil.rrule` Alone Isn't Enough

Python's `dateutil.rrule` is a battle-tested implementation of RFC 5545 recurrence math, and `ical` builds on top of it rather than reimplementing rule evaluation from scratch. On its own, though, `dateutil.rrule` leaves several hard calendar problems to the caller.

### All-day events (`DATE` values)

`dateutil.rrule` always yields `datetime.datetime` objects, even when `DTSTART` is a calendar `datetime.date`. `ical` wraps the stream in `AllDayConverter` so all-day recurrences stay `date` objects and anchor cleanly to midnight-to-midnight in the viewer's timezone.

### Combining `RRULE`, `RDATE`, and `EXDATE`

A single RFC 5545 event can define a recurrence rule, add extra ad-hoc dates or `PERIOD` spans via `RDATE`, and punch holes in the series with `EXDATE`. `RulesetIterable` combines all three into a single sorted stream. For timezone-aware dates, it compares UTC instants and keeps the original local times. When clocks fall back, the two occurrences of 01:30 remain distinct and an exclusion applies only to the matching instant.

### Daylight Saving Time edge cases

`dateutil.rrule` always steps in local wall-clock time. That is what you want for daily or weekly rules ("9:00 AM every day" stays at 9:00 AM after a clock change), but it breaks in three cases:

- Rules that repeat every N hours, minutes, or seconds without `BYHOUR`, `BYMINUTE`, or `BYSECOND` represent fixed elapsed intervals. Stepping in wall-clock time skips the repeated hour on fall-back and drops an occurrence on spring-forward, so `ical` steps those rules in UTC and converts each instant back to the local zone.
- When a daily or weekly rule lands in a spring-forward gap (such as 2:30 AM on the night clocks jump from 2:00 to 3:00), RFC 5545 says to shift it forward by the size of the jump.
- `dateutil.rrule` drops `fold=1` from `dtstart`, so a series starting on the second 1:30 AM of fall-back night gets its first occurrence shifted an hour early unless you restore `fold=1` for `dtstart` while leaving later fall-back days at `fold=0`.

### Merging multiple infinite streams

A calendar is not one rule. It is a mix of non-recurring events and arbitrarily many recurring series, some unbounded. You cannot expand everything into a list and call `sorted()`.

### Instance overrides (`RECURRENCE-ID`)

Moving or renaming a single occurrence in RFC 5545 creates a second `VEVENT` with the same `UID`. The recurrence engine has to suppress the original slot from the parent rule so the event does not appear twice.

---

## Lazy Heap Merging: Sorting Infinite Streams

Rather than materializing all events upfront, `ical` treats a calendar's timeline as a merge of sorted iterables.

In `ical/recur_adapter.py`, `merge_and_expand_items()` splits a calendar's events into:

1. One pre-sorted stream (`SortedItemIterable`) holding all non-recurring events and standalone edited instances.
2. One lazy stream (`RecurIterable`) per recurring series.

`MergedIterable` (defined in `ical/_iter_combinators.py` and re-exported from `ical/iter.py`) pulls just the *next* item from each stream and merges them with Python's `heapq.merge`. Each step pops the earliest item, yields it, and advances only that single underlying iterator by one step. Even if a calendar contains fifty unbounded `FREQ=DAILY` rules, memory stays proportional to the number of series rather than the number of occurrences.

### Deferring `Event` Construction

Constructing a full Pydantic `Event` model for every occurrence a timeline scans past would be expensive. Instead, every entry in the heap is a lightweight `SortableItem` keyed by a `Timespan` (normalized start and end timestamps).

For recurring series, `RecurAdapter.get()` wraps each occurrence in a `LazySortableItem` holding the `Timespan` and a `build()` closure. While the timeline scans past occurrences outside your query window, it compares only `Timespan` keys. The closure only runs `model_copy(update=...)` to allocate the flattened `Event` (with its updated `dtstart`, `dtend`, and `recurrence_id`) when an occurrence actually matches your query.

---

## Incremental Caching & Seekable Fast-Forwarding

Lazy merging solves memory for infinite rules, but it still leaves a real-world CPU bottleneck: repeated queries on long-lived calendars.

Consider a home automation server like Home Assistant polling "what events are active today?" every minute. If your calendar has a weekly standup or birthday that started in 2015, a naive lazy iterator has to walk through ten years of past occurrences from `DTSTART` on every single query just to reach today.

`ical` solves this in two layers.

### 1. Incremental Caching (`LazyCachedIterable`)

`RulesetIterable` wraps the underlying `dateutil.rrule` generator in `LazyCachedIterable`. The first time a query expands a rule up to 2026, those generated timestamps are kept in an internal list. On the next query, `LazyCachedIterable` uses binary search (`bisect`) over the cached prefix to jump straight to the requested date, advancing the underlying `dateutil` generator only if a query asks for dates further in the future than anything seen before.

### 2. Seekable Fast-Forwarding (`SeekableIterable`)

Range queries on `Timeline` (such as `overlapping()`, `on_date()`, `today()`, and `active_after()`) know a lower bound before iteration starts. They pass that cutoff down through `SeekableIterable.iter_after(cutoff)`:

- `MergedIterable` forwards the cutoff to every child stream.
- `SortedItemIterable` uses binary search over a pre-indexed prefix-max bound to skip non-recurring events that end before the cutoff.
- `RecurIterable` subtracts the event's `computed_duration` from the cutoff before asking `RulesetIterable` to seek, ensuring that a multi-day or ongoing event that started *before* the window but overlaps into it is never skipped.

In benchmarks on a calendar with 1,000 recurring series, the first (cold) range query takes ~2,370 ms as the rules expand and populate the cache. Subsequent (warm) queries on the same calendar drop to ~28 ms, roughly an 80× speedup with no change to the calling API.

---

## Instance Overrides (`RECURRENCE-ID`) and Exclusions (`EXDATE`)

In RFC 5545, modifying a single occurrence of a recurring event does not rewrite the `RRULE`. Instead, the calendar stores a second `VEVENT` with the same `UID` and a `RECURRENCE-ID` identifying the original start time of the occurrence it replaces. External calendars and iTIP feeds may also include `RECURRENCE-ID;RANGE=THISANDFUTURE` components that override and shift an occurrence and all subsequent occurrences of the same `UID`.

When `merge_and_expand_items()` builds a timeline:

1. It groups all components in the calendar by `UID`.
2. For each `UID`, it collects single-instance overrides into a `list` (rather than a `set`, because `RecurrenceId` inherits `str` hashing and overrides sharing a wall time across different TZIDs would collide), filtering out `RANGE=THISANDFUTURE` overrides and any component with its own `rrule` or `rdate`.
3. It wraps each recurring series in `FilteredRecurrenceIterable`, which suppresses any generated timestamp matching an overridden `recurrence_id` (comparing zoned timestamps by UTC instant and floating timestamps by wall time).
4. If the `UID` also contains `RECURRENCE-ID;RANGE=THISANDFUTURE` components (RFC 5545 §3.8.4.4), it resolves each boundary into the series's coordinate space and splits the series into separate sorted streams per slice:
   - Occurrences strictly before the first `THISANDFUTURE` boundary expand from the master.
   - Each non-recurring `THISANDFUTURE` slice applies the override's properties, duration, and wall-clock or date start shift (preserving DST wall time and PEP 495 `fold=1`) while keeping each occurrence's original unshifted `RECURRENCE-ID`. Because each slice is its own sorted stream, `MergedIterable` keeps the timeline chronologically ordered even when a `THISANDFUTURE` override shifts occurrences earlier.
   - Separate single-instance (`Range.NONE`) overrides remain unaffected by `THISANDFUTURE` overlays.
   - If a legacy `THISANDFUTURE` component carries its own `RRULE` or `RDATE`, it truncates the master before its boundary and expands its own rule.
5. Non-recurring items (including single-instance overrides) enter a single `SortedItemIterable` at their scheduled start times so they merge cleanly into the timeline without duplicating original occurrences.

Deleting a single occurrence is simpler: the parent `VEVENT` records the cancelled date in its `EXDATE` list, which `RulesetIterable` excludes during expansion.

---

## Editing Recurring Series Safely with `EventStore`

Mutating `cal.events` directly works for read-only scripts or simple creations, but editing a recurring event in an interactive calendar app requires keeping `UID`, `RECURRENCE-ID`, `EXDATE`, `UNTIL`, `SEQUENCE`, `RELATED-TO`, and `DTSTAMP` consistent.

`EventStore` handles edits across three scopes:

- Single occurrence: edits create a sibling override without adding `EXDATE`, while deletes add `EXDATE`.
- This and future: truncates the master before the split point and, for edits, forks a linked series with a new `UID`.
- Whole series: updates the master in place (pruning invalidated overrides) or deletes every component sharing that `UID`.

See [RECURRENCE-ID, RANGE=THISANDFUTURE, and Why Calendar Editing Is Hard](recurrence-editing.md) for before/after `.ics` output, `UNTIL` truncation rules, and edge cases.

### Write Side vs. Read Side: Why Both Exist

`ical` deliberately separates **how recurring edits are written** (`EventStore` / `TodoStore`) from **how calendars are expanded at query time** (`Calendar.timeline` / `merge_and_expand_items`):

| Concern | Write Side (`EventStore` / `TodoStore`) | Read / Query Side (`merge_and_expand_items`) |
| --- | --- | --- |
| **Role** | Mutates stored components safely (`add`, `edit`, `delete`) | Pure, lazy stream expansion over `SeekableIterable`s |
| **Split model** | RFC 8984 / CalExt: truncates old master + mints a **new `UID`** linked via `RELATED-TO` (`NEXT`/`FIRST`) | Supports **both** new-UID splits and imported RFC 5545 `RECURRENCE-ID;RANGE=THISANDFUTURE` overlays |
| **Why** | New-UID splits support arbitrary `RRULE` changes and avoid stacked `RANGE=THISANDFUTURE` ambiguity | External CalDAV/Exchange/iTIP feeds still emit `RECURRENCE-ID;RANGE=THISANDFUTURE` and legacy shared-UID splits on the wire |

In short, the store always writes clean, unambiguous RFC 8984 splits, while the timeline query engine stays strictly read-only and faithfully expands whatever valid RFC 5545 or RFC 8984 recurrence representation it receives.

In practice, you read expanded occurrences from `cal.timeline` first and pass an occurrence's `uid` and `recurrence_id` back to `EventStore`:

```python
from datetime import date
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore
from ical.types import Range, Recur

cal = Calendar()
store = EventStore(cal)

store.add(
    Event(
        summary="Weekly standup",
        start=date(2026, 1, 5),
        end=date(2026, 1, 6),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    )
)

# Expanded timeline events carry the uid and recurrence_id needed by EventStore
occurrences = list(cal.timeline.overlapping(date(2026, 1, 1), date(2026, 2, 1)))
jan_12, jan_19, jan_26 = occurrences[1], occurrences[2], occurrences[3]

# Cancel a single occurrence (adds EXDATE to the parent series)
store.delete(uid=jan_12.uid, recurrence_id=jan_12.recurrence_id)

# Rename a single occurrence (creates a RECURRENCE-ID override)
store.edit(
    uid=jan_19.uid,
    item=Event(summary="Standup + Retro"),
    recurrence_id=jan_19.recurrence_id,
)

# Stop the series from Jan 26 onward (truncates UNTIL to Jan 25)
store.delete(
    uid=jan_26.uid,
    recurrence_id=jan_26.recurrence_id,
    recurrence_range=Range.THIS_AND_FUTURE,
)
```

When `EventStore` checks whether a `recurrence_id` belongs to a recurring series, it delegates to `has_occurrence()` in `ical/_iter_rrule.py`. Rather than scanning linearly from `DTSTART`, `has_occurrence()` calls `SeekableIterable.iter_after()` to seek directly to the target `recurrence_id` and terminates immediately once an occurrence passes it. That keeps lookups fast and bounded even on infinite rules.

---

## Non-Gregorian recurrence (RFC 7529)

RFC 7529 adds an `RSCALE` part to `RRULE` so a rule can repeat in another calendar system. `RSCALE=HEBREW;FREQ=YEARLY` repeats on the same Hebrew date each year, which falls on a different Gregorian date every time. `DTSTART`, `UNTIL`, and every produced instance stay Gregorian dates; the calendar system only decides which days match.

Two other parts matter once a calendar can have irregular months. `SKIP` says what to do when a date does not exist in a period: `OMIT` (the default) drops it, `FORWARD` moves it to the next valid day, and `BACKWARD` moves it to the previous one. `SKIP` changes only `YEARLY` and `MONTHLY` rules: `WEEKLY` and `DAILY` rules only filter days that exist, so they never produce a date that does not exist. Leap months, like Adar I in a Hebrew leap year, are written with an `L` suffix, as in `BYMONTH=5L`. Under `RSCALE`, `BYMONTH`, `BYMONTHDAY`, `BYDAY`, and `BYSETPOS` apply to the calendar system's months and days (`BYSETPOS` is not supported on `WEEKLY` and `DAILY` rules).

`ical` expands `RSCALE` rules for `YEARLY`, `MONTHLY`, `WEEKLY`, and `DAILY` frequencies. `WEEKLY` and `DAILY` rules step through Gregorian days and use the calendar system only to filter by `BYMONTH` and `BYMONTHDAY`. Four systems are built in: `GREGORIAN`, `HEBREW`, `ISLAMIC-CIVIL`, and `ISLAMIC-TBLA`. The two Islamic systems are the arithmetic (tabular) calendars, which differ only in their epoch. The epoch of `ISLAMIC-TBLA` is one day earlier, so each of its dates falls one Gregorian day before the same `ISLAMIC-CIVIL` date. `GREGORY` and `ISLAMICC` are accepted as aliases for `GREGORIAN` and `ISLAMIC-CIVIL`. The following expands the start of Ramadan:

```python
import datetime
from ical.calendar import Calendar
from ical.event import Event
from ical.types import Recur

event = Event(
    summary="Ramadan begins",
    dtstart=datetime.date(2024, 3, 11),
    rrule=Recur.from_rrule(
        "RSCALE=ISLAMIC-CIVIL;FREQ=YEARLY;BYMONTH=9;BYMONTHDAY=1;COUNT=3"
    ),
)
cal = Calendar(events=[event])
print([ev.dtstart for ev in cal.timeline])
```

The above example will output:
```
[datetime.date(2024, 3, 11), datetime.date(2025, 3, 1), datetime.date(2026, 2, 18)]
```

The tabular calendars follow a fixed arithmetic rule, so a date can differ by a day or two from a moon-sighting or Umm al-Qura calendar. They are not built in, because they need data tables that `ical` does not ship.

### Rules that cannot be expanded

If the `RSCALE` value names a calendar system that is not built in, or the rule uses a part `ical` cannot expand in a calendar system (`BYYEARDAY`, `BYWEEKNO`, `BYHOUR`, `BYMINUTE`, `BYSECOND`, `BYSETPOS` on a `WEEKLY` or `DAILY` rule, or a sub-daily frequency), the series yields only its first occurrence, `DTSTART`. A series with no instance inside the range its calendar system supports (which ends with Gregorian year 9999) also shows only `DTSTART`. Nothing is raised on read, and the rule keeps its `RSCALE` and `SKIP` parts when written back to `.ics`, so a calendar written by a client that knows the system loses nothing.

`EventStore` and `TodoStore` refuse to edit a single instance of such a series, because they cannot tell which dates are real occurrences. Deleting or changing an instance raises `EventStoreError` (or `TodoStoreError`), while edits to the whole series work as usual:

```python
import datetime
from ical.calendar import Calendar
from ical.event import Event
from ical.exceptions import EventStoreError
from ical.store import EventStore
from ical.types import Recur

cal = Calendar()
store = EventStore(cal)
store.add(
    Event(
        summary="Moon watch",
        dtstart=datetime.date(2024, 1, 1),
        rrule=Recur.from_rrule("RSCALE=X-MOON;FREQ=MONTHLY"),
    )
)
uid = cal.events[0].uid
try:
    store.delete(uid, recurrence_id="20240201")
except EventStoreError as err:
    print("refused:", "cannot expand" in str(err))
```

The above example will output:
```
refused: True
```

---

## Querying Timelines & Materializing Slices

In application code, you rarely want to iterate over `cal.timeline` unboundedly because any calendar with an infinite `RRULE` will never terminate. Instead, use a bounded range method on `cal.timeline` (or `cal.timeline_tz(tz)` to specify an explicit viewer timezone):

```python
from datetime import date, datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore
from ical.timeline import materialize_timeline
from ical.types import Recur

cal = Calendar()
EventStore(cal).add(
    Event(
        summary="Weekly standup",
        start=date(2026, 1, 5),
        end=date(2026, 1, 6),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    )
)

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

For the full architecture and module map, see [ARCHITECTURE.md](../ARCHITECTURE.md). For how recurring events interact with Daylight Saving Time transitions and viewer timezones, see [Timezones and DST Folds in iCalendar](timezone.md). For handling non-compliant `UNTIL` values from external feeds, see the [Calendar Compatibility Guide](compatibility.md).
