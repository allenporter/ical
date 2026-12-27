"""Shared pytest fixtures for live RFC compliance tests in `tests/spec/compliance/`."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import datetime
import pathlib
from typing import Protocol

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.compat import CompatOptions, enable_compat_mode, with_compat_options
from ical.store import EventStore, JournalStore, TodoStore

from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

CRLF_OPTIONS = EncodeOptions(crlf=True)
FIXED_NOW = datetime.datetime(2026, 6, 1, 12, 0, tzinfo=datetime.UTC)


class IcsRoundtripFn(Protocol):
    """Callable protocol for the `ics_roundtrip` fixture."""

    def __call__(self, ics: str, *, crlf: bool = True) -> tuple[Calendar, str]: ...


class WireCheckFn(Protocol):
    """Callable protocol for the `wire_check` fixture."""

    def __call__(
        self,
        inv_ids: str | Iterable[str],
        *,
        ics_after: str,
        ics_before: str | None = None,
    ) -> list[str]: ...


@pytest.fixture
def ics_roundtrip() -> IcsRoundtripFn:
    """Parse an ICS string and re-serialize it (with CRLF by default)."""

    def _roundtrip(ics: str, *, crlf: bool = True) -> tuple[Calendar, str]:
        cal = IcsCalendarStream.calendar_from_ics(ics)
        if crlf:
            return cal, IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
        return cal, IcsCalendarStream.calendar_to_ics(cal)

    return _roundtrip


@pytest.fixture
def wire_check() -> WireCheckFn:
    """Run one or more wire invariant IDs against a WirePair and return violations."""

    def _check(
        inv_ids: str | Iterable[str],
        *,
        ics_after: str,
        ics_before: str | None = None,
    ) -> list[str]:
        pair = WirePair(ics_before=ics_before, ics_after=ics_after)
        if isinstance(inv_ids, str):
            return run_wire_check(get_invariant(inv_ids), pair)
        return [
            f"{inv_id}: {err}"
            for inv_id in inv_ids
            for err in run_wire_check(get_invariant(inv_id), pair)
        ]

    return _check


@pytest.fixture
def strict_parse() -> Callable[[str], Calendar]:
    """Parse an ICS string under `CompatOptions.strict()`."""

    def _parse(ics: str) -> Calendar:
        with with_compat_options(CompatOptions.strict()):
            return IcsCalendarStream.calendar_from_ics(ics)

    return _parse


@pytest.fixture
def compat_parse() -> Callable[[str], Calendar]:
    """Parse an ICS string under `enable_compat_mode()`."""

    def _parse(ics: str) -> Calendar:
        with enable_compat_mode(ics) as compat_ics:
            return IcsCalendarStream.calendar_from_ics(compat_ics)

    return _parse


@pytest.fixture
def fixed_now() -> datetime.datetime:
    """Return a deterministic UTC timestamp for store compliance tests."""
    return FIXED_NOW


@pytest.fixture
def calendar() -> Calendar:
    """Return a fresh empty Calendar."""
    return Calendar()


@pytest.fixture
def event_store(calendar: Calendar, fixed_now: datetime.datetime) -> EventStore:
    """Return an EventStore bound to `calendar` with deterministic `dtstamp_fn`."""
    return EventStore(calendar, dtstamp_fn=lambda: fixed_now)


@pytest.fixture
def todo_store(calendar: Calendar, fixed_now: datetime.datetime) -> TodoStore:
    """Return a TodoStore bound to `calendar` with UTC tzinfo and deterministic `dtstamp_fn`."""
    return TodoStore(calendar, tzinfo=datetime.UTC, dtstamp_fn=lambda: fixed_now)


@pytest.fixture
def journal_store(calendar: Calendar, fixed_now: datetime.datetime) -> JournalStore:
    """Return a JournalStore bound to `calendar` with deterministic `dtstamp_fn`."""
    return JournalStore(calendar, dtstamp_fn=lambda: fixed_now)


@pytest.fixture(scope="session")
def golden_ics_cache() -> Callable[[pathlib.Path], tuple[str, Calendar, str]]:
    """Session-scoped cache of `(ics_in, calendar, ics_out)` for golden ICS files."""
    cache: dict[pathlib.Path, tuple[str, Calendar, str]] = {}

    def _load(fixture_path: pathlib.Path) -> tuple[str, Calendar, str]:
        if fixture_path not in cache:
            ics_in = fixture_path.read_text("utf-8")
            cal = IcsCalendarStream.calendar_from_ics(ics_in)
            ics_out = IcsCalendarStream.calendar_to_ics(cal)
            cache[fixture_path] = (ics_in, cal, ics_out)
        return cache[fixture_path]

    return _load
