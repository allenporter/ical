"""Lazy append-only stream caching and transition timelines."""

from __future__ import annotations

import bisect
import datetime
import operator
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, Protocol, Self, TypeVar


class _SupportsLt(Protocol):
    """Structural protocol for values ordered with `<`."""

    def __lt__(self, other: Self, /) -> bool: ...


T = TypeVar("T")
_ComparableT = TypeVar("_ComparableT", bound=_SupportsLt)


class _CacheLimitExceeded(Exception):
    """Raised when a capped `LazyCachedIterable` would have to store another item.

    Attributes:
        cached_count: Number of items already stored in the cache.
        next_item: The first source item that did not fit, when one was pulled.
        remaining: The rest of the in-flight source iterator, when available.
            It is `None` when the overflow happened in another iterator, so the
            caller can only re-read the source from `cached_count` onward.
    """

    def __init__(
        self,
        cached_count: int,
        next_item: Any = None,
        remaining: Iterator[Any] | None = None,
    ) -> None:
        super().__init__(cached_count)
        self.cached_count = cached_count
        self.next_item = next_item
        self.remaining = remaining


class LazyCachedIterable(Iterable[_ComparableT]):
    """A lazily materialized, append-only cached stream over an underlying iterable.

    Iterating over this object yields previously cached values first, and
    advances the underlying iterator only when new values are requested.
    The internal `_cache` list is a gapless, contiguous prefix of the
    underlying stream, allowing multiple independent iterations to share the
    same materialized items.

    Threading model:
    - Instances may be shared across threads (e.g. via `_RECURRENCE_CACHE` or
      shared `Timezone` instances).
    - `_cache` is strictly append-only; already-materialized items at
      `idx < len(_cache)` are read without locking.
    - Advancing the underlying generator `_iter` and appending to `_cache`
      is serialized by `_lock`. The lock is never held across `yield` so
      paused or abandoned iterators do not block other threads or deadlock.
    - With `max_items` set, the cache stores at most that many items. Pulling
      one item more raises `_CacheLimitExceeded` carrying that item and the
      rest of the in-flight source iterator, and drops the source iterator so
      nothing is pinned. The cache is then overflowed: any later request past
      the cached prefix raises `_CacheLimitExceeded` with `remaining=None`,
      and the caller is expected to bypass the cache and re-read the source.
    """

    def __init__(
        self, source: Iterable[_ComparableT], *, max_items: int | None = None
    ) -> None:
        """Initialize LazyCachedIterable.

        Args:
            source: The underlying iterable to consume and cache lazily.
            max_items: Maximum number of items to keep in the cache. When
                reached, further items raise `_CacheLimitExceeded` instead of
                being stored.
        """
        self._source = source
        self._max_items = max_items
        self._cache: list[_ComparableT] = []
        self._iter: Iterator[_ComparableT] | None = None
        self._exhausted = False
        self._overflowed = False
        self._error: Exception | None = None
        self._lock = threading.Lock()

    def _advance_locked(self) -> bool:
        """Advance the underlying iterator by one item while holding `self._lock`."""
        if self._overflowed:
            raise _CacheLimitExceeded(len(self._cache))
        if self._iter is None:
            self._iter = iter(self._source)
        try:
            val = next(self._iter)
        except StopIteration:
            self._exhausted = True
            self._iter = None
            return False
        except Exception as err:
            self._error = err
            self._exhausted = True
            self._iter = None
            raise
        if self._max_items is not None and len(self._cache) >= self._max_items:
            self._overflowed = True
            remaining = self._iter
            self._iter = None
            raise _CacheLimitExceeded(len(self._cache), val, remaining)
        self._cache.append(val)
        return True

    def extend_through(
        self, predicate: Callable[[_ComparableT], bool]
    ) -> Sequence[_ComparableT]:
        """Advance the iterator until predicate(last_item) is false or exhausted.

        Returns the materialized prefix as a read-only sequence.
        """
        if not self._exhausted and (not self._cache or predicate(self._cache[-1])):
            with self._lock:
                while not self._exhausted and (
                    not self._cache or predicate(self._cache[-1])
                ):
                    if not self._advance_locked():
                        break
        if self._error is not None and (not self._cache or predicate(self._cache[-1])):
            raise self._error
        return self._cache

    def __iter__(self) -> Iterator[_ComparableT]:
        """Return an iterator over the cached values, advancing as needed."""
        return self._iter_from_index(0)

    def _iter_from_index(self, idx: int) -> Iterator[_ComparableT]:
        """Yield cached and newly generated items starting at `idx`."""
        while True:
            if idx < len(self._cache):
                yield self._cache[idx]
                idx += 1
                continue
            with self._lock:
                if idx < len(self._cache):
                    val = self._cache[idx]
                elif self._error is not None:
                    raise self._error
                elif self._exhausted:
                    return
                else:
                    if not self._advance_locked():
                        return
                    val = self._cache[idx]
            yield val
            idx += 1

    def iter_from(self, cutoff: _ComparableT) -> Iterator[_ComparableT]:
        """Return an iterator over values starting from the first item >= cutoff."""
        items = self.extend_through(lambda item: item < cutoff)
        idx = bisect.bisect_left(items, cutoff, hi=len(items))
        return self._iter_from_index(idx)

    def copy_empty(self) -> Self:
        """Return an independent copy with an empty cache."""
        return type(self)(self._source, max_items=self._max_items)

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        """Return an independent copy with an empty cache."""
        return self.copy_empty()


