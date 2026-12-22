"""Exhaustive, lattice, and BFS invariant verification for Timespan & Timeline (#768)."""

from __future__ import annotations

import datetime
import zoneinfo
from collections import deque
from typing import Any

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.timespan import Timespan
from ical.types import Period

from .checked_timeline import CheckedTimeline, timespan_relations
from .ical_bridge import ICAL_ERROR_TYPES, IcalStoreBackend, make_checked_ical_store
from .invariant_timespan import (
    Interval,
    QueryKind,
    SpanRelations,
    check_timeline_query,
    check_timeline_window_laws,
    check_timespan_pair,
    check_timespan_triple,
)
from .oracle.policy import StoreError
from .oracle.store import ReferenceStore
from .test_ical_compliance import (
    _BFS_SEEDS,
    ICAL_POLICY,
    _apply_bfs_action,
    _bfs_actions,
    _bfs_state_sig,
    _BfsAction,
)

UTC = datetime.UTC
LA = zoneinfo.ZoneInfo("America/Los_Angeles")
NY = zoneinfo.ZoneInfo("America/New_York")

_LATTICE_TIMES = tuple(
    datetime.datetime(2025, 5, 1, hour, 0, tzinfo=UTC) for hour in range(5)
)


def _all_lattice_spans() -> list[tuple[Interval, Timespan]]:
    """All 25 intervals on a 5-point lattice: normal, zero-duration, and inverted."""
    return [
        (Interval(s, e), Timespan(s, e)) for s in _LATTICE_TIMES for e in _LATTICE_TIMES
    ]


# ---------------------------------------------------------------------------
# Canary tests: confirm every clean-room checker catches deliberate violations
# ---------------------------------------------------------------------------


def test_invariant_canary_catches_broken_timespan_predicates() -> None:
    """Deliberately buggy predicate results must be flagged by check_timespan_pair."""
    a = Interval(_LATTICE_TIMES[0], _LATTICE_TIMES[2])
    b = Interval(_LATTICE_TIMES[2], _LATTICE_TIMES[2])
    buggy_ab = SpanRelations(
        intersects=True,  # Bug: zero-duration at exclusive end
        includes=False,
        is_included_in=False,
        starts_within=False,
        ends_within=False,
    )
    buggy_ba = SpanRelations(
        intersects=True,
        includes=False,
        is_included_in=True,  # Bug: not converse of a.includes(b)
        starts_within=False,
        ends_within=True,  # Bug: zero-duration at exclusive end
    )
    violations = check_timespan_pair(a, b, buggy_ab, buggy_ba)
    assert any("intersects mismatch" in v for v in violations)

    violations_rev = check_timespan_pair(b, a, buggy_ba, buggy_ab)
    assert any("not converse" in v for v in violations_rev)
    assert any("ends_within mismatch" in v for v in violations_rev)


def test_invariant_canary_catches_non_transitive_includes() -> None:
    """check_timespan_triple must flag broken transitivity."""
    a = Interval(_LATTICE_TIMES[0], _LATTICE_TIMES[4])
    b = Interval(_LATTICE_TIMES[1], _LATTICE_TIMES[3])
    c = Interval(_LATTICE_TIMES[2], _LATTICE_TIMES[2])
    violations = check_timespan_triple(
        a, b, c, a_includes_b=True, b_includes_c=True, a_includes_c=False
    )
    assert any("not transitive" in v for v in violations)


