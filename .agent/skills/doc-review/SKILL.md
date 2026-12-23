---
name: doc-review
description: Step-by-step workflow for grading, auditing, and reviewing documentation PRs against ical's altitude model, 5-point rubric, code parity checks, and 4-persona cold-read tests.
---

# Documentation Review Skill

Use this workflow to audit existing docs or review a documentation PR in `ical`. Always read `.agent/rules/documentation-style.md` first so you grade against the current altitude model and rubric.

## Step 1: Map Scope, Assign Altitude, and Flag Violations

1. List every documentation file in scope (e.g., `git diff --name-only origin/main...HEAD` or the requested doc set).
2. Assign each file its tier from `.agent/rules/documentation-style.md`:
   - **30,000 ft — Orientation**: `README.md` (~150–190 lines), `llms.txt`
   - **10,000 ft — Library How-To Guides**: `guides/timelines.md`, `guides/store.md` (under **Using `ical`** in `guides/index.md`)
   - **Deep Dives — Technical Articles**: `guides/recurrence.md`, `guides/timezone.md`, `guides/compatibility.md`, `guides/verification.md` (under **Technical Articles** in `guides/index.md`)
   - **1,000 ft — API Reference**: `pdoc` docstrings and `ical/__init__.py`
   - **Ground Level — Architecture & Contributor**: `DESIGN.md`, `CONTRIBUTING.md`, `ical/tzif/README.md`, `tests/spec/AGENTS.md`
3. Check for altitude violations:
   - Lower-altitude internals, raw benchmarks, or duplicated guides leaking upward (especially into `README.md` or How-To guides).
   - Missing up/down links (e.g., Technical Articles not linking up to How-Tos for quick usage or down to `DESIGN.md` for module maps).
   - Line-budget bloat in `README.md` (target ~150–190 lines).
4. Flag AI writing tells and style issues:
   - SaaS and AI excess vocabulary (*"robust"*, *"seamlessly"*, *"effortlessly"*, *"delve"*, *"leverage"*, *"streamline"*, *"empower"*, *"cutting-edge"*, *"landscape"*, *"tapestry"*, *"just work"*, *"complete, modern solution"*, *"Performance Heroics"*).
   - Formulaic AI structures: negative parallelisms (*"not just X, but Y"*), compulsive triplets, throat-clearing or slide-deck intros (*"Here is an overview of..."*), wrap-up filler (*"Overall,"*, *"In conclusion,"*, *"Key takeaways:"*), inflated significance, and empty interpretive tack-ons.
   - Formatting noise: bold-prefix prose bullet lists (`- **Catchy Label**: ...`) or deeply nested bullet soup where prose, numbered steps, or a table fits better; decorative emojis in headings/bullets; ASCII banners; unverified badges; or boilerplate sections/directory trees that add filler.
   - Heavy em-dash density, uniform robotic sentence cadence, or refactor-history narration ("previously...", "after the refactor...").
   - Passive voice, evasive hedging (*"typically"*, *"generally"*), unanchored metrics/percentages not backed by code or benchmarks, or vague caveats that hide exact behavior, strict defaults, or optional dependencies.
   - In docstrings and comments: restating obvious syntax (*what* instead of *why*) or boilerplate `Args:`/`Returns:` blocks on self-evident helpers.

## Step 2: Verify Code Parity & Build Health

Cross-check every technical claim against the live codebase instead of trusting prior docs:

1. **Public exports (`ical/__init__.py`)**: Verify `__all__` matches documented public modules (including `compat` when exposed) and that import paths in examples work.
2. **Compatibility flags (`ical/compat/make_compat.py`, `ical/parse_context.py`)**:
   - Check every field on `CompatOptions` in `ical/parse_context.py`.
   - Check which flags `enable_compat_mode()` enables unconditionally versus per-`PRODID` (Microsoft Exchange Server, Google Calendar) in `ical/compat/make_compat.py`.
   - Verify `guides/compatibility.md` and How-To guides do not list removed flags or omit active ones.
