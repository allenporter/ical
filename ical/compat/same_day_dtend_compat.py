"""Compatibility layer for same-day DTEND all-day events.

Some calendar providers use DTSTART and DTEND with the same date for all-day events.
RFC 5545 specifies DTEND should be the next day (non-inclusive).
"""

from collections.abc import Generator
import contextlib
from dataclasses import replace

from ical.parse_context import get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_same_day_dtend_compat() -> Generator[None]:
    """Context manager to enable same-day DTEND compatibility mode."""
    with with_compat_options(replace(get_parse_context().compat, same_day_dtend=True)):
        yield


def is_same_day_dtend_compat_enabled() -> bool:
    """Check if same-day DTEND compatibility mode is enabled."""
    return get_parse_context().compat.same_day_dtend
