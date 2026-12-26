"""Clean-room RFC 5545 Section 3.3.6 / 3.8.2.5 DURATION parser and canonicalizer.

Uses ONLY the Python standard library. Shared by the invariant layer and the
reference store oracle so duration syntax, positivity, and DATE unit rules are
enforced identically.
"""

from __future__ import annotations

import dataclasses
import datetime
import re
from typing import Any

from .policy import StoreError

_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:"
    r"(?P<weeks>\d+)W"
    r"|(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
    r")$"
)


@dataclasses.dataclass(frozen=True)
class ParsedDuration:
    """A parsed RFC 5545 DURATION value with unit-granularity metadata."""

    raw: str
    delta: datetime.timedelta
    has_time_part: bool
    nominal_days: int = 0
    elapsed_seconds: int = 0


def parse_rfc5545_duration(raw: Any, field_name: str = "duration") -> ParsedDuration:
    """Parse an RFC 5545 Section 3.3.6 DURATION string, rejecting negative values."""
    if not isinstance(raw, str) or not raw:
        raise StoreError(f"Invalid {field_name} value: {raw!r}")
    match = _DURATION_RE.match(raw)
    if (
        match is None
        or raw.endswith(("P", "T"))
        or (
            match.group("hours")
            and match.group("seconds")
            and not match.group("minutes")
        )
    ):
        raise StoreError(f"Malformed RFC 5545 DURATION for {field_name}: {raw!r}")
    if match.group("sign") == "-":
        raise StoreError(
            f"Negative DURATION is not permitted on components ({field_name}={raw!r})"
        )
    nominal_days = int(match.group("weeks") or 0) * 7 + int(match.group("days") or 0)
    elapsed_seconds = (
        int(match.group("hours") or 0) * 3600
        + int(match.group("minutes") or 0) * 60
        + int(match.group("seconds") or 0)
    )
    delta = datetime.timedelta(days=nominal_days, seconds=elapsed_seconds)
    return ParsedDuration(
        raw=raw,
        delta=delta,
        has_time_part="T" in raw,
        nominal_days=nominal_days,
        elapsed_seconds=elapsed_seconds,
    )


def try_parse_duration(raw: Any) -> ParsedDuration | None:
    """Parse an RFC 5545 DURATION string, returning None if absent or invalid."""
    if raw is None:
        return None
    try:
        return parse_rfc5545_duration(raw)
    except StoreError:
        return None


def canonical_duration_str(raw: Any, field_name: str = "duration") -> str | None:
    """Validate and return a strictly positive RFC 5545 DURATION string (or None)."""
    if raw is None:
        return None
    dur = parse_rfc5545_duration(raw, field_name)
    if dur.delta <= datetime.timedelta(0):
        raise StoreError(
            f"DURATION must be strictly positive for {field_name}: {raw!r}"
        )
    return dur.raw


def coerce_duration_for_date(raw_dur: str, is_date: bool) -> str:
    """Convert a sub-day/time DURATION to whole days (min P1D) when DTSTART becomes DATE."""
    dur = parse_rfc5545_duration(raw_dur)
    if is_date and dur.has_time_part:
        return f"P{max(1, dur.delta.days)}D"
    return dur.raw
