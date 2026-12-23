# RFC 8536 and TZif: Why Your Calendar Doesn't Know About the Latest Timezone Change

Suppose someone sent you a calendar invite in January 2026 for an October 15, 2026 meeting at 10:00 AM in Casablanca (`Africa/Casablanca`). When that invite was created, Morocco observed UTC+1 year-round (pausing only during Ramadan), so the `.ics` file embedded a `VTIMEZONE` snapshot encoding `+0100`.

Then on September 20, 2026, Morocco changed its law and switched permanently to UTC+0 (`tzdata 2026c`). That was not a routine seasonal DST clock change: the government changed the rules *after* the invite had already been sent, leaving the embedded `VTIMEZONE` out of date.

```python
import datetime
from zoneinfo import ZoneInfo

casa = ZoneInfo("Africa/Casablanca")
aug_2026 = datetime.datetime(2026, 8, 15, 10, 0, tzinfo=casa)
oct_2026 = datetime.datetime(2026, 10, 15, 10, 0, tzinfo=casa)

print(aug_2026.isoformat(), "->", aug_2026.astimezone(datetime.UTC).isoformat())
print(oct_2026.isoformat(), "->", oct_2026.astimezone(datetime.UTC).isoformat())
```

```text
2026-08-15T10:00:00+01:00 -> 2026-08-15T09:00:00+00:00
2026-10-15T10:00:00+00:00 -> 2026-10-15T10:00:00+00:00
```

This is the central tension of iCalendar timezones. RFC 5545 tries to make every `.ics` file self-contained by embedding a `VTIMEZONE` snapshot inside the file. In practice, snapshots go stale whenever governments change the law, so modern clients largely ignore embedded `VTIMEZONE` blocks for known IANA zones and trust their own timezone database instead. Yet RFC 5545 still requires calendar producers to write valid, up-to-date `VTIMEZONE` blocks when exporting `.ics` files, and Python's `zoneinfo.ZoneInfo` cannot give you the recurrence rules needed to build them.

That is why `ical` includes `ical.tzif`, a parser for the binary **TZif** files ([RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536)) that back `zoneinfo` and the `tzdata` package.

If you only need to query a calendar in a viewer timezone, start with the [Timelines guide](timelines.md). For viewer timezones, DST folds, Windows `TZID`s, and `X-WR-TIMEZONE`, see [Timezones, DST Folds, and TZif in iCalendar](timezone.md).

---

## Governments Change Timezone Laws Every Year

Timezone law changes are not rare historical edge cases. IANA ships multiple `tzdata` releases every year because countries abolish DST, reinstate it, shift their standard offset, or unify regions. Recent examples in `tzdata 2026.6`:

| Year | Country / IANA zone | Policy change | Current POSIX footer |
| --- | --- | --- | --- |
| 2026 | Morocco (`Africa/Casablanca`) | Switched to permanent UTC+0 on September 20, 2026 (`tzdata 2026c`) after years of Ramadan pauses | `<+00>0` |
| 2024 | Paraguay (`America/Asuncion`) | Made UTC-3 permanent in October 2024 instead of falling back to UTC-4 | `<-03>3` |
| 2024 | Kazakhstan (`Asia/Almaty`) | Unified the country onto permanent UTC+5 on March 1, 2024 | `<+05>-5` |
| 2023 | Egypt (`Africa/Cairo`) | Reinstated seasonal DST in April 2023 after nine years without it | `EET-2EEST,M4.5.5/0,M10.5.4/24` |
| 2023 | Greenland (`America/Nuuk`) | Shifted permanently an hour forward from UTC-3/-2 to UTC-2/-1 | `<-02>2<-01>,M3.5.0/-1,M10.5.0/0` |
| 2022 | Mexico (`America/Mexico_City`) | Abolished seasonal DST across most of the country in October 2022 | `CST6` |

Every one of those changes invalidated existing `.ics` invites whose embedded `VTIMEZONE` blocks had been generated under the old law.

---

## Why Embedded `VTIMEZONE` Snapshots Go Stale (and How `ical` Handles Them)

RFC 5545 requires a `VTIMEZONE` component for every referenced `TZID` so that an `.ics` file can be read without external timezone data. In practice, two things happen:

