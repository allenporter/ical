"""Scoped parse context for iCalendar parsing and compatibility options."""

from __future__ import annotations

from collections.abc import Generator
import contextlib
import contextvars
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class CompatOptions:
    """Compatibility flags for relaxing strict RFC 5545 parsing."""

    allow_invalid_dates: bool = False
    dtstart_dtend: bool = False
    dtstart_until: bool = False
    duration: bool = False
    duration_dtend: bool = False
    same_day_dtend: bool = False
    allow_invalid_timezones: bool = False
    extended_timezones: bool = False


@dataclass(frozen=True)
class ParseContext:
    """Ambient options active while parsing an iCalendar stream."""

    compat: CompatOptions = field(default_factory=CompatOptions)


_DEFAULT_CONTEXT = ParseContext()
_PARSE_CONTEXT: contextvars.ContextVar[ParseContext] = contextvars.ContextVar(
    "ical_parse_context", default=_DEFAULT_CONTEXT
)


def get_parse_context() -> ParseContext:
    """Return the active parse context."""
    return _PARSE_CONTEXT.get()


@contextlib.contextmanager
def with_compat_options(**overrides: bool) -> Generator[ParseContext]:
    """Enable or override compatibility flags within a scoped context."""
    current = _PARSE_CONTEXT.get()
    updated = replace(current, compat=replace(current.compat, **overrides))
    token = _PARSE_CONTEXT.set(updated)
    try:
        yield updated
    finally:
        _PARSE_CONTEXT.reset(token)
