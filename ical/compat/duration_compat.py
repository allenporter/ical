"""Compatibility layer for allowing non-conforming duration formats in iCalendar files."""

from collections.abc import Generator
import contextlib
from dataclasses import replace

from ical.parse_context import get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_duration_compat() -> Generator[None]:
    """Context manager to allow non-conforming duration formats in iCalendar files."""
    with with_compat_options(replace(get_parse_context().compat, duration=True)):
        yield


def is_duration_compat_enabled() -> bool:
    """Check if non-conforming duration compatibility is enabled."""
    return get_parse_context().compat.duration
