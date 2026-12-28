# Calendar Compatibility Guide

The `ical` library enforces RFC 5545 strictly by default. Strict parsing is valuable when generating iCalendar data (such as Home Assistant's `local_calendar`) because it catches invalid output immediately, while external feeds from third-party calendar providers often bend or break the specification. The `ical.compat` layer applies targeted, opt-in fixups so a single non-compliant event does not prevent an entire remote calendar from loading.

## Quick Usage

Wrap `IcsCalendarStream.calendar_from_ics()` in `enable_compat_mode()` to turn on compatibility fixups for a raw `.ics` payload. The context manager inspects the calendar's `PRODID` header, activates the matching compatibility options in a scoped parse context, and yields the `.ics` string for parsing:

```python
from ical.calendar_stream import IcsCalendarStream
from ical.compat import enable_compat_mode

ics_content = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Feed//EN
BEGIN:VEVENT
UID:demo-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Eastern Standard Time:20260315T090000
DTEND;TZID=Eastern Standard Time:20260315T100000
SUMMARY:Quarterly Review
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-P1DT
END:VALARM
END:VEVENT
END:VCALENDAR
"""

with enable_compat_mode(ics_content) as compat_ics:
    calendar = IcsCalendarStream.calendar_from_ics(compat_ics)

event = calendar.events[0]
print(event.summary, event.start, event.alarm[0].trigger)
```

### Fetching Remote Feeds (`calendar_from_url`)

`IcsCalendarStream.calendar_from_url()` (available with the optional `ical[async]` extra) fetches and parses a remote feed in a single call, so it does not have the `.ics` text available ahead of time to inspect `PRODID` for `enable_compat_mode()`. When consuming remote subscriptions that need full compatibility mode (including Exchange `PRODID` detection), fetch the `.ics` text first and pass it to `enable_compat_mode()` with `calendar_from_ics()`.

If you want to call `calendar_from_url()` directly with a fixed set of compatibility flags, `with_compat_options()` (shown below) uses `contextvars.ContextVar` and propagates across `await` calls in the same `asyncio` task, though it will not auto-detect `PRODID`.

## Compatibility Fixups at a Glance

The table below summarizes every flag in `ical.parse_context.CompatOptions` and how `enable_compat_mode()` configures it.

| Quirk | Default Mode | Compat Mode (`PRODID`-Scoped?) | Tradeoff |
| --- | --- | --- | --- |
| All-day `DTEND == DTSTART` (`same_day_dtend`) | Parses as zero-length `DATE` event | Shifts `DTEND` forward by 1 day (All) | Turns an explicit zero-day `DATE` span into a 1-day event |
| `DTEND` earlier than `DTSTART` (`inverted_dtend`) | Raises `CalendarParseError` | Drops `dtend` and logs warning (All) | Event falls back to RFC 5545 no-`DTEND` default (1 day or instant) |
| `DATE` vs `DATE-TIME` mismatch on `DTSTART`/`DTEND` (`dtstart_dtend`) | Raises `CalendarParseError` | Coerces `DTEND` to match `DTSTART`'s type (All) | Sub-day end times on `DATE` events round up to next-day boundary |
| Both `DURATION` and `DTEND` on one event (`duration_dtend`) | Raises `CalendarParseError` | Keeps `DTEND`, drops `DURATION`, logs warning (All) | Discards `DURATION` if the two fields disagree |
| `VALUE=DATE` with time suffix (`allow_invalid_dates`) | Raises `CalendarParseError` | Strips `T...` suffix before parsing `YYYYMMDD` (All) | Drops any time-of-day portion on a `DATE` field |
| Missing `T`, trailing `T`, or repeated `-` in `DURATION` (`duration`) | Raises `CalendarParseError` | Parses relaxed syntax and normalizes on output (All) | Accepts common typos; still rejects `-P`/`+P`/`PT`/`-PT`/`+PT` or mixed signs (bare `P` parses as zero duration) |
| `DISPLAY` `VALARM` missing `DESCRIPTION` (`allow_missing_alarm_description`) | Raises `CalendarParseError` | Defaults `description` to `""` (All) | Produces an empty notification description on re-serialization |
| Non-standard `ATTENDEE` usage (`allow_nonstandard_attendees`) | Raises `CalendarParseError` | Allows `ATTENDEE` under `METHOD:PUBLISH` and group-scheduling params on `VFREEBUSY`/`VALARM` (All) | Relaxes RFC 5545 §3.8.4.1 attendee restrictions; mutating `Calendar`/`FreeBusy`/`Alarm` fields outside compat scope re-runs strict validation |
| Floating `DTSTART` with UTC `UNTIL` (`floating_dtstart_until`) | Raises `CalendarParseError` | Strips `tzinfo` from `UNTIL` (All) | Interprets UTC `UNTIL` wall-clock digits as floating local time |
| Windows `TZID` without `VTIMEZONE` (`extended_timezones`) | Raises `CalendarParseError` | Maps Windows `TZID` to IANA zone (All) | Uses canonical CLDR territory zone when no `VTIMEZONE` is present |
| Unrecognized custom `TZID` (`allow_invalid_timezones`) | Raises `CalendarParseError` | Falls back to naive `datetime` (`tzinfo=None`) (**Exchange only**) | Drops timezone info; event becomes floating local time |
| Midnight `RECURRENCE-ID` on timed exception (`exchange_midnight_recurrence_id`) | Parses as-is (duplicate on timeline) | Infers original start time from master rule (**Exchange only**) | Heuristic rewrite; skipped for ambiguous or non-daily-or-slower series |
| `DATE-TIME` `DTSTART` with `DATE` `UNTIL` (`dtstart_until`) | Coerced by default | Legacy no-op (not set) | No difference between strict and compat mode |
| Missing `UID` on `VEVENT`/`VTODO`/`VJOURNAL`/`VFREEBUSY` (`allow_missing_uid`) | Synthesizes a UUID by default (`True`) | Unchanged | Set to `False` (or use `CompatOptions.strict()`) to reject missing or blank `UID`s |
| Empty stream, stray root, missing/non-`2.0` `VERSION`, or unknown sub-components (`allow_lenient_stream`) | Accepted by default (`True`) | Unchanged | Set to `False` (or use `CompatOptions.strict()`) to enforce strict RFC 5545 envelope and component rules |
| Missing, duplicate, or empty `VTIMEZONE`/`TZID` definitions (`allow_missing_vtimezone`) | Accepted by default (`True`); unresolvable `TZID`s still fail unless `allow_invalid_timezones=True` | Unchanged | Set to `False` (or use `CompatOptions.strict()`) to require single non-empty `TZID` params with unique non-empty `VTIMEZONE`s before `X-WR-TIMEZONE` synthesis |
| Invalid backslash escapes in `TEXT` (`allow_invalid_text_escapes`) | Preserved literally by default (`True`) | Unchanged | Set to `False` (or use `CompatOptions.strict()`) to reject unknown escapes and trailing backslashes |

## How `ical.compat` Works

Rather than offering a blanket lenient switch that disables validation everywhere, `enable_compat_mode(ics)` splits its options into two tiers:

1. Ten broadly safe fixups enabled for **every** calendar, regardless of `PRODID` (including feeds with non-Exchange `PRODID`s or no `PRODID` line at all): `same_day_dtend`, `inverted_dtend`, `allow_invalid_dates`, `allow_missing_alarm_description`, `allow_nonstandard_attendees`, `duration`, `duration_dtend`, `dtstart_dtend`, `floating_dtstart_until`, and `extended_timezones`.
2. Two higher-risk fixups enabled only when the `PRODID` header contains `"Microsoft Exchange Server"`: `allow_invalid_timezones` and `exchange_midnight_recurrence_id`. (`dtstart_until` is retained only as a backwards-compatible no-op and is not set by `enable_compat_mode()`.)

The active `CompatOptions` dataclass lives inside `ParseContext`, which is stored in a `contextvars.ContextVar`. Entering a compatibility context manager never mutates global state, so concurrent threads and `asyncio` tasks stay isolated and nested scopes compose cleanly.

### Opting Into Individual Flags

If you need a specific fixup for a non-Exchange feed (for example, `allow_invalid_timezones` for a third-party server that emits custom `TZID` strings), or if you want only one relaxation without enabling the rest, use `with_compat_options()` directly:

```python
from ical.calendar_stream import IcsCalendarStream
from ical.parse_context import CompatOptions, with_compat_options

ics_with_custom_tz = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//CustomServer//EN
BEGIN:VEVENT
UID:custom-tz-1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Custom/NonExistent:20260315T090000
DTEND;TZID=Custom/NonExistent:20260315T100000
SUMMARY:Floating Fallback
END:VEVENT
END:VCALENDAR
"""

with with_compat_options(CompatOptions(allow_invalid_timezones=True)):
    calendar = IcsCalendarStream.calendar_from_ics(ics_with_custom_tz)

assert calendar.events[0].start.tzinfo is None
```

Individual wrapper context managers also exist in `ical/compat/` (such as `enable_extended_timezones`, `enable_same_day_dtend_compat`, and `enable_duration_compat`) for callers that already import them.

To disable every relaxation at once (including the default-enabled flags `allow_missing_uid`, `allow_lenient_stream`, `allow_missing_vtimezone`, and `allow_invalid_text_escapes`), pass `CompatOptions.strict()` to `with_compat_options()`:

```python
from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options

with with_compat_options(CompatOptions.strict()):
    calendar = IcsCalendarStream.calendar_from_ics(ics_content)
```

## Detailed Breakdown of Compatibility Fixups

### Same-Day All-Day `DTEND` (`same_day_dtend`)

RFC 5545 Section 3.6.1 defines `DTEND` as non-inclusive, so a one-day all-day event on January 1 should have `DTSTART;VALUE=DATE:20260101` and `DTEND;VALUE=DATE:20260102`. Some holiday feeds (such as Calendar Labs) set `DTEND` to the same date as `DTSTART`. In strict mode this parses as a zero-length date event; with `same_day_dtend` enabled, `ical` shifts `DTEND` forward by one day.

### Inverted `DTEND` Earlier Than `DTSTART` (`inverted_dtend`)

RFC 5545 Section 3.8.2.2 requires `DTEND` to be later than `DTSTART`. When a remote feed contains a broken `VEVENT` whose end time precedes its start time, strict mode raises `CalendarParseError`. With `inverted_dtend` enabled, `ical` logs a warning and clears `dtend` to `None`, so the event falls back to RFC 5545 Section 3.6.1's default duration (one day for `DATE` events, zero duration for `DATE-TIME` events) rather than failing the entire calendar.

### `DTSTART` and `DTEND` Type Mismatch (`dtstart_dtend`)

RFC 5545 Section 3.8.2.2 requires `DTSTART` and `DTEND` to share the same value type (both `DATE` or both `DATE-TIME`). Some webcal feeds (such as Edlio) emit all-day events with a `DATE` start and a `DATE-TIME` end like `20260529T235959`, or the reverse. With `dtstart_dtend` enabled, `ical` coerces `DTEND` to match `DTSTART`'s type:

- When `DTSTART` is a `DATE` and `DTEND` is a `DATE-TIME`, a midnight end time (`00:00:00`) becomes `dtend.date()`, while any non-zero time of day advances to `dtend.date() + 1 day` to preserve non-inclusive all-day semantics.
- When `DTSTART` is a `DATE-TIME` and `DTEND` is a `DATE`, `ical` combines `DTEND` with midnight in `DTSTART`'s timezone (advancing by one day if `dtend == dtstart.date()`).

### Conflicting `DURATION` and `DTEND` (`duration_dtend`)

RFC 5545 Section 3.6.1 forbids specifying both `DTEND` and `DURATION` on the same `VEVENT`, yet some generators emit both properties together (often redundantly). Strict mode rejects the event. With `duration_dtend` enabled, `ical` logs a warning, keeps the more explicit `DTEND`, and drops `DURATION`.

### Invalid `DATE` Strings With Time Suffixes (`allow_invalid_dates`)

Some feeds tag a property with `VALUE=DATE` but include a time component anyway (for example, `DTSTART;VALUE=DATE:20240115T000000`). Strict mode rejects anything that does not match an 8-digit `YYYYMMDD` date. With `allow_invalid_dates` enabled, `ical` strips the `T...` suffix before parsing the date.

### Non-Conforming `DURATION` Formats (`duration`)

RFC 5545 Section 3.3.6 requires a `T` separator before hours, minutes, or seconds (such as `PT1H30M`), forbids a trailing `T` without time components, and allows a sign only at the beginning. Real-world generators emit variants such as `P1H30M` (omitted `T`), `-P1DT` (trailing `T`, seen in ECAL sports feeds), and `-P0DT-8H-30M` (repeated `-` signs on negative components, seen in AWIDO municipal waste feeds).

With `duration` enabled, `ical` accepts all three variants and normalizes them to valid RFC 5545 durations when serialized back to ICS. Bare `P` is accepted as `timedelta(0)` and re-serialized as `PT0S` even in strict mode, while `-P`, `+P`, `PT`, `-PT`, `+PT`, and `-` signs inside positive durations remain rejected.

### `DISPLAY` `VALARM` Missing `DESCRIPTION` (`allow_missing_alarm_description`)

RFC 5545 Section 3.6.6 requires a `DESCRIPTION` property on every `VALARM` with `ACTION:DISPLAY`. Some external feeds (such as municipal waste calendars) omit `DESCRIPTION`, which fails strict parsing. With `allow_missing_alarm_description` enabled, `ical` defaults a missing `DESCRIPTION` on `DISPLAY` alarms to `""` so the calendar parses and re-serializes to valid RFC 5545 output. `EMAIL` alarms still require both `DESCRIPTION` and `SUMMARY`.

### Non-Standard `ATTENDEE` Usage (`allow_nonstandard_attendees`)

RFC 5545 Section 3.8.4.1 forbids `ATTENDEE` properties on top-level components (`VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`) when `METHOD:PUBLISH` is set, and forbids group-scheduling parameters (`CN`, `CUTYPE`, `DELEGATED-FROM`, `DELEGATED-TO`, `DIR`, `MEMBER`, `PARTSTAT`, `ROLE`, `RSVP`, `SENT-BY`) on `ATTENDEE` inside `VFREEBUSY` or `VALARM`. Published subscription feeds from Google Calendar and Microsoft Exchange/Office 365 routinely include `ATTENDEE` properties on `METHOD:PUBLISH` events, and some clients emit `CN`/`PARTSTAT` on `VALARM` or `VFREEBUSY` attendees. With `allow_nonstandard_attendees` enabled, `ical` accepts these calendars without raising `CalendarParseError`. Because compatibility options are scoped to parsing, directly mutating `Calendar`, `FreeBusy`, or `Alarm` fields outside the compatibility context will re-run strict validation.

### Floating `DTSTART` With UTC `UNTIL` (`floating_dtstart_until`)

RFC 5545 Section 3.3.10 requires `UNTIL` in an `RRULE` to be floating when `DTSTART` is floating (naive). Some providers, notably Apple iCloud, emit a floating `DTSTART` paired with a UTC `UNTIL=...Z`. Strict mode raises `CalendarParseError`. With `floating_dtstart_until` enabled, `ical` strips `tzinfo` from `UNTIL` so recurrence expansion and round-trip serialization remain valid.

`ical` coerces a `DATE` `UNTIL` paired with a `DATE-TIME` `DTSTART` unconditionally even in strict mode, promoting the `DATE` `UNTIL` to `23:59:59` on that day in `DTSTART`'s timezone (converted to UTC when `DTSTART` is aware). The `dtstart_until` flag remains only as a backwards-compatible no-op. See [Recurrence Rules & Event Generation](recurrence.md) for more on how recurrence rules are validated and expanded.

### Windows and Extended Timezone Names (`extended_timezones`)

Microsoft Exchange and Outlook emit Windows timezone names (such as `Eastern Standard Time` or `W. Europe Standard Time`) without a matching `VTIMEZONE` block, and non-Exchange CalDAV servers often re-serve those invitations. With `extended_timezones` enabled (for all producers in compat mode), `ical` maps known Windows `TZID` names to their corresponding IANA timezones via its built-in CLDR mapping table.

When a calendar *does* include a `VTIMEZONE` block for a non-IANA `TZID`, `ical` parses that `VTIMEZONE` directly even in strict mode and preserves the original `TZID` name on round-trip serialization. See [Timezones and DST Folds in iCalendar](timezone.md) for the full resolution order.

### Unrecognized Custom Timezones (`allow_invalid_timezones`, Exchange Only)

Microsoft Office 365 and Exchange occasionally emit proprietary or synthetic timezone identifiers (such as `tzone://Microsoft/Custom` or `Customized Time Zone`) with no usable `VTIMEZONE` definition. In strict mode, unrecognized timezone names raise `CalendarParseError`.

When `allow_invalid_timezones` is enabled (scoped to `Microsoft Exchange Server` `PRODID`s by `enable_compat_mode()`), `ical` falls back to `tzinfo=None` instead of raising. The tradeoff is significant: the parsed `datetime` becomes naive (floating local time) and `calendar.timeline` interprets it in the viewer's timezone. Scoping this flag to Exchange avoids silently turning a misspelled `TZID` in an arbitrary calendar into floating time.

### Exchange Midnight `RECURRENCE-ID` Overrides (`exchange_midnight_recurrence_id`, Exchange Only)

Some published Exchange calendars stamp edited timed occurrences with a midnight `RECURRENCE-ID` (`T000000`) instead of the original occurrence's start time. Because the midnight identifier does not match the timed occurrence generated by the master rule, both the original instance and the edited exception can appear on the timeline.

When `exchange_midnight_recurrence_id` is enabled (scoped to `Microsoft Exchange Server` `PRODID`s), `Calendar` infers the original start time from a single daily-or-less-frequent series master, verifies that the inferred occurrence exists in that rule, and repairs the `RECURRENCE-ID` while keeping the exception's moved start/end or cancellation intact. `Calendar` leaves all-day, subdaily, extra-`RDATE`, different-timezone, and ambiguous multi-master cases unchanged. See [Recurrence Rules & Event Generation](recurrence.md) for how `RECURRENCE-ID` overrides interact with timeline expansion.

## What Already Works Without Compatibility Mode

Strict mode already handles several patterns that look like compatibility edge cases, so you do not need `enable_compat_mode()` for them.

### Missing `DTEND` (and Missing `DURATION`)

RFC 5545 Section 3.6.1 allows a `VEVENT` to omit both `DTEND` and `DURATION`. In strict mode, `event.dtend` remains `None`, and `event.end` computes the RFC default: `dtstart + timedelta(days=1)` for `DATE` (all-day) events, and `dtstart` (zero duration) for `DATE-TIME` events.

### Unknown `X-*` Properties and `X-WR-TIMEZONE`

Unknown or vendor-specific properties (such as `X-MICROSOFT-CDO-BUSYSTATUS` or `X-APPLE-TRAVEL-ADVISORY-BEHAVIOR`) do not cause parse errors in strict mode. Every component stores unrecognized properties in its `extras` list (`list[ExtraProperty]`) and writes them back out on serialization.

`Calendar` handles `X-WR-TIMEZONE` directly (`calendar.x_wr_timezone`) in strict mode. When present, `ical` resolves it against the calendar's `VTIMEZONE` blocks or system/tzdata zones, promotes floating `DATE-TIME` values on `DTSTART`, `DTEND`, `DUE`, `EXDATE`, `RDATE`, and `RECURRENCE-ID` to that timezone, and auto-injects a `VTIMEZONE` component if one is missing. If `X-WR-TIMEZONE` cannot be resolved, `ical` logs a warning and leaves floating datetimes floating rather than failing to parse. (In compat mode, `extended_timezones` also lets Windows timezone names inside `X-WR-TIMEZONE` resolve.)

### Missing `VTIMEZONE` With a Valid IANA `TZID`

An event referencing a standard IANA timezone such as `TZID=America/New_York` without a `VTIMEZONE` component resolves in default mode (`allow_missing_vtimezone=True`) via Python's `zoneinfo` and `tzdata`. You only need compatibility mode when the missing `VTIMEZONE` uses a non-IANA Windows name (`extended_timezones`) or an unrecognized custom identifier (`allow_invalid_timezones`). To require matching `VTIMEZONE` components per RFC 5545 §3.2.19, set `allow_missing_vtimezone=False` or use `CompatOptions.strict()`.

### Other Patterns Supported in Strict Mode

Strict mode parses these patterns without any compatibility fixup:

- Long, unfolded property lines (the parser does not require 75-octet RFC 5545 line folding).
- Missing `UID` properties (`Event` auto-generates a `UID` when one is absent).
- Smart quotes and other valid UTF-8 Unicode characters in text properties.
- `ORGANIZER` and `ATTENDEE` values without a `mailto:` prefix or with an empty value.
- `DATE` `UNTIL` values paired with a `DATE-TIME` `DTSTART`, or floating `UNTIL` values paired with a timezone-aware `DTSTART`.
- Bare `P` `DURATION` values, accepted as `timedelta(0)` and re-serialized as `PT0S`.

## Strict by Default vs. Other Python Engines

Libraries like `icalendar` accept malformed input silently by default, which can postpone errors until recurrence expansion or timezone conversion later in an application. `ical` takes the opposite stance: strict validation by default for predictable models, paired with an explicit, scoped compatibility layer when reading untrusted third-party feeds.

For more on querying parsed calendars, see the [documentation index](index.md). If you encounter a real-world feed that still fails to parse under `enable_compat_mode()`, first ask the calendar provider to fix their non-compliant output; if that is not possible, see [CONTRIBUTING.md](../CONTRIBUTING.md) for how to report the quirk or contribute a new compatibility fixup.
