---
trigger: glob
globs: "**/guides/**, **/README.md, **/DESIGN.md, **/CONTRIBUTING.md, **/llms.txt, **/script/build_doc.py"
description: Altitude model, voice, and grading rubric for user, technical article, and architecture documentation.
---

# Documentation Style & Altitude Rules

Every documentation file in `ical` serves a specific audience at a specific altitude. Keep each page focused on its tier, link cleanly up or down to other tiers, and verify every API claim and code snippet against the live codebase.

## 1. The Altitude Model

| Tier | Files | Audience | What belongs here | What never belongs here |
| :--- | :--- | :--- | :--- | :--- |
| **30,000 ft — Orientation** | `README.md` (~150–190 lines), `llms.txt` | First-time Python developer evaluating `ical` | Outcomes, install & runtime footprint (`pydantic`, `python-dateutil`, `tzdata`, optional `ical[async]`), minimal quickstart (bounded timeline query + `enable_compat_mode` pointer), links down to guides and API docs | Raw benchmark dumps, internal iterator/parser classes, duplicated how-to guides, exhaustive API tables |
| **10,000 ft — Library How-To Guides** | `guides/timelines.md`, `guides/store.md` (listed under **Using `ical`** in `guides/index.md`) | Python developer integrating `ical` | Runnable <30s workflows: bounded queries, viewer timezones, `EventStore`/`TodoStore` CRUD, `Todo`/`Journal`/`Alarm`/`FreeBusy` usage, opt-in `enable_compat_mode()` | Deep binary `TZif` or parser internals, RFC design history, contributor/CI setup |
| **Deep Dives — Technical Articles** | `guides/recurrence.md`, `guides/timezone.md`, `guides/compatibility.md`, `guides/verification.md` (listed under **Technical Articles** in `guides/index.md`) | Calendar and software engineering community | In-depth essays explaining *why* RFC 5545, DST/TZif, real-world ICS quirks, and bounded model checking work the way they do. Link up to How-Tos for quick usage and down to `DESIGN.md` for pure module maps | Stale code claims, raw module inventories copied from `DESIGN.md`, AI writing tells, unverified snippets |
| **1,000 ft — API Reference** | `pdoc` output generated via `script/build_doc.py` from `ical/__init__.py` and module docstrings | Developer looking up exact contracts | Exact signatures, Pydantic fields, types, exceptions, and `ical.compat` behavior | Long narrative tutorials better suited to `guides/` |
| **Ground Level — Architecture & Contributor** | `DESIGN.md`, `CONTRIBUTING.md` (repo root for GitHub auto-detection), `ical/tzif/README.md`, `tests/spec/AGENTS.md` | Maintainers and contributors | Module maps, internal data structures (`_iter_*.py`, `_store_recur.py`, `parse_context.py`), dev/test/lint/doc/spec-verification commands | End-user marketing pitch or introductory quickstarts |

## 2. Core Principles

### Golden Altitude Rule
Keep each document at its assigned altitude. Link down for deeper mechanics and link up for orientation or quick recipes; never inline lower-altitude reference tables or duplicate a guide across two pages.

### Explicit Optionality & Honest Tradeoffs
Be direct about defaults, costs, and alternatives:
- **Strict by default, opt-in compatibility**: `ical` enforces strict RFC 5545 validation by default; messy third-party feeds require opting into `enable_compat_mode()`.
- **Core vs. optional dependencies**: Core runtime requires `pydantic`, `python-dateutil`, and `tzdata`; `aiohttp` is optional via `ical[async]`.
- **Direct `Calendar` mutation vs. stores**: Explain when editing `Calendar` objects directly is enough versus when `EventStore` or `TodoStore` is needed for safe recurring edits, splits, and overrides.
- **Honest library comparisons**: Compare `ical` fairly with `icalendar` and `ics.py` (strict typed Pydantic models and built-in recurrence/store support versus lighter raw parsing or different dependency footprints).

### One Topic Per Page & Single Source of Truth
Each guide owns one clear subject. Define each flag, command, or concept in one canonical place and link to it from everywhere else so docs do not drift out of sync.