1. **On export**, calendar producers rarely embed decades of historical laws; they emit only the rule active at export time so the `.ics` file stays compact. `ical` makes the same choice when generating `VTIMEZONE` blocks: `Timezone.from_tzif()` writes only the current ongoing rule (starting at `2010-01-01` by default) rather than every historical transition.
2. **On import**, any `.ics` file generated before a law change carries an outdated `VTIMEZONE` snapshot.

Take that January 2026 Casablanca invite, which still carries `+0100` in its embedded `VTIMEZONE` for an October 15, 2026 meeting. Compare what `ical` produces when that exact same stale `VTIMEZONE` is labeled with the standard IANA name `Africa/Casablanca` versus a custom non-IANA name:

```python
import datetime
from ical.calendar_stream import IcsCalendarStream

stale_ics = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Calendar//EN
BEGIN:VTIMEZONE
TZID:Africa/Casablanca
BEGIN:STANDARD
DTSTART:20260101T000000
TZOFFSETFROM:+0100
TZOFFSETTO:+0100
TZNAME:+01
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:casablanca-oct-2026
DTSTAMP:20260115T090000Z
DTSTART;TZID=Africa/Casablanca:20261015T100000
DTEND;TZID=Africa/Casablanca:20261015T110000
SUMMARY:Quarterly Review
END:VEVENT
END:VCALENDAR
"""

ev_iana = IcsCalendarStream.calendar_from_ics(stale_ics).events[0]
print(
    "IANA TZID:",
    ev_iana.start.isoformat(),
    "->",
    ev_iana.start.astimezone(datetime.UTC).isoformat(),
    type(ev_iana.start.tzinfo).__name__,
)

custom_ics = stale_ics.replace("Africa/Casablanca", "Custom/CasablancaSnapshot")
ev_custom = IcsCalendarStream.calendar_from_ics(custom_ics).events[0]
print(
    "Custom TZID:",
    ev_custom.start.isoformat(),
    "->",
    ev_custom.start.astimezone(datetime.UTC).isoformat(),
    type(ev_custom.start.tzinfo).__name__,
)
```

```text
IANA TZID: 2026-10-15T10:00:00+00:00 -> 2026-10-15T10:00:00+00:00 ZoneInfo
Custom TZID: 2026-10-15T10:00:00+01:00 -> 2026-10-15T09:00:00+00:00 IcsTimezoneInfo
```

Here is what that means in practice:

- **For standard IANA timezone names**, `ical` ignores the embedded `VTIMEZONE` snapshot and resolves the timezone through Python's `zoneinfo.ZoneInfo` instead (see `build_tzinfos()` in `ical/timezone.py`). Both future events after a law change (October 2026 at `+00:00`) and historical events before a law change (August 2026 at `+01:00`) resolve to the right UTC instant as long as your local timezone database is up to date.
- **For custom, non-IANA timezone names**, `ZoneInfo` has no matching zone, so `ical` evaluates the embedded `VTIMEZONE` block from the file (`IcsTimezoneInfo`). If that snapshot is stale, the event shifts by an hour. (Windows timezone names like `W. Europe Standard Time` can also be mapped to IANA rules in [compatibility mode](compatibility.md).)

**Takeaway:** Do not rely on an `.ics` file's embedded `VTIMEZONE` to survive a government timezone change. For standard IANA `TZID`s, `ical` trusts your system/`tzdata` database, not the snapshot stored inside the file.

---

## Why `zoneinfo.ZoneInfo` Alone Isn't Enough

If `ZoneInfo` already handles reading calendars, why does `ical` need its own RFC 8536 TZif parser at all?

**Takeaway:** `zoneinfo.ZoneInfo` is a black box. You can ask it "what is the UTC offset on October 15, 2026?", which is everything you need to *read* a calendar. You cannot ask it "what yearly recurrence rule produces this zone's DST transitions?", which is what you need to *write* a valid RFC 5545 `VTIMEZONE` block.

Python's standard library parses TZif files internally inside `zoneinfo` (in C), but it does not expose the parsed transition tables or recurrence rules to Python code. A Python iCalendar library that wants to generate `VTIMEZONE` blocks has two options:

