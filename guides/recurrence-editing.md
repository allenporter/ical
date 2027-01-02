# RECURRENCE-ID, RANGE=THISANDFUTURE, and Why Calendar Editing Is Hard

A weekly team standup is stored in iCalendar as one `VEVENT` with an `RRULE`. When a user clicks Tuesday's standup and drags it to Thursday, or moves "this and all following meetings" from 9:00 AM to 10:00 AM, the application cannot simply update one row in a table. It has to rewrite a compact recurrence description without breaking every other week, losing earlier edits, or tripping over a Daylight Saving Time shift.

This article walks through how recurring edits look on the `.ics` wire, why `RECURRENCE-ID` and `RANGE=THISANDFUTURE` have so many sharp edges, and how `EventStore` handles those transitions. For quick CRUD recipes, start with [Managing Events and To-Dos with Stores](store.md) or [Querying Calendars, Timelines, and Components](timelines.md). For how `ical` expands and caches recurrence streams at read time, see [Recurrence Rules and Event Generation](recurrence.md).

## The user story: one weekly standup, two edits

Suppose you have a weekly standup every Monday from 9:00 to 9:30 AM in `America/New_York`, running for five weeks starting March 2, 2026:

- March 2, 2026 (EST, UTC-5)
- March 9, 2026 (EDT, UTC-4 — the day after US spring-forward on March 8)
- March 16, 2026 (EDT, UTC-4)
- March 23, 2026 (EDT, UTC-4)
- March 30, 2026 (EDT, UTC-4)

You want to:

1. Move just the March 9 meeting to Thursday, March 12 at 10:00 AM for a client demo.
2. Move the March 16 meeting and all following occurrences to 10:00 AM.

Here is the starting state created with `EventStore`:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.store import EventStore
from ical.types import Range, Recur

_TZ = ZoneInfo("America/New_York")

cal = Calendar()
store = EventStore(cal)
store.add(
    Event(
        uid="standup-2026",
        summary="Weekly Standup",
        start=datetime.datetime(2026, 3, 2, 9, 0, tzinfo=_TZ),
        end=datetime.datetime(2026, 3, 2, 9, 30, tzinfo=_TZ),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=5"),
    )
)

print(IcsCalendarStream.calendar_to_ics(cal))
```

Serialized output (`VTIMEZONE` omitted for brevity; `EventStore` injects the `America/New_York` `VTIMEZONE` into `cal.timezones` automatically, and timestamps reflect when the code runs):

```text
BEGIN:VCALENDAR
PRODID:-//github.com/allenporter/ical//14.4.0//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20261223T191728Z
UID:standup-2026
DTSTART;TZID=America/New_York:20260302T090000
DTEND;TZID=America/New_York:20260302T093000
SUMMARY:Weekly Standup
CREATED:20261223T191728Z
RRULE:FREQ=WEEKLY;COUNT=5
SEQUENCE:0
END:VEVENT
END:VCALENDAR
```

At this point, there is only one `VEVENT` in the file. The five Monday slots exist only when a calendar reader expands `RRULE:FREQ=WEEKLY;COUNT=5`.

## Editing one occurrence with `RECURRENCE-ID`

To move only the March 9 instance, query that date from `cal.timeline_tz(_TZ)` and pass the occurrence's `uid` and `recurrence_id` to `store.edit(...)`:

```python
mar9 = next(cal.timeline_tz(_TZ).on_date(datetime.date(2026, 3, 9)))
store.edit(
    mar9.uid,
    Event(
        summary="Weekly Standup (Client Demo)",
        start=datetime.datetime(2026, 3, 12, 10, 0, tzinfo=_TZ),
    ),
    recurrence_id=mar9.recurrence_id,
)

