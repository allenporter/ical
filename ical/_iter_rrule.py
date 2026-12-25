"""Recurrence rule expansion, DST handling, and process-wide recurrence caching."""

from __future__ import annotations

from collections import OrderedDict
import datetime
import heapq
import itertools
import operator
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, TypeGuard

from dateutil import rrule

from ._iter_cache import LazyCachedIterable, _CacheLimitExceeded
from ._iter_combinators import SeekableIterable
from .exceptions import CalendarParseError, RecurrenceError
from .rscale import engine
from .rscale.calendars import CalendarRangeError, CalendarSystem, get_calendar_system
from .types.duration import Duration
from .types.period import Period
from .types.recur import Frequency, Recur, is_dateutil_expandable
from .util import comparable_in_series, is_aware, resolve_dst_gap, to_utc


class AllDayConverter(Iterable[datetime.date | datetime.datetime]):
    """An iterable that converts datetimes to all days events."""

    def __init__(self, dt_iter: Iterable[datetime.date | datetime.datetime]):
        """Initialize AllDayConverter."""
        self._dt_iter = dt_iter

    def __iter__(self) -> Iterator[datetime.date | datetime.datetime]:
        """Return an iterator with all day events converted."""
        for value in self._dt_iter:
            # Convert back to datetime.date if needed for the original event
            yield datetime.date.fromordinal(value.toordinal())


class _DstGapConverter(Iterable[datetime.date | datetime.datetime]):
    """Resolve spring-forward DST gaps and preserve an explicit dtstart fold=1.

    `dateutil.rrule` drops `dtstart.fold=1` when `dtstart` falls in an
    ambiguous DST fall-back hour, emitting the first occurrence an hour early
    with `fold=0`. Restoring `dtstart_fold1` on that wall-clock match
    preserves `dtstart`'s exact instant while leaving future ambiguous
    fall-back occurrences at `fold=0` per RFC 5545 §3.3.5.
    """

    def __init__(
        self,
        dt_iter: Iterable[datetime.date | datetime.datetime],
        dtstart_fold1: datetime.datetime | None,
    ):
        """Initialize _DstGapConverter."""
        self._dt_iter = dt_iter
        self._dtstart_fold1 = dtstart_fold1

    def __iter__(self) -> Iterator[datetime.date | datetime.datetime]:
        """Yield occurrences with DST gaps shifted forward and dtstart fold=1 preserved."""
        for value in self._dt_iter:
            resolved = resolve_dst_gap(value)
            # PEP 495: same-zone `==` compares wall clock and ignores `fold`, so
            # this matches `dateutil.rrule`'s fold=0 output for `dtstart` and
            # swaps back the explicit fold=1 instant without affecting future
            # ambiguous fall-back days (which stay fold=0 per RFC 5545 §3.3.5).
            if (
                self._dtstart_fold1 is not None
                and isinstance(resolved, datetime.datetime)
                and resolved.fold == 0
                and resolved == self._dtstart_fold1
            ):
                resolved = self._dtstart_fold1
            yield resolved


_SUBDAILY_FREQS = frozenset({Frequency.HOURLY, Frequency.MINUTELY, Frequency.SECONDLY})


def _is_utc_steppable_subdaily(rule: Recur, dtstart: datetime.datetime) -> bool:
    """Return True if a sub-daily rule can step in UTC without shifting BY* parts.

    Excludes `BYHOUR` and date-part filters (pinned to local calendar/clock
    values) and checks seasonal offsets so `BYMINUTE`/`BYSECOND` stay local in
    fractional-offset or 30-minute-DST zones like `Australia/Lord_Howe`.
    """
    if rule.freq not in _SUBDAILY_FREQS or (
        rule.by_hour
        or rule.by_weekday
        or rule.by_month_day
        or rule.by_year_day
        or rule.by_week_no
        or rule.by_month
    ):
        return False
    granularity = 3600 if rule.by_minute else (60 if rule.by_second else 0)
    if not granularity:
        return True
    return all(
        (off := probe.utcoffset()) is not None
        and int(off.total_seconds()) % granularity == 0
        for probe in (
            dtstart,
            dtstart.replace(month=1, day=1),
            dtstart.replace(month=7, day=1),
        )
    )


