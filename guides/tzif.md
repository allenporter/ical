# RFC 8536 and TZif: Why Your Calendar Doesn't Know About the Latest Timezone Change

Suppose you have a calendar invite from July 1, 2014 for a 10:00 AM meeting in Moscow. On October 26, 2014, Russia switched `Europe/Moscow` permanently from UTC+4 to UTC+3. So was that July meeting at `06:00Z` or `07:00Z`?

```python
import datetime
from zoneinfo import ZoneInfo

july_2014 = datetime.datetime(2014, 7, 1, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
nov_2014 = datetime.datetime(2014, 11, 1, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))

print(july_2014.isoformat(), "->", july_2014.astimezone(datetime.UTC).isoformat())
print(nov_2014.isoformat(), "->", nov_2014.astimezone(datetime.UTC).isoformat())
```

```text
2014-07-01T10:00:00+04:00 -> 2014-07-01T06:00:00+00:00
2014-11-01T10:00:00+03:00 -> 2014-11-01T07:00:00+00:00
```

That answer depends on having the full transition history from the IANA Time Zone Database, encoded on disk in the binary **TZif (Time Zone Information Format)** specified by [RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536). In `ical`, `ical.tzif` parses those files directly from the `tzdata` package and system zoneinfo directories using a stdlib-only binary parser (`ical/tzif/tzif.py`).

If you only need to query a calendar in a viewer timezone, start with the [Timelines guide](timelines.md). For viewer timezones, DST folds, Windows `TZID`s, and `X-WR-TIMEZONE`, see [Timezones, DST Folds, and TZif in iCalendar](timezone.md).

---

## Timezones Change More Often Than You Think

Timezone rules are political decisions, not fixed offsets. Hardcoded offset tables and stale timezone databases silently shift historical and future events whenever a government changes policy.

Four examples from `tzdata 2026.6` show how varied those changes are:

| IANA zone | What changed | Transitions in `tzdata 2026.6` | Current POSIX footer |
| --- | --- | --- | --- |
| `Europe/Moscow` | Switched from UTC+4 to permanent UTC+3 on October 26, 2014 (after moving to permanent UTC+4 in 2011) | 78 | `MSK-3` |
| `Europe/Istanbul` | Stayed on UTC+3 permanently in September 2016 instead of falling back to UTC+2 | 115 | `<+03>-3` |
| `Pacific/Apia` | Crossed the International Date Line at the end of 2011, skipping December 30, 2011 entirely (and later ended DST after April 2021) | 26 | `<+13>-13` |
| `Africa/Casablanca` | Paused UTC+1 during Ramadan each year (dates shifted annually), then switched to permanent UTC+0 on September 20, 2026 (`tzdata 2026c`) | 72 | `<+00>0` |

One minute of UTC time around Samoa's 2011 jump shows why wall-clock assumptions break:

```python
import datetime
from zoneinfo import ZoneInfo

apia = ZoneInfo("Pacific/Apia")
before = datetime.datetime(2011, 12, 30, 9, 59, tzinfo=datetime.UTC).astimezone(apia)
after = datetime.datetime(2011, 12, 30, 10, 0, tzinfo=datetime.UTC).astimezone(apia)

print(before.isoformat())  # 2011-12-29T23:59:00-10:00
print(after.isoformat())   # 2011-12-31T00:00:00+14:00
```

Morocco shows the forward-looking side of the same problem. With `tzdata 2026.6` (which includes the `2026c` change), April 20, 2026 is UTC+1 while April 20, 2027 is UTC+0. Any environment running a `tzdata` release older than `2026c` still places `Africa/Casablanca` in 2027 at UTC+1.

---

## Why `VTIMEZONE` Alone Doesn't Protect Historical Events