print(IcsCalendarStream.calendar_to_ics(cal))
```

After this edit, the calendar contains two `VEVENT` components sharing `UID:standup-2026`:

```text
BEGIN:VCALENDAR
PRODID:-//github.com/allenporter/ical//14.4.0//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20261223T191728Z
UID:standup-2026
DTSTART;TZID=America/New_York:20260302T090000
DTEND;TZID=America/New_York:20260302T093000
SUMMARY:Weekly Standup
CREATED:20261223T191728Z
RRULE:FREQ=WEEKLY;COUNT=5
SEQUENCE:0
END:VEVENT
BEGIN:VEVENT
DTSTAMP:20261223T191728Z
UID:standup-2026
DTSTART;TZID=America/New_York:20260312T100000
DTEND;TZID=America/New_York:20260312T103000
SUMMARY:Weekly Standup (Client Demo)
CREATED:20261223T191728Z
LAST-MODIFIED:20261223T191728Z
RECURRENCE-ID;TZID=America/New_York:20260309T090000
SEQUENCE:1
END:VEVENT
END:VCALENDAR
```

Three details matter here:

1. `RECURRENCE-ID` points to the original slot (`20260309T090000`), not the moved start time (`20260312T100000`). That is what tells readers which occurrence from `RRULE` to replace.
2. `DTEND` moved automatically from 9:30 to 10:30 AM because `EventStore` preserves the original 30-minute duration when `start` changes without an explicit `end` or `duration`.
3. The master `VEVENT` has no `EXDATE`.

### Why single-instance edits do not add `EXDATE`

Editing one occurrence does not require adding an `EXDATE` to the master `VEVENT`. In `ical`, `EventStore` writes only the sibling `RECURRENCE-ID` override for edits (the `RFC_OVERRIDE_ONLY` policy in [Specification-Driven Verification and Bounded Model Checking](verification.md)) and reserves `EXDATE` for deletions.

RFC 5545 Section 3.8.5.1 defines `EXDATE` as excluding dates generated by `RRULE` and `RDATE`, not sibling `RECURRENCE-ID` overrides, and RFC 8984 Section 4.3.5 forbids marking a slot as excluded while also patching its properties. Leaving `EXDATE` off the master keeps the wire format clean: an occurrence is either deleted (`EXDATE`) or overridden (sibling `RECURRENCE-ID`). Some legacy calendar stores write both (dual-`EXDATE`); `ical` reads and expands those files cleanly, preserves valid dual-`EXDATE` overrides on whole-series edits, and strips dual-`EXDATE`s for overrides discarded by `THIS_AND_FUTURE`.

## Editing "this and future": splits vs. `RANGE=THISANDFUTURE`

Next, move the March 16 standup and every occurrence after it to 10:00 AM. Pass `recurrence_range=Range.THIS_AND_FUTURE`:

```python
mar16 = next(cal.timeline_tz(_TZ).on_date(datetime.date(2026, 3, 16)))
store.edit(
    mar16.uid,
    Event(
        uid="standup-2026-v2",
        summary="Weekly Standup (New Time)",
        start=datetime.datetime(2026, 3, 16, 10, 0, tzinfo=_TZ),
    ),
    recurrence_id=mar16.recurrence_id,
    recurrence_range=Range.THIS_AND_FUTURE,
)

print(IcsCalendarStream.calendar_to_ics(cal))
for occ in cal.timeline_tz(_TZ).overlapping(
    datetime.date(2026, 3, 1), datetime.date(2026, 4, 5)
):
    print(occ.start.isoformat(), "|", occ.uid, "|", occ.recurrence_id, "|", occ.summary)
