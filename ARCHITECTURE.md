# Architecture

*For the original historical design article written when `ical` was first created, see [DESIGN.md](DESIGN.md).*

## Codebase Module Map

| Area | Modules | Responsibility |
| --- | --- | --- |
| Wire parsing & folding | `ical/parsing/` | Hand-written RFC 5545 contentline unfolding, folding, and syntax tree parsing. |
| Component & type bridge | `ical/component.py`, `ical/types/`, `ical/calendar_stream.py` | Base `ComponentModel`, RFC 5545 data type conversion, and `IcsCalendarStream` entry points. |
| Calendar components | `ical/calendar.py`, `ical/event.py`, `ical/todo.py`, `ical/journal.py`, `ical/freebusy.py`, `ical/alarm.py` | Typed Pydantic models for `VCALENDAR`, `VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`, and `VALARM`. |
| Recurrence & timelines | `ical/iter.py`, `ical/_iter_*.py`, `ical/recur_adapter.py`, `ical/timeline.py`, `ical/rscale/` | Lazy recurrence expansion, caching, fast-forwarding, RFC 7529 calendar systems, and chronological `Timeline` queries. |
| Mutation stores | `ical/store.py`, `ical/_store_recur.py`, `ical/_recur_range.py` | `EventStore` and `TodoStore` lifecycle management, recurrence editing, and range splitting. |
| Compatibility layer | `ical/compat/`, `ical/parse_context.py` | Opt-in scoped parse flags (`CompatOptions`) for handling real-world non-compliant `.ics` feeds. |
| Timezones | `ical/tzif/`, `ical/timezone.py` | TZif v2/v3 parsing, POSIX TZ rule evaluation, and `VTIMEZONE` generation/resolution. |
| Specification tests | `tests/spec/` | Clean-room ABNF grammar checks, reference oracle comparisons, and bounded model checking. |

For in-depth technical articles on individual subsystems, see:
- [Recurrence Rules & Event Generation](guides/recurrence.md)
- [RECURRENCE-ID, RANGE=THISANDFUTURE, and Why Calendar Editing Is Hard](guides/recurrence-editing.md)
- [Timezones and DST Folds in iCalendar](guides/timezone.md)
- [RFC 8536 and TZif](guides/tzif.md)
- [Real-World Calendar Compatibility](guides/compatibility.md)
- [Specification-Driven Verification and Bounded Model Checking](guides/verification.md)

## Data Model

