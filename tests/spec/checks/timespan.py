"""Clean-room half-open [start, end) interval and timeline query invariants.

Defines a pure set-theoretic model of UTC intervals and half-open query windows
with zero imports from the production implementation:

* An item interval `(s, e)` denotes:
    - `[s, e)` when `s < e` (positive-duration interval),
    - `{s}` when `s == e` (zero-duration instant, e.g. RFC 5545 §3.6.1
      VEVENT with `DTSTART == DTEND` or `DTSTART` only),
    - `empty` when `s > e` (degenerate / inverted interval).
* A half-open range query window `(w_start, w_end)` ALWAYS denotes:
    - `[w_start, w_end)` when `w_start < w_end`,
    - `empty` when `w_start >= w_end` (empty or inverted query window).

Range queries (`overlapping`, `included`, `on_date`, `at_instant`, and
bounded `materialize`) reduce to set intersection, subset, or membership over
these two definitions. Unbounded forward scans (`start_after`, `active_after`,
and unbounded `materialize(..., stop=None)`) filter by raw UTC endpoint bounds
(`start_utc > t` or `end_utc > t`).
"""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum

from ..schema import AuthorityLevel
from .schema import InvariantScope, SpecInvariant


@dataclasses.dataclass(frozen=True, order=True)
class Interval:
    """UTC half-open/point interval `(start_utc, end_utc)`."""

    start_utc: datetime.datetime
    end_utc: datetime.datetime

    @property
    def is_inverted(self) -> bool:
        """Return True when `end_utc < start_utc` (denotes the empty set)."""
        return self.end_utc < self.start_utc

    @property
    def is_zero_duration(self) -> bool:
        """Return True when `start_utc == end_utc` (denotes singleton `{start}`)."""
        return self.start_utc == self.end_utc


@dataclasses.dataclass(frozen=True)
class SpanRelations:
    """Observed boolean outcomes of pairwise span predicates for `(a, b)`."""

    intersects: bool
    includes: bool
    is_included_in: bool
    starts_within: bool
    ends_within: bool


class QueryKind(StrEnum):
    """Supported timeline query kinds checked against the clean-room oracle."""

    OVERLAPPING = "overlapping"
    INCLUDED = "included"
    ON_DATE = "on_date"
    AT_INSTANT = "at_instant"
    START_AFTER = "start_after"
    ACTIVE_AFTER = "active_after"
    MATERIALIZE = "materialize"


# ---------------------------------------------------------------------------
# Clean-room set-theoretic interval predicates
# ---------------------------------------------------------------------------


def oracle_intersects(a: Interval, b: Interval) -> bool:
    """Return True iff `pts(a) ∩ pts(b) != empty`."""
    if a.is_inverted or b.is_inverted:
        return False
    if a.is_zero_duration and b.is_zero_duration:
        return a.start_utc == b.start_utc
    if a.is_zero_duration:
        return b.start_utc <= a.start_utc < b.end_utc
    if b.is_zero_duration:
        return a.start_utc <= b.start_utc < a.end_utc
    return a.start_utc < b.end_utc and b.start_utc < a.end_utc


def oracle_includes(a: Interval, b: Interval) -> bool:
    """Return True iff `pts(b) != empty` and `pts(b) ⊆ pts(a)`."""
    if a.is_inverted or b.is_inverted:
        return False
    if a.is_zero_duration:
        return b.is_zero_duration and a.start_utc == b.start_utc
    if b.is_zero_duration:
        return a.start_utc <= b.start_utc < a.end_utc
    return a.start_utc <= b.start_utc and b.end_utc <= a.end_utc


def oracle_is_included_in(a: Interval, b: Interval) -> bool:
    """Return True iff `b` includes `a` (exact converse of `includes`)."""
    return oracle_includes(b, a)


def oracle_starts_within(a: Interval, b: Interval) -> bool:
    """Return True iff `a` is non-inverted and `a.start_utc` lies in `pts(b)`."""
    if a.is_inverted or b.is_inverted:
        return False
    if b.is_zero_duration:
        return a.is_zero_duration and a.start_utc == b.start_utc
    return b.start_utc <= a.start_utc < b.end_utc


def oracle_ends_within(a: Interval, b: Interval) -> bool:
    """Return True iff `a` ends within `b`'s half-open/singleton span.

    * When `b` is a singleton `{t}`, only `a = {t}` ends within `b`.
    * When `a` is a singleton `{t}` and `b = [s, e)`, `t in [s, e)`
      (so a point on `b`'s exclusive end does not end within `b`).
    * When both are positive-duration, `b.start < a.end <= b.end`.
    """
    if a.is_inverted or b.is_inverted:
        return False
    if b.is_zero_duration:
        return a.is_zero_duration and a.start_utc == b.start_utc
    if a.is_zero_duration:
        return b.start_utc <= a.start_utc < b.end_utc
    return b.start_utc < a.end_utc <= b.end_utc


