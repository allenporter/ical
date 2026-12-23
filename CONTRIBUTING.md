# Contributing

Thank you for contributing to `ical`. This guide covers setting up a local development environment, running tests and linters, building documentation, and working on common areas of the codebase.

All contributors are expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Prerequisites and Setup

`ical` requires Python 3.11 or newer.

Run the setup script to install runtime and development dependencies and configure pre-commit hooks:

```bash
./script/setup
```

`script/setup` calls `./script/bootstrap` (using `uv` if installed, or `python3 -m pip` otherwise) and installs the git pre-commit hooks.

If `uv` is installed, `./script/test` and `./script/lint` run inside the managed environment via `uv run` automatically. If you are not using `uv`, activate your virtual environment (for example, `source .venv/bin/activate`) before running those scripts.

## Running Tests and Linters

Run the test suite:

```bash
./script/test
```

Any arguments are forwarded to `pytest`, so you can target individual files or tests (for example, `./script/test tests/test_event.py`).

Run all formatting, linting, and type checks before opening a pull request:

```bash
./script/lint
```

## Running Benchmarks and Spec Verification

Benchmark tests are skipped by default via `pytest.ini` (`--benchmark-skip`). Run them explicitly with:

```bash
./script/test --benchmark-only
```

The RFC 5545 clean-room specification, invariant, and bounded model checking suite lives under `tests/spec/`:

```bash
./script/test tests/spec/
```

To run the exhaustive multi-policy sweep (matching the weekly CI job in `.github/workflows/spec-exhaustive.yaml`), set `ICAL_EXHAUSTIVE_SPEC=1`:

```bash
ICAL_EXHAUSTIVE_SPEC=1 ./script/test tests/spec/
```

## Building Documentation

API documentation, library guides, and technical articles are generated with `pdoc` via `script/build_doc.py`:

```bash
uv run python script/build_doc.py
```

Without `uv`, run `python script/build_doc.py` from your activated virtual environment. The script temporarily wraps every markdown file in `guides/*.md` under `ical/guides` so `pdoc` renders them alongside the API reference into `docs/`, then removes the temporary wrappers.

## Architecture and Codebase Map

- [ARCHITECTURE.md](ARCHITECTURE.md) covers the current package layout, data model, parsing pipeline, and recurrence architecture (see [DESIGN.md](DESIGN.md) for the original historical design article).
- [ical/tzif/README.md](ical/tzif/README.md) documents the TZif binary parser used to generate `VTIMEZONE` definitions from system timezone data.
- [guides/verification.md](guides/verification.md) is a technical article explaining the RFC-grounded specification suite, invariants, and bounded model checking workflow in `tests/spec/`.

## Adding Compatibility Fixups

`ical` parses strictly according to RFC 5545 by default and isolates real-world provider workarounds behind `CompatOptions`. When adding a new compatibility fixup:

1. Add a boolean flag (defaulting to `False`) to `CompatOptions` and update `CompatOptions.merge()` in `ical/parse_context.py`.
2. Add a small helper module in `ical/compat/` (or extend an existing one) that wraps `with_compat_options(...)` and checks `get_parse_context().compat.<flag>`.
3. Enable the flag in `enable_compat_mode()` in `ical/compat/make_compat.py` (either unconditionally for broadly safe fixups or scoped to a specific `PRODID` when the workaround is provider-specific).
4. Check `get_parse_context().compat.<flag>` at the relevant parsing or validation boundary so strict parsing remains unchanged when the flag is off.
5. Add unit and `.ics` regression tests in `tests/compat/` verifying both that strict mode rejects the malformed input and that compat mode parses and re-serializes it cleanly.

## Pull Requests

Pre-commit hooks run formatting, linting, and type checking on commit. Prefer small, focused pull requests that address a single logical change so reviews stay straightforward.
