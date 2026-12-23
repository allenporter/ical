# Timezones, DST Folds, and TZif in iCalendar

Timezone handling in RFC 5545 is a frequent source of subtle bugs in Python calendar applications. Calendars arrive with missing `VTIMEZONE` blocks or non-standard timezone names, host timezone databases drift across machines, Daylight Saving Time (DST) transitions shift or repeat wall-clock times twice a year, and Python's own timezone ecosystem has evolved through several incompatible APIs.

> If you only need a quick way to query a calendar in a specific timezone (such as `cal.timeline_tz(ZoneInfo(...))`), see the [Timelines guide](timelines.md). This article is the deeper technical reference on how timezones, DST folds, `TZif` parsing, and real-world calendar quirks work in RFC 5545 and `ical`.

---

## Core Concepts: Timezones, All-Day Events, and the Viewer

Before getting into Python libraries and RFC details, it helps to separate the three temporal types a calendar can hold and how they are projected onto a single timeline.

### Timezone-Aware vs. Floating Time

A calendar event is scheduled for humans, so it usually has a local wall-clock time like 9:00 AM. On its own, that local time is ambiguous.

A timezone-aware event pins that wall-clock time to a specific instant. A 9:00 AM business meeting hosted in `America/New_York` (or defined in UTC) happens at one moment worldwide, so attendees in other zones see it shifted to their own local time.

A floating event intentionally stays unpinned. A "Breakfast at 8:00 AM" event during a trip should stay at 8:00 AM local time wherever you are, rather than moving to 5:00 AM or 11:00 PM as you travel. In iCalendar, floating times are naive `DATE-TIME` values (such as `20260709T080000`, with no `Z` suffix and no `TZID` parameter), interpreted in the local timezone of whoever is viewing the calendar.

### All-Day Events (Date Values)

Events without a time of day, such as birthdays, holidays, or vacations, use the iCalendar `DATE` value type (for example, `VALUE=DATE:20260709`). All-day events have no timezone: they represent the full calendar day for the observer, regardless of the observer's UTC offset.

### The Viewer Timezone

A single calendar often mixes timezone-aware datetimes, floating datetimes, and all-day dates. To place all of them on one chronological timeline, an application picks a perspective called the viewer timezone:

- Timezone-aware events are converted from their stored timezone (or UTC) into the viewer's timezone.
- Floating events are evaluated as local wall-clock times in the viewer's timezone.
- All-day events span midnight to midnight on that calendar date in the viewer's timezone.

In `ical`, `cal.timeline` defaults to the local system timezone, and `cal.timeline_tz(...)` evaluates the same calendar from any explicit viewer timezone:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.event import Event

cal = Calendar()
cal.events.append(
    Event(
        summary="New York Standup",
        start=datetime.datetime(2026, 7, 9, 9, 0, tzinfo=ZoneInfo("America/New_York")),
        end=datetime.datetime(2026, 7, 9, 9, 30, tzinfo=ZoneInfo("America/New_York")),
    )
)
cal.events.append(
    Event(
        summary="Breakfast",
        start=datetime.datetime(2026, 7, 9, 8, 0),
        end=datetime.datetime(2026, 7, 9, 8, 30),
    )
)
cal.events.append(
    Event(
        summary="Summer Holiday",
        start=datetime.date(2026, 7, 9),
        end=datetime.date(2026, 7, 10),
    )
)

timeline = cal.timeline_tz(ZoneInfo("America/Los_Angeles"))
for event in timeline.on_date(datetime.date(2026, 7, 9)):
    print(f"{event.summary}: {event.start}")