class _UtcToZoneIterable(Iterable[datetime.datetime]):
    """Expand a UTC-seeded rrule and convert each instant into a target timezone."""

    def __init__(self, rule: rrule.rrule, tzinfo: datetime.tzinfo) -> None:
        """Initialize _UtcToZoneIterable."""
        self._rule = rule
        self._tzinfo = tzinfo

    def __iter__(self) -> Iterator[datetime.datetime]:
        """Yield occurrences converted from UTC into the target timezone."""
        for dt in self._rule:
            yield dt.astimezone(self._tzinfo)

    def __str__(self) -> str:
        """Return the underlying rrule string for recurrence cache keys."""
        return str(self._rule)


def _calendar_system(rule: Recur, rscale: str) -> CalendarSystem | None:
    """Return the built-in calendar system that expands an RSCALE rule, if any."""
    if engine.supports(rule):
        return get_calendar_system(rscale)
    return None


def rule_is_expandable(rule: Recur) -> bool:
    """Return True if the rule produces more than its first occurrence."""
    rscale = rule.rscale
    if rscale is None or is_dateutil_expandable(rscale, rule.skip, rule.by_month):
        return True
    return _calendar_system(rule, rscale) is not None


class FirstOccurrenceIterable(Iterable[datetime.datetime]):
    """Occurrences of a rule that cannot be expanded.

    Only the first occurrence (DTSTART) is produced, in the form
    `dateutil.rrule` would use, so the rest of the pipeline is unchanged.
    """

    def __init__(self, rule: Recur, dtstart: datetime.datetime | datetime.date):
        """Initialize FirstOccurrenceIterable."""
        self._rule = rule
        self._dtstart = dtstart

    def __iter__(self) -> Iterator[datetime.datetime]:
        """Yield the first occurrence."""
        if isinstance(self._dtstart, datetime.datetime):
            yield self._dtstart
        else:
            yield datetime.datetime.combine(self._dtstart, datetime.time())

    def __str__(self) -> str:
        """Return the rule string for recurrence cache keys."""
        return self._rule.as_rrule_str()


class RscaleRuleIterable(Iterable[datetime.datetime]):
    """Occurrences of a rule expanded in a non-Gregorian calendar system."""

    def __init__(
        self,
        rule: Recur,
        dtstart: datetime.datetime | datetime.date,
        system: CalendarSystem,
    ):
        """Initialize RscaleRuleIterable."""
        self._rule = rule
        self._dtstart = dtstart
        self._system = system

    def __iter__(self) -> Iterator[datetime.datetime]:
        """Yield the occurrences in ascending order."""
        try:
            yield from engine.iter_occurrences(self._rule, self._dtstart, self._system)
        except CalendarRangeError:
            # DTSTART is always the first instance, so a series whose first
            # instance lies outside the system's range still shows it rather
            # than vanishing from the timeline.
            yield from FirstOccurrenceIterable(self._rule, self._dtstart)

    def __str__(self) -> str:
        """Return the rule string for recurrence cache keys."""
        return self._rule.as_rrule_str()


def build_rrule(
    rule: Recur, dtstart: datetime.datetime | datetime.date
) -> Iterable[datetime.datetime | datetime.date]:
    """Build a recurrence iterable handling RSCALE and sub-daily DST stepping.

    `Recur.as_rrule` is a public method that must keep returning a
    `dateutil.rrule.rrule` object, which cannot step in UTC and convert back
    to a local timezone on its own. Internal callers that feed
    `RulesetIterable` use this helper instead so sub-daily DST rules
    (including `BYMINUTE`/`BYSECOND` in aligned zones) step in elapsed UTC
    intervals and convert each occurrence back to `dtstart`'s timezone.
    """
    rscale = rule.rscale
    if rscale is not None and not is_dateutil_expandable(
        rscale, rule.skip, rule.by_month
    ):
        if (system := _calendar_system(rule, rscale)) is None:
            return FirstOccurrenceIterable(rule, dtstart)
        return RscaleRuleIterable(rule, dtstart, system)
    try:
        if (
            is_aware(dtstart)
            and dtstart.tzinfo is not None
            and not isinstance(dtstart.tzinfo, datetime.timezone)
        ):
            if (
                isinstance(rule.until, datetime.datetime)
                and rule.until.tzinfo is not None
                and to_utc(rule.until) < to_utc(dtstart)
            ):
                return ()
            if _is_utc_steppable_subdaily(rule, dtstart):
                return _UtcToZoneIterable(
                    rule.as_rrule(dtstart.astimezone(datetime.UTC)), dtstart.tzinfo
                )
        return rule.as_rrule(dtstart)
    except (ValueError, OverflowError) as err:
        raise RecurrenceError(
            f"Error constructing recurrence rule ({rule.as_rrule_str()}): {err!s}"
        ) from err