```

Passing `uid="standup-2026-v2"` sets a readable identifier for the new segment; if you omit `uid`, `Event(...)` generates a fresh UUID automatically. Here is the serialized output:

```text
BEGIN:VCALENDAR
PRODID:-//github.com/allenporter/ical//14.4.0//EN
VERSION:2.0
BEGIN:VEVENT
DTSTAMP:20261223T191728Z
UID:standup-2026
DTSTART;TZID=America/New_York:20260302T090000
DTEND;TZID=America/New_York:20260302T093000
SUMMARY:Weekly Standup
CREATED:20261223T191728Z
LAST-MODIFIED:20261223T191728Z
RELATED-TO;RELTYPE=NEXT:standup-2026-v2
RRULE:FREQ=WEEKLY;UNTIL=20260316T125959Z
SEQUENCE:1
END:VEVENT
BEGIN:VEVENT
DTSTAMP:20261223T191728Z
UID:standup-2026
DTSTART;TZID=America/New_York:20260312T100000
DTEND;TZID=America/New_York:20260312T103000
SUMMARY:Weekly Standup (Client Demo)
CREATED:20261223T191728Z
LAST-MODIFIED:20261223T191728Z
RECURRENCE-ID;TZID=America/New_York:20260309T090000
SEQUENCE:1
END:VEVENT
BEGIN:VEVENT
DTSTAMP:20261223T191728Z
UID:standup-2026-v2
DTSTART;TZID=America/New_York:20260316T100000
DTEND;TZID=America/New_York:20260316T103000
SUMMARY:Weekly Standup (New Time)
CREATED:20261223T191728Z
RELATED-TO;RELTYPE=FIRST:standup-2026
RRULE:FREQ=WEEKLY;COUNT=3
SEQUENCE:0
END:VEVENT
END:VCALENDAR
```

And the expanded timeline produces all five meetings in order:

```text
2026-03-02T09:00:00-05:00 | standup-2026 | 20260302T090000 | Weekly Standup
2026-03-12T10:00:00-04:00 | standup-2026 | 20260309T090000 | Weekly Standup (Client Demo)
2026-03-16T10:00:00-04:00 | standup-2026-v2 | 20260316T100000 | Weekly Standup (New Time)
2026-03-23T10:00:00-04:00 | standup-2026-v2 | 20260323T100000 | Weekly Standup (New Time)
2026-03-30T10:00:00-04:00 | standup-2026-v2 | 20260330T100000 | Weekly Standup (New Time)
```

Notice what changed on each segment:

- The original master (`standup-2026`) dropped `COUNT=5`, gained `UNTIL=20260316T125959Z`, bumped `SEQUENCE` to `1`, and linked forward with `RELATED-TO;RELTYPE=NEXT:standup-2026-v2`.
- The earlier March 9 override stayed attached to `standup-2026`.
- The new series (`standup-2026-v2`) started at `2026-03-16T10:00:00` with `SEQUENCE:0`, reduced `COUNT` from `5` to `3` (accounting for the two prior slots on March 2 and March 9), and linked back to the root with `RELATED-TO;RELTYPE=FIRST:standup-2026`.

### Three ways `THIS_AND_FUTURE` appears in iCalendar

Calendar specifications and servers represent "this and all future occurrences" in three different ways:

| Representation | Wire shape | How `ical` handles it |
| --- | --- | --- |
| RFC 8984 / CalExt split (new `UID`) | Original master truncated with `UNTIL` (or `RRULE` dropped if no occurrence falls before the split, or left unchanged if it already ended earlier) and linked via `RELATED-TO;RELTYPE=NEXT`; new `UID` starts at split point with `RELTYPE=FIRST` | Written by `EventStore` and `TodoStore`; expanded as two independent series |
| RFC 5545 Section 3.8.4.4 `RANGE=THISANDFUTURE` | Single `UID`; sibling `VEVENT` carries `RECURRENCE-ID;RANGE=THISANDFUTURE` and shifted `DTSTART` / properties | Read and expanded by `cal.timeline` / `cal.timeline_tz(tz)` (not emitted by `EventStore`) |
| Legacy shared-`UID` split | Single `UID`; truncated master plus a second recurring `VEVENT` carrying `RECURRENCE-ID` and its own `RRULE` or `RDATE` | Read and expanded by `cal.timeline` / `cal.timeline_tz(tz)` |

`EventStore` and `TodoStore` write RFC 8984 new-`UID` splits instead of emitting `RECURRENCE-ID;RANGE=THISANDFUTURE` because a separate `UID` can express any `RRULE` change cleanly and avoids ambiguous stacked `RANGE=THISANDFUTURE` overlays across clients that interpret that parameter inconsistently.

At read time, external CalDAV, Exchange, and iTIP feeds still deliver `RECURRENCE-ID;RANGE=THISANDFUTURE` components (see the [Calendar Compatibility Guide](compatibility.md) for handling non-compliant feeds from those providers). Suppose an external server sends `imported.ics`:

```ics
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Calendar//EN
BEGIN:VEVENT
UID:imported-standup
DTSTAMP:20260301T120000Z
DTSTART;TZID=America/New_York:20260302T090000
DTEND;TZID=America/New_York:20260302T093000
SUMMARY:Weekly Standup
RRULE:FREQ=WEEKLY;COUNT=5
END:VEVENT
BEGIN:VEVENT
UID:imported-standup
DTSTAMP:20260305T120000Z
SEQUENCE:1
RECURRENCE-ID;TZID=America/New_York;RANGE=THISANDFUTURE:20260316T090000
DTSTART;TZID=America/New_York:20260316T100000
DTEND;TZID=America/New_York:20260316T104500
SUMMARY:Weekly Standup (New Time)
END:VEVENT
END:VCALENDAR
```

When `ical` reads it, the timeline applies the override's properties, duration, and wall-clock shift from the boundary onward while keeping each occurrence's original unshifted `RECURRENCE-ID`:

```python
import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from ical.calendar_stream import IcsCalendarStream