```

Separating the stored representation from the viewer timezone keeps the underlying calendar portable while rendering events in the right local order for any observer.

---

## Python's Timezone Ecosystem

Python's timezone history explains why multiple timezone libraries still appear across calendar codebases. Two historical gaps drove that fragmentation:

1. Python originally shipped without an IANA timezone database, so projects had to pull in external packages.
2. Early versions of `datetime.tzinfo` could not represent DST transition gaps (skipped hours) or folds (repeated hours), leaving ambiguous wall-clock times unrepresentable in standard constructors.

### Pre-PEP 495: `pytz`

Before the standard library could read the [IANA Time Zone Database](https://www.iana.org/time-zones) (see also the [IANA tz links](https://data.iana.org/time-zones/tz-link.html)), `pytz` filled the gap by bundling it.

Because standard `datetime` constructors could not disambiguate folds or gaps at the time, `pytz` bypassed them and required `.localize()` and `.normalize()` calls. Passing a `pytz` zone directly to `datetime(..., tzinfo=...)` attached the zone's earliest historical offset (such as Local Mean Time; see [UTC time off by 53 minutes?](https://github.com/stub42/pytz/issues/12)), earning `pytz` its reputation as [The Fastest Footgun in the West](https://ganssle.io/articles/2018/03/pytz-fastest-footgun.html). `pytz` also lacks a public API to inspect raw transition rules when generating RFC 5545 `VTIMEZONE` components.

### `dateutil.tz`

Used alongside `dateutil.rrule` for recurrence expansion, `dateutil.tz` supports several backends under one API, including binary `TZif` files (`tz.tzfile`), the Windows Registry (`tz.tzwin`), POSIX strings (`tz.tzstr`), and local system time (`tz.tzlocal`). Historically, `tz.tzfile` focused on v1 headers and transition tables rather than exposing the v2/v3 POSIX footer rules defined in [RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536.html) that are needed to synthesize future-facing `VTIMEZONE` components.

### PEP 495 and PEP 615: Modern Standard Library Support

Python 3.6 and 3.9 closed most of those gaps in the standard library:

- PEP 495 added the `fold` attribute so `tzinfo` implementations can represent repeated fall-back times and skipped spring-forward gaps directly in standard `datetime` constructors.
- PEP 615 added `zoneinfo.ZoneInfo`, giving Python native access to the host operating system's IANA database (or the PyPI `tzdata` package on platforms without one, such as Windows).

Two constraints remain for an iCalendar library. First, `ZoneInfo` is an opaque wrapper: it evaluates offsets for any timestamp, but it does not expose the underlying transition tables or POSIX recurrence rules needed to emit a `VTIMEZONE` block. Second, iCalendar files can define custom `VTIMEZONE` rules whose `TZID` does not exist in IANA at all.

### How `ical` Delegates Across Backends

`ical` combines standard `zoneinfo.ZoneInfo` with two focused internal components:

- Standard IANA timezone names (like `America/New_York`) use `zoneinfo.ZoneInfo` directly for datetime arithmetic, fold handling, and interoperability with the rest of the Python ecosystem.
- Exporting `VTIMEZONE` blocks uses `ical`'s zero-dependency binary `TZif` parser (`ical.tzif`), which reads the same system `TZPATH` and `tzdata` sources as `zoneinfo` to extract future observance rules.
- Custom or non-IANA `VTIMEZONE` definitions imported from an `.ics` stream are parsed into `IcsTimezoneInfo` (a `datetime.tzinfo` subclass in `ical/timezone.py`) that resolves offsets from the stream's own `STANDARD` and `DAYLIGHT` `RRULE`/`RDATE` observances.

---

## DST Transitions and Recurrence Expansion

Expanding recurring events across DST boundaries is a classic failure mode in calendar code.

Consider a weekly meeting at 9:00 AM `America/New_York`:
- In February (Standard Time, UTC-5), 9:00 AM EST is 2:00 PM UTC.
- In April (Daylight Saving Time, UTC-4), 9:00 AM EDT is 1:00 PM UTC.

If recurrence expansion runs in UTC or on naive datetimes that are converted afterward, the meeting drifts to 10:00 AM or 8:00 AM local time when clocks change.

`ical` expands daily and coarser rules in local time using `dateutil.rrule` with the event's `tzinfo` intact, so each generated occurrence picks up the active UTC offset for its own date without wall-clock drift. For the full picture of recurrence expansion, overrides, and store edits, see the [Recurrence guide](recurrence.md).

### Ambiguous Local Times During Fall-Back

Under RFC 5545 Section 3.3.5, a zoned local time is written as:

```ics
DTSTART;TZID=America/New_York:20261101T013000
```

During a fall-back DST transition, 1:30 AM occurs twice: first in EDT (UTC-4) and an hour later in EST (UTC-5). Because iCalendar has no parameter to encode a `fold` or active UTC offset alongside `TZID`, a serialized local time cannot explicitly select the second occurrence.

RFC 5545 Section 3.3.5 resolves the ambiguity by fiat:
> "If, based on the definition of the referenced time zone, the local time described occurs more than once (when changing from daylight to standard time), the DATE-TIME value refers to the first occurrence of the referenced time."

`ical` follows this rule across both timezone backends:
- `zoneinfo.ZoneInfo` defaults to `fold=0` (the first occurrence, EDT), matching RFC 5545, while `fold=1` selects the second occurrence (EST).
- `IcsTimezoneInfo` honors `dt.fold` in `utcoffset()` (defaulting to `fold=0`) and overrides `fromutc()` so converting a UTC timestamp back to local time sets `fold=1` on the second occurrence of a repeated hour.

### Python `datetime` Gotchas Around DST

PEP 495 has three behaviors that regularly trip up calendar logic during DST transitions:

#### Equality ignores `fold` within the same zone

Comparing two aware datetimes that share the same `tzinfo` only compares their wall-clock fields. The two 1:30 AM instants on fall-back night compare equal (`==`) and produce the same `hash()`. Putting local datetimes directly into a `set` or `dict` for deduplication, `EXDATE` matching, or `RECURRENCE-ID` lookups silently collapses them into one entry. Compare or key aware datetimes by their UTC instant instead.

#### Same-zone arithmetic uses wall-clock time, not elapsed time

Subtracting `end - start` or adding `start + duration` on datetimes with the same `tzinfo` ignores offset changes. Across spring-forward, `03:30 EDT - 01:30 EST` evaluates to 2 hours instead of 1, and `01:30 EST + timedelta(hours=1)` lands in the non-existent 2:30 AM gap. When you need real elapsed time, convert to UTC before adding or subtracting, then convert back.

#### Spring-forward gaps do not exist on the clock

On spring-forward night, a wall-clock time like 2:30 AM in `America/New_York` never occurs. In Python you can detect a gap when `dt.replace(fold=1).utcoffset() > dt.replace(fold=0).utcoffset()`. RFC 5545 Section 3.3.5 specifies shifting a recurrence that lands in a gap forward by the size of the transition (which is not always one hour: `Australia/Lord_Howe` shifts by 30 minutes, moving 2:15 to 2:45).

### Serializing Ambiguous `fold=1` Times

Because RFC 5545 `TZID` properties cannot carry a `fold` flag, writing `2026-11-01 01:30-05:00` (`fold=1`) as `DTSTART;TZID=America/New_York:20261101T013000` loses the fold: any compliant parser reads it back as `fold=0`, an hour earlier.

To preserve the exact instant across `.ics` round-trips, `ical` checks during serialization whether `dt.fold == 1` has a different UTC offset than `fold=0`. When it does, `ical` emits UTC instead:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.event import Event

# Second occurrence of 1:30 AM (EST, fold=1)
dt_local = datetime.datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=ZoneInfo("America/New_York"))
event = Event(summary="Unambiguous Transition Meeting", start=dt_local)
```