`ical` models RFC 5545 components (`Calendar`, `Event`, `Todo`, `Journal`, `FreeBusy`, `Alarm`) with [Pydantic](https://github.com/pydantic/pydantic) v2. Using Pydantic gives callers strict validation, clear error reporting, and full type annotations whether a component came from an `.ics` file or was constructed directly in Python.

## Parsing

Parsing is split into two stages so syntax handling stays decoupled from calendar semantics:

1. **Wire syntax (`ical/parsing/`):** Unfolds physical lines, parses each contentline into a property name, value, and parameters, and assembles nested `BEGIN`/`END` blocks into a raw component tree. The parser originally used `pyparsing`, was hand-rolled for performance, and is still differentially validated against a clean-room `pyparsing` implementation of the RFC 5545 Section 3.1 ABNF grammar in `tests/spec/`.
2. **Typed models (`ical/component.py`, `ical/types/`):** Converts the syntax tree into validated Pydantic models, translating RFC 5545 value types (like `DATE`, `DATE-TIME`, and `DURATION`) into native Python types while preserving property parameters needed for round-trip serialization.

By default, parsing enforces strict RFC 5545 rules. When reading messy real-world feeds from Outlook, Exchange, or other providers, callers can opt into scoped relaxations through `ical.compat` (backed by `ContextVar` state in `ical/parse_context.py`). See the [Real-World Calendar Compatibility](guides/compatibility.md) technical article for details.

## Encoding

Encoding reverses the two-stage pipeline. Typed Pydantic models serialize their fields back into RFC 5545 values and preserved parameters, rebuild the nested component tree, and hand it to `ical/parsing/` for contentline formatting, CRLF line endings, and 75-octet UTF-8 line folding.

## Recurrence

Rather than denormalizing recurring events into pre-expanded rows on write (which makes editing and storage complex), `ical` keeps the storage format simple and expands recurring rules at read time. Each recurring `Event` or `Todo` stores its `RRULE`, `RDATE`, `EXDATE`, and `RECURRENCE-ID` fields directly, following RFC 5545 and the [Calendar Pro recurrence overview](https://github.com/bmoeskau/Extensible/blob/master/recurrence-overview.md). All seven RFC 5545 frequencies (`SECONDLY` through `YEARLY`) are supported via `dateutil.rrule`.

### Timelines and Lazy Expansion

In much of the Python calendar ecosystem, reading a calendar means pairing a parser with a separate recurrence package and manually merging one-off events with expanded recurring instances. `ical` solves this natively with `Timeline` (`ical/timeline.py`), which presents a single chronological stream across both one-off and recurring items.

Because recurring rules can repeat indefinitely and real calendars can span years of history, the timeline engine (`ical/_iter_*.py`, `ical/recur_adapter.py`) is built around lazy iteration and caching for performance:

- Recurring series are expanded on demand rather than materialized up front, and merged chronologically with one-off items via lazy heap merging (`MergedIterable`).
- Range queries (`overlapping`, `included`, `on_date`, `active_after`) fast-forward past old history instead of scanning from the start of a series (`SeekableIterable`, binary-searched one-off indexes).
- Thread-safe prefix caches (`LazyCachedIterable`, `CachedTransitionTimeline`) reuse previously computed recurrence instances and timezone transitions across repeated queries.

### Non-Gregorian Rules (RFC 7529)

A rule with an `RSCALE` part cannot be expanded by `dateutil.rrule`. `build_rrule` in `ical/_iter_rrule.py` looks up the built-in calendar system once and wraps the rule in `RscaleRuleIterable`, which calls the engine in `ical/rscale/`. The built-in systems are fixed, so the recurrence cache key is unchanged. A rule with no built-in system, or with parts the engine cannot expand, falls back to its first occurrence (`FirstOccurrenceIterable`), and the stores refuse instance edits on such a series. A `VTIMEZONE` observance whose rule cannot be expanded raises instead, because a single onset would freeze the zone's offset. See [ical/rscale/README.md](ical/rscale/README.md) for the package's modules and error contract.

Each expanded occurrence shares the master's `UID` and receives a `RECURRENCE-ID` for its original start time. See the [Recurrence Rules & Event Generation](guides/recurrence.md) technical article for the full walkthrough.

### Recurrence Editing

`EventStore` and `TodoStore` (`ical/store.py`) handle stateful mutations so callers do not have to manage RFC 5545 recurrence invariants by hand:

- Whole-series edits update the master component in place.
- Single-instance edits fork a sibling override with the same `UID` and target `RECURRENCE-ID`, leaving the master's `EXDATE` untouched (the `RFC_OVERRIDE_ONLY` policy in `tests/spec/modes/single_edit_exdate_mode.json`).
- Single-instance deletes add the occurrence to the master's `EXDATE` list and remove any matching override.
- `THIS_AND_FUTURE` edits truncate the original master with `UNTIL` and fork a new series linked via `RELATED-TO`.

See [RECURRENCE-ID, RANGE=THISANDFUTURE, and Why Calendar Editing Is Hard](guides/recurrence-editing.md) for the wire-level walkthrough and edge cases.

## Timezones and Verification

Timezone handling (reading system and `tzdata` TZif files, evaluating POSIX TZ rules, and synthesizing `VTIMEZONE` blocks) lives in `ical/tzif/` and `ical/timezone.py`. See [Timezones and DST Folds in iCalendar](guides/timezone.md), [RFC 8536 and TZif](guides/tzif.md), and [ical/tzif/README.md](ical/tzif/README.md).

RFC 5545 compliance, wire-format ABNF checks, recurrence invariants, and multi-step store edits are verified in `tests/spec/` using specification rules, an independent reference oracle, and bounded model checking. See [Specification-Driven Verification and Bounded Model Checking](guides/verification.md).