3. **Store, recurrence, and timezone mechanics**:
   - Spot-check documented behavior against `ical/store.py`, `ical/_store_recur.py`, `ical/_iter_*.py`, `ical/calendar.py`, and `ical/tzif/`.
   - Confirm dependency claims match `pyproject.toml` (`pydantic`, `python-dateutil`, `tzdata`, optional `ical[async]`).
4. **Links, snippets, and site build**:
   - Confirm cross-guide links use relative `.md` paths (valid on both GitHub and `pdoc`) and contain zero `file://` URIs.
   - Run `python3 script/build_doc.py` and verify it completes with no errors (and leaves no temporary `ical/guides/` files behind).
   - Run key Python code snippets from `README.md` and modified guides against the local package to confirm they execute without error.
   - Run `./script/lint` to verify formatting, spelling (`codespell`), and YAML/Python checks pass.

## Step 3: Run the 4-Persona Cold-Read Test

Invoke a fresh-context `research` subagent (so it has no prior bias from authoring the docs) and ask it to evaluate the docs in scope from four distinct reader perspectives:

1. **Quick-Start / Read-Only Consumer**: Wants to install `ical`, parse an `.ics` string/file, and query events in a date window with a viewer timezone in under 60 seconds.
2. **Calendar & Todo Author / Store User**: Wants to create, update, split, or delete recurring `Event` and `Todo` items using `EventStore` / `TodoStore` (or work with `Journal`, `Alarm`, `FreeBusy`) without corrupting recurrence rules.
3. **Real-World Messy ICS Integrator**: Has a broken third-party feed (Google Calendar, Microsoft Exchange, bad `DTEND`, invalid timezone) that fails strict validation and needs to know when and how to opt into `enable_compat_mode()`.
4. **Contributor / Spec Verifier**: Wants to set up a local dev environment, understand where recurrence/store/timezone logic lives, run `./script/test`, `./script/lint`, `script/build_doc.py`, and run the spec verification suite.

For each persona, record:
- First file they land on and how many hops it takes to reach an answer.
- Whether the code snippet or command is complete and unambiguous.
- Any missing link, dead end, or jargon wall.

## Step 4: Score Against the 5-Point Rubric & Produce Report

Score each dimension from 0 to 2 (10 points total). **Ship bar: 9–10 with no `0`s.**

Use this report template in your review summary:

```markdown
# Documentation Review Report

**Scope**: <files reviewed>
**Overall Score**: <X>/10 — <SHIP | REVISE>

## Rubric Breakdown

| Dimension | Score | Notes |
| :--- | :---: | :--- |
| 1. Altitude Fit | /2 | |
| 2. Time-to-First-Answer | /2 | |
| 3. Optionality & Honest Tradeoffs | /2 | |
| 4. Single Source of Truth | /2 | |
| 5. Code & Build Accuracy | /2 | |

## Code Parity & Build Checks
- `ical/__init__.py` exports: <PASS/FAIL + notes>
- `CompatOptions` / `enable_compat_mode` parity: <PASS/FAIL + notes>
- Store / recurrence / timezone accuracy: <PASS/FAIL + notes>
- Relative `.md` links & zero `file://` URIs: <PASS/FAIL + notes>
- `python3 script/build_doc.py`: <PASS/FAIL>
- Snippet execution: <PASS/FAIL>
- `./script/lint`: <PASS/FAIL>

## 4-Persona Cold-Read Summary
- **Quick-Start / Read-Only Consumer**: <hops, gaps>
- **Calendar & Todo Author / Store User**: <hops, gaps>
- **Real-World Messy ICS Integrator**: <hops, gaps>
- **Contributor / Spec Verifier**: <hops, gaps>

## Required Changes (Blockers)
1. ...

## Optional Suggestions
1. ...
```