def test_invariant_canary_catches_broken_timeline_query_and_laws() -> None:
    """check_timeline_query and check_timeline_window_laws must catch all 5 laws."""
    t0, t1, t2, t3 = _LATTICE_TIMES[:4]
    universe = [(Interval(t2, t2), "z2"), (Interval(t0, t3), "long")]
    q_violations = check_timeline_query(
        universe, QueryKind.OVERLAPPING, t0, t2, ["z2", "long"]
    )
    assert any("mismatch" in v for v in q_violations)

    # Trigger all 5 window laws at once:
    # 1. Empty window returns ["long"]
    # 2. Containment: included(t0, t2) has "extra" not in overlapping(t0, t2)
    # 3. Split additivity + zero-duration leak: z2 leaked into [t0, t2)
    # 4. Monotonicity: [t1, t2) has "only_inner" missing from [t0, t3)
    # 5. Point-window consistency: at_instant(t1) has "inst_missing" not in [t0, t2)
    law_violations = check_timeline_window_laws(
        overlapping_map={
            (t1, t1): ["long"],
            (t0, t2): ["z2", "long"],
            (t2, t3): ["long"],
            (t0, t3): ["z2", "long"],
            (t1, t2): ["only_inner", "long"],
        },
        included_map={
            (t0, t2): ["extra"],
            (t0, t3): [],
        },
        at_instant_map={t1: ["inst_missing"]},
        zero_duration_points={t2: ["z2"]},
    )
    assert any("empty/inverted" in v for v in law_violations)
    assert any("containment violated" in v for v in law_violations)
    assert any("leaked into left window" in v for v in law_violations)
    assert any("missing from right window" in v for v in law_violations)
    assert any("monotonicity violated" in v for v in law_violations)
    assert any("point-window consistency violated" in v for v in law_violations)


def test_checked_timeline_canary_strict_mode_and_anonymous_events() -> None:
    """CheckedTimeline handles uid=None events cleanly and enforces horizon bounds."""
    cal = Calendar(
        events=[
            Event(summary="Anon A", start=_LATTICE_TIMES[0], end=_LATTICE_TIMES[1]),
            Event(summary="Anon B", start=_LATTICE_TIMES[2], end=_LATTICE_TIMES[3]),
        ]
    )
    checked = CheckedTimeline(
        cal.timeline_tz(UTC), UTC, horizon_end=_LATTICE_TIMES[3], strict=True
    )
    assert len(checked.overlapping(_LATTICE_TIMES[1], _LATTICE_TIMES[3])) == 1
    with pytest.raises(ValueError, match="exceeds CheckedTimeline horizon"):
        checked.overlapping(_LATTICE_TIMES[0], _LATTICE_TIMES[4])


# ---------------------------------------------------------------------------
# Exhaustive Timespan lattice verification (625 pairs + all 25^3 triples)
# ---------------------------------------------------------------------------


def test_timespan_exhaustive_lattice_pairs() -> None:
    """Verify every (a, b) pair on the 5-point lattice (normal, zero, inverted)."""
    spans = _all_lattice_spans()
    violations: list[str] = []
    for a_int, a_ts in spans:
        for b_int, b_ts in spans:
            ab = timespan_relations(a_ts, b_ts)
            ba = timespan_relations(b_ts, a_ts)
            violations.extend(check_timespan_pair(a_int, b_int, ab, ba))
    assert not violations, (
        f"Found {len(violations)} Timespan lattice violations:\n"
        + "\n".join(violations[:20])
    )


def test_timespan_includes_transitivity_lattice() -> None:
    """Verify transitivity of Timespan.includes across all 25^3 lattice triples."""
    spans = _all_lattice_spans()
    violations: list[str] = []
    for a_int, a_ts in spans:
        for b_int, b_ts in spans:
            ab = a_ts.includes(b_ts)
            if not ab:
                continue
            for c_int, c_ts in spans:
                bc = b_ts.includes(c_ts)
                if not bc:
                    continue
                violations.extend(
                    check_timespan_triple(
                        a_int,
                        b_int,
                        c_int,
                        a_includes_b=ab,
                        b_includes_c=bc,
                        a_includes_c=a_ts.includes(c_ts),
                    )
                )
    assert not violations, "\n".join(violations[:20])


# ---------------------------------------------------------------------------
# Exhaustive CheckedTimeline verification on a boundary-dense calendar
# ---------------------------------------------------------------------------