_TZ = ZoneInfo("America/New_York")
imported_cal = IcsCalendarStream.calendar_from_ics(
    Path("imported.ics").read_text(encoding="utf-8")
)
for occ in imported_cal.timeline_tz(_TZ).overlapping(
    datetime.date(2026, 3, 1), datetime.date(2026, 4, 5)
):
    print(f"{occ.start.isoformat()} -> {occ.end.isoformat()} | rid={occ.recurrence_id} | {occ.summary}")
```

Output:

```text
2026-03-02T09:00:00-05:00 -> 2026-03-02T09:30:00-05:00 | rid=20260302T090000 | Weekly Standup
2026-03-09T09:00:00-04:00 -> 2026-03-09T09:30:00-04:00 | rid=20260309T090000 | Weekly Standup
2026-03-16T10:00:00-04:00 -> 2026-03-16T10:45:00-04:00 | rid=20260316T090000 | Weekly Standup (New Time)
2026-03-23T10:00:00-04:00 -> 2026-03-23T10:45:00-04:00 | rid=20260323T090000 | Weekly Standup (New Time)
2026-03-30T10:00:00-04:00 -> 2026-03-30T10:45:00-04:00 | rid=20260330T090000 | Weekly Standup (New Time)
```

Notice that on March 16, 23, and 30, `start` and `end` shift to 10:00–10:45 AM, while `recurrence_id` remains at `090000` (the original unshifted slot). See [Recurrence Rules and Event Generation](recurrence.md) for how `ical` slices these streams to keep timeline iteration sorted even when an override shifts occurrences earlier.

## Why timezone-aware `UNTIL` and DST break naive code

In RFC 5545, `UNTIL` is **inclusive**: if you set `UNTIL` equal to the split occurrence's start time, that occurrence still belongs to the old series and appears twice. To stop the original series strictly before the split point, `EventStore` applies three different rules depending on the value type of `DTSTART`:

| `DTSTART` value type | Truncation rule | Example split point | Resulting `UNTIL` |
| --- | --- | --- | --- |
| Timezone-aware `DATE-TIME` | Convert split instant to UTC and subtract 1 second | `2026-03-16 09:00 EDT` (`13:00:00Z`) | `20260316T125959Z` |
| Floating `DATE-TIME` | Subtract 1 second in local wall time | `2026-03-04 08:00:00` | `20260304T075959` |
| All-day `DATE` | Subtract 1 day | `2026-03-16` | `20260315` |

The March 2026 standup illustrates why timezone conversion matters at the split point rather than reusing the master's `DTSTART` offset. The series starts on March 2 in EST (UTC-5, `14:00:00Z`), then US Daylight Saving Time begins on March 8. By March 16, 9:00 AM in `America/New_York` is EDT (UTC-4, `13:00:00Z`). Naive code that copied the March 2 offset would compute `UNTIL=20260316T135959Z`, leaving March 16 inside the truncated master and duplicating it alongside the new series.

Fall-back transitions add another wrinkle. When clocks repeat 1:30 AM on November 1, 2026 in `America/New_York`, two distinct instants share the same local wall-clock time. `ical` distinguishes them by encoding the second occurrence's `RECURRENCE-ID` in UTC:

```text
2026-11-01T01:30:00-04:00  fold=0  rid=20261101T013000
2026-11-01T01:30:00-05:00  fold=1  rid=20261101T063000Z
```

For full coverage of DST folds, gaps, and `VTIMEZONE` synthesis, see [Timezones and DST Folds in iCalendar](timezone.md).

## How a store edit executes

Every call to `store.edit(...)`—whether it updates a whole series, forks a single occurrence, or splits a series at `THIS_AND_FUTURE`—follows the same four-stage pipeline:

1. **Resolve the target and mode.** The store checks that the series can be expanded, matches the target component(s) by `UID` and `RECURRENCE-ID`, and chooses one of three paths:
   - *Whole-series edit* when no `recurrence_id` is given, or when a `THIS_AND_FUTURE` edit starts on the very first occurrence of the series (so no split is needed).
   - *Single-instance edit* (`Range.NONE`) targeting an existing single-instance override in place, or the recurring master when forking a new override.
   - *Split edit* (`Range.THIS_AND_FUTURE`) targeting the recurring master at the split point.
2. **Plan the updates without mutating state.** Using the fields set on the caller's patch object, the store computes the new field values in plain dictionaries: bumping `SEQUENCE` and `LAST-MODIFIED`, shifting `DTEND` or `DUE` to preserve duration when `DTSTART` moves, clearing mutually exclusive `DURATION` / `DTEND` fields, and—for splits—computing both the truncated master (`UNTIL` and pruned `RDATE`s) and the new future segment linked with `RELATED-TO`.
3. **Validate atomically before touching the calendar.** Every updated or newly forked component is constructed and validated as a Pydantic model, and any required `VTIMEZONE` definitions are resolved up front. If validation fails (for example, an invalid `RRULE` on a single instance or an unsupported fixed-offset timezone), `StoreError` is raised and the calendar's item list and timezones remain unchanged.
4. **Commit and prune unused timezones.** Once validation succeeds, the store adds any new `VTIMEZONE`s, applies the item replacements or insertions, removes overrides invalidated by a reschedule or split, and prunes any `VTIMEZONE`s that are no longer referenced by any component on the calendar.

Separating pure planning and validation (steps 2–3) from in-place mutation (step 4) is what makes failed edits atomic across multi-component operations like `THIS_AND_FUTURE` splits.

## Edge cases `EventStore` handles

The table below summarizes how `EventStore` handles common multi-step editing edge cases:

| Scenario | Behavior in `EventStore` |
| --- | --- |
| Editing an already-edited single instance | Updates the existing override component in place instead of creating a duplicate `(UID, RECURRENCE-ID)` pair, keeps `RECURRENCE-ID` fixed to the original slot when omitted from the patch, increments `SEQUENCE`, and preserves the override's own prior duration if `start` moves again without an explicit `end` or `duration`. |
| Editing a single instance at a `RANGE=THISANDFUTURE` boundary | Advances the existing `RANGE=THISANDFUTURE` override to the next occurrence (or replaces it if none remain) so two components never share the same `(UID, RECURRENCE-ID)`. |
| Deleting an already-edited single instance | Removes the override component and adds an `EXDATE` for the original slot on the master so the unedited occurrence does not reappear. |
| `THIS_AND_FUTURE` edit or delete on the first occurrence | Updates the master in place (without splitting) or deletes the whole series instead of emitting an invalid `UNTIL < DTSTART` rule. Unlike a plain whole-series edit, a first-instance `THIS_AND_FUTURE` edit discards all standalone overrides, strips legacy dual-`EXDATE`s for them, shifts same-class `UNTIL`/`RDATE`/`EXDATE` values by the wall-clock delta, and makes the edited occurrence the new `DTSTART`. If that occurrence is only an `RDATE` and the edit sets no `rrule`, `DTSTART` and an edited `DTEND`/`DUE` are shifted by the delta instead. |
| `THIS_AND_FUTURE` edit that includes `rrule` | Treats an unchanged `rrule` as omitted, so `UNTIL`, `RDATE`, and `EXDATE` shift with `DTSTART` and a split keeps the remaining `COUNT`. A changed `rrule` is used as given and prunes `EXDATE`s that no longer match it. |
| Single-instance overrides around a `THIS_AND_FUTURE` split | Discards standalone overrides at or after the split point and keeps earlier overrides attached to the truncated master. If truncating removes both `RRULE` and `RDATE` while an earlier override still references the master, `EventStore` sets `RDATE` to `[DTSTART]` so the timeline still suppresses the original slot. |
| Re-splitting an already-split segment | Preserves `RELATED-TO;RELTYPE=FIRST` pointing to the root `UID` and transfers any existing `RELTYPE=NEXT` link onto the new middle segment so the chain order stays intact. |
| Whole-series edit with existing overrides | Preserves all overrides when `DTSTART`, `RRULE`, and `RDATE` stay the same. A reschedule preserves overrides that still match the master's new schedule and prunes the others. |
| Setting a new `RRULE` on a single instance | Passing a different `rrule` while forking from the master, or any `rrule` when re-editing an existing single-instance override, raises `EventStoreError` (subclass of `StoreError`) without modifying `cal.events`. |

You can see the re-edit and delete interaction directly:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore
from ical.types import Recur

_TZ = ZoneInfo("America/New_York")
cal = Calendar()
store = EventStore(cal)
store.add(
    Event(
        uid="edge-demo",
        summary="Weekly Review",
        start=datetime.datetime(2026, 3, 2, 9, 0, tzinfo=_TZ),
        end=datetime.datetime(2026, 3, 2, 9, 30, tzinfo=_TZ),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=4"),
    )
)

mar9 = next(cal.timeline_tz(_TZ).on_date(datetime.date(2026, 3, 9)))

# Override March 9: move to Tuesday March 10 and extend duration to 60 minutes
store.edit(
    mar9.uid,
    Event(
        summary="Weekly Review (Extended)",
        start=datetime.datetime(2026, 3, 10, 10, 0, tzinfo=_TZ),
        end=datetime.datetime(2026, 3, 10, 11, 0, tzinfo=_TZ),
    ),
    recurrence_id=mar9.recurrence_id,
)

# Re-edit the same occurrence: move start again without passing end
store.edit(
    mar9.uid,
    Event(start=datetime.datetime(2026, 3, 11, 11, 0, tzinfo=_TZ)),
    recurrence_id=mar9.recurrence_id,
)

override = next(e for e in cal.events if e.recurrence_id is not None)
print(
    f"events={len(cal.events)} rid={override.recurrence_id} "
    f"duration={override.computed_duration} seq={override.sequence}"
)

# Delete the edited occurrence: removes override and adds EXDATE to master
store.delete(mar9.uid, recurrence_id=mar9.recurrence_id)
print(f"events={len(cal.events)} master_exdate={cal.events[0].exdate}")
```

