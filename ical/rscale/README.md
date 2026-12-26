# rscale

This internal subpackage (`ical.rscale`) expands recurrence rules with an `RSCALE` part (RFC 7529) in calendar systems other than the Gregorian calendar. It has no public API yet: timelines, stores and `VTIMEZONE` observances use it through `build_rrule` in `ical/_iter_rrule.py`.

For how `RSCALE`, `SKIP` and leap months behave from a calendar user's point of view, see [guides/recurrence.md](../../guides/recurrence.md).

## Modules

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Package docstring: the built-in systems and the first-occurrence fallback for everything else. |
| `calendars.py` | The `CalendarSystem` protocol the engine uses, `CalendarDate`, `CalendarRangeError`, the built-in `GregorianCalendar`, `HebrewCalendar` and `IslamicTabularCalendar` (ISLAMIC-CIVIL and ISLAMIC-TBLA), and `get_calendar_system`, a lookup over a fixed table that accepts CLDR aliases such as `GREGORY` and `ISLAMICC`. |
| `engine.py` | Expands a `Recur` in a calendar system following the RFC 7529 §4.1 order (BYMONTH, SKIP for a missing month, BYMONTHDAY, SKIP for a missing day, BYDAY, BYSETPOS), and `supports` reports whether it can expand a rule's parts. |

## Boundaries

The package imports only `ical.exceptions` and the recurrence value types in `ical.types.recur`; `tests/rscale/test_init.py` checks this. `ical/types/recur.py` does not import the package, so it keeps its own copy of the `GREGORY` alias for `is_dateutil_expandable`.

Callers see two behaviours at the edge of a calendar system's range: a series that reaches the end of the range stops there quietly, and a series with no instance inside the range shows only `DTSTART`.