def _build_boundary_calendar() -> Calendar:
    """Build a calendar mixing normal, zero-duration, touching, and inverted events."""
    return Calendar(
        events=[
            Event(
                uid="normal-0-2",
                summary="Normal 00-02",
                start=_LATTICE_TIMES[0],
                end=_LATTICE_TIMES[2],
            ),
            Event(
                uid="touching-2-4",
                summary="Touching 02-04",
                start=_LATTICE_TIMES[2],
                end=_LATTICE_TIMES[4],
            ),
            Event(
                uid="zero-at-0",
                summary="Zero at 00",
                start=_LATTICE_TIMES[0],
            ),
            Event(
                uid="zero-at-2",
                summary="Zero at 02",
                start=_LATTICE_TIMES[2],
            ),
            Event(
                uid="zero-at-4",
                summary="Zero at 04",
                start=_LATTICE_TIMES[4],
            ),
            Event(
                uid="inverted-3-1",
                summary="Inverted 03-01",
                start=_LATTICE_TIMES[3],
                end=_LATTICE_TIMES[1],
            ),
        ]
    )


def test_checked_timeline_exhaustive_lattice_windows() -> None:
    """Exhaustively query all (start, end) lattice pairs through CheckedTimeline."""
    cal = _build_boundary_calendar()
    checked = CheckedTimeline(cal.timeline_tz(UTC), UTC, strict=False)

    for w_start in _LATTICE_TIMES:
        checked.at_instant(w_start)
        checked.start_after(w_start)
        checked.active_after(w_start)
        checked.materialize(w_start, stop=None)
        for w_end in _LATTICE_TIMES:
            checked.overlapping(w_start, w_end)
            checked.included(w_start, w_end)
            checked.materialize(w_start, stop=w_end)

    checked.sweep_boundary_queries(extra_points=_LATTICE_TIMES)
    assert not checked.violations, (
        f"Found {len(checked.violations)} CheckedTimeline violations:\n"
        + "\n".join(checked.violations[:20])
    )


def test_checked_timeline_dst_fallback_and_midnight_zero_duration() -> None:
    """Verify zero-duration midnight and DST fall-back inverted query windows (#768)."""
    cal = Calendar(
        events=[
            Event(
                uid="midnight-nov6",
                summary="Midnight Nov 6 (zero-duration)",
                start=datetime.datetime(2023, 11, 6, 0, 0, tzinfo=UTC),
            ),
            Event(
                uid="all-day-nov5",
                summary="All-day Nov 5",
                start=datetime.date(2023, 11, 5),
                end=datetime.date(2023, 11, 6),
            ),
        ]
    )
    checked_utc = CheckedTimeline(cal.timeline_tz(UTC), UTC, strict=False)
    checked_utc.on_date(datetime.date(2023, 11, 5))
    checked_utc.on_date(datetime.date(2023, 11, 6))
    checked_utc.overlapping(
        datetime.datetime(2023, 11, 5, 12, 0, tzinfo=UTC),
        datetime.datetime(2023, 11, 5, 12, 0, tzinfo=UTC),
    )

    # Inverted window caused by omitting fold=1 across America/Los_Angeles fall-back
    checked_la = CheckedTimeline(cal.timeline_tz(LA), LA, strict=False)
    checked_la.overlapping(
        datetime.datetime(2023, 11, 5, 1, 55, tzinfo=LA, fold=0),
        datetime.datetime(2023, 11, 5, 1, 20, tzinfo=LA, fold=0),
    )
    checked_la.included(
        datetime.datetime(2023, 11, 5, 1, 55, tzinfo=LA, fold=0),
        datetime.datetime(2023, 11, 5, 1, 20, tzinfo=LA, fold=0),
    )

    all_violations = [*checked_utc.violations, *checked_la.violations]
    assert not all_violations, "\n".join(all_violations)


# ---------------------------------------------------------------------------
# BFS state-space exploration with CheckedTimeline wrapping every reached state
# ---------------------------------------------------------------------------