Output:

```text
events=2 rid=20260309T090000 duration=1:00:00 seq=2
events=1 master_exdate=[datetime.datetime(2026, 3, 9, 9, 0, tzinfo=zoneinfo.ZoneInfo(key='America/New_York'))]
```

And if a caller attempts a disallowed change, such as replacing `rrule` on a single instance, `EventStore` fails before mutating the calendar:

```python
from ical.exceptions import StoreError

mar16 = next(cal.timeline_tz(_TZ).on_date(datetime.date(2026, 3, 16)))
try:
    store.edit(
        mar16.uid,
        Event(rrule=Recur.from_rrule("FREQ=DAILY;COUNT=2")),
        recurrence_id=mar16.recurrence_id,
    )
except StoreError as err:
    print(type(err).__name__, "->", err)
```

Output:

```text
EventStoreError -> Can't update single instance with rrule (rrule=freq=<Frequency.DAILY: 'DAILY'> until=None count=2 interval=1 by_weekday=[] by_month_day=[] by_month=[] by_setpos=[] by_hour=[] by_minute=[] by_second=[] by_year_day=[] by_week_no=[] wkst=None)
```

`tests/spec/` checks these rules across multi-step edit sequences using bounded model checking and an independent reference oracle. See [Specification-Driven Verification and Bounded Model Checking](verification.md) for how it verifies invariants such as unique `(UID, RECURRENCE-ID)` keys and failure atomicity.

