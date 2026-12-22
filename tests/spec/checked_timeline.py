"""Test-time invariant wrapper around ``SortableItemTimeline`` (``CheckedTimeline``).

Mirrors ``CheckedStore`` in ``invariant_harness.py``: wraps a production
timeline, snapshots its bounded item universe from raw sorted iteration (never
via the range-query methods under test), verifies raw sort order, and checks
every query against the clean-room set-theoretic oracle in
``invariant_timespan.py``.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Sequence

from ical.event import Event
from ical.iter import SortableItemTimeline
from ical.timeline import materialize_timeline
from ical.timespan import Timespan

from .invariant_timespan import (
    Interval,
    QueryKind,
    SpanRelations,
    check_timeline_query,
    check_timeline_window_laws,
)


def _to_utc(
    value: datetime.date | datetime.datetime,
    tzinfo: datetime.tzinfo,
) -> datetime.datetime:
    """Independently normalize a date or datetime into UTC."""
    if not isinstance(value, datetime.datetime):
        dt = datetime.datetime(value.year, value.month, value.day, tzinfo=tzinfo)
    elif value.tzinfo is None:
        dt = value.replace(tzinfo=tzinfo)
    else:
        dt = value
    return dt.astimezone(datetime.UTC)


def _event_interval(event: Event, tzinfo: datetime.tzinfo) -> Interval:
    """Convert an event's start/end into a UTC ``Interval`` independently."""
    return Interval(_to_utc(event.start, tzinfo), _to_utc(event.end, tzinfo))


def _event_id(event: Event, tzinfo: datetime.tzinfo) -> str:
    """Stable content-based identifier (never depends on list position)."""
    interval = _event_interval(event, tzinfo)
    uid = event.uid or ""
    rid = str(event.recurrence_id) if event.recurrence_id else ""
    return (
        f"{uid}@{rid}|{interval.start_utc.isoformat()}|"
        f"{interval.end_utc.isoformat()}|{event.summary or ''}"
    )