_TIMELINE_BFS_SEEDS: dict[str, list[dict[str, Any]]] = {
    **{
        k: v
        for k, v in _BFS_SEEDS.items()
        if any(c.get("type", "VEVENT") == "VEVENT" for c in v)
    },
    "zero_duration_midnight": [
        {
            "type": "VEVENT",
            "uid": "zd-1",
            "dtstart": "2026-04-01T00:00:00Z",
            "rrule": "FREQ=DAILY;COUNT=4",
            "summary": "Midnight Instant",
            "sequence": 0,
            "dtstamp": "2026-03-01T00:00:00Z",
        }
    ],
}


@pytest.mark.parametrize(
    ("seed_name", "seed"),
    list(_TIMELINE_BFS_SEEDS.items()),
    ids=list(_TIMELINE_BFS_SEEDS.keys()),
)
def test_bfs_states_satisfy_timeline_half_open_invariants(
    seed_name: str, seed: list[dict[str, Any]]
) -> None:
    """Wrap every BFS-reached calendar in CheckedTimeline (UTC & NY) and sweep queries."""
    max_depth = 2
    max_states = 8
    queue: deque[list[_BfsAction]] = deque([[]])
    visited: set[tuple[Any, ...]] = set()
    states_explored = 0
    violations: list[str] = []

    while queue and states_explored < max_states:
        trace = queue.popleft()
        oracle = ReferenceStore(seed, policy=ICAL_POLICY)
        backend = make_checked_ical_store(seed, strict=False)
        o_to_b: dict[str, str] = {}
        ok = True
        for step_action in trace:
            o_uids_before = {c["uid"] for c in oracle.components if "uid" in c}
            b_uids_before = {c["uid"] for c in backend.components if "uid" in c}
            o_ok, _ = _apply_bfs_action(oracle, step_action, (StoreError,), {})
            b_ok, _ = _apply_bfs_action(backend, step_action, ICAL_ERROR_TYPES, o_to_b)
            if not o_ok or not b_ok:
                ok = False
                break
            o_new = {c["uid"] for c in oracle.components if "uid" in c} - o_uids_before
            b_new = {c["uid"] for c in backend.components if "uid" in c} - b_uids_before
            if len(o_new) == 1 and len(b_new) == 1:
                o_to_b[next(iter(o_new))] = next(iter(b_new))
        if not ok:
            continue

        sig = _bfs_state_sig(oracle)
        if sig in visited:
            continue
        visited.add(sig)
        states_explored += 1

        assert isinstance(backend.backend, IcalStoreBackend)
        cal = backend.backend.calendar
        if cal.events:
            for tz_name, tz in (("UTC", UTC), ("America/New_York", NY)):
                first_ev = next(iter(cal.timeline_tz(tz)), None)
                if first_ev is None:
                    continue
                horizon_end = first_ev.timespan_of(tz).start_utc + datetime.timedelta(
                    days=30
                )
                checked = CheckedTimeline(
                    cal.timeline_tz(tz),
                    tz,
                    horizon_end=horizon_end,
                    max_items=60,
                    strict=False,
                )
                state_violations = checked.sweep_boundary_queries(max_points=6)
                if state_violations:
                    violations.append(
                        f"{seed_name} [{tz_name}] trace={trace}: {state_violations[0]} "
                        f"(+{len(state_violations) - 1} more)"
                    )

        if len(trace) < max_depth:
            for action in _bfs_actions(oracle, len(trace) + 1):
                queue.append([*trace, action])

    assert states_explored >= 1
    assert not violations, (
        f"Found timeline invariant violations in {len(violations)} BFS states:\n"
        + "\n".join(violations[:10])
    )


