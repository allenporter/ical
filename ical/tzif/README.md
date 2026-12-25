# tzif

This internal subpackage (`ical.tzif`) provides time transitions for timezones. It does not bundle timezone data directly; instead, it reads from the same sources as Python's `zoneinfo` module (the system timezone database or the `tzdata` package).

For the higher-level overview of how `ical` resolves and serializes timezones, see [guides/timezone.md](../../guides/timezone.md). For the deep dive into the RFC 8536 binary format, real-world rule changes, and keeping `tzdata` current, see [guides/tzif.md](../../guides/tzif.md).

## Modules

| Module | Responsibility |
| --- | --- |
| `timezoneinfo.py` | Locates and caches TZif files from `tzdata` or system `TZPATH`, resolves extended timezone names, and exposes `TimezoneInfo` and `TzInfo`. |
| `tzif.py` | Binary parser for RFC 8536 TZif v1/v2/v3 files, reading transition times, local time types, leap seconds, and the v2/v3 footer. |
| `tz_rule.py` | Parses POSIX TZ rule strings from TZif v2/v3 footers into `Rule` objects, including extended transition hours (such as `-167` to `167`) and quoted `<...>` designations. |
| `model.py` | Core data classes (`Transition`, `LeapSecond`, `TimezoneInfo`) returned by the parser. |
| `extended_timezones.py` | Windows-to-IANA timezone name mapping table; generated automatically by `script/update_tzlocal.py`. |

## Background

iCalendar files are self-contained so there is no ambiguity in how local times are interpreted. A `VTIMEZONE` component encodes all relevant local time transitions explicitly, which requires access to a timezone database when generating or resolving timezones.

[PEP 615](https://peps.python.org/pep-0615/) added support for the IANA Time Zone Database to the Python standard library via `zoneinfo`, but `zoneinfo` does not expose the underlying list of transitions or footer rules needed to construct `VTIMEZONE` components.

## Details

This subpackage follows the same data source model as `zoneinfo`, reading Time Zone Information Format (TZif) files as defined in [RFC 8536](https://datatracker.ietf.org/doc/html/rfc8536) from either the `tzdata` package or system `TZPATH` directories.

To avoid blocking disk I/O on asyncio event loops at runtime, `timezoneinfo.py` preloads all available timezones at import time using the rule-only parser (`read_tzif_rule`), which skips the V1 and V2+ transition datablocks in O(1) and caches only the POSIX TZ footer `Rule`. Runtime APIs (`read_rule`, `read_tzinfo`, and `Timezone.from_tzif`) use this preloaded cache with zero runtime disk I/O. Calling `read()` parses and caches the full `TimezoneInfo` (including historical `transitions` and `leap_seconds`) on demand, so its first call for a key may perform disk I/O.

TZif v2/v3 files include a footer containing a POSIX TZ string that describes ongoing DST transition rules after the last explicit transition. RFC 8536 §3.3.1 specifies the footer format and references POSIX TZ strings, and these two resources supplement it with concrete POSIX TZ syntax examples (not referenced directly in the RFC):

- https://developer.ibm.com/articles/au-aix-posix/
- https://www.di-mgt.com.au/wclock/help/wclo_tzexplain.html
