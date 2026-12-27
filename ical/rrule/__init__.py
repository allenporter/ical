"""Native RFC 5545 and RFC 7529 recurrence rule engine for ical.

This package implements recurrence rule expansion (including non-Gregorian
RSCALE calendar systems such as Gregorian, Hebrew, and Islamic) directly on
top of the Python standard library (datetime, calendar, zoneinfo) with no
Pydantic or third-party recurrence dependencies.

Although python-dateutil provides a widely used rrule implementation, this
package exists to address two limitations that matter for calendar applications:

1. Daylight-saving transitions and PEP 495 fold semantics (RFC 5545 §3.3.5):
   dateutil predates PEP 495 and drops fold across fall-back transitions,
   making repeated local hours and spring-forward gaps difficult to handle
   accurately without post-hoc fixups.
2. Fast seeking without global caching: dateutil expands lazily from DTSTART
   on every query, forcing callers to either scan years of history or cache
   materialized occurrences in memory (which grows unbounded for dense rules
   such as FREQ=MINUTELY). NativeRuleIterable computes the starting period in
   O(1) via iter_from() and iter_after().
"""

from .engine import NativeRuleIterable
from .ruleset import RulesetIterable
from .types import (
    Frequency,
    MonthValue,
    SeekableIterable,
    Skip,
    Weekday,
    WeekdayValue,
)

__all__ = [
    "Frequency",
    "MonthValue",
    "NativeRuleIterable",
    "RulesetIterable",
    "SeekableIterable",
    "Skip",
    "Weekday",
    "WeekdayValue",
]
