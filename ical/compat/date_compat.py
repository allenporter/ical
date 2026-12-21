"""Compatibility layer for allowing invalid date formats in iCalendar files."""

from collections.abc import Generator
import contextlib
from dataclasses import replace

from ical.parse_context import get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_allow_invalid_dates() -> Generator[None]:
    """Context manager to allow invalid dates in iCalendar files."""
    with with_compat_options(
        replace(get_parse_context().compat, allow_invalid_dates=True)
    ):
        yield


def is_allow_invalid_dates_enabled() -> bool:
    """Check if allowing invalid dates is enabled."""
    return get_parse_context().compat.allow_invalid_dates
