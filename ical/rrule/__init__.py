"""Native RFC 5545 recurrence rule engine for ``ical``.

This package implements recurrence rule expansion directly on top of the Python
standard library (:mod:`datetime`, :mod:`calendar`, :mod:`zoneinfo`) with no
Pydantic or third-party recurrence dependencies.

Why a native engine instead of ``python-dateutil``?
---------------------------------------------------
``dateutil.rrule`` is the standard Python recurrence library, and ``ical``
originally delegated to it, but two limitations forced heavy workarounds:

1. **PEP 495 ``fold`` and DST transitions (RFC 5545 §3.3.5):** ``dateutil``
   predates PEP 495 and drops ``fold`` across daylight-saving fall-back
   transitions, making repeated local hours and spring-forward gaps hard to
   handle accurately without post-hoc fixups.
2. **Fast seeking without global caching:** ``dateutil.rrule`` expands lazily
   from ``DTSTART`` on every query, which requires either scanning years of
   history or caching materialized occurrences in memory (unbounded for dense
   rules like ``FREQ=MINUTELY``). :class:`NativeRuleIterable` computes the
   starting period in O(1) via :meth:`~NativeRuleIterable.iter_from` and
   :meth:`~NativeRuleIterable.iter_after`.

Relationship to other modules
-----------------------------
``ical.rrule`` is a low-level engine package: it owns the core recurrence enums
and value types (:class:`Frequency`, :class:`Weekday`, :class:`WeekdayValue`,
:class:`MonthValue`, :class:`Skip`) and the expansion engine
(:class:`NativeRuleIterable`). Higher-level ICS parsing, validation, and
serialization live in :mod:`ical.types.recur`, which re-exports these types so
callers can import them from either place.
"""

from .engine import NativeRuleIterable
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
    "SeekableIterable",
    "Skip",
    "Weekday",
    "WeekdayValue",
]