# ---------------------------------------------------------------------------
# DST fall-back DTSTART/DTEND non-inversion invariants (#769)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tzid", "start_ics", "end_ics", "expected_duration"),
    [
        pytest.param(
            "America/Los_Angeles",
            "20231105T014500",
            "20231105T011500",
            datetime.timedelta(minutes=30),
            id="america-los-angeles-30m",
        ),
        pytest.param(
            "America/New_York",
            "20231105T014500",
            "20231105T011500",
            datetime.timedelta(minutes=30),
            id="america-new-york-30m",
        ),
        pytest.param(
            "Europe/London",
            "20231029T014500",
            "20231029T011500",
            datetime.timedelta(minutes=30),
            id="europe-london-30m",
        ),
        pytest.param(
            "Australia/Sydney",
            "20240407T024500",
            "20240407T021500",
            datetime.timedelta(minutes=30),
            id="australia-sydney-30m",
        ),
    ],
)
def test_dst_fallback_parse_roundtrip_and_timeline_non_inversion(
    tzid: str,
    start_ics: str,
    end_ics: str,
    expected_duration: datetime.timedelta,
) -> None:
    """Parsed VEVENT/VTODO/Period straddling DST fall-back disambiguates end to fold=1."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:fallback-ev@example.com\r\n"
        "SUMMARY:Fall-Back Event\r\n"
        f"DTSTART;TZID={tzid}:{start_ics}\r\n"
        f"DTEND;TZID={tzid}:{end_ics}\r\n"
        f"RDATE;VALUE=PERIOD;TZID={tzid}:{start_ics}/{end_ics}\r\n"
        "DTSTAMP:20231101T000000Z\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:fallback-todo@example.com\r\n"
        "SUMMARY:Fall-Back Todo\r\n"
        f"DTSTART;TZID={tzid}:{start_ics}\r\n"
        f"DUE;TZID={tzid}:{end_ics}\r\n"
        "DTSTAMP:20231101T000000Z\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    tz = zoneinfo.ZoneInfo(tzid)

    # 1. Event disambiguates DTEND to fold=1 with positive elapsed duration
    ev = cal.events[0]
    assert isinstance(ev.dtstart, datetime.datetime)
    assert isinstance(ev.dtend, datetime.datetime)
    assert ev.dtstart.fold == 0
    assert ev.dtend.fold == 1
    assert ev.computed_duration == expected_duration
    assert ev.timespan_of(tz).duration == expected_duration

    # 2. Period in RDATE disambiguates end to fold=1
    period = ev.rdate[0]
    assert isinstance(period, Period)
    assert period.end is not None
    assert period.start.fold == 0
    assert period.end.fold == 1
    assert (
        period.end.astimezone(UTC) - period.start.astimezone(UTC) == expected_duration
    )

    # 3. Todo disambiguates DUE to fold=1 and preserves DTSTART
    todo = cal.todos[0]
    assert isinstance(todo.dtstart, datetime.datetime)
    assert isinstance(todo.due, datetime.datetime)
    assert todo.dtstart.fold == 0
    assert todo.due.fold == 1
    assert todo.dtstart == ev.dtstart
    assert todo.computed_duration == expected_duration

    # 4. ICS round-trip preserves exact UTC instants for Event, Todo, and Period
    rt_cal = IcsCalendarStream.calendar_from_ics(IcsCalendarStream.calendar_to_ics(cal))
    rt_ev = rt_cal.events[0]
    rt_todo = rt_cal.todos[0]
    assert isinstance(rt_ev.dtstart, datetime.datetime)
    assert isinstance(rt_ev.dtend, datetime.datetime)
    assert rt_ev.dtstart.astimezone(UTC) == ev.dtstart.astimezone(UTC)
    assert rt_ev.dtend.astimezone(UTC) == ev.dtend.astimezone(UTC)
    assert rt_ev.computed_duration == expected_duration
    assert isinstance(rt_todo.dtstart, datetime.datetime)
    assert isinstance(rt_todo.due, datetime.datetime)
    assert rt_todo.dtstart.astimezone(UTC) == todo.dtstart.astimezone(UTC)
    assert rt_todo.due.astimezone(UTC) == todo.due.astimezone(UTC)
    assert rt_todo.computed_duration == expected_duration

    # 5. CheckedTimeline queries across the fall-back boundary satisfy all laws
    checked = CheckedTimeline(cal.timeline_tz(tz), tz, strict=True)
    midpoint_utc = ev.dtstart.astimezone(UTC) + expected_duration / 2
    assert len(checked.at_instant(midpoint_utc)) >= 1
    assert not checked.sweep_boundary_queries(
        extra_points=[
            ev.dtstart.astimezone(UTC),
            midpoint_utc,
            ev.dtend.astimezone(UTC),
        ]
    )


def test_dst_fallback_custom_vtimezone_disambiguates_end() -> None:
    """Custom VTIMEZONE (IcsTimezoneInfo) also disambiguates fall-back DTEND to fold=1."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VTIMEZONE\r\n"
        "TZID:Custom/FallBack\r\n"
        "BEGIN:DAYLIGHT\r\n"
        "DTSTART:20230312T020000\r\n"
        "TZOFFSETFROM:-0800\r\n"
        "TZOFFSETTO:-0700\r\n"
        "END:DAYLIGHT\r\n"
        "BEGIN:STANDARD\r\n"
        "DTSTART:20231105T020000\r\n"
        "TZOFFSETFROM:-0700\r\n"
        "TZOFFSETTO:-0800\r\n"
        "END:STANDARD\r\n"
        "END:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:custom-vtz@example.com\r\n"
        "SUMMARY:Custom VTZ Fall-Back\r\n"
        "DTSTART;TZID=Custom/FallBack:20231105T014500\r\n"
        "DTEND;TZID=Custom/FallBack:20231105T011500\r\n"
        "DTSTAMP:20231101T000000Z\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    ev = cal.events[0]
    assert isinstance(ev.dtstart, datetime.datetime)
    assert isinstance(ev.dtend, datetime.datetime)
    assert ev.dtstart.fold == 0
    assert ev.dtend.fold == 1
    assert ev.computed_duration == datetime.timedelta(minutes=30)