# ---------------------------------------------------------------------------
# Algebraic & oracle checkers for pairwise / triple span predicates
# ---------------------------------------------------------------------------


def check_timespan_pair(
    a: Interval,
    b: Interval,
    ab: SpanRelations,
    ba: SpanRelations,
) -> list[str]:
    """Verify algebraic laws and set-theoretic oracle parity for `(a, b)`."""
    violations: list[str] = []

    # 1. Algebraic laws (independent of the oracle formulas)
    if ab.intersects != ba.intersects:
        violations.append(
            f"intersects not symmetric for {a} vs {b}: {ab.intersects} != {ba.intersects}"
        )
    if ab.is_included_in != ba.includes:
        violations.append(
            f"is_included_in not converse of includes for {a} vs {b}: "
            f"a.is_included_in(b)={ab.is_included_in} != b.includes(a)={ba.includes}"
        )
    if ab.includes and not ab.intersects:
        violations.append(f"includes implies intersects violated for {a} vs {b}")
    if ab.is_included_in and not (ab.starts_within and ab.ends_within):
        violations.append(
            f"is_included_in implies starts_within and ends_within violated for {a} vs {b}"
        )
    if a == b and not a.is_inverted:
        if not ab.intersects:
            violations.append(f"non-inverted span must intersect itself: {a}")
        if not ab.includes:
            violations.append(f"non-inverted span must include itself: {a}")
    if a.is_inverted or b.is_inverted:
        if ab.intersects:
            violations.append(f"inverted span must not intersect: {a} vs {b}")
        if ab.includes:
            violations.append(
                f"inverted span must not participate in includes: {a} vs {b}"
            )
        if ab.is_included_in:
            violations.append(
                f"inverted span must not participate in is_included_in: {a} vs {b}"
            )

    # 2. Exact parity against set-theoretic oracle
    checks = (
        ("intersects", ab.intersects, oracle_intersects(a, b)),
        ("includes", ab.includes, oracle_includes(a, b)),
        ("is_included_in", ab.is_included_in, oracle_is_included_in(a, b)),
        ("starts_within", ab.starts_within, oracle_starts_within(a, b)),
        ("ends_within", ab.ends_within, oracle_ends_within(a, b)),
    )
    for name, observed, expected in checks:
        if observed != expected:
            violations.append(
                f"{name} mismatch for {a} vs {b}: observed={observed}, expected={expected}"
            )
    return violations


def check_timespan_triple(
    a: Interval,
    b: Interval,
    c: Interval,
    *,
    a_includes_b: bool,
    b_includes_c: bool,
    a_includes_c: bool,
) -> list[str]:
    """Verify transitivity of `includes` across `(a, b, c)`."""
    if a_includes_b and b_includes_c and not a_includes_c:
        return [f"includes not transitive for {a} >= {b} >= {c}"]
    return []


# ---------------------------------------------------------------------------
# Clean-room timeline query oracle & cross-query algebraic laws
# ---------------------------------------------------------------------------


def oracle_query_ids(
    universe: Sequence[tuple[Interval, str]],
    kind: QueryKind,
    w_start: datetime.datetime,
    w_end: datetime.datetime | None = None,
) -> list[str]:
    """Compute the expected ordered item IDs for a timeline query."""
    if kind in (QueryKind.OVERLAPPING, QueryKind.ON_DATE) or (
        kind == QueryKind.MATERIALIZE and w_end is not None
    ):
        if w_end is None:
            raise ValueError(f"{kind.value} requires w_end")
        if w_end <= w_start:
            return []
        window = Interval(w_start, w_end)
        return [
            item_id for span, item_id in universe if oracle_intersects(span, window)
        ]

    if kind == QueryKind.INCLUDED:
        if w_end is None:
            raise ValueError("included requires w_end")
        if w_end <= w_start:
            return []
        window = Interval(w_start, w_end)
        return [item_id for span, item_id in universe if oracle_includes(window, span)]

    if kind == QueryKind.AT_INSTANT:
        instant = Interval(w_start, w_start)
        return [item_id for span, item_id in universe if oracle_includes(span, instant)]

    if kind == QueryKind.START_AFTER:
        return [item_id for span, item_id in universe if span.start_utc > w_start]

    if kind in (QueryKind.ACTIVE_AFTER, QueryKind.MATERIALIZE):
        return [
            item_id
            for span, item_id in universe
            if span.start_utc > w_start or span.end_utc > w_start
        ]

    raise ValueError(f"Unsupported query kind: {kind}")