Serialized to `.ics`, this produces an unambiguous UTC timestamp:

```ics
DTSTART:20261101T063000Z
```

Converting to UTC explicitly with `.astimezone(datetime.UTC)` before creating the event produces the same output.

---

## Automated VTIMEZONE Generation

RFC 5545 requires every `TZID` referenced by properties such as `DTSTART` or `DTEND` to have a matching `VTIMEZONE` component in the same calendar stream. That requirement makes an `.ics` file self-contained even when producer and consumer have different local timezone databases.

A typical `VTIMEZONE` component describes its `STANDARD` and `DAYLIGHT` observances, offsets, and recurrence rules:

```ics
BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:STANDARD
DTSTART:20071104T020000
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
TZNAME:EST
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:20070311T020000
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
TZNAME:EDT
END:DAYLIGHT
END:VTIMEZONE
```

Constructing these blocks by hand is tedious and breaks whenever governments change DST rules. In `ical`, adding or editing an item through `EventStore` or `TodoStore` inspects the item's timezone-aware properties (`dtstart`, `dtend`/`due`, `recurrence_id`, `rdate`, and `exdate`) and calls `Timezone.from_tzif()` to append any missing `VTIMEZONE` definitions to the calendar automatically. See the [Store guide](store.md) for store lifecycle details.

