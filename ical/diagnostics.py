"""Library for diagnostics or debugging information about calendars."""

from __future__ import annotations

from collections.abc import Generator
import itertools


__all__ = [
    "redact_ics",
]


COMPONENT_ALLOWLIST = {
    "BEGIN",
    "END",
    "DTSTAMP",
    "CREATED",
    "LAST-MODIFIED",
    "DTSTART",
    "DTEND",
    "RRULE",
    "PRODID",
}
REDACT = "***"
MAX_CONTENTLINES = 5000


def component_sep(contentline: str) -> int:
    """Return the component prefix index in the string."""
    colon = contentline.find(":")
    semi = contentline.find(";")
    if colon > -1 and semi > -1:
        return min(colon, semi)
    if colon > -1:
        return colon
    return semi


def redact_contentline(contentline: str, component_allowlist: set[str]) -> str:
    """Return a redacted version of an ics content line.

    Entries in `component_allowlist` must be uppercase ASCII property names.
    """
    if contentline.startswith((" ", "\t")):
        return REDACT
    if (i := component_sep(contentline)) and i > -1:
        component = contentline[0:i]
        # Guard with isascii() so non-ASCII chars cannot upper-fold to ASCII names.
        if component.isascii() and component.upper() in component_allowlist:
            return contentline
        return f"{component}:{REDACT}"
    return REDACT


def redact_ics(
    ics: str,
    max_contentlines: int = MAX_CONTENTLINES,
    component_allowlist: set[str] | None = None,
) -> Generator[str, None, None]:
    """Generate redacted ics file contents one line at a time.

    Property-name matching against `component_allowlist` is case-insensitive for
    ASCII names.
    """
    if component_allowlist is None:
        component_allowlist = COMPONENT_ALLOWLIST
    else:
        component_allowlist = {
            name.upper() for name in component_allowlist if name.isascii()
        }
    contentlines = ics.replace("\r\n", "\n").split("\n")
    for contentline in itertools.islice(contentlines, max_contentlines):
        if contentline:
            yield redact_contentline(contentline, component_allowlist)