_TRANSITION_ONSET_KEY = operator.itemgetter(0)


class CachedTransitionTimeline(Iterable[T]):
    """A lazily materialized timeline over sorted `(onset, item)` transitions.

    Given a re-iterable source of sorted `(onset, item)` pairs, each item is
    active from its own `onset` until the next transition's `onset`
    (`[onset_i, onset_{i+1})`). Transitions are materialized lazily and
    appended to a cache only as far as the highest value queried so far, so an
    unbounded recurrence (such as a timezone observance rule starting in year
    1601) is expanded once instead of on every lookup. The source must be
    re-iterable, since a fresh iterator is taken from it after a deep copy.
    """

    def __init__(
        self,
        transitions: Iterable[tuple[datetime.datetime | datetime.date, T]],
    ) -> None:
        """Initialize CachedTransitionTimeline with a sorted transition source."""
        self._cached: LazyCachedIterable[
            tuple[datetime.datetime | datetime.date, T]
        ] = LazyCachedIterable(transitions)

    def __iter__(self) -> Iterator[T]:
        """Yield transition items in chronological onset order."""
        for _, item in self._cached:
            yield item

    def active_at(self, value: datetime.datetime | datetime.date) -> T | None:
        """Return the item active at `value` (latest onset <= value)."""
        # Extend the cache only when the request reaches past what has already
        # been materialized; the iterator is append-only and never restarted.
        items = self._cached.extend_through(lambda item: item[0] <= value)
        index = bisect.bisect_right(
            items, value, hi=len(items), key=_TRANSITION_ONSET_KEY
        )
        if index == 0:
            return None
        return items[index - 1][1]

    def overlapping(
        self,
        start: datetime.datetime | datetime.date,
        end: datetime.datetime | datetime.date,
    ) -> list[T]:
        """Return items active at any point during `[start, end)`.

        The end bound is exclusive (matching :meth:`SortableItemTimeline.overlapping`).
        Includes the transition already active at `start` (if any) followed by
        all transitions whose onset falls in `(start, end)`.
        """
        if start >= end:
            return []
        items = self._cached.extend_through(lambda item: item[0] < end)
        n = len(items)
        hi = bisect.bisect_left(items, end, hi=n, key=_TRANSITION_ONSET_KEY)
        if hi == 0:
            return []
        lo_after = bisect.bisect_right(items, start, hi=hi, key=_TRANSITION_ONSET_KEY)
        first_idx = max(0, lo_after - 1)
        return [items[idx][1] for idx in range(first_idx, hi)]

    def __deepcopy__(self, memo: dict[int, Any]) -> CachedTransitionTimeline[T]:
        """Return an independent copy with an empty cache.

        `dateutil.rrule` iterators hold non-copyable thread locks, so the
        source is not deep-copied. It is re-iterable and shared, and the copy
        takes its own fresh iterator and rebuilds its cache lazily.
        """
        clone = type(self).__new__(type(self))
        clone._cached = self._cached.copy_empty()
        return clone