class CheckedTimeline:
    """Wrap a ``SortableItemTimeline[Event]`` and check half-open invariants on every query."""

    def __init__(
        self,
        timeline: SortableItemTimeline[Event],
        tzinfo: datetime.tzinfo,
        *,
        horizon_end: datetime.datetime | None = None,
        max_items: int = 500,
        strict: bool = True,
    ) -> None:
        self._timeline = timeline
        self._tzinfo = tzinfo
        self._horizon_end_utc = (
            _to_utc(horizon_end, tzinfo) if horizon_end is not None else None
        )
        self._strict = strict
        self.violations: list[str] = []

        # Snapshot the raw sorted universe without invoking overlapping/included.
        universe: list[tuple[Interval, str]] = []
        truncated_at: datetime.datetime | None = None
        for event in timeline:
            interval = _event_interval(event, tzinfo)
            if (
                self._horizon_end_utc is not None
                and interval.start_utc > self._horizon_end_utc
            ):
                break
            if len(universe) >= max_items:
                truncated_at = interval.start_utc
                break
            universe.append((interval, _event_id(event, tzinfo)))

        # If max_items was hit before horizon_end, shrink horizon strictly before
        # the truncated item's start_utc and drop tied items so universe is exact.
        if truncated_at is not None:
            self._horizon_end_utc = truncated_at - datetime.timedelta(microseconds=1)
            universe = [
                entry
                for entry in universe
                if entry[0].start_utc <= self._horizon_end_utc
            ]

        self.universe: tuple[tuple[Interval, str], ...] = tuple(universe)

        # Verify raw timeline iteration is monotonically sorted by (start_utc, end_utc)
        for prev, curr in zip(self.universe, self.universe[1:], strict=False):
            if prev[0] > curr[0]:
                self._record(
                    [
                        f"raw timeline sort order violated: "
                        f"{prev[1]} ({prev[0]}) > {curr[1]} ({curr[0]})"
                    ]
                )

    def _record(self, violations: list[str]) -> None:
        if not violations:
            return
        self.violations.extend(violations)
        if self._strict:
            raise AssertionError("\n".join(violations))

    def _ids_for(self, events: Sequence[Event]) -> list[str]:
        return [_event_id(ev, self._tzinfo) for ev in events]

    def _check_within_horizon(self, bound_utc: datetime.datetime, label: str) -> None:
        if self._horizon_end_utc is not None and bound_utc > self._horizon_end_utc:
            raise ValueError(
                f"{label} ({bound_utc.isoformat()}) exceeds CheckedTimeline "
                f"horizon ({self._horizon_end_utc.isoformat()})"
            )

    def overlapping(
        self,
        start: datetime.date | datetime.datetime,
        end: datetime.date | datetime.datetime,
    ) -> list[Event]:
        """Run ``timeline.overlapping`` and verify against the clean-room oracle."""
        w_start = _to_utc(start, self._tzinfo)
        w_end = _to_utc(end, self._tzinfo)
        self._check_within_horizon(max(w_start, w_end), "overlapping bound")
        result = list(self._timeline.overlapping(start, end))
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.OVERLAPPING,
                w_start,
                w_end,
                self._ids_for(result),
            )
        )
        return result

    def included(
        self,
        start: datetime.date | datetime.datetime,
        end: datetime.date | datetime.datetime,
    ) -> list[Event]:
        """Run ``timeline.included`` and verify against the clean-room oracle."""
        w_start = _to_utc(start, self._tzinfo)
        w_end = _to_utc(end, self._tzinfo)
        self._check_within_horizon(max(w_start, w_end), "included bound")
        result = list(self._timeline.included(start, end))
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.INCLUDED,
                w_start,
                w_end,
                self._ids_for(result),
            )
        )
        return result

    def on_date(self, day: datetime.date) -> list[Event]:
        """Run ``timeline.on_date`` and verify against ``[day, day + 1d)``."""
        w_start = _to_utc(day, self._tzinfo)
        w_end = _to_utc(day + datetime.timedelta(days=1), self._tzinfo)
        self._check_within_horizon(w_end, "on_date end")
        result = list(self._timeline.on_date(day))
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.ON_DATE,
                w_start,
                w_end,
                self._ids_for(result),
            )
        )
        return result

    def at_instant(self, instant: datetime.date | datetime.datetime) -> list[Event]:
        """Run ``timeline.at_instant`` and verify against singleton membership."""
        t_utc = _to_utc(instant, self._tzinfo)
        self._check_within_horizon(t_utc, "at_instant")
        result = list(self._timeline.at_instant(instant))
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.AT_INSTANT,
                t_utc,
                None,
                self._ids_for(result),
            )
        )
        return result

    def start_after(self, instant: datetime.date | datetime.datetime) -> list[Event]:
        """Run ``timeline.start_after`` (bounded to horizon if set) and verify."""
        t_utc = _to_utc(instant, self._tzinfo)
        result: list[Event] = []
        for ev in self._timeline.start_after(instant):
            if (
                self._horizon_end_utc is not None
                and _event_interval(ev, self._tzinfo).start_utc > self._horizon_end_utc
            ):
                break
            result.append(ev)
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.START_AFTER,
                t_utc,
                None,
                self._ids_for(result),
            )
        )
        return result

    def active_after(self, instant: datetime.date | datetime.datetime) -> list[Event]:
        """Run ``timeline.active_after`` (bounded to horizon if set) and verify."""
        t_utc = _to_utc(instant, self._tzinfo)
        result: list[Event] = []
        for ev in self._timeline.active_after(instant):
            if (
                self._horizon_end_utc is not None
                and _event_interval(ev, self._tzinfo).start_utc > self._horizon_end_utc
            ):
                break
            result.append(ev)
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.ACTIVE_AFTER,
                t_utc,
                None,
                self._ids_for(result),
            )
        )
        return result

    def materialize(
        self,
        start: datetime.date | datetime.datetime,
        stop: datetime.date | datetime.datetime | None = None,
    ) -> list[Event]:
        """Run ``materialize_timeline`` and verify against the clean-room oracle."""
        w_start = _to_utc(start, self._tzinfo)
        w_end = _to_utc(stop, self._tzinfo) if stop is not None else None
        if w_end is not None:
            self._check_within_horizon(max(w_start, w_end), "materialize stop")
            mat = materialize_timeline(self._timeline, start, stop=stop)
            result = list(mat)
        else:
            mat = materialize_timeline(
                self._timeline,
                start,
                max_number_of_events=len(self.universe) + 1,
            )
            result = list(mat)
            if self._horizon_end_utc is not None:
                result = [
                    ev
                    for ev in result
                    if _event_interval(ev, self._tzinfo).start_utc
                    <= self._horizon_end_utc
                ]
        self._record(
            check_timeline_query(
                self.universe,
                QueryKind.MATERIALIZE,
                w_start,
                w_end,
                self._ids_for(result),
            )
        )
        return result

    def sweep_boundary_queries(
        self,
        extra_points: Iterable[datetime.datetime] = (),
        *,
        max_points: int = 8,
    ) -> list[str]:
        """Derive boundary points from the timeline's own items and sweep queries.

        Probes empty windows ``[t, t)``, inverted windows ``[t, t - 1s)``,
        right-touching windows ``[t - 1h, t)``, left-touching windows ``[t, t + 1h)``,
        adjacent ``on_date`` queries, ``included``, ``at_instant``,
        ``start_after``, ``active_after``, and ``materialize_timeline``,
        then checks all 5 cross-query algebraic laws.
        """
        points_set: set[datetime.datetime] = set()
        for pt in extra_points:
            pt_utc = _to_utc(pt, self._tzinfo)
            if self._horizon_end_utc is None or pt_utc < self._horizon_end_utc:
                points_set.add(pt_utc)

        zero_points: dict[datetime.datetime, list[str]] = {}
        for interval, item_id in self.universe:
            if (
                self._horizon_end_utc is not None
                and interval.end_utc >= self._horizon_end_utc
            ):
                continue
            points_set.add(interval.start_utc)
            points_set.add(interval.end_utc)
            if interval.is_zero_duration:
                zero_points.setdefault(interval.start_utc, []).append(item_id)

        points = sorted(points_set)[:max_points]
        if not points:
            return list(self.violations)

        overlapping_map: dict[
            tuple[datetime.datetime, datetime.datetime], list[str]
        ] = {}
        included_map: dict[tuple[datetime.datetime, datetime.datetime], list[str]] = {}
        at_instant_map: dict[datetime.datetime, list[str]] = {}

        one_sec = datetime.timedelta(seconds=1)
        one_hour = datetime.timedelta(hours=1)

        for t in points:
            at_instant_map[t] = self._ids_for(self.at_instant(t))
            self.start_after(t)
            self.active_after(t)

            # Empty [t, t) and inverted [t, t - 1s)
            for w_end in (t, t - one_sec):
                overlapping_map[(t, w_end)] = self._ids_for(self.overlapping(t, w_end))
                included_map[(t, w_end)] = self._ids_for(self.included(t, w_end))
                self.materialize(t, stop=w_end)

            # Right-touching [t - 1h, t) and left-touching [t, t + 1h)
            for w_start, w_end in ((t - one_hour, t), (t, t + one_hour)):
                if self._horizon_end_utc is not None and w_end > self._horizon_end_utc:
                    continue
                overlapping_map[(w_start, w_end)] = self._ids_for(
                    self.overlapping(w_start, w_end)
                )
                included_map[(w_start, w_end)] = self._ids_for(
                    self.included(w_start, w_end)
                )
                self.materialize(w_start, stop=w_end)

            # Adjacent day on_date checks for local midnight boundaries
            day = t.astimezone(self._tzinfo).date()
            for d in (day - datetime.timedelta(days=1), day):
                d_end_utc = _to_utc(d + datetime.timedelta(days=1), self._tzinfo)
                if (
                    self._horizon_end_utc is not None
                    and d_end_utc > self._horizon_end_utc
                ):
                    continue
                self.on_date(d)

        # Pairwise windows between boundary points for split-additivity & monotonicity
        for i, a in enumerate(points):
            for b in points[i + 1 :]:
                if self._horizon_end_utc is not None and b > self._horizon_end_utc:
                    continue
                overlapping_map[(a, b)] = self._ids_for(self.overlapping(a, b))
                included_map[(a, b)] = self._ids_for(self.included(a, b))

        law_violations = check_timeline_window_laws(
            overlapping_map,
            included_map,
            at_instant_map,
            zero_points,
        )
        self._record(law_violations)
        return list(self.violations)


def timespan_relations(a: Timespan, b: Timespan) -> SpanRelations:
    """Evaluate all 5 pairwise predicates on two production ``Timespan`` objects."""
    return SpanRelations(
        intersects=a.intersects(b),
        includes=a.includes(b),
        is_included_in=a.is_included_in(b),
        starts_within=a.starts_within(b),
        ends_within=a.ends_within(b),
    )
