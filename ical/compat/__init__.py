"""Compatibility layer for fixing invalid ical files.

This module provides a compatibility layer for handling invalid iCalendar files.
"""

from ical.parse_context import CompatOptions, allow_partial_parse, with_compat_options

from .make_compat import enable_compat_mode

__all__ = [
    "CompatOptions",
    "allow_partial_parse",
    "enable_compat_mode",
    "with_compat_options",
]
