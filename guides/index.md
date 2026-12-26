# Guides

Documentation for using `ical` in applications and understanding how it implements RFC 5545.

## Using ical

Task-oriented guides with runnable examples for common calendar workflows:

- [Querying Calendars, Timelines, and Components](timelines.md): Loading `.ics` files and remote URLs, running bounded date-range queries with viewer timezones, and working with events, to-dos, journals, alarms, and free/busy blocks.
- [Managing Events and To-Dos with Stores](store.md): Creating, editing, and deleting events and to-dos (including recurring series overrides and `THIS_AND_FUTURE` splits) with `EventStore` and `TodoStore`.
- [Calendar Compatibility Guide](compatibility.md): Strict RFC 5545 parsing by default, opt-in `enable_compat_mode()`, and documented quirks from Exchange, Google, and Apple.

## Technical Articles

Engineering articles on the library's design, RFC 5545 edge cases, and verification strategy:

- [Recurrence Rules and Event Generation](recurrence.md): Lazy expansion, incremental caching, write-side vs. read-side expansion, non-Gregorian (`RSCALE`) rules, and `RECURRENCE-ID` overrides.
- [RECURRENCE-ID, RANGE=THISANDFUTURE, and Why Calendar Editing Is Hard](recurrence-editing.md): Step-by-step `.ics` walkthrough of single-instance overrides, `THIS_AND_FUTURE` splits, DST-safe `UNTIL` truncation, and editing edge cases.
- [Timezones and DST Folds in iCalendar](timezone.md): Viewer timezones, DST ambiguity, `X-WR-TIMEZONE`, and Windows timezones.
- [RFC 8536 and TZif](tzif.md): Why timezone rules change, the TZif binary format, POSIX `TZ` footer quirks, and keeping `tzdata` current.
- [Practical Specification and Bounded Model Checking](verification.md): RFC 5545 specification coverage, reference-oracle invariants, and bounded state-space testing.
