"""Compatibility layer for Office 365 and Exchange Server iCalendar files.

This module provides a context manager that can allow invalid calendar files
to be parsed.
"""

import contextlib
from collections.abc import Generator
import logging
import re

from ical.parse_context import CompatOptions, with_compat_options
from . import recurrence_id_compat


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
    prodid = _get_prodid(ics)
    is_exchange = bool(prodid and _EXCHANGE_PRODID in prodid)
    is_google = bool(prodid and not is_exchange and _GOOGLE_PRODID in prodid)
    if is_exchange:
        _LOGGER.debug("Enabling compatibility mode for Microsoft Exchange Server")
    elif is_google:
        _LOGGER.debug("Enabling compatibility mode for Google Calendar")

    # Always enable same-day DTEND, invalid dates, and duration compatibility
    # for all calendars, plus provider-specific flags for Exchange and Google.
    options = CompatOptions(
        same_day_dtend=True,
        allow_invalid_dates=True,
        duration=True,
        duration_dtend=True,
        dtstart_dtend=True,
        allow_invalid_timezones=is_exchange,
        extended_timezones=is_exchange,
        dtstart_until=is_google,
    )
    with with_compat_options(options):
        if is_exchange:
            with recurrence_id_compat.enable_recurrence_id_compat():
                yield ics
        else:
            yield ics
