"""Compatibility layer for DTSTART/UNTIL type mismatch in recurrence rules.

Some calendar providers (notably Google Calendar) generate iCalendar files
where DTSTART is a DATE-TIME but UNTIL in the RRULE is a DATE, which violates
RFC 5545 section 3.3.10. That mismatch is now coerced unconditionally when
the recurrence rule is parsed, so this compat mode no longer changes behavior.
It is kept as a no-op for backwards compatibility with existing callers.
"""

from collections.abc import Generator
import contextlib
from dataclasses import replace

from ical.parse_context import get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_dtstart_until_compat() -> Generator[None]:
    """Context manager to enable DTSTART/UNTIL type mismatch compatibility mode."""
    with with_compat_options(replace(get_parse_context().compat, dtstart_until=True)):
        yield


def is_dtstart_until_compat_enabled() -> bool:
    """Check if DTSTART/UNTIL compatibility mode is enabled."""
    return get_parse_context().compat.dtstart_until