def _defloat(
    dt: datetime.datetime | datetime.date,
) -> datetime.datetime | datetime.date:
    """Convert a datetime to a floating time."""
    if isinstance(dt, datetime.datetime) and dt.tzinfo is not None:
        return dt.replace(tzinfo=None)
    return dt


# Recurrence cache sizing constants (measured via tracemalloc):
# Each cached rule holds ~11-13 KB of suspended dateutil.rrule generator state
# (year/weekday masks and local daysets), plus ~56-64 bytes per materialized
# date/datetime (including object + list pointer).
#
# Full-capacity (1,024 distinct rules) memory usage by workload:
# - Yearly events (100 years, ~100 instances/rule): ~20.5 MB
# - Monthly events (10 years, ~120 instances/rule): ~18.7 MB
# - Daily events (1 year, ~365 instances/rule): ~33.7 MB
_MAX_RECURRENCE_CACHE_RULES = 1024
# Pathological sub-daily rules (e.g. FREQ=MINUTELY queried far ahead) can
# materialize hundreds of thousands of datetimes. Once a rule reaches this
# item cap its cached list is dropped and later queries stream from a fresh
# ruleset without caching, so memory stays bounded.
_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE = 10_000


class _OversizedRule:
    """Sentinel left in `_RECURRENCE_CACHE` for a rule over the item cap.

    Keeping the LRU slot means later queries for the rule stream from a fresh
    ruleset instead of rebuilding and evicting cached items again.
    """


_OVERSIZED_RULE = _OversizedRule()

_RECURRENCE_CACHE: OrderedDict[
    tuple[Any, ...],
    LazyCachedIterable[datetime.datetime | datetime.date] | _OversizedRule,
] = OrderedDict()
# Protects _RECURRENCE_CACHE lookups, LRU reordering, and eviction across threads.
# Lock ordering: _RECURRENCE_CACHE_LOCK is a leaf lock (never held while advancing
# iterators or acquiring LazyCachedIterable._lock). LazyCachedIterable._lock for
# higher-level streams (e.g. CachedTransitionTimeline) may acquire _RECURRENCE_CACHE_LOCK
# or a child LazyCachedIterable._lock in a strict DAG.
_RECURRENCE_CACHE_LOCK = threading.Lock()


def _dt_cache_key(
    d: datetime.datetime | datetime.date | Period | Any,
) -> tuple[Any, ...]:
    if isinstance(d, Period):
        dur_key: Any = (
            (Duration, d.duration.nominal_days, d.duration.elapsed_seconds)
            if isinstance(d.duration, Duration)
            else d.duration
        )
        return (Period, _dt_cache_key(d.start), _dt_cache_key(d.end), dur_key)
    if isinstance(d, datetime.datetime):
        return (
            datetime.datetime,
            d.replace(tzinfo=None),
            d.tzinfo,
            str(d.tzinfo),
            d.fold,
        )
    return (type(d), d)


def _rule_cache_key(
    dtstart: datetime.datetime | datetime.date,
    rrule: Sequence[Any],
    rdate: Sequence[Any],
    exdate: Sequence[Any],
) -> tuple[Any, ...]:
    return (
        _dt_cache_key(dtstart),
        tuple(str(r) for r in rrule),
        tuple(_dt_cache_key(d) for d in rdate),
        tuple(_dt_cache_key(d) for d in exdate),
    )


def _get_cached_ruleset(
    key: tuple[Any, ...],
    ruleset_factory: Callable[[], Iterable[datetime.datetime | datetime.date]],
) -> LazyCachedIterable[datetime.datetime | datetime.date] | None:
    with _RECURRENCE_CACHE_LOCK:
        entry = _RECURRENCE_CACHE.get(key)
        if isinstance(entry, _OversizedRule):
            _RECURRENCE_CACHE.move_to_end(key)
            return None
        if entry is not None:
            _RECURRENCE_CACHE.move_to_end(key)
            return entry

        cached = LazyCachedIterable(
            ruleset_factory(), max_items=_MAX_RECURRENCE_CACHE_ITEMS_PER_RULE
        )
        _RECURRENCE_CACHE[key] = cached
        if len(_RECURRENCE_CACHE) > _MAX_RECURRENCE_CACHE_RULES:
            _RECURRENCE_CACHE.popitem(last=False)
        return cached


