"""Native RFC 5545 recurrence engine with PEP 495 DST/fold semantics and O(1) seeking.

Expands Gregorian RFC 5545 §3.3.10 recurrence rules across all 7 frequencies
(`YEARLY` through `SECONDLY`) and all `BY*` parts without depending on
`dateutil.rrule`.

Key properties:
- Preserves `datetime.date` vs naive `datetime.datetime` vs timezone-aware
  `datetime.datetime` natively without post-hoc converters.
- Resolves spring-forward DST gaps and ambiguous fall-back `fold=0`/`fold=1`
  inside each period, sorting and deduplicating by UTC instant before applying
  `COUNT` and `UNTIL`.
- Steps sub-daily aware rules in elapsed UTC intervals so DST transitions
  (including 30-minute shifts such as `Australia/Lord_Howe`) never drop or
  duplicate instants.
- Supports O(1) period seeking (`iter_from` / `iter_after`) for all non-`COUNT`
  rules and filterless `COUNT` rules without process-global prefix caches.
"""

from __future__ import annotations

import calendar
import datetime
from collections.abc import Iterator, Sequence
from functools import lru_cache
from typing import TypeVar

from ..exceptions import RecurrenceError
from ..util import is_aware, resolve_dst_gap, to_utc
from .types import (
    CalendarDate,
    CalendarRangeError,
    CalendarSystem,
    Frequency,
    MonthValue,
    SeekableIterable,
    Skip,
    Weekday,
    WeekdayValue,
)

_T = TypeVar("_T")

_SUBDAILY_FREQS = frozenset({Frequency.HOURLY, Frequency.MINUTELY, Frequency.SECONDLY})

# Guard against impossible rules (e.g. FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30)
# looping until datetime.MAXYEAR, scaled by frequency so valid sparse sub-daily
# rules (e.g. FREQ=MINUTELY;BYHOUR=9 or FREQ=HOURLY;BYMONTH=1) are not cut short.
_MAX_EMPTY_PERIODS_BY_FREQ: dict[Frequency, int] = {
    Frequency.YEARLY: 1_000,
    Frequency.MONTHLY: 1_000,
    Frequency.WEEKLY: 2_100,
    Frequency.DAILY: 15_000,
    Frequency.HOURLY: 72_000,
    Frequency.MINUTELY: 100_000,
    Frequency.SECONDLY: 100_000,
}

# Cap linear pre-cutoff scanning during iter_from()/iter_after() when O(1)
# seeking cannot jump (e.g. non-uniform COUNT + sub-daily BY* rules from
# untrusted calendars).
_MAX_SEEK_SCAN_STEPS = 50_000

_MIN_ORD = datetime.date.min.toordinal()
_MAX_ORD = datetime.date.max.toordinal()


def _validate_int_range(
    name: str, values: Sequence[int], low: int, high: int, *, exclude_zero: bool
) -> None:
    for val in values:
        if val < low or val > high or (exclude_zero and val == 0):
            raise RecurrenceError(
                f"{name} value {val} out of range [{low}, {high}]"
                + (" (excluding 0)" if exclude_zero else "")
            )


def _is_date_only(value: datetime.date | datetime.datetime) -> bool:
    return not isinstance(value, datetime.datetime)


