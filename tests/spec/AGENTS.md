# Verification Harness & Compliance Bridge Rules

- **No fixups in test bridges:** Never repair, normalize away, or default broken output from `ical` (e.g., never append missing `Z` to `UNTIL`, relabel fixed-offset `tzinfo` as `TZID`, or map unknown enum strings via `else` fallbacks). Emit outputs verbatim so invariants catch real bugs.
- **Keep error boundaries narrow:** Only catch the specific public store exception (`IcalStoreError`) as an expected store rejection—never bare `ValueError` or `Exception`—so bridge parsing errors and unexpected crashes fail loudly.
- **Avoid hidden defaults in test helpers:** Pass component types (`is_todo: bool`) and modes explicitly rather than defaulting to `False` / `VEVENT` / `NONE`.
- **Self-test new harnesses before trusting baselines:** Any new compliance adapter or codec must ship with:
  1. Independent round-trip tests (`dict -> Calendar -> dict` and `.ics` round-trip) over existing spec vectors without calling `EventStore`/`TodoStore`.
  2. Negative "canary" tests proving deliberate defects are preserved by the bridge and trip `I-*` invariants.