1. **Sample dates across a range:** Call `tzinfo.utcoffset()` repeatedly across decades to reverse-engineer when offsets change (the approach used by `icalendar` 6.0+'s `Calendar.add_missing_timezones()` and `Timezone.from_tzinfo()`, defaulting to `1970-01-01` through `2038-01-01`).
2. **Read the TZif file directly:** Parse the binary file from `tzdata` or `/usr/share/zoneinfo/` and read the exact ongoing rule out of its footer without date-probing heuristics.

`ical` takes the second approach via `ical.tzif`, using a stdlib-only binary parser (`ical/tzif/tzif.py`) so `EventStore`, `TodoStore`, and `Timezone.from_tzif()` can emit fresh, RFC-compliant `VTIMEZONE` blocks directly from the installed timezone database. The tradeoff is deliberate: `Timezone.from_tzif()` emits only the ongoing rule (compact `.ics` output with no multi-decade historical chains), while relying on `ZoneInfo` on read for pre-change timestamps.

---

## What `ical.tzif` Reads From a TZif File

You do not need to memorize the RFC 8536 binary layout to use `ical` (for the full byte-level specification, see [RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536) and [`ical/tzif/README.md`](../ical/tzif/README.md)). At a high level, a modern TZif v2/v3 file contains two pieces of data that matter to calendar code:

```mermaid
flowchart LR
    H["Historical Transition Table (64-bit timestamps)"] --> F["Ongoing POSIX TZ Footer (future rules)"]
```

- The **historical transition table** lists past (and scheduled) UTC timestamps where the offset changed. `zoneinfo.ZoneInfo` uses this table to resolve historical dates accurately.
- The **ongoing POSIX `TZ` footer** is a short rule string at the end of the file that describes how the timezone behaves from the last transition onward without listing every future year. `Timezone.from_tzif()` translates this footer directly into RFC 5545 `STANDARD`/`DAYLIGHT` observances and `RRULE`s.

Because real governments have unusual transition schedules, `ical/tzif/tz_rule.py` has to translate several POSIX `TZ` quirks into RFC 5545 `RRULE`s (note also that POSIX offsets use the opposite sign from ISO 8601, so `CST6` means UTC-6 and `<+05>-5` means UTC+5):

| IANA zone | POSIX footer (`tzdata 2026.6`) | Translation handled by `ical.tzif.tz_rule` |
| --- | --- | --- |
| `Africa/Casablanca` | `<+00>0` | Strips `<...>` quoting delimiters around numeric designations per RFC 8536 §3.3.1 |
| `America/New_York` | `EST5EDT,M3.2.0,M11.1.0` | Standard `Mm.w.d` rule (2nd Sunday in March, 1st Sunday in November, default 02:00) |
| `America/Nuuk` | `<-02>2<-01>,M3.5.0/-1,M10.5.0/0` | TZif v3 negative hour `-1` shifts Sunday back to Saturday (`BYDAY=SA;BYMONTHDAY=-8,-7,-6,-5,-4,-3,-2`) |
| `Africa/Cairo` | `EET-2EEST,M4.5.5/0,M10.5.4/24` | Hour `24` shifts Thursday 24:00 to Friday 00:00 (splitting across two observances when a shifted 7-day window straddles a month boundary) |

---

## Using `ical.tzif` and Its Three APIs

The public entry point for inspecting parsed TZif records is `ical.tzif.timezoneinfo.read()`. Pair it with `Timezone.from_tzif()` to generate an RFC 5545 `VTIMEZONE` component for any supported zone:

```python
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.timezone import Timezone
from ical.tzif import timezoneinfo

nuuk_info = timezoneinfo.read("America/Nuuk")
print("transitions:", len(nuuk_info.transitions), "leap_seconds:", len(nuuk_info.leap_seconds))
print("std:", nuuk_info.rule.std, "dst:", nuuk_info.rule.dst)

cal = Calendar()
cal.timezones.append(Timezone.from_tzif("America/Nuuk"))
print(IcsCalendarStream.calendar_to_ics(cal))
```

```text
transitions: 89 leap_seconds: 0
std: RuleOccurrence(name='-02', offset=datetime.timedelta(days=-1, seconds=79200)) dst: RuleOccurrence(name='-01', offset=datetime.timedelta(days=-1, seconds=82800))
BEGIN:VCALENDAR
PRODID:-//github.com/allenporter/ical//14.4.0//EN
VERSION:2.0
BEGIN:VTIMEZONE
TZID:America/Nuuk
BEGIN:STANDARD
DTSTART:20101031T000000
TZOFFSETTO:-0200
TZOFFSETFROM:-0100
RRULE:FREQ=YEARLY;BYDAY=-1SU;BYMONTH=10
TZNAME:-02
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:20100327T230000
TZOFFSETTO:-0100
TZOFFSETFROM:-0200
RRULE:FREQ=YEARLY;BYDAY=SA;BYMONTHDAY=-8,-7,-6,-5,-4,-3,-2;BYMONTH=3
TZNAME:-01
END:DAYLIGHT
END:VTIMEZONE
END:VCALENDAR
```

(The version in `PRODID` matches the installed `ical` release.)

The three APIs in this subsystem serve different purposes, and mixing them up causes subtle offset errors:

| API | Historical transitions? | What it does |
| --- | --- | --- |
| `ical.tzif.timezoneinfo.read(key)` | Yes | Returns `TimezoneInfo` with `transitions`, `leap_seconds`, and the ongoing POSIX `rule` (`None` for v1 files or empty footers) |
| `Timezone.from_tzif(key, start=...)` | No (footer rule only) | Builds an RFC 5545 `VTIMEZONE` starting at `2010-01-01` by default; raises `ValueError` if `info.rule` is `None` |
| `ical.tzif.timezoneinfo.read_tzinfo(key)` | No (footer rule only) | Internal helper (not in `__all__`) returning a `TzInfo` backed only by `info.rule`; used as a fallback when `zoneinfo.ZoneInfo` cannot resolve a key (such as Windows names in compat mode) |

For example, `datetime.datetime(2026, 8, 15, 10, 0, tzinfo=timezoneinfo.read_tzinfo("Africa/Casablanca")).utcoffset()` returns `0:00:00` (today's rule), not `1:00:00`. Use `zoneinfo.ZoneInfo` whenever you need historical offset accuracy on Python `datetime` objects.

At import time, `ical/tzif/timezoneinfo.py` also preloads parsed `TimezoneInfo` records (and zone-list/file lookups) for native system and `tzdata` timezones (not extended Windows names) so async applications such as Home Assistant do not trigger blocking disk reads inside the event loop.

---

## Keeping Timezone Data Current with `tzdata`

Python's `zoneinfo` module reads `/usr/share/zoneinfo/` on Unix, which is absent on Windows and in minimal container images. To give both `zoneinfo` and `ical.tzif` a consistent cross-platform baseline out of the box, `ical` declares `tzdata>=2023.3` as a core dependency in `pyproject.toml`.

Check which IANA release your environment has installed and upgrade it when governments announce new rule changes:

```bash
python3 -c "import tzdata; print(tzdata.__version__)"
pip install --upgrade tzdata
# or with uv (keeps tzdata transitive via ical):
uv lock --upgrade-package tzdata && uv sync
```

Watch out for a lookup-order difference between `zoneinfo` and `ical.tzif`:

- `zoneinfo.ZoneInfo` checks the operating system's `TZPATH` directories first and falls back to `tzdata` only if the key is missing on disk.
- `ical.tzif.timezoneinfo.read()` checks the `tzdata` Python package first and falls back to `zoneinfo.TZPATH`.

On Linux and macOS (when `/usr/share/zoneinfo/` is present), upgrading `pip install --upgrade tzdata` alone updates `ical.tzif`'s `VTIMEZONE` generation, while `ZoneInfo` keeps reading the OS database under `/usr/share/zoneinfo/`. Keep both the OS `tzdata` package (for example, `apt` or `apk` updates) and the Python `tzdata` package current so parsing and `VTIMEZONE` export agree on the same IANA release.

For module-level responsibilities inside `ical.tzif` and links to POSIX `TZ` syntax references, see [`ical/tzif/README.md`](../ical/tzif/README.md) and [`ARCHITECTURE.md`](../ARCHITECTURE.md).
