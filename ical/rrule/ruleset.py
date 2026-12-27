"""Seekable RFC 5545 recurrence set merging (`RRULE` + `RDATE` + `EXDATE`)."""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable, Iterator, Sequence
import datetime
import heapq
import operator
from typing import Any, Protocol

from ..exceptions import RecurrenceError
from ..util import comparable_in_series, is_aware, resolve_dst_gap, to_utc
from .engine import NativeRuleIterable
from .types import SeekableIterable

_INSTANT_KEY = operator.itemgetter(0)


class _HasStart(Protocol):
    @property
    def start(self) -> datetime.datetime | datetime.date: ...


def _identity(
    val: datetime.datetime | datetime.date,
) -> datetime.datetime | datetime.date:
    return val


def _anchor_floating(
    dt: datetime.datetime | datetime.date, tz: datetime.tzinfo
) -> datetime.datetime | datetime.date:
    return (
        dt.replace(tzinfo=tz, fold=0)
        if isinstance(dt, datetime.datetime) and dt.tzinfo is None
        else dt
    )


def _strip_tz(
    dt: datetime.datetime | datetime.date,
) -> datetime.datetime | datetime.date:
    return (
        dt.replace(tzinfo=None)
        if isinstance(dt, datetime.datetime) and dt.tzinfo is not None
        else dt
    )


def _to_utc_key(dt: datetime.datetime | datetime.date) -> datetime.datetime:
    if not isinstance(dt, datetime.datetime) or dt.tzinfo is None:
        raise TypeError(
            f"can't compare {type(dt).__name__} ({dt!r}) with aware datetime"
        )
    try:
        return to_utc(dt)
    except ValueError as err:
        raise TypeError(str(err)) from err


def _normalize_legacy(
    val: datetime.datetime | datetime.date,
    date_only: bool,
    dtstart_fold1: datetime.datetime | None,
) -> datetime.datetime | datetime.date:
    if date_only:
        return (
            datetime.date.fromordinal(val.toordinal())
            if isinstance(val, datetime.datetime)
            else val
        )
    if (
        isinstance(val, datetime.datetime)
        and val.tzinfo is not None
        and not isinstance(val.tzinfo, datetime.timezone)
    ):
        resolved = resolve_dst_gap(val)
        return (
            dtstart_fold1
            if dtstart_fold1 is not None
            and resolved.fold == 0
            and resolved == dtstart_fold1
            else resolved
        )
    return val