def _anchor_floating(
    dt: datetime.datetime | datetime.date,
    tzinfo: datetime.tzinfo,
) -> datetime.datetime | datetime.date:
    """Anchor a floating datetime to `tzinfo` with fold=0 per RFC 5545 §3.3.5."""
    if isinstance(dt, datetime.datetime) and dt.tzinfo is None:
        return dt.replace(tzinfo=tzinfo, fold=0)
    return dt


def _evict_oversized_ruleset(key: tuple[Any, ...]) -> None:
    """Drop a cached rule that hit the item cap, keeping an LRU sentinel."""
    with _RECURRENCE_CACHE_LOCK:
        if key in _RECURRENCE_CACHE:
            _RECURRENCE_CACHE[key] = _OVERSIZED_RULE
            _RECURRENCE_CACHE.move_to_end(key)


def _all_aware(
    dates: Sequence[datetime.datetime | datetime.date],
) -> TypeGuard[Sequence[datetime.datetime]]:
    """Check for aware datetimes, leaving mixed date types to dateutil."""
    return all(is_aware(dt) for dt in dates)


def _to_utc_pair(
    dt: datetime.datetime | datetime.date,
) -> tuple[datetime.datetime, datetime.datetime]:
    """Return `(utc_instant, dt)` for an aware datetime, raising TypeError otherwise."""
    if not isinstance(dt, datetime.datetime) or dt.tzinfo is None:
        raise TypeError(
            f"can't compare {type(dt).__name__} ({dt!r}) with timezone-aware datetime"
        )
    try:
        return (to_utc(dt), dt)
    except ValueError as err:
        raise TypeError(str(err)) from err


_INSTANT_KEY = operator.itemgetter(0)


class _InstantMergedRuleset(Iterable[datetime.datetime]):
    """Re-iterable merge of rule occurrences, explicit dates, and exclusions by instant."""

    def __init__(
        self,
        rules: Sequence[Iterable[datetime.datetime | datetime.date]],
        dates: Sequence[datetime.datetime],
        exdates: Sequence[datetime.datetime],
    ) -> None:
        self._rules = rules
        self._dates = dates
        self._exdates = exdates

    def __iter__(self) -> Iterator[datetime.datetime]:
        """Merge rule streams and explicit dates by UTC instant."""
        # dateutil.rruleset compares same-zone datetimes by wall time, ignoring
        # fold. Compare in UTC but yield the original values to preserve their zones.
        excluded = {to_utc(dt) for dt in self._exdates}
        streams: list[Iterable[tuple[datetime.datetime, datetime.datetime]]] = [
            (_to_utc_pair(dt) for dt in rule) for rule in self._rules
        ]
        if self._dates:
            streams.append(
                sorted(((to_utc(dt), dt) for dt in self._dates), key=_INSTANT_KEY)
            )
        previous: datetime.datetime | None = None
        for instant, dt in heapq.merge(*streams, key=_INSTANT_KEY):
            if instant != previous and instant not in excluded:
                yield dt
            previous = instant


