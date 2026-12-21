"""Compatibility layer for Office 365 and Exchange Server iCalendar files.

This module provides a context manager that can allow invalid calendar files
to be parsed.
"""

import contextlib
from collections.abc import Generator
from dataclasses import replace
import logging
import re

from ical.parse_context import get_parse_context, with_compat_options


_LOGGER = logging.getLogger(__name__)

# Capture group that extracts the PRODID from the ics content.
_PRODID_RE = r"PRODID:(?P<prodid>[^\r\n]+)"

_EXCHANGE_PRODID = "Microsoft Exchange Server"
_GOOGLE_PRODID = "Google Inc//Google Calendar"


def _get_prodid(ics: str) -> str | None:
    """Extract the PRODID from the iCalendar content."""
    match = re.search(_PRODID_RE, ics)
    if match:
        _LOGGER.debug("Extracted PRODID: %s", match)
        return match.group("prodid")
    return None


@contextlib.contextmanager
def enable_compat_mode(ics: str) -> Generator[str]:
    """Enable compatibility mode to fix known broken calendar content."""
    # Always enable same-day DTEND, invalid dates, and duration compatibility for all calendars
    # This is a common issue across many calendar providers
    options = replace(
        get_parse_context().compat,
        same_day_dtend=True,
        allow_invalid_dates=True,
        duration=True,
        duration_dtend=True,
        dtstart_dtend=True,
    )

    prodid = _get_prodid(ics)
    if prodid and _EXCHANGE_PRODID in prodid:
        _LOGGER.debug("Enabling compatibility mode for Microsoft Exchange Server")
        options = replace(
            options,
            allow_invalid_timezones=True,
            extended_timezones=True,
        )
    elif prodid and _GOOGLE_PRODID in prodid:
        _LOGGER.debug("Enabling compatibility mode for Google Calendar")
        # Google Calendar historically generates RRULE UNTIL as DATE when
        # DTSTART is DATE-TIME, violating RFC 5545 section 3.3.10.
        options = replace(options, dtstart_until=True)

    with with_compat_options(options):
        yield ics