def test_dst_fallback_does_not_mask_genuinely_inverted_or_zero_duration() -> None:
    """Disambiguation only applies when fold=1 changes offset and resolves inversion."""
    # 1. Genuinely inverted outside a fold hour -> stays fold=0 (not masked)
    non_fold = Event(
        summary="Inverted non-fold",
        start=datetime.datetime(2023, 11, 5, 10, 0, tzinfo=LA),
        end=datetime.datetime(2023, 11, 5, 9, 0, tzinfo=LA),
    )
    assert isinstance(non_fold.dtend, datetime.datetime)
    assert non_fold.dtend.fold == 0
    assert non_fold.computed_duration == datetime.timedelta(hours=-1)

    # 2. End in fold hour but still earlier than start even with fold=1 -> stays fold=0
    still_earlier = Event(
        summary="Still inverted even with fold=1",
        start=datetime.datetime(2023, 11, 5, 3, 0, tzinfo=LA),
        end=datetime.datetime(2023, 11, 5, 1, 15, tzinfo=LA),
    )
    assert isinstance(still_earlier.dtend, datetime.datetime)
    assert still_earlier.dtend.fold == 0
    assert still_earlier.computed_duration < datetime.timedelta(0)

    # 3. Equal ambiguous start/end -> stays zero-duration fold=0 per RFC 5545 §3.3.5
    zero_dur = Event(
        summary="Zero-duration in fold",
        start=datetime.datetime(2023, 11, 5, 1, 30, tzinfo=LA, fold=0),
        end=datetime.datetime(2023, 11, 5, 1, 30, tzinfo=LA, fold=0),
    )
    assert isinstance(zero_dur.dtend, datetime.datetime)
    assert zero_dur.dtend.fold == 0
    assert zero_dur.computed_duration == datetime.timedelta(0)