class RulesetIterable(SeekableIterable[datetime.datetime | datetime.date]):
    """A wrapper around the dateutil ruleset library to workaround limitations.

    The `dateutil.rrule` library does not allow iteration in terms of dates and requires
    additional workarounds to support them properly: namely converting back and forth
    between a datetime and a date. It is also very common to have the library throw
    errors that it can't compare properly between dates and times, which are difficult to
    debug. This wrapper is meant to assist with that.
    """

    _converter: Callable[
        [Iterable[datetime.date | datetime.datetime]],
        Iterable[datetime.date | datetime.datetime],
    ]
    _defloat: Callable[
        [datetime.datetime | datetime.date], datetime.datetime | datetime.date
    ]

    def __init__(
        self,
        dtstart: datetime.datetime | datetime.date,
        recur: Sequence[Iterable[datetime.datetime | datetime.date]],
        rdate: Sequence[datetime.datetime | datetime.date | Period],
        exdate: Sequence[datetime.datetime | datetime.date],
    ) -> None:
        """Create the RulesetIterable."""
        self._dtstart = dtstart
        self._rrule = recur
        self._rdate = rdate
        self._exdate = exdate
        # dateutil.rrule will convert all input values to datetime even if the
        # input value is a date. If needed, convert back to a date so that
        # comparisons between exdate/rdate as a date in the rruleset will
        # be in the right format.
        if not isinstance(dtstart, datetime.datetime):
            self._converter = AllDayConverter
        elif dtstart.tzinfo is not None and not isinstance(
            dtstart.tzinfo, datetime.timezone
        ):
            dtstart_fold1 = dtstart if dtstart.fold == 1 else None
            self._converter = lambda x: _DstGapConverter(x, dtstart_fold1)
        else:
            self._converter = lambda x: x
        if (
            isinstance(self._dtstart, datetime.datetime)
            and self._dtstart.tzinfo is None
        ):
            self._defloat = _defloat
        else:
            self._defloat = lambda x: x

    def _ruleset(self) -> Iterable[datetime.datetime | datetime.date]:
        """Combine rule occurrences with explicit dates and exclusions."""
        dates = [
            rdate.start if isinstance(rdate, Period) else rdate for rdate in self._rdate
        ]
        if not self._rrule:
            # DTSTART is the first instance of the recurrence set (RFC 5545
            # 3.8.5.2). Put it first so it keeps its zone on an RDATE tie.
            dates.insert(0, self._dtstart)
        exdates = self._exdate
        if is_aware(self._dtstart) and self._dtstart.tzinfo is not None:
            tzinfo = self._dtstart.tzinfo
            dates = [_anchor_floating(d, tzinfo) for d in dates]
            exdates = [_anchor_floating(d, tzinfo) for d in exdates]
        if isinstance(self._dtstart, datetime.datetime):
            dates = [resolve_dst_gap(d) for d in dates]

        if (
            is_aware(self._dtstart)
            and (
                self._rdate
                or self._exdate
                or any(isinstance(r, _UtcToZoneIterable) for r in self._rrule)
            )
            and _all_aware(dates)
            and _all_aware(exdates)
        ):
            return _InstantMergedRuleset(
                [self._converter(rule) for rule in self._rrule],
                dates,
                exdates,
            )

        ruleset = rrule.rruleset()
        for rule in self._rrule:
            ruleset.rrule(self._converter(rule))  # ty: ignore[invalid-argument-type]
        for rdate in dates:
            ruleset.rdate(self._defloat(rdate))  # ty: ignore[invalid-argument-type]
        for exdate in exdates:
            ruleset.exdate(self._defloat(exdate))  # ty: ignore[invalid-argument-type]
        return ruleset

    def __iter__(self) -> Iterator[datetime.datetime | datetime.date]:
        """Return an iterator as a traversal over events in chronological order."""
        return self._iter_cached(None)

    def iter_after(
        self, cutoff: datetime.datetime
    ) -> Iterator[datetime.datetime | datetime.date]:
        """Return an iterator fast-forwarded toward `cutoff`."""
        return self._iter_cached(self._coerce_cutoff(cutoff))

    def _coerce_cutoff(
        self, cutoff: datetime.datetime
    ) -> datetime.datetime | datetime.date | None:
        """Choose a cutoff comparable with the ordered recurrence stream."""
        if any(isinstance(r, Period) for r in self._rdate):
            return None
        try:
            safe_cutoff = cutoff - datetime.timedelta(days=2)
        except OverflowError:
            return None
        if type(self._dtstart) is datetime.date:
            return safe_cutoff.date()
        if isinstance(self._dtstart, datetime.datetime):
            if self._dtstart.tzinfo is None:
                return safe_cutoff.replace(tzinfo=None)
            if is_aware(safe_cutoff):
                # Bisect by instant even if the cutoff lands in a repeated hour.
                return to_utc(safe_cutoff)
        return None

    def _iter_uncached(
        self,
        cutoff: datetime.datetime | datetime.date | None,
        items: Iterable[datetime.datetime | datetime.date],
    ) -> Iterator[datetime.datetime | datetime.date]:
        """Stream occurrences from `items`, skipping values before `cutoff`."""
        for item in items:
            if cutoff is None or not (item < cutoff):
                yield item

    def _iter_cached(
        self, cutoff: datetime.datetime | datetime.date | None
    ) -> Iterator[datetime.datetime | datetime.date]:
        key = _rule_cache_key(self._dtstart, self._rrule, self._rdate, self._exdate)
        cutoff_matches = cutoff is not None and type(cutoff) is type(self._dtstart)
        active_cutoff = cutoff if cutoff_matches else None
        # Bound locally so closing a paused generator at interpreter shutdown
        # does not resolve a cleared module global in the `except` clause.
        cache_limit_exceeded = _CacheLimitExceeded
        try:
            cached = _get_cached_ruleset(key, self._ruleset)
            if cached is None:
                yield from self._iter_uncached(active_cutoff, self._ruleset())
                return
            try:
                if active_cutoff is not None:
                    yield from cached.iter_from(active_cutoff)
                else:
                    yield from cached
            except cache_limit_exceeded as err:
                _evict_oversized_ruleset(key)
                if err.remaining is not None:
                    tail: Iterable[datetime.datetime | datetime.date] = itertools.chain(
                        (err.next_item,), err.remaining
                    )
                else:
                    tail = itertools.islice(self._ruleset(), err.cached_count, None)
                yield from self._iter_uncached(active_cutoff, tail)
        except (TypeError, ValueError, OverflowError) as err:
            with _RECURRENCE_CACHE_LOCK:
                _RECURRENCE_CACHE.pop(key, None)
            raise RecurrenceError(
                f"Error evaluating recurrence rule ({self}): {err!s}"
            ) from err

    def __deepcopy__(self, memo: dict[int, Any]) -> RulesetIterable:
        """Return a fresh RulesetIterable (sharing the module-level recurrence cache)."""
        return RulesetIterable(
            self._dtstart,
            self._rrule,
            self._rdate,
            self._exdate,
        )

    def __repr__(self) -> str:
        return (
            f"RulesetIterable(dtstart={self._dtstart}, rrule={[str(r) for r in self._rrule]}, "
            f"rdate={self._rdate}, exdate={self._exdate})"
        )