## How this compares with other Python calendar libraries

Python iCalendar libraries differ in how much of the recurring-edit lifecycle they manage for you:

| Responsibility | `ical` (`EventStore` / `TodoStore`) | `icalendar` (+ `recurring-ical-events`) | `ics.py` |
| --- | --- | --- | --- |
| Read & expand `RRULE` / `EXDATE` / `RECURRENCE-ID` | Built-in via `cal.timeline` / `cal.timeline_tz(tz)` | Reading via `recurring-ical-events` | Not built-in |
| Single-instance override creation & in-place re-edit | Handled by `store.edit(uid, ..., recurrence_id=...)` | Manual override management (deduplication, re-edit, duration preservation) | Manual |
| Single-instance delete (`EXDATE` + override cleanup) | Handled by `store.delete(uid, recurrence_id=...)` | Manual | Manual |
| `THIS_AND_FUTURE` split (`UNTIL`, `COUNT`, `RELATED-TO`, `RDATE`/`EXDATE` pruning) | Handled with `recurrence_range=Range.THIS_AND_FUTURE` | Manual | Manual |
| `VTIMEZONE` injection | Handled automatically on add/edit | Explicit `Calendar.add_missing_timezones()` call | Manual |
| Revision fields (`DTSTAMP`, `SEQUENCE`, `LAST-MODIFIED`) | Handled automatically | Manual | Manual |