### Grounded in Verified Code & Synced with `script/build_doc.py`
- Verify every module name, class, method signature, and `CompatOptions` flag against the current source before publishing.
- Author cross-guide links as relative `.md` paths (for example, `timelines.md` or `guides/timelines.md`) so they work both on GitHub and in `pdoc` HTML output. Never commit `file://` URIs.
- Run `python3 script/build_doc.py` to confirm the `pdoc` site builds cleanly, execute runnable code snippets against the working tree, and run `./script/lint` before pushing.

### Friendly, Human Voice
- Write in second person, present tense, and active voice ("Pass a start and end date..." rather than "A start and end date should be passed...").
- State exact behavior, defaults, and failure modes instead of hedging ("raises `CalendarParseError` when..." rather than "typically handles..." or "generally helps..."), and never invent unanchored numbers, percentages, or performance claims without backing code or benchmarks.
- Start directly with what the tool, module, or feature does and stop when the facts are done; cut throat-clearing intros ("In today's...", "At its core...", "Here is an overview of...") and formulaic wrap-ups ("Overall,", "In conclusion,", "Key takeaways:", "Looking ahead...").
- Avoid repetitive AI rhetorical templates: negative parallelisms ("not just X, but Y"), compulsive triplets ("fast, reliable, and scalable"), inflated significance ("pivotal", "testament", "game-changer"), and empty interpretive tack-ons ("...highlighting its commitment to...").
- Cut SaaS and AI excess vocabulary such as *"robust"*, *"seamlessly"*, *"effortlessly"*, *"delve"*, *"leverage"*, *"streamline"*, *"empower"*, *"elevate"*, *"cutting-edge"*, *"comprehensive"*, *"landscape"*, *"tapestry"*, *"just work"*, *"complete, modern solution"*, or *"Performance Heroics"*.
- Prefer clear prose and concrete examples over bold-prefix prose bullet lists (`- **Catchy Label**: ...`) or deeply nested bullet soup. Use numbered lists for sequential steps and tables for structured comparisons or inventories.
- Skip decorative emojis in headings or bullets (`🚀`, `✨`, `📦`), ASCII divider banners, unverified badges, and boilerplate sections (*Troubleshooting*, *Roadmap*, ASCII directory trees) that only hold generic filler or quickly go stale.
- Use em dashes sparingly and vary sentence length naturally; prefer commas, parentheses, or shorter sentences.
- Describe current behavior directly rather than narrating refactor or edit history ("We used to do X, now we do Y"). In docstrings and code comments, explain *why* (invariants, edge cases, RFC/provider constraints) rather than restating obvious syntax or duplicating type annotations on trivial helpers.

## 3. Five-Point Grading Rubric (0–10)

Score each documentation change or page across five dimensions (0–2 points each). **Ship bar: 9–10 total, with no `0` in any category.**

| Dimension | 0 (Needs Rework) | 1 (Acceptable, Gaps Remain) | 2 (Ship-Ready) |
| :--- | :--- | :--- | :--- |
| **1. Altitude Fit** | Mixes tiers freely (e.g., parser internals in `README.md` or marketing fluff in `DESIGN.md`) | Mostly on-tier with minor leaks or missing up/down links | Strictly matches its tier in the altitude table and links cleanly up/down |
| **2. Time-to-First-Answer** | Reader must hunt through narrative or multiple files for the primary task | Main answer is present but buried below long context or incomplete | Target reader gets a runnable or actionable answer within seconds |
| **3. Optionality & Honest Tradeoffs** | Hides strictness, optional extras, or tradeoffs; makes exaggerated claims | Mentions caveats but leaves defaults or alternatives vague | Clearly states defaults vs. opt-ins (`enable_compat_mode`, `ical[async]`, stores) and honest tradeoffs |
| **4. Single Source of Truth** | Duplicates whole guides, flag tables, or command lists across pages | Small overlaps exist between sibling docs | One topic per page; cross-references canonical docs instead of duplicating |
| **5. Code & Build Accuracy** | Broken imports, stale flags/APIs, `file://` links, or failing `build_doc.py` | Minor drift or unverified snippet, but structure and build work | Every symbol, flag, snippet, relative `.md` link, `script/build_doc.py`, and `./script/lint` verified |
