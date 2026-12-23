"""Scoped parse context for iCalendar parsing and compatibility options.

Parsing an iCalendar stream spans multiple layers — component validators,
property decoders, and timezone resolution — without threading options through
every Pydantic validator signature. This module consolidates per-parse ambient
state into a single immutable dataclass stored in a ``ContextVar``, so scoped
overrides compose cleanly across nested context managers and remain isolated
across concurrent threads and async tasks.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
import contextlib
import contextvars
from dataclasses import dataclass, field, replace
import datetime
from types import MappingProxyType


@dataclass(frozen=True)
class CompatOptions:
    """Compatibility flags for relaxing strict RFC 5545 parsing."""

    allow_invalid_dates: bool = False
    allow_missing_alarm_description: bool = False
    dtstart_dtend: bool = False
    dtstart_until: bool = False
    floating_dtstart_until: bool = False
    duration: bool = False
    duration_dtend: bool = False
    same_day_dtend: bool = False
    inverted_dtend: bool = False
    allow_invalid_timezones: bool = False
    extended_timezones: bool = False
    exchange_midnight_recurrence_id: bool = False

    def merge(self, other: CompatOptions) -> CompatOptions:
        """Return a new CompatOptions with flags enabled in either instance."""
        return CompatOptions(
            allow_invalid_dates=self.allow_invalid_dates or other.allow_invalid_dates,
            allow_missing_alarm_description=self.allow_missing_alarm_description
            or other.allow_missing_alarm_description,
            dtstart_dtend=self.dtstart_dtend or other.dtstart_dtend,
            dtstart_until=self.dtstart_until or other.dtstart_until,
            floating_dtstart_until=self.floating_dtstart_until
            or other.floating_dtstart_until,
            duration=self.duration or other.duration,
            duration_dtend=self.duration_dtend or other.duration_dtend,
            same_day_dtend=self.same_day_dtend or other.same_day_dtend,
            inverted_dtend=self.inverted_dtend or other.inverted_dtend,
            allow_invalid_timezones=self.allow_invalid_timezones
            or other.allow_invalid_timezones,
            extended_timezones=self.extended_timezones or other.extended_timezones,
            exchange_midnight_recurrence_id=self.exchange_midnight_recurrence_id
            or other.exchange_midnight_recurrence_id,
        )


_EMPTY_TZINFOS: Mapping[str, datetime.tzinfo] = MappingProxyType({})


@dataclass(frozen=True)
class ParseContext:
    """Ambient options active while parsing an iCalendar stream."""

    compat: CompatOptions = field(default_factory=CompatOptions)
    tzinfos: Mapping[str, datetime.tzinfo] = field(
        default_factory=lambda: _EMPTY_TZINFOS
    )
    default_tzinfo: datetime.tzinfo | None = None
    skip_invalid_components: bool = False


_DEFAULT_CONTEXT = ParseContext()
_PARSE_CONTEXT: contextvars.ContextVar[ParseContext] = contextvars.ContextVar(
    "ical_parse_context", default=_DEFAULT_CONTEXT
)


def get_parse_context() -> ParseContext:
    """Return the active parse context."""
    return _PARSE_CONTEXT.get()


@contextlib.contextmanager
def with_compat_options(options: CompatOptions) -> Generator[ParseContext]:
    """Enable the given compatibility options within a scoped parse context.

    Flags enabled in ``options`` are merged on top of the currently active
    compatibility options and restored when exiting the context.
    """
    current = _PARSE_CONTEXT.get()
    updated = replace(current, compat=current.compat.merge(options))
    token = _PARSE_CONTEXT.set(updated)
    try:
        yield updated
    finally:
        _PARSE_CONTEXT.reset(token)


@contextlib.contextmanager
def with_timezones(
    tzinfos: Mapping[str, datetime.tzinfo],
    default_tzinfo: datetime.tzinfo | None = None,
) -> Generator[ParseContext]:
    """Expose calendar VTIMEZONE and X-WR-TIMEZONE mappings within a parse scope."""
    current = _PARSE_CONTEXT.get()
    updated = replace(
        current,
        tzinfos=MappingProxyType(dict(tzinfos)),
        default_tzinfo=default_tzinfo,
    )
    token = _PARSE_CONTEXT.set(updated)
    try:
        yield updated
    finally:
        _PARSE_CONTEXT.reset(token)


@contextlib.contextmanager
def allow_partial_parse() -> Generator[ParseContext]:
    """Skip invalid calendar components (such as `VEVENT`, `VTODO`, or `VTIMEZONE`) and log warnings.

    Strict all-or-nothing parsing remains the default outside this context.
    Use this for read-only subscribed or remote feeds where losing one broken
    component is preferable to failing the entire calendar. Do not use with
    `EventStore` or `TodoStore` write-back flows, where saving a partial
    calendar would drop the skipped components.
    """
    current = _PARSE_CONTEXT.get()
    updated = replace(current, skip_invalid_components=True)
    token = _PARSE_CONTEXT.set(updated)
    try:
        yield updated
    finally:
        _PARSE_CONTEXT.reset(token)
