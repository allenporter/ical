"""Compatibility layer for resolving conflicting DURATION and DTEND values.

RFC 5545 Section 3.6.1 states that a VEVENT may specify either DTEND or
DURATION to describe its end, but never both. Some real-world calendar
generators emit both properties on the same event regardless (often
redundantly, with DTEND equal to DTSTART + DURATION). Strict parsing
rejects this outright; this compatibility fixup instead prefers the
more explicit DTEND value and discards DURATION.
"""

from collections.abc import Generator
import contextlib
from dataclasses import replace

from ical.parse_context import get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_duration_dtend_compat() -> Generator[None]:
    """Context manager to enable DURATION/DTEND conflict compatibility mode."""
    with with_compat_options(replace(get_parse_context().compat, duration_dtend=True)):
        yield


def is_duration_dtend_compat_enabled() -> bool:
    """Check if DURATION/DTEND conflict compatibility mode is enabled."""
    return get_parse_context().compat.duration_dtend
