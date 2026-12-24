"""Compatibility for Exchange exceptions identifying timed occurrences at midnight."""

from __future__ import annotations

from collections.abc import Generator
import contextlib

from ical.parse_context import CompatOptions, get_parse_context, with_compat_options


@contextlib.contextmanager
def enable_recurrence_id_compat() -> Generator[None]:
    """Enable the Exchange recurrence identifier fix during parsing."""
    with with_compat_options(CompatOptions(exchange_midnight_recurrence_id=True)):
        yield


def is_recurrence_id_compat_enabled() -> bool:
    """Check if the Exchange recurrence identifier fix is enabled."""
    return bool(get_parse_context().compat.exchange_midnight_recurrence_id)
