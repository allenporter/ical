"""Self-tests (canaries) for the clean-room Timespan & Timeline algebraic checker (`checks/timespan.py`)."""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.event import Event

from ..checked_timeline import CheckedTimeline
from ..checks.timespan import (
    Interval,
    QueryKind,
    SpanRelations,
    check_timeline_query,
    check_timeline_window_laws,
    check_timespan_pair,
    check_timespan_triple,
)

_LATTICE_TIMES = tuple(
    datetime.datetime(2025, 5, 1, hour, 0, tzinfo=datetime.UTC) for hour in range(5)
)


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
        cal.timeline_tz(datetime.UTC),
        datetime.UTC,
        horizon_end=_LATTICE_TIMES[3],
        strict=True,
    )
    assert len(checked.overlapping(_LATTICE_TIMES[1], _LATTICE_TIMES[3])) == 1
    with pytest.raises(ValueError, match="exceeds CheckedTimeline horizon"):
        checked.overlapping(_LATTICE_TIMES[0], _LATTICE_TIMES[4])
