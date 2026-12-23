"""Compatibility layer for fixing invalid ical files.

This module provides a compatibility layer for handling invalid iCalendar files.
"""

from ical.parse_context import allow_partial_parse

from .make_compat import enable_compat_mode

__all__ = [
    "allow_partial_parse",
    "enable_compat_mode",
]