def check_timeline_query(
    universe: Sequence[tuple[Interval, str]],
    kind: QueryKind,
    w_start: datetime.datetime,
    w_end: datetime.datetime | None,
    actual_ids: Sequence[str],
) -> list[str]:
    """Compare actual timeline query output against the clean-room oracle."""
    expected = oracle_query_ids(universe, kind, w_start, w_end)
    actual = list(actual_ids)
    if actual == expected:
        return []
    return [
        f"timeline {kind.value}({w_start.isoformat()}, "
        f"{w_end.isoformat() if w_end is not None else None}) mismatch: "
        f"actual={actual} expected={expected}"
    ]


def check_timeline_window_laws(
    overlapping_map: Mapping[
        tuple[datetime.datetime, datetime.datetime], Sequence[str]
    ],
    included_map: Mapping[tuple[datetime.datetime, datetime.datetime], Sequence[str]],
    at_instant_map: Mapping[datetime.datetime, Sequence[str]],
    zero_duration_points: Mapping[datetime.datetime, Sequence[str]],
) -> list[str]:
    """Verify cross-query algebraic laws over collected query results.

    Checks:
    1. Empty/inverted window emptiness: `end <= start` yields `[]`.
    2. Containment: `included(s, e) ⊆ overlapping(s, e)`.
    3. Split additivity: for `a < m < b`,
       `set(overlapping(a, b)) == set(overlapping(a, m)) | set(overlapping(m, b))`,
       and any zero-duration item at `m` appears in `[m, b)` and NOT in `[a, m)`.
    4. Monotonicity: `[a, b) ⊆ [c, d)` implies subset for both overlapping and included.
    5. Point-window consistency: `t in [a, b)` implies `at_instant(t) ⊆ overlapping(a, b)`.
    """
    violations: list[str] = []

    # Law 1: Empty/inverted window emptiness
    for label, result_map in (
        ("overlapping", overlapping_map),
        ("included", included_map),
    ):
        for (start, end), ids in result_map.items():
            if end <= start and ids:
                violations.append(
                    f"empty/inverted {label}({start.isoformat()}, {end.isoformat()}) "
                    f"returned {list(ids)}"
                )

    # Law 2: Containment: included(s, e) <= overlapping(s, e)
    for window, inc_ids in included_map.items():
        if window in overlapping_map:
            ov_set = set(overlapping_map[window])
            extra = set(inc_ids) - ov_set
            if extra:
                violations.append(
                    f"containment violated for {window}: included has {sorted(extra)} "
                    f"not in overlapping"
                )

    # Law 3: Split additivity and exclusive-end boundary partitioning
    valid_ov_windows = [(s, e) for (s, e) in overlapping_map if s < e]
    all_midpoints = sorted(
        {s for s, _ in overlapping_map} | {e for _, e in overlapping_map}
    )
    for a, b in valid_ov_windows:
        ab_set = set(overlapping_map[(a, b)])
        for m in all_midpoints:
            if not (a < m < b):
                continue
            if (a, m) in overlapping_map and (m, b) in overlapping_map:
                am_set = set(overlapping_map[(a, m)])
                mb_set = set(overlapping_map[(m, b)])
                if ab_set != (am_set | mb_set):
                    violations.append(
                        f"split additivity violated for [{a.isoformat()}, {b.isoformat()}) "
                        f"at {m.isoformat()}: union={sorted(am_set | mb_set)} "
                        f"!= whole={sorted(ab_set)}"
                    )
                for zero_id in zero_duration_points.get(m, ()):
                    if zero_id in am_set:
                        violations.append(
                            f"zero-duration item {zero_id!r} at {m.isoformat()} leaked into "
                            f"left window [{a.isoformat()}, {m.isoformat()})"
                        )
                    if zero_id not in mb_set:
                        violations.append(
                            f"zero-duration item {zero_id!r} at {m.isoformat()} missing from "
                            f"right window [{m.isoformat()}, {b.isoformat()})"
                        )

    # Law 4: Monotonicity: [a, b) <= [c, d) implies subset for overlapping and included
    for label, result_map in (
        ("overlapping", overlapping_map),
        ("included", included_map),
    ):
        valid_windows = [(s, e) for (s, e) in result_map if s < e]
        for a, b in valid_windows:
            ab_set = set(result_map[(a, b)])
            for c, d in valid_windows:
                if (a, b) != (c, d) and c <= a and b <= d:
                    extra = ab_set - set(result_map[(c, d)])
                    if extra:
                        violations.append(
                            f"monotonicity violated for {label}: "
                            f"[{a.isoformat()}, {b.isoformat()}) <= "
                            f"[{c.isoformat()}, {d.isoformat()}) has extra {sorted(extra)}"
                        )

    # Law 5: Point-window consistency: t in [a, b) => at_instant(t) <= overlapping(a, b)
    for a, b in valid_ov_windows:
        ov_set = set(overlapping_map[(a, b)])
        for t, inst_ids in at_instant_map.items():
            if a <= t < b:
                missing = set(inst_ids) - ov_set
                if missing:
                    violations.append(
                        f"point-window consistency violated: at_instant({t.isoformat()}) "
                        f"has {sorted(missing)} missing from "
                        f"overlapping({a.isoformat()}, {b.isoformat()})"
                    )

    return violations


