# ical

[![PyPI version](https://img.shields.io/pypi/v/ical.svg)](https://pypi.org/project/ical/)
[![CI](https://github.com/allenporter/ical/actions/workflows/test.yaml/badge.svg)](https://github.com/allenporter/ical/actions/workflows/test.yaml)
[![Documentation](https://img.shields.io/badge/docs-allenporter.github.io%2Fical-blue)](https://allenporter.github.io/ical/)

A Python [RFC 5545](https://datatracker.ietf.org/doc/html/rfc5545) iCalendar library with built-in recurring event expansion and Pydantic validation.

```python
from ical.calendar_stream import IcsCalendarStream

cal = IcsCalendarStream.calendar_from_ics(ics_content)

# Recurring events are expanded lazily as you iterate
for event in cal.timeline.today():
    print(event.start, event.summary)
```

Used in production by [Home Assistant](https://www.home-assistant.io/) to power the [Local Calendar](https://www.home-assistant.io/integrations/local_calendar/), [Remote Calendar](https://www.home-assistant.io/integrations/remote_calendar/), and [Google Calendar](https://www.home-assistant.io/integrations/google/) integrations.

## Installation and dependencies

Requires Python 3.11+. Core runtime dependencies are `pydantic`, `python-dateutil`, and `tzdata`.

```bash
uv add ical
# or
pip install ical
```

Async HTTP fetching uses the optional `async` extra (`aiohttp`):

```bash
pip install 'ical[async]'
```

`ical` validates calendars strictly against RFC 5545 by default. To parse non-compliant third-party feeds, opt into `ical.compat.enable_compat_mode()`.

## Quickstart

### Reading an `.ics` file

```python
from pathlib import Path
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError

try:
    cal = IcsCalendarStream.calendar_from_ics(
        Path("calendar.ics").read_text(encoding="utf-8")
    )
except CalendarParseError as err:
    print(f"Failed to parse calendar: {err}")
```

If you are parsing non-compliant feeds from Outlook, Exchange, or Apple Calendar, wrap parsing in `ical.compat.enable_compat_mode()`. See [Real-World Calendar Compatibility](https://allenporter.github.io/ical/ical/guides/compatibility.html) for details.

### Querying a date range with timezones

Use [`Timeline`](https://allenporter.github.io/ical/ical/timeline.html) with a viewer timezone and a bounded range query:

```python
from datetime import datetime
from zoneinfo import ZoneInfo

tz = ZoneInfo("America/Los_Angeles")
timeline = cal.timeline_tz(tz)

start = datetime(2024, 1, 1, tzinfo=tz)
end = datetime(2024, 1, 31, tzinfo=tz)
for event in timeline.overlapping(start, end):
    print(event.start, event.summary)
```

Unbounded iteration (`for event in cal.timeline:`) never terminates on calendars containing infinite `RRULE`s. See [Querying Calendars, Timelines, and Components](https://allenporter.github.io/ical/ical/guides/timelines.html) for all `Timeline` methods (`on_date`, `today`, `active_after`, and more).

### Fetching a remote `.ics` URL

```python
from ical.calendar_stream import IcsCalendarStream

cal = await IcsCalendarStream.calendar_from_url("https://example.com/calendar.ics")
```

See the [`calendar_stream` API reference](https://allenporter.github.io/ical/ical/calendar_stream.html) and [Querying Calendars, Timelines, and Components](https://allenporter.github.io/ical/ical/guides/timelines.html) for passing a shared `aiohttp.ClientSession` or HTTP Basic Auth credentials.

### Creating and writing a calendar

```python
from datetime import date
from pathlib import Path
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.types.recur import Recur

cal = Calendar()
cal.events.append(
    Event(
        summary="Weekly standup",
        start=date(2024, 1, 15),
        end=date(2024, 1, 16),
        rrule=Recur.from_rrule("FREQ=WEEKLY;COUNT=10"),
    )
)
Path("output.ics").write_text(IcsCalendarStream.calendar_to_ics(cal), encoding="utf-8")
```

### Managing events and to-dos with stores

For application-level mutations (timezone normalization, editing individual recurring instances, and `THIS_AND_FUTURE` splits), use `EventStore` or `TodoStore`:

```python
from datetime import datetime, timezone
from ical.calendar import Calendar
from ical.event import Event
from ical.store import EventStore

cal = Calendar()
store = EventStore(cal)
store.add(Event(summary="Meeting", start=datetime(2024, 1, 15, 9, tzinfo=timezone.utc)))
```

`ical` also models `Todo` (with `TodoStore`), `Journal`, `Alarm`, and `FreeBusy` components. See [Managing Events and To-Dos with Stores](https://allenporter.github.io/ical/ical/guides/store.html) and the [API reference](https://allenporter.github.io/ical/).

## Performance

`ical` expands recurring rules lazily, constructing full `Event` objects only for occurrences that match your query. Range queries (`overlapping`, `on_date`, `active_after`) seek past historical occurrences rather than walking from the series start, and repeated queries reuse cached recurrence expansions and timezone transitions. See [Recurrence Rules and Event Generation](https://allenporter.github.io/ical/ical/guides/recurrence.html) for architectural details.

## Comparison with other libraries

`ical` combines parsing, validation, recurrence expansion, and store-level editing in one package with a [`Timeline`](https://allenporter.github.io/ical/ical/timeline.html) query interface.

| Capability | `ical` | `icalendar` | `ics.py` |
|---|---|---|---|
| Recurrence expansion | Built-in | Via `recurring-ical-events` | Not built-in |
| Data access style | Typed attributes (`event.start`) | Dict-like (`event.get('DTSTART').dt`) | Typed attributes |
| Schema validation | Pydantic models | Raw component tree | Minimal |
| Type annotations (`py.typed`) | Full type annotations (`ty`) | Yes (v7+) | No |
| Store-level recurrence editing | `EventStore` / `TodoStore` | Manual | Manual |
| Python versions | 3.11+ | 3.8+ | 3.7+ (no release since 2021) |

Choose [`icalendar`](https://github.com/collective/icalendar) (optionally with [`recurring-ical-events`](https://github.com/niccokunzmann/python-recurring-ical-events)) if you need direct access to raw iCalendar component trees or Python < 3.11. Choose [`ics.py`](https://github.com/ics-py/ics-py) only for simple read-only scripts that do not need recurrence support.

## Guides and technical articles

Browse the [documentation hub](https://allenporter.github.io/ical/ical/guides.html) or jump directly to a guide:

- [Querying Calendars, Timelines, and Components](https://allenporter.github.io/ical/ical/guides/timelines.html): Loading `.ics` files and URLs, timezone-aware range queries, and working with calendar components.
- [Managing Events and To-Dos with Stores](https://allenporter.github.io/ical/ical/guides/store.html): Creating, editing, and deleting events and to-dos, including recurring series overrides.
- [Calendar Compatibility Guide](https://allenporter.github.io/ical/ical/guides/compatibility.html): Strict RFC 5545 parsing, `enable_compat_mode()`, and third-party feed quirks.
- [Recurrence Rules and Event Generation](https://allenporter.github.io/ical/ical/guides/recurrence.html): Lazy expansion, incremental caching, non-Gregorian (`RSCALE`) rules, and `RECURRENCE-ID` overrides.
- [Recurrence Editing and Overrides](https://allenporter.github.io/ical/ical/guides/recurrence-editing.html): Step-by-step `.ics` walkthrough of `RECURRENCE-ID`, `THIS_AND_FUTURE` splits, `RANGE=THISANDFUTURE`, and edge cases.
- [Timezones and DST Folds in iCalendar](https://allenporter.github.io/ical/ical/guides/timezone.html): Viewer timezones, DST ambiguity, `X-WR-TIMEZONE`, and Windows timezones.
- [RFC 8536 and TZif](https://allenporter.github.io/ical/ical/guides/tzif.html): Why timezone rules change, the TZif binary format, POSIX `TZ` footers, and keeping `tzdata` current.
- [Practical Specification and Bounded Model Checking](https://allenporter.github.io/ical/ical/guides/verification.html): Reference-oracle invariants and bounded state-space testing.

## Supported RFCs

- [RFC 5545](https://datatracker.ietf.org/doc/html/rfc5545): Internet Calendaring and Scheduling Core Object Specification (iCalendar)
- [RFC 6868](https://datatracker.ietf.org/doc/html/rfc6868): Parameter Value Encoding in iCalendar and vCard
- [RFC 7529](https://datatracker.ietf.org/doc/html/rfc7529): Non-Gregorian Recurrence Rules in iCalendar (`RSCALE` and `SKIP`)
- [RFC 7986](https://datatracker.ietf.org/doc/html/rfc7986): New Properties for iCalendar
- [RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536): The Time Zone Information Format (TZif)

## Contributing

See [CONTRIBUTING.md](https://github.com/allenporter/ical/blob/main/CONTRIBUTING.md) for setup and development instructions.
