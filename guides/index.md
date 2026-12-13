# Technical Guides

Welcome to the technical deep-dive articles for the `ical` library. These guides explore the design decisions, RFC 5545 edge cases, and real-world calendar quirks behind the library:

- [Recurrence Rules & Event Generation](guides/recurrence.html) — How `ical` expands infinite recurring series lazily, caches and fast-forwards range queries, and handles `RECURRENCE-ID` overrides.
- [Timezones & Custom TzInfo](guides/timezone.html) — The excruciating details of iCalendar timezones in Python: viewer timezones, DST folds, binary `TZif` parsing, and Exchange custom timezones.
- [Calendar Compatibility Layer](guides/compatibility.html) — Why strict parsing matters, the real-world feed quirks we've seen in Home Assistant, and how `ical.compat` heals them safely.
- [Practical Specification & Bounded Model Checking](guides/verification.html) — How `ical` verifies RFC 5545 editing and recurrence invariants with a reference oracle and bounded model checking.