# ---------------------------------------------------------------------------
# Unified algebraic invariant catalog entries (I-A-###)
# ---------------------------------------------------------------------------

ALGEBRAIC_CHECKS: dict[str, Callable[..., list[str]]] = {
    "timespan_pair_algebra": check_timespan_pair,
    "timespan_includes_transitivity": check_timespan_triple,
    "timeline_query_oracle_parity": check_timeline_query,
    "timeline_window_algebra": check_timeline_window_laws,
}

ALGEBRAIC_INVARIANTS: tuple[SpecInvariant, ...] = (
    SpecInvariant(
        id="I-A-001",
        title="Timespan Pairwise Interval Algebra & Oracle Parity",
        scope=InvariantScope.ALGEBRAIC,
        authority=AuthorityLevel.ALGEBRAIC_API,
        statement=(
            "Pairwise half-open interval predicates (intersects, includes, "
            "is_included_in, starts_within, ends_within) satisfy symmetry, "
            "converse, implication, reflexivity, inverted-span emptiness, and "
            "exact parity with the set-theoretic interval oracle."
        ),
        rationale=(
            "Half-open [start, end) intervals, zero-duration singleton points, "
            "and degenerate inverted spans form a well-defined set-theoretic "
            "algebra whose pairwise laws must hold across all boundary cases."
        ),
        check="timespan_pair_algebra",
        applies_to_scenario_vectors=False,
    ),
    SpecInvariant(
        id="I-A-002",
        title="Timespan Includes Transitivity",
        scope=InvariantScope.ALGEBRAIC,
        authority=AuthorityLevel.ALGEBRAIC_API,
        statement=(
            "Interval containment (includes) is transitive: whenever interval A "
            "includes B and B includes C, A must also include C."
        ),
        rationale=(
            "Set inclusion over half-open intervals and singleton points is a "
            "preorder; violating transitivity breaks nested window filtering "
            "and monotonic timeline queries."
        ),
        check="timespan_includes_transitivity",
        applies_to_scenario_vectors=False,
    ),
    SpecInvariant(
        id="I-A-003",
        title="Timeline Range & Scan Query Oracle Parity",
        scope=InvariantScope.ALGEBRAIC,
        authority=AuthorityLevel.ALGEBRAIC_API,
        statement=(
            "Timeline queries (overlapping, included, on_date, at_instant, "
            "start_after, active_after, and materialize) return the exact "
            "ordered item set computed by the clean-room interval query oracle."
        ),
        rationale=(
            "Range and forward-scan timeline queries must agree with set "
            "intersection, subset, membership, and endpoint bounds across "
            "normal, zero-duration, touching, and inverted boundary spans."
        ),
        check="timeline_query_oracle_parity",
        applies_to_scenario_vectors=False,
    ),
    SpecInvariant(
        id="I-A-004",
        title="Timeline Cross-Query Window Algebra",
        scope=InvariantScope.ALGEBRAIC,
        authority=AuthorityLevel.ALGEBRAIC_API,
        statement=(
            "Collected timeline query results satisfy empty/inverted window "
            "emptiness, included-in-overlapping containment, split additivity "
            "with exclusive-end partitioning, window monotonicity, and "
            "point-window consistency."
        ),
        rationale=(
            "Cross-query algebraic laws guarantee that partitioning, widening, "
            "or narrowing query windows never drops or duplicates items at "
            "half-open boundaries or zero-duration instants."
        ),
        check="timeline_window_algebra",
        applies_to_scenario_vectors=False,
    ),
)