def as_rrule(
    rrule: Recur | None,
    rdate: list[datetime.datetime | datetime.date | Period],
    exdate: list[datetime.datetime | datetime.date],
    start: datetime.datetime | datetime.date | None,
) -> Iterable[datetime.datetime | datetime.date] | None:
    """Return an iterable containing the occurrences of a recurring event.

    A recurring event is typically evaluated specially on the timeline. The
    data model has a single event, but the timeline evaluates the recurrence
    to expand and copy the event to multiple places on the timeline.

    This is only valid for events where `recurring` is True.
    """
    if not rrule and not rdate:
        return None
    if not start:
        raise CalendarParseError("Event must have a start date to be recurring")
    return RulesetIterable(
        start,
        [build_rrule(rrule, start)] if rrule else [],
        rdate,
        exdate,
    )


def has_occurrence(
    recur: Iterable[datetime.datetime | datetime.date],
    target: datetime.datetime | datetime.date,
) -> bool:
    """Return True if `target` matches an occurrence in `recur`.

    Uses `SeekableIterable.iter_after` when available so checking membership
    in long or sub-daily recurrence rules does not linearly scan from DTSTART.
    """
    target_is_dt = isinstance(target, datetime.datetime)
    target_aware = is_aware(target)
    target_tz = target.tzinfo if target_aware else None
    target_key = comparable_in_series(target, target_tz)
    target_date = target.date() if target_is_dt else target

    if isinstance(recur, SeekableIterable):
        cutoff = (
            target
            if target_is_dt
            else datetime.datetime.combine(target, datetime.time())
        )
        source: Iterable[datetime.datetime | datetime.date] = recur.iter_after(cutoff)
    else:
        source = recur

    for occ in source:
        occ_is_dt = isinstance(occ, datetime.datetime)
        occ_aware = is_aware(occ)
        if occ_is_dt == target_is_dt and occ_aware == target_aware:
            occ_key = comparable_in_series(occ, target_tz)
            if occ_key == target_key:
                return True
            if occ_key > target_key:
                return False
        else:
            occ_date = occ.date() if occ_is_dt else occ
            if occ_date - target_date > datetime.timedelta(days=1):
                return False
    return False