@lru_cache(maxsize=256)
def _year_info(year: int, wkst: int) -> tuple[int, int, int, int]:
    """Return `(year_len, first_ordinal, week1_ord, num_weeks)` for `(year, wkst)`."""
    year_len = 366 if calendar.isleap(year) else 365
    jan1 = datetime.date(year, 1, 1)
    first_ordinal = jan1.toordinal()
    # RFC 5545 §3.3.10: week 1 is the first week containing at least 4 days
    # in the new year, starting on `wkst`.
    jan1_offset = (jan1.weekday() - wkst) % 7
    if jan1_offset <= 3:
        week1_ord = first_ordinal - jan1_offset
    else:
        week1_ord = first_ordinal + (7 - jan1_offset)

    # Next year's week 1 start determines whether `year` has 52 or 53 weeks.
    if year < datetime.MAXYEAR:
        next_jan1 = datetime.date(year + 1, 1, 1)
        next_offset = (next_jan1.weekday() - wkst) % 7
        if next_offset <= 3:
            next_week1_ord = next_jan1.toordinal() - next_offset
        else:
            next_week1_ord = next_jan1.toordinal() + (7 - next_offset)
        num_weeks = (next_week1_ord - week1_ord) // 7
    else:
        dec31_ord = first_ordinal + year_len - 1
        num_weeks = ((dec31_ord - week1_ord) // 7) + 1

    return (year_len, first_ordinal, week1_ord, num_weeks)


def _resolve_yeardays(year: int, by_year_day: Sequence[int]) -> set[datetime.date]:
    """Resolve positive and negative BYYEARDAY values into Gregorian dates."""
    year_len = 366 if calendar.isleap(year) else 365
    jan1_ord = datetime.date(year, 1, 1).toordinal()
    result: set[datetime.date] = set()
    for yd in by_year_day:
        idx = yd if yd > 0 else year_len + 1 + yd
        if 1 <= idx <= year_len:
            result.add(datetime.date.fromordinal(jan1_ord + idx - 1))
    return result


def _resolve_weeknos(
    year: int, wkst: int, by_week_no: Sequence[int]
) -> set[datetime.date]:
    """Resolve positive and negative BYWEEKNO values within calendar `year`.

    Matches RFC 5545 §3.3.10 and `dateutil.rrule`: dates are clipped to
    calendar `year`, and trailing December days belonging to `year + 1`'s
    week 1 are included when week 1 is requested.
    """
    year_len, year_start_ord, week1_ord, num_weeks = _year_info(year, wkst)
    year_end_ord = year_start_ord + year_len - 1
    result: set[datetime.date] = set()
    for wn in by_week_no:
        idx = wn if wn > 0 else num_weeks + 1 + wn
        if 1 <= idx <= num_weeks:
            w_start_ord = week1_ord + (idx - 1) * 7
            for offset in range(7):
                day_ord = w_start_ord + offset
                if year_start_ord <= day_ord <= year_end_ord:
                    result.add(datetime.date.fromordinal(day_ord))
        if wn == 1 and year < datetime.MAXYEAR:
            # Trailing December days of `year` that belong to `year + 1`'s week 1.
            _, _, next_week1_ord, _ = _year_info(year + 1, wkst)
            for day_ord in range(next_week1_ord, year_end_ord + 1):
                result.add(datetime.date.fromordinal(day_ord))
    return result


def _resolve_monthdays(
    year: int, month: int, by_month_day: Sequence[int]
) -> set[datetime.date]:
    """Resolve positive and negative BYMONTHDAY values within `(year, month)`."""
    dim = calendar.monthrange(year, month)[1]
    result: set[datetime.date] = set()
    for md in by_month_day:
        day = md if md > 0 else dim + 1 + md
        if 1 <= day <= dim:
            result.add(datetime.date(year, month, day))
    return result


def _resolve_weekdays_in_range(
    first_ord: int,
    length: int,
    by_weekday: Sequence[tuple[int, int | None]],
    *,
    allow_nth: bool,
) -> set[datetime.date]:
    """Return dates in `[first_ord, first_ord + length)` matching `by_weekday`."""
    first_wd = datetime.date.fromordinal(first_ord).weekday()
    result: set[datetime.date] = set()
    for target_wd, nth in by_weekday:
        first_offset = (target_wd - first_wd) % 7
        if first_offset >= length:
            continue
        count = (length - 1 - first_offset) // 7 + 1
        if nth is None or not allow_nth:
            for k in range(count):
                result.add(datetime.date.fromordinal(first_ord + first_offset + k * 7))
        elif nth > 0:
            if nth <= count:
                result.add(
                    datetime.date.fromordinal(first_ord + first_offset + (nth - 1) * 7)
                )
        elif -nth <= count:
            result.add(
                datetime.date.fromordinal(first_ord + first_offset + (count + nth) * 7)
            )
    return result


def _apply_setpos(values: Sequence[_T], by_setpos: Sequence[int]) -> list[_T]:
    """Select 1-based positive/negative positions, preserving ascending order."""
    n = len(values)
    indices: set[int] = set()
    for pos in by_setpos:
        idx = pos - 1 if pos > 0 else n + pos
        if 0 <= idx < n:
            indices.add(idx)
    return [values[i] for i in sorted(indices)]


def _resolve_local_datetime(
    naive: datetime.datetime,
    tz: datetime.tzinfo,
    dtstart_fold1: datetime.datetime | None,
) -> datetime.datetime:
    """Attach `tz` with RFC 5545 §3.3.5 gap resolution and `dtstart.fold=1` preservation."""
    if isinstance(tz, datetime.timezone):
        return naive.replace(tzinfo=tz)
    resolved = resolve_dst_gap(naive.replace(tzinfo=tz, fold=0))
    if dtstart_fold1 is not None and resolved.fold == 0 and resolved == dtstart_fold1:
        return dtstart_fold1
    return resolved


def _dedup_and_order_aware(
    candidates: list[datetime.datetime],
) -> list[datetime.datetime]:
    """Sort aware candidates by UTC instant, deduplicating spring-forward collisions."""
    if len(candidates) <= 1:
        return candidates
    paired = [(to_utc(dt), dt) for dt in candidates]
    paired.sort(key=lambda item: item[0])
    result: list[datetime.datetime] = []
    prev_utc: datetime.datetime | None = None
    for utc_inst, dt in paired:
        if utc_inst != prev_utc:
            result.append(dt)
            prev_utc = utc_inst
    return result


def _comparison_key(
    value: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Return a strictly comparable key (UTC instant for aware datetimes)."""
    if isinstance(value, datetime.datetime) and value.tzinfo is not None:
        return to_utc(value)
    return value


def _rscale_month_value(month: int | MonthValue) -> MonthValue:
    return month if isinstance(month, MonthValue) else MonthValue(month)


def _rscale_resolve_month(
    month: MonthValue, available: Sequence[MonthValue], skip: Skip | None
) -> MonthValue | None:
    """Apply RFC 7529 §4.1 SKIP to a month missing from a non-Gregorian year."""
    if month in available:
        return month
    key = (month.month, month.leap)
    if skip is Skip.BACKWARD:
        earlier = [m for m in available if (m.month, m.leap) < key]
        return earlier[-1] if earlier else None
    if skip is Skip.FORWARD:
        later = [m for m in available if (m.month, m.leap) > key]
        return later[0] if later else None
    return None


def _rscale_month_dates(
    system: CalendarSystem, year: int, month: MonthValue
) -> list[datetime.date]:
    first = system.from_calendar(CalendarDate(year, month, 1))
    assert first is not None
    return [
        first + datetime.timedelta(days=offset)
        for offset in range(system.days_in_month(year, month))
    ]


def _rscale_skip_day(
    day: int, dates: Sequence[datetime.date], skip: Skip | None
) -> datetime.date | None:
    if 1 <= day <= len(dates):
        return dates[day - 1]
    if day < 1:
        return None
    if skip is Skip.BACKWARD:
        return dates[-1]
    if skip is Skip.FORWARD:
        return dates[-1] + datetime.timedelta(days=1)
    return None


def _rscale_weekday_days(
    dates: Sequence[datetime.date], weekdays: Sequence[tuple[int, int | None]]
) -> set[datetime.date]:
    result: set[datetime.date] = set()
    for target_wd, nth in weekdays:
        matches = [d for d in dates if d.weekday() == target_wd]
        if nth is None:
            result.update(matches)
        else:
            result.update(_apply_setpos(matches, (nth,)))
    return result


def _rscale_in_weekdays(
    date: datetime.date,
    weekdays: Sequence[tuple[int, int | None]],
    system: CalendarSystem,
    in_year: bool,
) -> bool:
    position: tuple[int, int] | None = None
    for target_wd, nth in weekdays:
        if date.weekday() != target_wd:
            continue
        if nth is None:
            return True
        if position is None:
            val = system.to_calendar(date)
            months = system.months(val.year) if in_year else [val.month]
            lengths = [system.days_in_month(val.year, m) for m in months]
            length = sum(lengths)
            elapsed = (
                val.day
                - 1
                + (sum(lengths[: months.index(val.month)]) if in_year else 0)
            )
            position = (elapsed // 7 + 1, -((length - 1 - elapsed) // 7 + 1))
        if nth in position:
            return True
    return False


class RuleIterable(SeekableIterable[datetime.datetime | datetime.date]):
    """Seekable, PEP 495 fold-aware RFC 5545 recurrence rule iterable.

    Supports all 7 RFC 5545 frequencies, all `BY*` parts, `WKST`, `INTERVAL`,
    `COUNT`, and `UNTIL`. Non-`COUNT` rules and filterless `COUNT` rules seek
    directly to the period preceding `cutoff` in O(1) time and O(1) memory.
    """

    def __init__(
        self,
        freq: Frequency,
        dtstart: datetime.datetime | datetime.date,
        *,
        interval: int = 1,
        count: int | None = None,
        until: datetime.datetime | datetime.date | None = None,
        wkst: Weekday | None = None,
        by_month: Sequence[int | MonthValue] = (),
        by_week_no: Sequence[int] = (),
        by_year_day: Sequence[int] = (),
        by_month_day: Sequence[int] = (),
        by_weekday: Sequence[WeekdayValue] = (),
        by_hour: Sequence[int] = (),
        by_minute: Sequence[int] = (),
        by_second: Sequence[int] = (),
        by_setpos: Sequence[int] = (),
        calendar_system: CalendarSystem | None = None,
        skip: Skip | None = None,
    ) -> None:
        """Initialize the native recurrence iterable for the given rule parts."""
        if interval < 1:
            raise RecurrenceError(f"INTERVAL must be >= 1, got {interval}")
        self._dtstart = dtstart
        self._date_only = _is_date_only(dtstart)
        self._freq = freq
        self._interval = interval
        self._count = count
        self._wkst = wkst.weekday_num if wkst is not None else 0
        self._calendar_system = calendar_system
        self._skip = skip

        self._rscale_months: tuple[MonthValue, ...] = ()
        months: list[int] = []
        if calendar_system is not None:
            self._rscale_months = tuple(_rscale_month_value(m) for m in by_month)
        else:
            for m in by_month:
                if isinstance(m, MonthValue):
                    if m.leap:
                        raise RecurrenceError(
                            f"Leap month {m} is not supported in Gregorian recurrence expansion"
                        )
                    months.append(m.month)
                else:
                    months.append(m)
            _validate_int_range("BYMONTH", months, 1, 12, exclude_zero=False)
        for name, vals, lo, hi, excl_zero in (
            ("BYWEEKNO", by_week_no, -53, 53, True),
            ("BYYEARDAY", by_year_day, -366, 366, True),
            ("BYMONTHDAY", by_month_day, -31, 31, True),
            ("BYHOUR", by_hour, 0, 23, False),
            ("BYMINUTE", by_minute, 0, 59, False),
            ("BYSECOND", by_second, 0, 60, False),
            ("BYSETPOS", by_setpos, -366, 366, True),
        ):
            _validate_int_range(name, vals, lo, hi, exclude_zero=excl_zero)

        self._by_month: tuple[int, ...] = tuple(sorted(set(months)))
        self._by_month_set: frozenset[int] = frozenset(self._by_month)
        self._by_week_no: tuple[int, ...] = tuple(by_week_no)
        self._by_year_day: tuple[int, ...] = tuple(by_year_day)
        self._by_month_day: tuple[int, ...] = tuple(by_month_day)
        self._by_weekday: tuple[tuple[int, int | None], ...] = tuple(
            (wd.weekday.weekday_num, wd.occurrence) for wd in by_weekday
        )
        self._by_weekday_ints: frozenset[int] = frozenset(
            wd for wd, _ in self._by_weekday
        )
        self._by_hour: tuple[int, ...] = tuple(sorted(set(by_hour)))
        self._by_minute: tuple[int, ...] = tuple(sorted(set(by_minute)))
        # RFC 5545 permits 60 for a leap second; clamp to 59 for datetime.
        self._by_second: tuple[int, ...] = tuple(
            sorted({min(s, 59) for s in by_second})
        )
        self._by_setpos: tuple[int, ...] = tuple(by_setpos)

        is_dt = isinstance(dtstart, datetime.datetime)
        self._start_date = dtstart.date() if is_dt else dtstart
        self._tz: datetime.tzinfo | None = dtstart.tzinfo if is_dt else None
        self._aware_dst = self._tz is not None and not isinstance(
            self._tz, datetime.timezone
        )
        self._dtstart_fold1: datetime.datetime | None = (
            dtstart if is_dt and self._aware_dst and dtstart.fold == 1 else None
        )
        self._start_resolved: datetime.date | datetime.datetime = (
            resolve_dst_gap(dtstart) if is_dt and self._aware_dst else dtstart
        )
        self._start_key: datetime.date | datetime.datetime = _comparison_key(
            self._start_resolved
        )
        self._hours = self._by_hour or (dtstart.hour if is_dt else 0,)
        self._minutes = self._by_minute or (dtstart.minute if is_dt else 0,)
        self._seconds = self._by_second or (dtstart.second if is_dt else 0,)
        self._microsecond = dtstart.microsecond if is_dt else 0

        self._week0_ord = (
            self._start_date.toordinal() - (self._start_date.weekday() - self._wkst) % 7
        )
        if self._by_weekday:
            week_wds: Sequence[int] | frozenset[int] = self._by_weekday_ints
        elif self._by_month_day or self._by_year_day:
            week_wds = range(7)
        else:
            week_wds = (self._start_date.weekday(),)
        self._week_offsets: tuple[int, ...] = tuple(
            sorted((w - self._wkst) % 7 for w in week_wds)
        )
        self._until_key: datetime.date | datetime.datetime | None = (
            self._coerce_bound(until, error_cls=RecurrenceError, label="RRULE UNTIL")
            if until is not None
            else None
        )
        self._is_uniform_single = self._check_uniform_single()

    def _coerce_bound(
        self,
        value: datetime.date | datetime.datetime,
        *,
        error_cls: type[Exception],
        label: str,
    ) -> datetime.date | datetime.datetime:
        """Convert a date/datetime bound (`UNTIL` or `cutoff`) to this rule's key space."""
        if self._date_only:
            return value.date() if isinstance(value, datetime.datetime) else value
        if not isinstance(value, datetime.datetime):
            dt = datetime.datetime.combine(value, datetime.time())
            return to_utc(dt.replace(tzinfo=self._tz)) if self._tz is not None else dt
        if self._tz is not None:
            if value.tzinfo is None:
                raise error_cls(
                    f"{label} must be timezone-aware when DTSTART is timezone-aware (got naive cutoff)"
                )
            return to_utc(value)
        if value.tzinfo is not None:
            raise error_cls(
                f"{label} must be naive when DTSTART is naive (got timezone-aware cutoff)"
            )
        return value

    def _check_uniform_single(self) -> bool:
        """Return True if every period k >= 0 emits exactly 1 occurrence."""
        if (
            self._by_month
            or self._by_week_no
            or self._by_year_day
            or self._by_month_day
            or self._by_weekday
            or self._by_hour
            or self._by_minute
            or self._by_second
            or self._by_setpos
        ):
            return False
        if self._freq in (Frequency.MONTHLY, Frequency.YEARLY):
            return self._start_date.day <= 28
        return True

    def __repr__(self) -> str:
        return f"RuleIterable(freq={self._freq.value!r}, dtstart={self._dtstart!r}, interval={self._interval})"

    def __iter__(self) -> Iterator[datetime.datetime | datetime.date]:
        """Yield all matching occurrences in chronological order."""
        return self._expand(cutoff_key=None)

    def iter_from(
        self, cutoff: datetime.datetime | datetime.date
    ) -> Iterator[datetime.datetime | datetime.date]:
        """Yield all matching occurrences >= `cutoff`, seeking in O(1) when possible."""
        cutoff_key = self._coerce_bound(cutoff, error_cls=TypeError, label="cutoff")
        return self._expand(cutoff_key=cutoff_key)

    def iter_after(
        self, cutoff: datetime.datetime
    ) -> Iterator[datetime.datetime | datetime.date]:
        """Yield occurrences fast-forwarded toward `cutoff` (conservative -2d margin)."""
        try:
            safe_cutoff = cutoff - datetime.timedelta(days=2)
        except OverflowError:
            return self._expand(cutoff_key=None)
        if self._date_only:
            return self._expand(cutoff_key=safe_cutoff.date())
        if self._tz is None:
            return self._expand(cutoff_key=safe_cutoff.replace(tzinfo=None))
        if is_aware(safe_cutoff):
            return self._expand(cutoff_key=to_utc(safe_cutoff))
        return self._expand(cutoff_key=None)

    # ------------------------------------------------------------------
    # Period seeking
    # ------------------------------------------------------------------

    def _seek_period(
        self, cutoff_key: datetime.date | datetime.datetime
    ) -> tuple[int, int]:
        """Return `(start_period, pre_emitted_count)` for O(1) seeking.

        For non-`COUNT` rules, jumps to 1 period before `cutoff_key` (with
        `pre_emitted_count = 0`). For uniform single-occurrence `COUNT` rules,
        jumps directly to `k` with `pre_emitted_count = k`. Otherwise returns
        `(0, 0)` so `COUNT` is counted accurately from `DTSTART`.
        """
        if self._calendar_system is not None:
            return (0, 0)
        if self._count is not None and not self._is_uniform_single:
            return (0, 0)
        if cutoff_key <= self._start_key:
            return (0, 0)

        target_date = (
            cutoff_key.date()
            if isinstance(cutoff_key, datetime.datetime)
            else cutoff_key
        )
        interval = self._interval

        if self._freq is Frequency.YEARLY:
            raw_k = (target_date.year - self._start_date.year) // interval
        elif self._freq is Frequency.MONTHLY:
            start_m = self._start_date.year * 12 + (self._start_date.month - 1)
            target_m = target_date.year * 12 + (target_date.month - 1)
            raw_k = (target_m - start_m) // interval
        elif self._freq is Frequency.WEEKLY:
            raw_k = (target_date.toordinal() - self._week0_ord) // (7 * interval)
        elif self._freq is Frequency.DAILY:
            raw_k = (target_date - self._start_date).days // interval
        else:
            # Sub-daily: compute elapsed seconds between start and cutoff.
            if self._date_only:
                delta_sec = (target_date - self._start_date).days * 86400
            else:
                assert isinstance(cutoff_key, datetime.datetime)
                assert isinstance(self._start_key, datetime.datetime)
                delta_sec = int((cutoff_key - self._start_key).total_seconds())
            unit = (
                3600
                if self._freq is Frequency.HOURLY
                else (60 if self._freq is Frequency.MINUTELY else 1)
            )
            raw_k = delta_sec // (unit * interval)

        if self._count is not None:
            # Uniform single-occurrence rule: back up 2 periods for DST safety,
            # ensuring we don't overshoot COUNT, and set emitted = safe_k.
            # Because every period 0..safe_k-1 yields strictly 1 occurrence >=
            # DTSTART, emitted == safe_k is exact.
            safe_k = max(0, min(raw_k - 2, self._count))
            return (safe_k, safe_k)

        # Non-COUNT rule: step back 1 period (or 2 for sub-daily/yearly weekno)
        # so boundary shifts (WKST, BYWEEKNO, BYSETPOS, DST offsets) are never skipped.
        margin = 2 if self._freq in _SUBDAILY_FREQS or self._by_week_no else 1
        return (max(0, raw_k - margin), 0)

    # ------------------------------------------------------------------
    # Main expansion loop
    # ------------------------------------------------------------------

    def _expand(
        self, cutoff_key: datetime.date | datetime.datetime | None
    ) -> Iterator[datetime.datetime | datetime.date]:
        if self._count is not None and self._count <= 0:
            return
        if self._until_key is not None and self._until_key < self._start_key:
            return

        if cutoff_key is not None:
            step, emitted = self._seek_period(cutoff_key)
            if self._count is not None and emitted >= self._count:
                return
        else:
            step, emitted = (0, 0)

        last_key: datetime.date | datetime.datetime | None = None
        past_bounds = False
        seek_steps = 0
        need_key = self._until_key is not None or self._calendar_system is not None
        period_stream = (
            self._iter_rscale_periods(self._calendar_system, cutoff_key)
            if self._calendar_system is not None
            else self._iter_gregorian_periods(step)
        )
        try:
            for candidates in period_stream:
                for cand in candidates:
                    if not past_bounds or need_key:
                        cand_key = _comparison_key(cand)
                        if cand_key < self._start_key:
                            continue
                        if self._until_key is not None and cand_key > self._until_key:
                            return
                        if (
                            self._calendar_system is not None
                            and last_key is not None
                            and cand_key <= last_key
                        ):
                            continue
                        last_key = cand_key
                        emitted += 1
                        if cutoff_key is None or cand_key >= cutoff_key:
                            past_bounds = True
                            yield cand
                        else:
                            seek_steps += 1
                            if seek_steps > _MAX_SEEK_SCAN_STEPS:
                                raise RecurrenceError(
                                    f"Recurrence rule exceeded maximum seek scan steps ({_MAX_SEEK_SCAN_STEPS})"
                                )
                    else:
                        emitted += 1
                        yield cand
                    if self._count is not None and emitted >= self._count:
                        return
        except (CalendarRangeError, OverflowError):
            if (
                self._calendar_system is not None
                and emitted == 0
                and (cutoff_key is None or self._start_key >= cutoff_key)
            ):
                yield self._start_resolved
            return

    def _iter_gregorian_periods(
        self, step: int
    ) -> Iterator[Sequence[datetime.date | datetime.datetime]]:
        empty = 0
        max_empty = _MAX_EMPTY_PERIODS_BY_FREQ[self._freq]
        while True:
            candidates = self._period_candidates(step)
            step += 1
            if not candidates:
                empty += 1
                if empty >= max_empty:
                    return
                continue
            empty = 0
            yield candidates

    def _expand_days(
        self, days: Sequence[datetime.date]
    ) -> Sequence[datetime.date | datetime.datetime]:
        """Attach wall-clock times (with DST/fold resolution) and BYSETPOS to sorted days."""
        if not days:
            return ()
        if self._date_only:
            return _apply_setpos(days, self._by_setpos) if self._by_setpos else days
        tz, fold1, us = self._tz, self._dtstart_fold1, self._microsecond
        if tz is None:
            raw = [
                datetime.datetime(day.year, day.month, day.day, h, mn, s, us)
                for day in days
                for h in self._hours
                for mn in self._minutes
                for s in self._seconds
            ]
        else:
            raw = [
                _resolve_local_datetime(
                    datetime.datetime(day.year, day.month, day.day, h, mn, s, us),
                    tz,
                    fold1,
                )
                for day in days
                for h in self._hours
                for mn in self._minutes
                for s in self._seconds
            ]
            if self._aware_dst:
                raw = _dedup_and_order_aware(raw)
        if self._by_setpos:
            return _apply_setpos(raw, self._by_setpos)
        return raw

    def _period_candidates(
        self, step: int
    ) -> Sequence[datetime.date | datetime.datetime]:
        if self._freq in _SUBDAILY_FREQS:
            return self._subdaily_candidates(step)
        if self._freq is Frequency.DAILY:
            return self._expand_days(self._daily_days(step))
        if self._freq is Frequency.WEEKLY:
            return self._expand_days(self._weekly_days(step))
        days = (
            self._yearly_days(step)
            if self._freq is Frequency.YEARLY
            else self._monthly_days(step)
        )
        return self._expand_days(sorted(days)) if days else []

    def _yearly_days(self, step: int) -> set[datetime.date]:
        year = self._start_date.year + step * self._interval
        if year > datetime.MAXYEAR:
            raise OverflowError("Year out of range")

        has_weekno = bool(self._by_week_no)
        has_yearday = bool(self._by_year_day)
        has_monthday = bool(self._by_month_day)
        has_weekday = bool(self._by_weekday)
        has_month = bool(self._by_month)

        if not (has_weekno or has_yearday or has_monthday or has_weekday):
            months = self._by_month if has_month else (self._start_date.month,)
            return {
                datetime.date(year, m, self._start_date.day)
                for m in months
                if self._start_date.day <= calendar.monthrange(year, m)[1]
            }

        # Build and intersect active date sets in RFC 5545 §3.3.10 order.
        active: set[datetime.date] | None = None

        if has_weekno:
            active = _resolve_weeknos(year, self._wkst, self._by_week_no)
            if has_month:
                active = {d for d in active if d.month in self._by_month_set}

        if has_yearday:
            yd_set = _resolve_yeardays(year, self._by_year_day)
            if has_month:
                yd_set = {d for d in yd_set if d.month in self._by_month_set}
            active = yd_set if active is None else (active & yd_set)

        if has_monthday:
            target_months = self._by_month if has_month else range(1, 13)
            md_set: set[datetime.date] = set()
            for m in target_months:
                md_set |= _resolve_monthdays(year, m, self._by_month_day)
            active = md_set if active is None else (active & md_set)

        if has_weekday:
            if has_weekno:
                # RFC 5545 §3.3.10: ordinal BYDAY is not used with BYWEEKNO;
                # filter the weekno dates by weekday directly.
                assert active is not None
                active = {d for d in active if d.weekday() in self._by_weekday_ints}
            elif has_month:
                # With BYMONTH, ordinal BYDAY is scoped to each specified month.
                wd_set: set[datetime.date] = set()
                for m in self._by_month:
                    first_ord = datetime.date(year, m, 1).toordinal()
                    dim = calendar.monthrange(year, m)[1]
                    wd_set |= _resolve_weekdays_in_range(
                        first_ord, dim, self._by_weekday, allow_nth=True
                    )
                active = wd_set if active is None else (active & wd_set)
            else:
                # Without BYMONTH or BYWEEKNO, ordinal BYDAY is scoped to the full year.
                year_len, first_ord, _, _ = _year_info(year, self._wkst)
                wd_set = _resolve_weekdays_in_range(
                    first_ord, year_len, self._by_weekday, allow_nth=True
                )
                active = wd_set if active is None else (active & wd_set)

        return active if active is not None else set()

    def _monthly_days(self, step: int) -> set[datetime.date]:
        total_months = (
            self._start_date.year * 12 + (self._start_date.month - 1)
        ) + step * self._interval
        year, month_zero = divmod(total_months, 12)
        month = month_zero + 1
        if year > datetime.MAXYEAR:
            raise OverflowError("Year out of range")
        if self._by_month_set and month not in self._by_month_set:
            return set()

        dim = calendar.monthrange(year, month)[1]
        active: set[datetime.date] | None = None

        if self._by_year_day:
            yd_set = {
                d
                for d in _resolve_yeardays(year, self._by_year_day)
                if d.month == month
            }
            active = yd_set

        if self._by_month_day:
            md_set = _resolve_monthdays(year, month, self._by_month_day)
            active = md_set if active is None else (active & md_set)

        if self._by_weekday:
            first_ord = datetime.date(year, month, 1).toordinal()
            wd_set = _resolve_weekdays_in_range(
                first_ord, dim, self._by_weekday, allow_nth=True
            )
            active = wd_set if active is None else (active & wd_set)

        if active is None:
            if self._start_date.day <= dim:
                return {datetime.date(year, month, self._start_date.day)}
            return set()
        return active

    def _matches_date(self, day: datetime.date, *, check_weekday: bool = True) -> bool:
        """Return True if `day` passes BYMONTH, BYDAY, BYMONTHDAY, and BYYEARDAY."""
        if self._by_month_set and day.month not in self._by_month_set:
            return False
        if (
            check_weekday
            and self._by_weekday
            and day.weekday() not in self._by_weekday_ints
        ):
            return False
        if self._by_month_day:
            dim = calendar.monthrange(day.year, day.month)[1]
            if not any(
                day.day == (md if md > 0 else dim + 1 + md) for md in self._by_month_day
            ):
                return False
        return not (
            self._by_year_day
            and day not in _resolve_yeardays(day.year, self._by_year_day)
        )

    def _matches_dt(
        self,
        dt: datetime.datetime,
        *,
        check_hour: bool = True,
        check_minute: bool = True,
        check_second: bool = True,
    ) -> bool:
        """Return True if `dt` passes all enabled BY* time and date filters."""
        if check_hour and self._by_hour and dt.hour not in self._by_hour:
            return False
        if check_minute and self._by_minute and dt.minute not in self._by_minute:
            return False
        if check_second and self._by_second and dt.second not in self._by_second:
            return False
        return self._matches_date(dt.date())

    def _weekly_days(self, step: int) -> list[datetime.date]:
        week_start_ord = self._week0_ord + 7 * step * self._interval
        if week_start_ord > _MAX_ORD:
            raise OverflowError("Week out of range")
        return [
            day
            for offset in self._week_offsets
            if _MIN_ORD <= (day_ord := week_start_ord + offset) <= _MAX_ORD
            and self._matches_date(
                day := datetime.date.fromordinal(day_ord), check_weekday=False
            )
        ]

    def _daily_days(self, step: int) -> list[datetime.date]:
        day = self._start_date + datetime.timedelta(days=step * self._interval)
        return [day] if self._matches_date(day) else []

    # ------------------------------------------------------------------
    # Sub-daily expansion (HOURLY, MINUTELY, SECONDLY)
    # ------------------------------------------------------------------

    def _subdaily_candidates(
        self, step: int
    ) -> list[datetime.date | datetime.datetime]:
        if self._date_only:
            base_naive = datetime.datetime.combine(self._start_date, datetime.time())
            return [
                dt.date()
                for dt in self._subdaily_naive_or_fixed(step, base_naive, None)
            ]

        assert isinstance(self._dtstart, datetime.datetime)
        if self._aware_dst:
            assert self._tz is not None
            return list(self._subdaily_aware_dst(step, self._tz))
        return list(self._subdaily_naive_or_fixed(step, self._dtstart, self._tz))

    def _subdaily_naive_or_fixed(
        self,
        step: int,
        dtstart: datetime.datetime,
        tz: datetime.tzinfo | None,
    ) -> list[datetime.datetime]:
        delta = step * self._interval
        if self._freq is Frequency.HOURLY:
            base = dtstart.replace(minute=0, second=0) + datetime.timedelta(hours=delta)
            if not self._matches_dt(base, check_minute=False, check_second=False):
                return []
            candidates = [
                base.replace(minute=mn, second=s, tzinfo=tz)
                for mn in self._minutes
                for s in self._seconds
            ]
        elif self._freq is Frequency.MINUTELY:
            base = dtstart.replace(second=0) + datetime.timedelta(minutes=delta)
            if not self._matches_dt(base, check_second=False):
                return []
            candidates = [base.replace(second=s, tzinfo=tz) for s in self._seconds]
        else:
            base = dtstart + datetime.timedelta(seconds=delta)
            if not self._matches_dt(base):
                return []
            candidates = [base.replace(tzinfo=tz)]

        return (
            _apply_setpos(candidates, self._by_setpos)
            if self._by_setpos
            else candidates
        )

    def _subdaily_aware_dst(
        self,
        step: int,
        tz: datetime.tzinfo,
    ) -> list[datetime.datetime]:
        """Expand sub-daily rules in elapsed UTC instants, converting to `tz`.

        Stepping in elapsed UTC guarantees that spring-forward transitions never
        drop or collide occurrences and fall-back transitions visit both `fold=0`
        and `fold=1` passes. For `HOURLY` with `BYMINUTE` in fractional-offset
        zones (e.g. `Australia/Lord_Howe` with a 30-minute DST shift), local
        minutes are mapped to their exact UTC offsets inside the elapsed hour.
        """
        assert isinstance(self._start_key, datetime.datetime)
        delta = step * self._interval
        candidates: list[datetime.datetime] = []

        if (
            self._freq is Frequency.HOURLY
            and not self._by_minute
            and not self._by_second
        ):
            cand = (self._start_key + datetime.timedelta(hours=delta)).astimezone(tz)
            if self._matches_dt(cand, check_minute=False, check_second=False):
                candidates.append(cand)
        elif self._freq is Frequency.HOURLY:
            assert isinstance(self._start_resolved, datetime.datetime)
            base_utc = self._start_key - datetime.timedelta(
                minutes=self._start_resolved.minute,
                seconds=self._start_resolved.second,
            )
            step_utc = base_utc + datetime.timedelta(hours=delta)
            start_local_min = step_utc.astimezone(tz).minute
            for mn in self._minutes:
                utc_min_offset = (mn - start_local_min) % 60
                for s in self._seconds:
                    cand = (
                        step_utc + datetime.timedelta(minutes=utc_min_offset, seconds=s)
                    ).astimezone(tz)
                    if cand.minute != mn:
                        alt_offset = (utc_min_offset + (mn - cand.minute)) % 60
                        cand = (
                            step_utc + datetime.timedelta(minutes=alt_offset, seconds=s)
                        ).astimezone(tz)
                    if (not self._by_minute or cand.minute == mn) and self._matches_dt(
                        cand, check_minute=False, check_second=False
                    ):
                        candidates.append(cand)
            candidates = _dedup_and_order_aware(candidates)
        elif self._freq is Frequency.MINUTELY:
            assert isinstance(self._start_resolved, datetime.datetime)
            step_utc = (
                self._start_key
                - datetime.timedelta(seconds=self._start_resolved.second)
                + datetime.timedelta(minutes=delta)
            )
            candidates = [
                cand
                for s in self._seconds
                if self._matches_dt(
                    cand := (step_utc + datetime.timedelta(seconds=s)).astimezone(tz),
                    check_second=False,
                )
            ]
        else:
            cand = (self._start_key + datetime.timedelta(seconds=delta)).astimezone(tz)
            if self._matches_dt(cand):
                candidates.append(cand)

        return (
            _apply_setpos(candidates, self._by_setpos)
            if self._by_setpos
            else candidates
        )

    # ------------------------------------------------------------------
    # Non-Gregorian RSCALE expansion (RFC 7529)
    # ------------------------------------------------------------------

    def _iter_rscale_periods(
        self,
        system: CalendarSystem,
        cutoff_key: datetime.date | datetime.datetime | None = None,
    ) -> Iterator[Sequence[datetime.date | datetime.datetime]]:
        """Yield candidate lists for YEARLY, MONTHLY, WEEKLY, or DAILY RSCALE rules."""
        if self._freq in (Frequency.WEEKLY, Frequency.DAILY):
            yield from (
                self._expand_days([d]) for d in self._rscale_filtered_days(system)
            )
            return

        seed = system.to_calendar(self._start_date)
        in_year = (
            self._freq is Frequency.YEARLY
            and bool(self._by_weekday)
            and not self._rscale_months
        )
        empty, max_empty = 0, _MAX_EMPTY_PERIODS_BY_FREQ[self._freq]
        year = seed.year
        if (
            self._freq is Frequency.YEARLY
            and self._count is None
            and cutoff_key is not None
        ):
            target_date = (
                cutoff_key.date()
                if isinstance(cutoff_key, datetime.datetime)
                else cutoff_key
            )
            target_year = system.to_calendar(target_date).year - 1
            if target_year > year:
                year += ((target_year - year) // self._interval) * self._interval
        available = system.months(year)
        month_idx = (
            available.index(seed.month) if self._freq is Frequency.MONTHLY else 0
        )
        while True:
            cur_available = system.months(year)
            if self._freq is Frequency.YEARLY:
                months = (
                    list(self._rscale_months)
                    if self._rscale_months
                    else (
                        list(cur_available)
                        if (self._by_month_day or self._by_weekday)
                        else [seed.month]
                    )
                )
                next_year = year + self._interval
            else:
                m = available[month_idx]
                months = (
                    [m] if not self._rscale_months or m in self._rscale_months else []
                )
                next_year = year
                month_idx += self._interval
                while month_idx >= len(available):
                    month_idx -= len(available)
                    next_year += 1
                    available = system.months(next_year)

            if in_year and not self._by_month_day:
                dates = _rscale_weekday_days(
                    [
                        d
                        for m in cur_available
                        for d in _rscale_month_dates(system, year, m)
                    ],
                    self._by_weekday,
                )
            else:
                dates = set()
                for m in months:
                    if (
                        res := _rscale_resolve_month(m, cur_available, self._skip)
                    ) is not None:
                        mdates = _rscale_month_dates(system, year, res)
                        if not self._by_month_day and self._by_weekday:
                            dates |= _rscale_weekday_days(mdates, self._by_weekday)
                        else:
                            raw_days = [
                                v if v > 0 else len(mdates) + 1 + v
                                for v in self._by_month_day
                            ] or [seed.day]
                            mres = {
                                d
                                for dnum in raw_days
                                if (d := _rscale_skip_day(dnum, mdates, self._skip))
                                is not None
                            }
                            if self._by_weekday:
                                mres = {
                                    d
                                    for d in mres
                                    if _rscale_in_weekdays(
                                        d, self._by_weekday, system, in_year
                                    )
                                }
                            dates |= mres

            year = next_year
            if not dates:
                empty += 1
                if empty >= max_empty:
                    return
                continue
            empty = 0
            yield self._expand_days(sorted(dates))

    def _rscale_filtered_days(self, system: CalendarSystem) -> Iterator[datetime.date]:
        months = set(self._rscale_months)
        empty, current, step = 0, None, 0
        target_wds = (
            self._by_weekday_ints
            if self._by_weekday
            else frozenset({self._start_date.weekday()})
        )
        while True:
            if self._freq is Frequency.DAILY:
                day = self._start_date + datetime.timedelta(days=step * self._interval)
                batch = (
                    [day]
                    if (not self._by_weekday or day.weekday() in self._by_weekday_ints)
                    else []
                )
            else:
                w_start = self._week0_ord + 7 * step * self._interval
                if w_start > _MAX_ORD:
                    return
                batch = [
                    day
                    for off in range(7)
                    if _MIN_ORD <= (d_ord := w_start + off) <= _MAX_ORD
                    and (day := datetime.date.fromordinal(d_ord)).weekday()
                    in target_wds
                ]
            step += 1
            for day in batch:
                if day < self._start_date:
                    continue
                cdate = system.to_calendar(day)
                if (cdate.year, cdate.month) != current:
                    current = (cdate.year, cdate.month)
                    empty += 1
                if (not months or cdate.month in months) and (
                    not self._by_month_day
                    or any(
                        cdate.day
                        == (
                            v
                            if v > 0
                            else system.days_in_month(cdate.year, cdate.month) + 1 + v
                        )
                        for v in self._by_month_day
                    )
                ):
                    empty = 0
                    yield day
                elif empty >= _MAX_EMPTY_PERIODS_BY_FREQ[Frequency.MONTHLY]:
                    return