---

## Decoding TZif (RFC 8536)

Because `zoneinfo.ZoneInfo` does not expose its transition rules, `ical` includes a zero-dependency binary parser for **TZif (Time Zone Information Format)** files ([RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536.html)) in the `ical.tzif` package. It reads from the same `tzdata` package and system `TZPATH` directories that `zoneinfo` uses.

When `Timezone.from_tzif()` builds a `VTIMEZONE`, the parser runs through four stages:

1. Header parsing with `struct` validates the 44-byte `TZif` header, version (v1, v2, or v3), and record counts.
2. For v2 and v3 files, the parser skips the 32-bit block and reads the 64-bit transition records and local time types.
3. From the v2/v3 footer, it parses the POSIX `TZ` string (for example, `EST5EDT,M3.2.0,M11.1.0`) that describes ongoing rules without enumerating every future year.
4. [ical/tzif/tz_rule.py](https://github.com/allenporter/ical/blob/main/ical/tzif/tz_rule.py) translates that POSIX rule into RFC 5545 `Observance` entries and `RRULE` strings.

The POSIX rule parser handles two edge cases that appear in modern IANA data:
- Quoted angle-bracket designations such as `<-03>` have their `<...>` delimiters stripped to `-03` per RFC 8536 Section 3.3.1 rather than leaking brackets into `TZNAME`.
- Extended POSIX transition hours outside `00:00`–`24:00` (negative hours like `M3.5.0/-1` or hours `>= 24` like `M3.4.4/26`, used by zones whose transitions occur relative to a neighboring day) are translated into `BYDAY` + `BYMONTHDAY` recurrence rules, splitting across two observances when the shifted 7-day window straddles a month boundary.

Because rules are read directly from the installed `tzdata` or OS database, policy changes such as Türkiye abolishing DST in 2016 or regional offset updates in Central Asia are reflected without hardcoded tables in `ical`. For internal module details and references on the POSIX `TZ` syntax, see [`ical/tzif/README.md`](../ical/tzif/README.md).

---

## Windows Timezones and Legacy `VTIMEZONE` Feeds

Microsoft Exchange Server, Outlook, and several other calendar producers frequently emit Windows timezone names (such as `W. Europe Standard Time`) in `TZID` parameters instead of IANA identifiers (`Europe/Berlin`). Because `zoneinfo` only accepts IANA keys, strict parsing rejects these feeds.

Handling non-IANA timezone names requires opting into compatibility mode via `ical.compat.enable_compat_mode()`:

- In compatibility mode, `ical` enables extended Windows-to-IANA timezone mapping (backed by the CLDR table in [ical/tzif/extended_timezones.py](https://github.com/allenporter/ical/blob/main/ical/tzif/extended_timezones.py)) for **all** calendar producers, not only Microsoft Exchange Server. A `TZID` like `W. Europe Standard Time` resolves to `Europe/Berlin`.
- When `PRODID` identifies Microsoft Exchange Server, compatibility mode also enables invalid-timezone fallback (`allow_invalid_timezones`), treating completely unrecognized `TZID` values as floating (`tzinfo=None`) instead of raising `ParameterValueError`.

For the full list of compatibility flags, provider heuristics, and usage examples, see the [Compatibility guide](compatibility.md).

### Lazy Caching for 1601-Epoch Custom Timezones

Exchange and Outlook `VTIMEZONE` blocks often set observance `DTSTART` values back to the year 1601. If a custom `tzinfo` expanded that recurrence rule from 1601 up to the present on every `utcoffset()` call, parsing a calendar with hundreds of events would stall.

`ical` avoids repeated expansion with [CachedTransitionTimeline](https://github.com/allenporter/ical/blob/main/ical/_iter_cache.py). Observance transitions are materialized lazily and cached only up to the highest timestamp queried so far. Subsequent lookups at or before that watermark use binary search (`bisect_right` / `bisect_left`), so a 1601-epoch rule is expanded at most once up to the dates the calendar actually uses.

---

## Mismatched `UNTIL` Timezones

RFC 5545 Section 3.3.10 requires `UNTIL` to match `DTSTART`'s value type and, when `DTSTART` is timezone-aware, to be written in UTC:
> "If the DTSTART property is specified as a DATE-TIME with a local time and a time zone reference, then the UNTIL rule part MUST be specified as a DATE-TIME with UTC time."

Many calendar providers violate this rule by emitting a `DATE`-only `UNTIL` alongside a timezone-aware `DATE-TIME` `DTSTART`. `ical` normalizes this unconditionally without needing [compatibility mode](compatibility.md): a `DATE` `UNTIL` under a `DATE-TIME` `DTSTART` is interpreted as `23:59:59` in `DTSTART`'s timezone (keeping occurrences on the `UNTIL` date) and converted to UTC when `DTSTART` is timezone-aware:

```python
# From ical/component.py
until = datetime.datetime.combine(
    date_value, datetime.time(23, 59, 59), tzinfo=dtstart.tzinfo
)
if dtstart.tzinfo is not None:
    until = until.astimezone(datetime.UTC)
```

Floating `UNTIL` values on timezone-aware `DTSTART` properties are similarly interpreted in `DTSTART`'s timezone and converted to UTC.

---

## Handling `X-WR-TIMEZONE`

Google Calendar and several other exporters include the non-standard `X-WR-TIMEZONE` calendar property (for example, `X-WR-TIMEZONE:America/New_York`) to declare a default timezone for floating datetimes in the calendar.

Rather than ignoring `X-WR-TIMEZONE`, `ical` parses it explicitly during `Calendar` validation (`ical/calendar.py`):

1. `Calendar` reads `X-WR-TIMEZONE` into `calendar.x_wr_timezone` and resolves it against the calendar's `VTIMEZONE` components first, then against system/`tzdata` timezones via `timezoneinfo.resolve_tzinfo(..., allow_invalid=True)`. If the value cannot be resolved, `ical` logs a warning and leaves floating datetimes naive.
2. The resolved timezone is exposed as `ParseContext.default_tzinfo` while validating child components. Any floating `DATE-TIME` on scheduling properties (`DTSTART`, `DTEND`, `DUE`, `EXDATE`, `RDATE`, and `RECURRENCE-ID`) is promoted to that timezone instead of remaining naive.
3. If the calendar does not already contain a `VTIMEZONE` matching `X-WR-TIMEZONE`, `ical` synthesizes one via `Timezone.from_tzif()` and appends it to `calendar.timezones`.

That combination lets `ical` read calendars that rely on `X-WR-TIMEZONE` while still producing self-contained RFC 5545 streams with real `VTIMEZONE` blocks when serialized back out.

---

## Why Calendar Timezones Stay Tricky

Building `ical` highlighted three reasons timezone handling in calendar software is harder than simple offset arithmetic:

- Timezone rules are political, not purely mathematical. Governments change offsets and abolish or restore DST, so hardcoded tables go stale quickly.
- Python's datetime ecosystem spans multiple eras (`pytz`, `dateutil.rrule`, PEP 495 `fold`, and PEP 615 `zoneinfo`), and RFC 5545 adds constraints like self-contained `VTIMEZONE` blocks that none of those libraries solve alone.
- Real-world feeds regularly bend RFC 5545, from `DATE`-typed `UNTIL` values and `X-WR-TIMEZONE` defaults to Windows `TZID` names and 1601-epoch `VTIMEZONE` rules.

### Case Study: Home Assistant

`ical` was originally built to power calendar integrations in **Home Assistant**, where timezone mistakes show up immediately in physical automations:

- A calendar event that turns on a heater at 8:00 AM needs to fire at 8:00 AM local time across both DST transitions.
- Remote feeds from Google Calendar, Outlook, or Exchange servers often contain non-conforming `UNTIL` values or Windows timezone names; compatibility mode lets an integration parse them instead of breaking the user's schedule.
- All-day events must be anchored to the home's viewer timezone. If an all-day holiday like `2026-12-25` were expanded in UTC (`00:00:00Z`), it would start at `2026-12-24 16:00:00-08:00` in California, sorting Christmas Day *before* a 6:00 PM Christmas Eve dinner on the timeline. Anchoring all-day events to local midnight-to-midnight in the viewer timezone keeps timeline order and automation triggers consistent.
