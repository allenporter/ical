# Architecture

*For the original historical design article written when `ical` was first created, see [DESIGN.md](DESIGN.md).*

## Codebase Module Map

| Area | Modules | Responsibility |
| --- | --- | --- |
| Wire parsing & folding | `ical/parsing/property.py`, `ical/parsing/component.py`, `ical/parsing/const.py` | Hand-written RFC 5545 contentline unfolding, folding, and component tree parsing (`ParsedProperty`, `ParsedPropertyParameter`, `ParsedComponent`). |
| Component & type bridge | `ical/component.py`, `ical/types/`, `ical/calendar_stream.py` | `ComponentModel` base class, RFC 5545 data type encoders/decoders (including `Frequency` and `Recur`), and `IcsCalendarStream` entry point. |
| Calendar components | `ical/calendar.py`, `ical/event.py`, `ical/todo.py`, `ical/journal.py`, `ical/freebusy.py`, `ical/alarm.py` | Pydantic models for `VCALENDAR`, `VEVENT`, `VTODO`, `VJOURNAL`, `VFREEBUSY`, and `VALARM`. |
| Recurrence & timelines | `ical/iter.py`, `ical/_iter_combinators.py`, `ical/_iter_cache.py`, `ical/_iter_rrule.py`, `ical/recur_adapter.py`, `ical/timeline.py` | Lazy recurrence expansion, stream caching, seekable fast-forwarding, and chronological `Timeline` queries. |
| Mutation stores | `ical/store.py`, `ical/_store_recur.py`, `ical/_recur_range.py` | `EventStore` and `TodoStore` lifecycle management, recurrence editing, and range splitting. |
| Compatibility layer | `ical/compat/`, `ical/parse_context.py` | Scoped `ContextVar` parse state (`ParseContext`, `CompatOptions`) for relaxing strict RFC 5545 validation on real-world calendars. |
| Timezones | `ical/tzif/`, `ical/timezone.py` | TZif v2/v3 parsing, POSIX TZ rule evaluation, and `VTIMEZONE` generation/resolution. |
| Specification tests | `tests/spec/` | RFC 5545 specification compliance checks, oracle comparisons, and bounded model checking. |

For deeper walkthroughs of individual subsystems, see:
- [Recurrence Rules & Event Generation](guides/recurrence.md)
- [Timezones, DST Folds, and TZif in iCalendar](guides/timezone.md)
- [Compatibility Guide](guides/compatibility.md)
- [Specification-Driven Verification and Bounded Model Checking](guides/verification.md)

## Data Model