class RulesetIterable(SeekableIterable[datetime.datetime | datetime.date]):
    """Seekable recurrence set combining rules, explicit `RDATE`s, and `EXDATE`s."""

    def __init__(
        self,
        dtstart: datetime.datetime | datetime.date,
        recur: Sequence[Iterable[datetime.datetime | datetime.date]],
        rdate: Sequence[datetime.datetime | datetime.date | _HasStart],
        exdate: Sequence[datetime.datetime | datetime.date],
    ) -> None:
        self._dtstart = dtstart
        self._rrule = recur
        self._rdate = rdate
        self._exdate = exdate

    def __iter__(self) -> Iterator[datetime.datetime | datetime.date]:
        return self._iter_stream(None)

    def iter_after(
        self, cutoff: datetime.datetime
    ) -> Iterator[datetime.datetime | datetime.date]:
        if any(not isinstance(r, datetime.date) for r in self._rdate):
            return self._iter_stream(None)
        if (
            isinstance(self._dtstart, datetime.datetime)
            and self._dtstart.tzinfo is not None
        ):
            return self._iter_stream(to_utc(cutoff) if is_aware(cutoff) else None)
        try:
            safe = cutoff - datetime.timedelta(days=2)
        except OverflowError:
            return self._iter_stream(None)
        coerced: datetime.datetime | datetime.date = (
            safe.date()
            if not isinstance(self._dtstart, datetime.datetime)
            else safe.replace(tzinfo=None)
        )
        return self._iter_stream(coerced)

    def _iter_stream(
        self, cutoff: datetime.datetime | datetime.date | None
    ) -> Iterator[datetime.datetime | datetime.date]:
        try:
            if (
                len(self._rrule) == 1
                and not self._rdate
                and not self._exdate
                and isinstance(self._dtstart, datetime.datetime)
                and isinstance(rule := self._rrule[0], NativeRuleIterable)
            ):
                yield from rule.iter_from(cutoff) if cutoff is not None else rule
                return
            dates = [
                r if isinstance(r, datetime.date) else r.start for r in self._rdate
            ]
            if not self._rrule:
                dates.insert(0, self._dtstart)
            exdates: Sequence[datetime.datetime | datetime.date] = self._exdate
            date_only = not isinstance(self._dtstart, datetime.datetime)
            aware = is_aware(self._dtstart) and self._dtstart.tzinfo is not None
            dtstart_fold1: datetime.datetime | None = None

            if aware:
                assert (
                    isinstance(self._dtstart, datetime.datetime)
                    and self._dtstart.tzinfo is not None
                )
                tz = self._dtstart.tzinfo
                dates = [resolve_dst_gap(_anchor_floating(d, tz)) for d in dates]
                exdates = [_anchor_floating(d, tz) for d in exdates]
                if not all(is_aware(d) for d in (*dates, *exdates)):
                    raise TypeError("Cannot mix date and timezone-aware datetime")
                if self._dtstart.fold == 1 and not isinstance(tz, datetime.timezone):
                    dtstart_fold1 = self._dtstart
                key_fn: Callable[[datetime.datetime | datetime.date], Any] = _to_utc_key
                cutoff_key: Any = (
                    to_utc(cutoff)
                    if isinstance(cutoff, datetime.datetime)
                    and cutoff.tzinfo is not None
                    else None
                )
            else:
                if not date_only:
                    dates = [_strip_tz(d) for d in dates]
                    exdates = [_strip_tz(d) for d in exdates]
                key_fn = _identity
                cutoff_key = (
                    cutoff
                    if cutoff is not None
                    and isinstance(cutoff, datetime.datetime) == (not date_only)
                    else None
                )

            excluded = {key_fn(dt) for dt in exdates}
            streams: list[Iterable[tuple[Any, datetime.datetime | datetime.date]]] = []
            for rule in self._rrule:
                if cutoff is not None and isinstance(rule, NativeRuleIterable):
                    src: Iterable[datetime.datetime | datetime.date] = rule.iter_from(
                        cutoff
                    )
                elif (
                    cutoff is not None
                    and isinstance(rule, SeekableIterable)
                    and isinstance(cutoff, datetime.datetime)
                ):
                    src = rule.iter_after(cutoff)
                else:
                    src = rule
                if isinstance(rule, NativeRuleIterable):
                    streams.append((key_fn(dt), dt) for dt in src)
                else:
                    streams.append(
                        (key_fn(n), n)
                        for dt in src
                        if (n := _normalize_legacy(dt, date_only, dtstart_fold1))
                        is not None
                    )

            if dates:
                paired = sorted(((key_fn(dt), dt) for dt in dates), key=_INSTANT_KEY)
                if cutoff_key is not None:
                    paired = paired[
                        bisect.bisect_left(paired, cutoff_key, key=_INSTANT_KEY) :
                    ]
                if paired:
                    streams.append(paired)

            previous: Any = None
            for key, dt in heapq.merge(*streams, key=_INSTANT_KEY):
                if cutoff_key is not None and key < cutoff_key:
                    continue
                if key != previous and key not in excluded:
                    yield dt
                previous = key
        except (TypeError, ValueError, OverflowError) as err:
            raise RecurrenceError(
                f"Error evaluating recurrence rule ({self}): {err!s}"
            ) from err

    def __repr__(self) -> str:
        return f"RulesetIterable(dtstart={self._dtstart}, rrule={[str(r) for r in self._rrule]}, rdate={self._rdate}, exdate={self._exdate})"


def has_occurrence(
    recur: Iterable[datetime.datetime | datetime.date],
    target: datetime.datetime | datetime.date,
) -> bool:
    """Return True if `target` matches an occurrence in `recur`."""
    target_is_dt = isinstance(target, datetime.datetime)
    target_aware = is_aware(target)
    target_tz = target.tzinfo if target_aware else None
    target_key = comparable_in_series(target, target_tz)
    target_date = target.date() if target_is_dt else target

    source: Iterable[datetime.datetime | datetime.date] = (
        recur.iter_after(
            target
            if target_is_dt
            else datetime.datetime.combine(target, datetime.time())
        )
        if isinstance(recur, SeekableIterable)
        else recur
    )
    for occ in source:
        occ_is_dt = isinstance(occ, datetime.datetime)
        if occ_is_dt == target_is_dt and is_aware(occ) == target_aware:
            occ_key = comparable_in_series(occ, target_tz)
            if occ_key == target_key:
                return True
            if occ_key > target_key:
                return False
        elif (occ.date() if occ_is_dt else occ) - target_date > datetime.timedelta(
            days=1
        ):
            return False
    return False
