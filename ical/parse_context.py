"""Scoped parse context for iCalendar parsing and compatibility options.

Parsing an iCalendar stream spans multiple layers — component validators,
property decoders, and timezone resolution — without threading options through
every Pydantic validator signature. This module consolidates per-parse ambient
state into a single immutable dataclass stored in a `ContextVar`, so scoped
overrides compose cleanly across nested context managers and remain isolated
across concurrent threads and async tasks.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
import contextlib
import contextvars
from dataclasses import dataclass, field, fields, replace
import datetime
from types import MappingProxyType


@dataclass(frozen=True)
class CompatOptions:
    """Compatibility flags for relaxing strict RFC 5545 parsing.

    Each flag is tri-state: `None` (default) inherits from the enclosing parse
    context or falls back to the library default (`CompatOptions.defaults()`),
    `True` explicitly enables the option, and `False` explicitly disables it.
    """

    allow_invalid_dates: bool | None = None
    allow_missing_alarm_description: bool | None = None
    allow_nonstandard_attendees: bool | None = None
    allow_missing_uid: bool | None = None
    """Synthesize a random UUID when `UID` is omitted on `VEVENT`, `VTODO`, `VJOURNAL`, or `VFREEBUSY`.

    Defaults to `True`. Set to `False` to reject missing, `None`, or blank `UID` values.
    """
    allow_lenient_stream: bool | None = None
    """Allow empty streams, non-`VCALENDAR` roots, missing/non-`2.0` `VERSION`, and arbitrary unknown sub-components.

    Defaults to `True`. Set to `False` (or use `CompatOptions.strict()`) to enforce
    strict RFC 5545 stream and component structure.
    """
    allow_missing_vtimezone: bool | None = None
    """Allow missing, duplicate, or invalid `VTIMEZONE`/`TZID` definitions.

    Defaults to `True`. Set to `False` (or use `CompatOptions.strict()`) to enforce
    RFC 5545 §3.2.19 by requiring each `TZID` parameter to appear once with a
    single non-empty value backed by a unique non-empty `VTIMEZONE` component
    (checked before `X-WR-TIMEZONE` synthesis).
    """
    dtstart_dtend: bool | None = None
    dtstart_until: bool | None = None
    floating_dtstart_until: bool | None = None
    duration: bool | None = None
    duration_dtend: bool | None = None
    same_day_dtend: bool | None = None
    inverted_dtend: bool | None = None
    allow_invalid_timezones: bool | None = None
    extended_timezones: bool | None = None
    exchange_midnight_recurrence_id: bool | None = None
    allow_invalid_text_escapes: bool | None = None
    """Preserve unknown backslash escapes and trailing backslashes in `TEXT` values.

    Defaults to `True`. Set to `False` (or use `CompatOptions.strict()`)
    to enforce RFC 5545 §3.3.11.
    """

    @classmethod
    def defaults(cls) -> CompatOptions:
        """Return the resolved default compatibility options."""
        return _DEFAULT_COMPAT

    @classmethod
    def strict(cls) -> CompatOptions:
        """Return compatibility options with every relaxation disabled."""
        return _STRICT_COMPAT

    def merge(self, other: CompatOptions) -> CompatOptions:
        """Return a new CompatOptions applying non-`None` overrides from `other`."""
        return CompatOptions(
            **{
                f.name: (
                    other_val
                    if (other_val := getattr(other, f.name)) is not None
                    else getattr(self, f.name)
                )
                for f in fields(self)
            }
        )


_DEFAULT_COMPAT = CompatOptions(
    allow_invalid_dates=False,
    allow_missing_alarm_description=False,
    allow_nonstandard_attendees=False,
    allow_missing_uid=True,
    allow_lenient_stream=True,
    allow_missing_vtimezone=True,
    allow_invalid_text_escapes=True,
    dtstart_dtend=False,
    dtstart_until=False,
    floating_dtstart_until=False,
    duration=False,
    duration_dtend=False,
    same_day_dtend=False,
    inverted_dtend=False,
    allow_invalid_timezones=False,
    extended_timezones=False,
    exchange_midnight_recurrence_id=False,
)

_STRICT_COMPAT = CompatOptions(**{f.name: False for f in fields(CompatOptions)})

_EMPTY_TZINFOS: Mapping[str, datetime.tzinfo] = MappingProxyType({})


@dataclass(frozen=True)
class ParseContext:
    """Ambient options active while parsing an iCalendar stream."""

    compat: CompatOptions = field(default_factory=CompatOptions.defaults)
    tzinfos: Mapping[str, datetime.tzinfo] = field(
        default_factory=lambda: _EMPTY_TZINFOS
    )
    default_tzinfo: datetime.tzinfo | None = None
    skip_invalid_components: bool = False
    retain_raw_properties: bool = False


_DEFAULT_CONTEXT = ParseContext()
_PARSE_CONTEXT: contextvars.ContextVar[ParseContext] = contextvars.ContextVar(
    "ical_parse_context", default=_DEFAULT_CONTEXT
)


def get_parse_context() -> ParseContext:
    """Return the active parse context."""
    return _PARSE_CONTEXT.get()


@contextlib.contextmanager
def with_compat_options(options: CompatOptions) -> Generator[ParseContext]:
    """Apply the given compatibility options within a scoped parse context.

    Non-`None` flags in `options` override the currently active compatibility
    options while `None` fields inherit from the enclosing scope. The prior
    context is restored on exit.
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


@contextlib.contextmanager
def retain_raw_properties() -> Generator[ParseContext]:
    """Retain incoming RFC 5545 properties and parameters on parsed components.

    Disabled by default with no retention overhead. Within this context, each
    parsed `ComponentModel` exposes its incoming unexpanded properties via
    `raw_properties` (for example, to evaluate CalDAV property or parameter
    filters alongside typed calendar fields).
    """
    current = _PARSE_CONTEXT.get()
    updated = replace(current, retain_raw_properties=True)
    token = _PARSE_CONTEXT.set(updated)
    try:
        yield updated
    finally:
        _PARSE_CONTEXT.reset(token)