The calendar data model is built on [Pydantic](https://github.com/pydantic/pydantic) v2 models. Pydantic gives each component typed fields and validation rules that can be shared across models. The structure mirrors RFC 5545, with a dedicated model for each component type such as `Calendar`, `Event`, `Todo`, `Journal`, `FreeBusy`, and `Alarm`.

## Parsing

RFC 5545 defines a text format made up of nested components (such as `VCALENDAR`, `VEVENT`, and `VTODO`) and properties (such as `SUMMARY`, `DTSTART`, and `DUE`). Properties can also carry parameters like a timezone (`TZID`) or alternate text representation (`ALTREP`).

The hand-written parser in `ical/parsing/property.py` unfolds physical lines and parses each contentline into a `ParsedProperty` containing a name, value, and list of `ParsedPropertyParameter` entries. `ical/parsing/component.py` walks the stream of properties using a stack of `BEGIN`/`END` markers to assemble a tree of `ParsedComponent` objects. At this stage the parser only represents syntax; it does not interpret property semantics or types.

`ComponentModel` in `ical/component.py` bridges that syntax tree to the typed Pydantic models. It maps RFC 5545 value types (such as `DATE` and `DATE-TIME`) to Python types (`datetime.date`, `datetime.datetime`) via the data type registry in `ical/types/data_types.py` and Pydantic v2 `@model_validator` hooks (`_parse_component` and `_capture_text_property_params`). The same models accept either parser output from `IcsCalendarStream.from_ics()` or plain Python values passed by callers constructing objects directly.

Real-world `.ics` files often deviate from strict RFC 5545. Scoped compatibility flags live in `ParseContext` and `CompatOptions` (`ical/parse_context.py`) and are exposed through `ical/compat/`; see the [Compatibility Guide](guides/compatibility.md) for details.

## Encoding

Encoding reverses the pipeline, converting Pydantic models back into RFC 5545 text. `ComponentModel.__encode_component_root__` calls `model_dump(mode="json", by_alias=True, exclude_none=True, context={"ics": True})`, which invokes `@field_serializer` (`_serialize_fields`) and `@model_serializer` (`_serialize_model`) to serialize field values and preserved property parameters. `ComponentModel.__encode_component__` then walks the serialized dictionary to build a `ParsedComponent` tree with the appropriate properties, parameters, and nested subcomponents. Finally, `IcsCalendarStream.ics()` hands that tree to `ical/parsing/component.py` for contentline formatting and 75-octet UTF-8 line folding.

## Recurrence

The recurrence design draws on the [recurrence overview](https://github.com/bmoeskau/Extensible/blob/master/recurrence-overview.md) from Calendar Pro and follows RFC 5545 recurrence semantics. See [Recurrence Rules & Event Generation](guides/recurrence.md) for the full design and edge cases.

### Recurrence Format

All seven RFC 5545 frequencies (`SECONDLY`, `MINUTELY`, `HOURLY`, `DAILY`, `WEEKLY`, `MONTHLY`, and `YEARLY`) are supported through `Frequency` and `Recur` in `ical/types/recur.py`, backed by [`dateutil.rrule`](https://dateutil.readthedocs.io/en/stable/rrule.html) via `ical/_iter_rrule.py`. The library keeps no separate internal database; an `RRULE` is stored directly as a field on `Event`/`Todo` alongside `RDATE`, `EXDATE`, and `RECURRENCE-ID`.

### Event Generation

`Timeline` (`ical/timeline.py`, aliasing `SortableItemTimeline[Event]` in `ical/iter.py`) presents a unified chronological stream over both one-off and recurring components. Because recurring rules can repeat indefinitely, instances are produced lazily rather than materialized up front:

- `SortedItemIterable` (`ical/_iter_combinators.py`) sorts non-recurring items once on first access and indexes a prefix-max end bound so `iter_after()` seeks in O(log N) time with `bisect`.
- `RecurIterable` (`ical/_iter_combinators.py`) and `RulesetIterable` (`ical/_iter_rrule.py`) expand each recurring series lazily, wired together by `ical/recur_adapter.py`.
- `MergedIterable` (`ical/_iter_combinators.py`) merges the sorted streams lazily using `heapq.merge`, pulling the next chronological item without materializing unbounded rules.
- `SeekableIterable` (`ical/_iter_combinators.py`) lets timeline range queries (`included`, `overlapping`, `at_instant`, `start_after`, `active_after`) fast-forward past historical occurrences instead of scanning from the beginning of a series.
- `LazyCachedIterable` and `CachedTransitionTimeline` (`ical/_iter_cache.py`) provide thread-safe, append-only prefix caching for recurrence streams and timezone transitions so repeated queries avoid redundant work.

Each generated instance of a recurring component shares the master's `UID` and receives a `RECURRENCE-ID` corresponding to its original occurrence start time.

### Recurrence Editing

`EventStore` and `TodoStore` (`ical/store.py`, with helpers in `ical/_store_recur.py` and `ical/_recur_range.py`) manage edits to recurring series:

- Editing a whole series (without a `RECURRENCE-ID`) updates the master component in place.
- Single-instance edits follow `RFC_OVERRIDE_ONLY`: the store forks a sibling override component with the same `UID` and the target `RECURRENCE-ID`, without adding an `EXDATE` to the master.
- Single-instance deletes add the target occurrence to the master's `EXDATE` list (and remove any matching override).
- `THIS_AND_FUTURE` edits truncate the original master with `UNTIL` and fork a new-`UID` segment linked via `RELATED-TO`.

## Timezones and Verification

Timezone handling (reading system and `tzdata` TZif files, evaluating POSIX TZ rules, and generating `VTIMEZONE` components) lives in `ical/tzif/` and `ical/timezone.py`. See [Timezones, DST Folds, and TZif in iCalendar](guides/timezone.md) and [ical/tzif/README.md](ical/tzif/README.md) for details.

RFC 5545 compliance, recurrence invariants, and stateful store edit sequences are verified in `tests/spec/` using specification rules, an independent oracle, and bounded model checking. See [Specification-Driven Verification and Bounded Model Checking](guides/verification.md).