RFC 5545 tries to make `.ics` files self-contained by requiring a `VTIMEZONE` component for every referenced `TZID`. In practice, calendar producers frequently emit only the current rule (or a single year's rule) instead of decades of historical transitions.

`ical` itself makes that same tradeoff when generating `VTIMEZONE` components via `Timezone.from_tzif()`: it reads only the ongoing POSIX `TZ` footer rule (`info.rule`) and starts the observance at `2010-01-01` by default. Look at what `EventStore` writes for the July 2014 Moscow meeting:

```python
import datetime
from zoneinfo import ZoneInfo
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.store import EventStore

start = datetime.datetime(2014, 7, 1, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
cal = Calendar()
EventStore(cal).add(
    Event(summary="Moscow Meeting", start=start, end=start + datetime.timedelta(hours=1))
)
ics_text = IcsCalendarStream.calendar_to_ics(cal)
print(ics_text)
```

The generated stream contains a single `STANDARD` observance reflecting the current UTC+3 rule (generated `DTSTAMP`, `UID`, and `CREATED` lines vary per run):

```ics
DTSTART;TZID=Europe/Moscow:20140701T100000
DTEND;TZID=Europe/Moscow:20140701T110000
...
BEGIN:VTIMEZONE
TZID:Europe/Moscow
BEGIN:STANDARD
DTSTART:20100101T000000
TZOFFSETTO:+0300
TZOFFSETFROM:+0300
TZNAME:MSK
END:STANDARD
END:VTIMEZONE
```

Now compare what happens when `ical` parses that stream back under its real IANA `TZID` versus an identical `VTIMEZONE` attached to a custom, non-IANA `TZID`:

```python
reparsed = IcsCalendarStream.calendar_from_ics(ics_text).events[0]
print("IANA TZID:", reparsed.start.isoformat(), type(reparsed.start.tzinfo).__name__)

custom_ics = ics_text.replace("Europe/Moscow", "Custom/MoscowCopy")
custom = IcsCalendarStream.calendar_from_ics(custom_ics).events[0]
print("Custom TZID:", custom.start.isoformat(), type(custom.start.tzinfo).__name__)
```

```text
IANA TZID: 2014-07-01T10:00:00+04:00 ZoneInfo
Custom TZID: 2014-07-01T10:00:00+03:00 IcsTimezoneInfo
```

In `ical/timezone.py`, `build_tzinfos()` skips the embedded `VTIMEZONE` whenever a `TZID` belongs to `timezoneinfo.native_timezones()`. For native IANA names, `ical` uses `zoneinfo.ZoneInfo` directly, so the July 2014 event recovers `+04:00` (`06:00Z`) from the full TZif transition history. Only non-IANA `TZID`s fall back to `IcsTimezoneInfo` (evaluating the embedded `VTIMEZONE`), or to rule-only `TzInfo` when mapped from a Windows name in [compatibility mode](compatibility.md).

### How This Compares With `icalendar`

Python's `icalendar` library (6.0+) can also generate `VTIMEZONE` components automatically via `Calendar.add_missing_timezones()`, `Timezone.from_tzid()`, and `Timezone.from_tzinfo()` across a date range (defaulting to `1970-01-01` through `2038-01-01`), working with `zoneinfo`, `dateutil.tz`, or `pytz`.

`ical` takes a different approach to reading timezone definitions: `ical.tzif` parses the RFC 8536 binary TZif file directly with Python's `struct` module. That gives `ical` direct access to the v2/v3 header, 64-bit transition records, leap seconds, and the POSIX `TZ` footer rule without probing `tzinfo.utcoffset()` across sampled dates. The tradeoff is that `Timezone.from_tzif()` emits only the ongoing POSIX rule (compact output, no historical `STANDARD`/`DAYLIGHT` chains), relying on `ZoneInfo` on read for pre-change timestamps.

---

## Inside a TZif Binary File (RFC 8536)

Every timezone file under `/usr/share/zoneinfo/` and inside `tzdata/zoneinfo/` is a compact binary record defined by [RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536). In `tzdata 2026.6`, `Europe/Moscow` is only 908 bytes.

```mermaid
flowchart LR
    H1["V1 Header (44 B)"] --> D1["V1 32-bit Block (7 B slim stub)"]
    D1 --> H2["V2+ Header (44 B)"]
    H2 --> D2["V2+ 64-bit Transitions, Types & Strings"]
    D2 --> F["POSIX TZ Footer (MSK-3)"]
```

Modern `tzdata` builds "slim" TZif v2/v3 files. The leading v1 block stays present for compatibility with older readers, yet holds almost no history (`timecnt=0` in `Europe/Moscow`). All 64-bit transition timestamps live in the v2+ block, followed by a newline-delimited POSIX `TZ` footer describing ongoing rules after the last explicit transition:

| Section | `Europe/Moscow` (`tzdata 2026.6`) | Purpose |
| --- | --- | --- |
| V1 header (44 bytes) | `magic=b"TZif"`, `version=b"2"`, `timecnt=0`, `typecnt=1`, `charcnt=1` | Identifies format and version (`b"\x00"` for v1, `b"2"` or `b"3"` for v2/v3) |
| V1 data block | 7 bytes | Minimal 32-bit stub in slim files |
| V2 header (44 bytes, offset 51) | `magic=b"TZif"`, `version=b"2"`, `timecnt=78`, `typecnt=11`, `charcnt=38` | Counts for 64-bit transitions, local time types (6 bytes each), designation bytes, leap seconds, and standard/UTC indicators |
| V2 data block | 78 transitions, 11 types, 38 bytes of NUL-terminated names | Full historical transition table (8-byte signed Unix timestamps) plus optional leap seconds |
| Footer | `\nMSK-3\n` | POSIX `TZ` rule governing dates after the last transition |

`ical/tzif/tzif.py` unpacks the 44-byte header with `>4sc15x6I`, parses and discards the v1 data block for v2/v3 files (verifying the second header matches the first version byte), reads the 64-bit data block, and validates that the footer begins and ends with `\n`.

You can inspect a raw TZif file yourself using `struct` and `ical.tzif.tzif.read_tzif()`:

```python
import datetime
import struct
from importlib import resources
from ical.tzif.tzif import read_tzif

with resources.files("tzdata.zoneinfo.Europe").joinpath("Moscow").open("rb") as f:
    raw = f.read()

magic, version, isutccnt, isstdcnt, leapcnt, timecnt, typecnt, charcnt = struct.unpack(
    ">4sc15x6I", raw[:44]
)
print(f"size={len(raw)} magic={magic!r} version={version!r} v1_timecnt={timecnt}")
footer = raw.split(b"\n")[-2].decode("utf-8")
print(f"footer={footer!r}")

info = read_tzif(raw)
last = info.transitions[-1]
when = datetime.datetime.fromtimestamp(last.transition_time, tz=datetime.UTC)
print(f"transitions={len(info.transitions)} last={when.isoformat()} {last.utoff / 3600:+.1f}h {last.designation}")
print(f"rule={info.rule}")
```

```text
size=908 magic=b'TZif' version=b'2' v1_timecnt=0
footer='MSK-3'
transitions=78 last=2014-10-25T22:00:00+00:00 +3.0h MSK
rule=Rule(std=RuleOccurrence(name='MSK', offset=datetime.timedelta(seconds=10800)), dst=None, dst_start=None, dst_end=None)
```

### POSIX `TZ` Footer Quirks in Real IANA Data

Version 3 of TZif extends POSIX `TZ` transition hours from `0`–`24` to `-167`–`167`, and both v2 and v3 allow angle-bracket quoting around signed or numeric designations. Notice also that POSIX offsets use the **opposite sign** from ISO 8601: `MSK-3` means subtract 3 hours from local time to reach UTC (so local time is UTC+3).

Real footers from `tzdata 2026.6` illustrate what `ical/tzif/tz_rule.py` has to translate into RFC 5545 `RRULE`s:

| IANA zone | TZif version | POSIX footer | Quirk handled by `ical.tzif.tz_rule` |
| --- | --- | --- | --- |
| `America/New_York` | v2 | `EST5EDT,M3.2.0,M11.1.0` | Standard `Mm.w.d` rule (2nd Sunday in March, 1st Sunday in November, default 02:00) |
| `Europe/Istanbul` | v2 | `<+03>-3` | Angle-bracket numeric designation stripped to `+03` per RFC 8536 §3.3.1 |
| `Europe/Dublin` | v2 | `IST-1GMT0,M10.5.0,M3.5.0/1` | Irish Standard Time (`+01:00`) is `std`; winter `GMT` (`+00:00`) is the `dst` slot |
| `America/Nuuk` | v3 | `<-02>2<-01>,M3.5.0/-1,M10.5.0/0` | Negative hour `-1` shifts Sunday back to Saturday (`BYDAY=SA;BYMONTHDAY=-8,-7,-6,-5,-4,-3,-2`) |
| `Asia/Jerusalem` | v3 | `IST-2IDT,M3.4.4/26,M10.5.0` | Hour `26` shifts Thursday 26:00 to Friday 02:00 (`BYDAY=FR;BYMONTHDAY=23,24,25,26,27,28,29`) |
| `America/Santiago` | v3 | `<-04>4<-03>,M9.1.6/24,M4.1.6/24` | Hour `24` shifts Saturday 24:00 to Sunday 00:00 (`BYDAY=SU;BYMONTHDAY=2,3,4,5,6,7,8`) |

When a shifted 7-day calendar window straddles a month boundary, `RuleDate.rrule_observances()` splits it into two RFC 5545 observances whose union hits the exact transition date every year.

---

## Using `ical.tzif` and Understanding Its Three Modes

The public entry point for reading parsed TZif records is `ical.tzif.timezoneinfo.read()`. Combine it with `Timezone.from_tzif()` to generate an RFC 5545 `VTIMEZONE` component for any supported zone:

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

The three APIs in this subsystem serve different purposes, and confusing them causes subtle offset errors:

| API | Historical transitions? | What it does |
| --- | --- | --- |
| `ical.tzif.timezoneinfo.read(key)` | Yes | Returns `TimezoneInfo` with `transitions`, `leap_seconds`, and the ongoing POSIX `rule` (`None` for v1 files or empty footers) |
| `Timezone.from_tzif(key, start=...)` | No (footer rule only) | Builds an RFC 5545 `VTIMEZONE` starting at `2010-01-01` by default; raises `ValueError` if `info.rule` is `None` |
| `ical.tzif.timezoneinfo.read_tzinfo(key)` | No (footer rule only) | Internal helper (not in `__all__`) returning a `TzInfo` backed only by `info.rule`; used as a fallback when `zoneinfo.ZoneInfo` cannot resolve a key (such as Windows names in compat mode) |

For example, `datetime.datetime(2014, 7, 1, 10, 0, tzinfo=timezoneinfo.read_tzinfo("Europe/Moscow")).utcoffset()` returns `3:00:00`, not `4:00:00`. Use `zoneinfo.ZoneInfo` whenever you need historical offset accuracy on Python `datetime` objects.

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
