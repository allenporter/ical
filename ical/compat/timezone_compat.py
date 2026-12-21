"""Compatibility layer for allowing extended timezones in iCalendar files."""

from collections.abc import Generator
import contextlib
from dataclasses import replace

from ical.parse_context import get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_extended_timezones() -> Generator[None]:
    """Context manager to allow extended timezones in iCalendar files."""
    with with_compat_options(
        replace(get_parse_context().compat, extended_timezones=True)
    ):
        yield


def is_extended_timezones_enabled() -> bool:
    """Check if extended timezones are enabled."""
    return get_parse_context().compat.extended_timezones


@contextlib.contextmanager
def enable_allow_invalid_timezones() -> Generator[None]:
    """Context manager to allow invalid timezones in iCalendar files."""
    with with_compat_options(
        replace(get_parse_context().compat, allow_invalid_timezones=True)
    ):
        yield


def is_allow_invalid_timezones_enabled() -> bool:
    """Check if allowing invalid timezones is enabled."""
    return get_parse_context().compat.allow_invalid_timezones