With `icalendar`, you get direct access to the raw component tree, which is a good fit when you need Python < 3.11 or low-level property control. High-level recurring-event editing has not traditionally been built in (though work in that ecosystem is evolving), so applications editing recurring series directly have to maintain these invariants themselves: DST-safe UTC `UNTIL` bounds, pinned `RECURRENCE-ID` values across re-edits, `DTEND`/`DURATION` exclusivity, remaining `COUNT` updates, and `EXDATE`/`RDATE`/override cleanup. `EventStore` packages that state machine into a tested API while keeping `cal.events` directly inspectable and serializable to standard `.ics`.

## Where to go next

- [Managing Events and To-Dos with Stores](store.md) for everyday `EventStore` and `TodoStore` workflows, partial updates, and `todo_list()`.
- [Recurrence Rules and Event Generation](recurrence.md) for lazy expansion, prefix caching, and read-side `RANGE=THISANDFUTURE` stream slicing.
- [Timezones and DST Folds in iCalendar](timezone.md) for DST gaps, folds, and `VTIMEZONE` handling.
- [Specification-Driven Verification and Bounded Model Checking](verification.md) for how `ical` verifies recurrence-editing invariants across multi-step edit sequences.
- [ARCHITECTURE.md](../ARCHITECTURE.md) for the module map covering `ical/store.py`, `ical/_store_recur.py`, and `ical/_recur_range.py`.
