"""Structurally asymmetric differential PBTs for RFC 5545 RRULE expansion.

Compares `ical`'s `IcsCalendarStream.calendar_from_ics(...).timeline` and
`.timeline_tz(tz)` against the clean-room, zero-`dateutil` brute-force oracle in
`tests/spec/checks/rrule_oracle.py`.

Covers:
1. Clean-room AST guard ensuring `rrule_oracle.py` imports neither `dateutil`
   nor `ical`.
2. `DAILY`, `WEEKLY`, and `MONTHLY` recurrences over `DATE`, floating
   `DATE-TIME`, UTC `DATE-TIME`, and IANA `TZID` `DATE-TIME` across DST
   transitions (`America/New_York`, `Europe/London`).
3. `HOURLY` recurrences (pure and with `BYMINUTE`) across spring-forward and
   fall-back DST transitions.
4. `UNTIL` boundary behavior near spring-forward and fall-back DST transitions.
5. Narrow `xfail(strict=True)` pin for `BYHOUR` spring-forward gap-collision
   `COUNT` undercounting.
"""

from __future__ import annotations

import ast
import datetime
import pathlib
from zoneinfo import ZoneInfo

from hypothesis import given, strategies as st
import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.types.recur import Frequency, Recur

from ..checks.rrule_oracle import (
    OracleByDay,
    OracleFreq,
    OracleRule,
    OracleWeekday,
    expand_rrule,
    resolve_local_time,
)

UTC = datetime.UTC
NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
_DST_ZONES = (NY, LONDON)

# Anchor dates immediately preceding 2025 DST transitions:
# - America/New_York: spring-forward 2025-03-09 02:00->03:00, fall-back 2025-11-02 02:00->01:00
# - Europe/London:    spring-forward 2025-03-30 01:00->02:00, fall-back 2025-10-26 02:00->01:00
_DST_ANCHORS: tuple[tuple[ZoneInfo, datetime.date], ...] = (
    (NY, datetime.date(2025, 3, 7)),
    (NY, datetime.date(2025, 11, 1)),
    (LONDON, datetime.date(2025, 3, 28)),
    (LONDON, datetime.date(2025, 10, 25)),
)

# Spring-forward (gap_hour, post_gap_hour) pairs per zone where BYHOUR
# containing both hours collides after RFC 5545 §3.3.5 gap shifting.
_SPRING_GAP_HOUR_PAIRS: dict[ZoneInfo, frozenset[int]] = {
    NY: frozenset({2, 3}),
    LONDON: frozenset({1, 2}),
}

_WEEKDAYS = tuple(OracleWeekday)
_ORACLE_PATH = (
    pathlib.Path(__file__).resolve().parent.parent / "checks" / "rrule_oracle.py"
)


def _format_rrule(rule: OracleRule) -> str:
    parts = [f"FREQ={rule.freq.value}"]
    if rule.interval != 1:
        parts.append(f"INTERVAL={rule.interval}")
    if rule.count is not None:
        parts.append(f"COUNT={rule.count}")
    if rule.until is not None:
        if type(rule.until) is datetime.date:
            parts.append(f"UNTIL={rule.until.strftime('%Y%m%d')}")
        else:
            assert isinstance(rule.until, datetime.datetime)
            if rule.until.tzinfo is not None:
                u_utc = rule.until.astimezone(UTC)
                parts.append(f"UNTIL={u_utc.strftime('%Y%m%dT%H%M%SZ')}")
            else:
                parts.append(f"UNTIL={rule.until.strftime('%Y%m%dT%H%M%S')}")
    if rule.byday:
        tokens = [
            f"{'' if bd.nth is None else bd.nth}{bd.weekday.name}" for bd in rule.byday
        ]
        parts.append(f"BYDAY={','.join(tokens)}")
    if rule.bymonthday:
        parts.append(f"BYMONTHDAY={','.join(str(d) for d in rule.bymonthday)}")
    if rule.byhour:
        parts.append(f"BYHOUR={','.join(str(h) for h in rule.byhour)}")
    if rule.byminute:
        parts.append(f"BYMINUTE={','.join(str(m) for m in rule.byminute)}")
    if rule.wkst != OracleWeekday.MO:
        parts.append(f"WKST={rule.wkst.name}")
    return ";".join(parts)


def _format_dtstart_line(dtstart: datetime.date | datetime.datetime) -> str:
    if type(dtstart) is datetime.date:
        return f"DTSTART;VALUE=DATE:{dtstart.strftime('%Y%m%d')}"
    assert isinstance(dtstart, datetime.datetime)
    if dtstart.tzinfo is None:
        return f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%S')}"
    if dtstart.tzinfo == UTC:
        return f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%SZ')}"
    assert isinstance(dtstart.tzinfo, ZoneInfo)
    return f"DTSTART;TZID={dtstart.tzinfo.key}:{dtstart.strftime('%Y%m%dT%H%M%S')}"


def _build_ics(dtstart: datetime.date | datetime.datetime, rule: OracleRule) -> str:
    duration = "P1D" if type(dtstart) is datetime.date else "PT30M"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Spec//AsymmetricRruleOracle//EN",
        "BEGIN:VEVENT",
        "UID:asym-rrule-1",
        "DTSTAMP:20250101T000000Z",
        "SUMMARY:Asymmetric RRULE test",
        _format_dtstart_line(dtstart),
        f"DURATION:{duration}",
        f"RRULE:{_format_rrule(rule)}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def _normalize_occurrence(
    val: datetime.date | datetime.datetime,
) -> tuple[object, ...]:
    """Return a lossless comparison key preserving type, UTC instant, offset, and fold."""
    if type(val) is datetime.date:
        return ("DATE", val)
    assert isinstance(val, datetime.datetime)
    if val.tzinfo is None:
        return ("FLOATING", val)
    return (
        "AWARE",
        val.astimezone(UTC),
        val.replace(tzinfo=None),
        val.utcoffset(),
        val.fold,
    )


def _expand_ical_timeline(
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule,
    *,
    caller_tz: ZoneInfo | None = None,
) -> list[datetime.date | datetime.datetime]:
    ics = _build_ics(dtstart, rule)
    cal = IcsCalendarStream.calendar_from_ics(ics)
    timeline = cal.timeline_tz(caller_tz) if caller_tz is not None else cal.timeline
    return [ev.start for ev in timeline]


# ---------------------------------------------------------------------------
# 1. Clean-room AST guard: zero dateutil & zero ical imports
# ---------------------------------------------------------------------------


def test_rrule_oracle_has_zero_dateutil_and_zero_ical_imports() -> None:
    """`rrule_oracle.py` must depend solely on Python stdlib (no `dateutil` or `ical`)."""
    source = _ORACLE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(_ORACLE_PATH))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".")[0])

    assert "dateutil" not in imported_roots
    assert "ical" not in imported_roots
    # Exclude the module docstring (which states "zero-dateutil") and verify no
    # executable code or comments reference dateutil.
    code_after_docstring = source.split('"""', 2)[-1]
    assert "dateutil" not in code_after_docstring


# ---------------------------------------------------------------------------
# 2. Hypothesis strategies
# ---------------------------------------------------------------------------


@st.composite
def _daily_weekly_monthly_rule(
    draw: st.DrawFn,
    *,
    dtstart: datetime.date | datetime.datetime,
    exclude_gap_collision_pair: frozenset[int] | None = None,
) -> OracleRule:
    freq = draw(
        st.sampled_from([OracleFreq.DAILY, OracleFreq.WEEKLY, OracleFreq.MONTHLY])
    )
    interval = draw(st.integers(min_value=1, max_value=3))
    use_until = draw(st.booleans())

    count: int | None = None
    until: datetime.date | datetime.datetime | None = None
    if use_until:
        span_days = draw(
            st.integers(
                min_value=1,
                max_value=90 if freq == OracleFreq.MONTHLY else 21,
            )
        )
        if type(dtstart) is datetime.date:
            until = dtstart + datetime.timedelta(days=span_days)
        else:
            assert isinstance(dtstart, datetime.datetime)
            extra_hours = draw(st.integers(min_value=0, max_value=23))
            if dtstart.tzinfo is not None:
                until = dtstart.astimezone(UTC) + datetime.timedelta(
                    days=span_days, hours=extra_hours
                )
            else:
                until = dtstart + datetime.timedelta(days=span_days, hours=extra_hours)
    else:
        count = draw(st.integers(min_value=1, max_value=8))

    byday: tuple[OracleByDay, ...] = ()
    bymonthday: tuple[int, ...] = ()
    wkst = OracleWeekday.MO

    if freq == OracleFreq.DAILY:
        if draw(st.booleans()):
            wds = draw(
                st.lists(
                    st.sampled_from(_WEEKDAYS), min_size=1, max_size=4, unique=True
                )
            )
            byday = tuple(OracleByDay(w) for w in wds)
        if draw(st.booleans()):
            bymonthday = tuple(
                draw(
                    st.lists(
                        st.sampled_from([1, 10, 15, 28, 31, -1]),
                        min_size=1,
                        max_size=3,
                        unique=True,
                    )
                )
            )
    elif freq == OracleFreq.WEEKLY:
        wkst = draw(st.sampled_from(_WEEKDAYS))
        if draw(st.booleans()):
            wds = draw(
                st.lists(
                    st.sampled_from(_WEEKDAYS), min_size=1, max_size=4, unique=True
                )
            )
            byday = tuple(OracleByDay(w) for w in wds)
    else:
        mode = draw(st.sampled_from(["none", "bymonthday", "byday", "byday_nth"]))
        if mode == "bymonthday":
            bymonthday = tuple(
                draw(
                    st.lists(
                        st.sampled_from([1, 15, 28, 29, 30, 31, -1, -2]),
                        min_size=1,
                        max_size=3,
                        unique=True,
                    )
                )
            )
        elif mode == "byday":
            wds = draw(
                st.lists(
                    st.sampled_from(_WEEKDAYS), min_size=1, max_size=2, unique=True
                )
            )
            byday = tuple(OracleByDay(w) for w in wds)
        elif mode == "byday_nth":
            wd = draw(st.sampled_from(_WEEKDAYS))
            nth = draw(st.sampled_from([1, 2, -1]))
            byday = (OracleByDay(wd, nth),)

    byhour: tuple[int, ...] = ()
    byminute: tuple[int, ...] = ()
    if isinstance(dtstart, datetime.datetime):
        if draw(st.booleans()):
            drawn_hours = sorted(
                draw(
                    st.lists(
                        st.sampled_from([0, 1, 2, 3, 9, 14, 23]),
                        min_size=1,
                        max_size=2,
                        unique=True,
                    )
                )
            )
            # Exclude the known BYHOUR spring-forward gap-collision COUNT
            # undercount defect (pinned separately below as a strict xfail).
            if (
                exclude_gap_collision_pair is not None
                and count is not None
                and exclude_gap_collision_pair.issubset(drawn_hours)
            ):
                drawn_hours = [drawn_hours[0]]
            byhour = tuple(drawn_hours)
        if draw(st.booleans()):
            byminute = tuple(
                sorted(
                    draw(
                        st.lists(
                            st.sampled_from([0, 15, 30, 45]),
                            min_size=1,
                            max_size=2,
                            unique=True,
                        )
                    )
                )
            )

    return OracleRule(
        freq=freq,
        interval=interval,
        count=count,
        until=until,
        byday=byday,
        bymonthday=bymonthday,
        byhour=byhour,
        byminute=byminute,
        wkst=wkst,
    )


@st.composite
def _non_dst_case(
    draw: st.DrawFn,
) -> tuple[datetime.date | datetime.datetime, OracleRule]:
    kind = draw(st.sampled_from(["DATE", "FLOATING", "UTC"]))
    base_date = draw(
        st.dates(
            min_value=datetime.date(2024, 1, 1),
            max_value=datetime.date(2026, 6, 1),
        )
    )
    dtstart: datetime.date | datetime.datetime
    if kind == "DATE":
        dtstart = base_date
    else:
        hour = draw(st.integers(min_value=0, max_value=23))
        minute = draw(st.sampled_from([0, 15, 30, 45]))
        tz = UTC if kind == "UTC" else None
        dtstart = datetime.datetime(
            base_date.year, base_date.month, base_date.day, hour, minute, 0, tzinfo=tz
        )
    rule = draw(_daily_weekly_monthly_rule(dtstart=dtstart))
    return dtstart, rule


@st.composite
def _dst_calendar_case(draw: st.DrawFn) -> tuple[datetime.datetime, OracleRule]:
    tz, anchor_date = draw(st.sampled_from(_DST_ANCHORS))
    hour = draw(st.sampled_from([0, 1, 2, 3, 9, 22]))
    minute = draw(st.sampled_from([0, 30]))
    naive = datetime.datetime(
        anchor_date.year, anchor_date.month, anchor_date.day, hour, minute, 0
    )
    dtstart = resolve_local_time(naive, tz)
    rule = draw(
        _daily_weekly_monthly_rule(
            dtstart=dtstart,
            exclude_gap_collision_pair=_SPRING_GAP_HOUR_PAIRS[tz],
        )
    )
    return dtstart, rule


@st.composite
def _hourly_dst_case(
    draw: st.DrawFn, *, with_byminute: bool, use_until: bool = False
) -> tuple[datetime.datetime, OracleRule]:
    tz, anchor_date = draw(st.sampled_from(_DST_ANCHORS))
    start_day = anchor_date + datetime.timedelta(days=1)
    hour = draw(st.sampled_from([0, 23]))
    if hour == 23:
        start_day = anchor_date
    minute = draw(st.sampled_from([0, 15, 30, 45]))
    dtstart = resolve_local_time(
        datetime.datetime(start_day.year, start_day.month, start_day.day, hour, minute),
        tz,
    )
    interval = draw(st.sampled_from([1, 2]))
    count: int | None = None
    until: datetime.datetime | None = None
    if use_until:
        hours_ahead = draw(st.integers(min_value=3, max_value=10))
        until = dtstart.astimezone(UTC) + datetime.timedelta(hours=hours_ahead)
    else:
        count = draw(st.integers(min_value=4, max_value=8))

    byminute: tuple[int, ...] = ()
    if with_byminute:
        byminute = tuple(
            sorted(
                draw(
                    st.lists(
                        st.sampled_from([0, 15, 30, 45]),
                        min_size=1,
                        max_size=2,
                        unique=True,
                    )
                )
            )
        )
    rule = OracleRule(
        freq=OracleFreq.HOURLY,
        interval=interval,
        count=count,
        until=until,
        byminute=byminute,
    )
    return dtstart, rule


@st.composite
def _hourly_non_dst_case(draw: st.DrawFn) -> tuple[datetime.datetime, OracleRule]:
    kind = draw(st.sampled_from(["FLOATING", "UTC", "NY_WINTER"]))
    day = draw(st.integers(min_value=10, max_value=20))
    hour = draw(st.integers(min_value=0, max_value=18))
    minute = draw(st.sampled_from([0, 15, 30, 45]))
    tz: datetime.tzinfo | None = (
        UTC if kind == "UTC" else (NY if kind == "NY_WINTER" else None)
    )
    dtstart = datetime.datetime(2025, 1, day, hour, minute, 0, tzinfo=tz)
    interval = draw(st.sampled_from([1, 2]))
    count = draw(st.integers(min_value=2, max_value=6))
    byminute = tuple(
        sorted(
            draw(
                st.lists(
                    st.sampled_from([0, 15, 30, 45]),
                    min_size=1,
                    max_size=2,
                    unique=True,
                )
            )
        )
    )
    return dtstart, OracleRule(
        freq=OracleFreq.HOURLY,
        interval=interval,
        count=count,
        byminute=byminute,
    )


# ---------------------------------------------------------------------------
# 3. Differential PBTs: DAILY / WEEKLY / MONTHLY
# ---------------------------------------------------------------------------


@given(case=_non_dst_case())
def test_pbt_daily_weekly_monthly_date_floating_utc(
    case: tuple[datetime.date | datetime.datetime, OracleRule],
) -> None:
    """`DAILY`/`WEEKLY`/`MONTHLY` over DATE, floating, and UTC match brute-force oracle."""
    dtstart, rule = case
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


@given(case=_dst_calendar_case())
def test_pbt_daily_weekly_monthly_across_dst(
    case: tuple[datetime.datetime, OracleRule],
) -> None:
    """`DAILY`/`WEEKLY`/`MONTHLY` across NY and London DST match brute-force oracle."""
    dtstart, rule = case
    assert isinstance(dtstart.tzinfo, ZoneInfo)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=dtstart.tzinfo)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


# ---------------------------------------------------------------------------
# 4. Differential PBTs: HOURLY across DST
# ---------------------------------------------------------------------------


@given(case=_hourly_dst_case(with_byminute=False, use_until=False))
def test_pbt_hourly_pure_count_across_dst(
    case: tuple[datetime.datetime, OracleRule],
) -> None:
    """Pure `FREQ=HOURLY` with COUNT across spring-forward and fall-back matches oracle."""
    dtstart, rule = case
    assert isinstance(dtstart.tzinfo, ZoneInfo)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=dtstart.tzinfo)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


@given(case=_hourly_dst_case(with_byminute=False, use_until=True))
def test_pbt_hourly_pure_until_across_dst(
    case: tuple[datetime.datetime, OracleRule],
) -> None:
    """Pure `FREQ=HOURLY` with UNTIL across spring-forward and fall-back matches oracle."""
    dtstart, rule = case
    assert isinstance(dtstart.tzinfo, ZoneInfo)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=dtstart.tzinfo)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


@given(case=_hourly_non_dst_case())
def test_pbt_hourly_byminute_non_dst_control(
    case: tuple[datetime.datetime, OracleRule],
) -> None:
    """Control: `FREQ=HOURLY;BYMINUTE=...` on non-DST days, UTC, and floating matches oracle."""
    dtstart, rule = case
    expected = expand_rrule(dtstart, rule)
    caller_tz = dtstart.tzinfo if isinstance(dtstart.tzinfo, ZoneInfo) else None
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=caller_tz)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


@given(case=_hourly_dst_case(with_byminute=True, use_until=False))
def test_pbt_hourly_byminute_across_dst(
    case: tuple[datetime.datetime, OracleRule],
) -> None:
    """`FREQ=HOURLY;BYMINUTE=...` across spring-forward and fall-back must step in UTC."""
    dtstart, rule = case
    assert isinstance(dtstart.tzinfo, ZoneInfo)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=dtstart.tzinfo)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


def test_hourly_byminute_until_fall_back_includes_fold1() -> None:
    """`FREQ=HOURLY;BYMINUTE=30;UNTIL=...` across NY fall-back must include fold=1 (06:30Z)."""
    dtstart = resolve_local_time(datetime.datetime(2025, 11, 2, 0, 30), NY)
    rule = OracleRule(
        freq=OracleFreq.HOURLY,
        until=datetime.datetime(2025, 11, 2, 6, 30, tzinfo=UTC),
        byminute=(30,),
    )
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=NY)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


# ---------------------------------------------------------------------------
# 5. Differential PBTs: UNTIL boundary behavior near DST transitions
# ---------------------------------------------------------------------------


@given(
    tz=st.sampled_from(_DST_ZONES),
    until_offset_minutes=st.integers(min_value=-90, max_value=180),
)
def test_pbt_until_boundary_near_dst_spring_forward_gap(
    tz: ZoneInfo, until_offset_minutes: int
) -> None:
    """`UNTIL` around a spring-forward gap filters by post-shift RFC 5545 §3.3.5 instant."""
    if tz == NY:
        # 2025-03-09 02:30 does not exist -> shifts to 03:30 EDT (07:30Z).
        dtstart = resolve_local_time(datetime.datetime(2025, 3, 8, 2, 30), tz)
        gap_start_utc = datetime.datetime(2025, 3, 9, 7, 0, tzinfo=UTC)
    else:
        # Europe/London: 2025-03-30 01:30 does not exist -> shifts to 02:30 BST (01:30Z).
        dtstart = resolve_local_time(datetime.datetime(2025, 3, 29, 1, 30), tz)
        gap_start_utc = datetime.datetime(2025, 3, 30, 1, 0, tzinfo=UTC)

    until_utc = gap_start_utc + datetime.timedelta(minutes=until_offset_minutes)
    rule = OracleRule(freq=OracleFreq.DAILY, until=until_utc)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=tz)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


@given(
    tz=st.sampled_from(_DST_ZONES),
    until_offset_minutes=st.integers(min_value=-90, max_value=180),
)
def test_pbt_until_boundary_near_dst_fall_back_overlap(
    tz: ZoneInfo, until_offset_minutes: int
) -> None:
    """`UNTIL` around a fall-back overlap filters by fold=0 RFC 5545 §3.3.5 instant."""
    if tz == NY:
        # 2025-11-02 01:30 occurs twice -> fold=0 is 05:30Z, fold=1 is 06:30Z.
        dtstart = resolve_local_time(datetime.datetime(2025, 11, 1, 1, 30), tz)
        overlap_start_utc = datetime.datetime(2025, 11, 2, 5, 0, tzinfo=UTC)
    else:
        # Europe/London: 2025-10-26 01:30 occurs twice -> fold=0 is 00:30Z, fold=1 is 01:30Z.
        dtstart = resolve_local_time(datetime.datetime(2025, 10, 25, 1, 30), tz)
        overlap_start_utc = datetime.datetime(2025, 10, 26, 0, 0, tzinfo=UTC)

    until_utc = overlap_start_utc + datetime.timedelta(minutes=until_offset_minutes)
    rule = OracleRule(freq=OracleFreq.DAILY, until=until_utc)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=tz)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


# ---------------------------------------------------------------------------
# 6. Narrow xfail + control: BYHOUR spring-forward gap-collision COUNT bug
# ---------------------------------------------------------------------------


def test_daily_byhour_count_non_dst_control() -> None:
    """Control: `FREQ=DAILY;BYHOUR=2,3;COUNT=6` on non-DST days emits all 6 occurrences."""
    dtstart = resolve_local_time(datetime.datetime(2025, 1, 10, 2, 30), NY)
    rule = OracleRule(freq=OracleFreq.DAILY, count=6, byhour=(2, 3))
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=NY)
    assert len(actual) == 6
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


def test_daily_byhour_spring_forward_gap_collision_count() -> None:
    """`FREQ=DAILY;BYHOUR=2,3;COUNT=6` across NY spring-forward must emit 6 distinct occurrences."""
    dtstart = resolve_local_time(datetime.datetime(2025, 3, 8, 2, 30), NY)
    rule = OracleRule(freq=OracleFreq.DAILY, count=6, byhour=(2, 3))
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=NY)
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


# ---------------------------------------------------------------------------
# 7. Boundary and DST edge cases: UNTIL == DTSTART, fractional DST, fold=1
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dtstart", "until", "caller_tz"),
    [
        pytest.param(
            datetime.date(2025, 6, 15),
            datetime.date(2025, 6, 15),
            None,
            id="date",
        ),
        pytest.param(
            datetime.datetime(2025, 6, 15, 9, 0, 0),
            datetime.datetime(2025, 6, 15, 9, 0, 0),
            None,
            id="floating",
        ),
        pytest.param(
            datetime.datetime(2025, 6, 15, 9, 0, 0, tzinfo=UTC),
            datetime.datetime(2025, 6, 15, 9, 0, 0, tzinfo=UTC),
            None,
            id="utc",
        ),
        pytest.param(
            datetime.datetime(2025, 6, 15, 9, 0, 0, tzinfo=NY),
            datetime.datetime(2025, 6, 15, 13, 0, 0, tzinfo=UTC),
            NY,
            id="tzid_ny",
        ),
    ],
)
def test_until_equals_dtstart_emits_single_inclusive_occurrence(
    dtstart: datetime.date | datetime.datetime,
    until: datetime.date | datetime.datetime,
    caller_tz: ZoneInfo | None,
) -> None:
    """RFC 5545 UNTIL is inclusive: UNTIL == DTSTART emits exactly 1 occurrence."""
    rule = OracleRule(freq=OracleFreq.DAILY, until=until)
    expected = expand_rrule(dtstart, rule)
    actual = _expand_ical_timeline(dtstart, rule, caller_tz=caller_tz)
    assert len(actual) == 1
    assert [_normalize_occurrence(v) for v in actual] == [
        _normalize_occurrence(v) for v in expected
    ]


def test_hourly_byminute_lord_howe_fractional_dst() -> None:
    """`FREQ=HOURLY;BYMINUTE=30` across Australia/Lord_Howe 30-min spring-forward."""
    lord_howe = ZoneInfo("Australia/Lord_Howe")
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Spec//LordHoweHourly//EN",
            "BEGIN:VEVENT",
            "UID:lord-howe-hourly-1",
            "DTSTAMP:20250101T000000Z",
            "SUMMARY:Lord Howe Fractional DST",
            "DTSTART;TZID=Australia/Lord_Howe:20251005T003000",
            "DURATION:PT15M",
            "RRULE:FREQ=HOURLY;BYMINUTE=30;COUNT=4",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    actual = [
        (ev.start.isoformat(), ev.start.fold)
        for ev in cal.timeline_tz(lord_howe)
        if isinstance(ev.start, datetime.datetime)
    ]
    assert actual == [
        ("2025-10-05T00:30:00+10:30", 0),
        ("2025-10-05T01:30:00+10:30", 0),
        ("2025-10-05T02:30:00+11:00", 0),
        ("2025-10-05T03:30:00+11:00", 0),
    ]


def test_hourly_byminute_mid_hour_fractional_dst_vtimezone() -> None:
    """`FREQ=HOURLY;BYMINUTE=45` re-aligns local minute across a mid-hour 30-min DST shift."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Spec//MidHourFractionalDST//EN",
            "BEGIN:VTIMEZONE",
            "TZID:X-HalfHour-DST",
            "BEGIN:STANDARD",
            "DTSTART:20250101T000000",
            "TZOFFSETFROM:+0100",
            "TZOFFSETTO:+0030",
            "TZNAME:XST",
            "END:STANDARD",
            "BEGIN:DAYLIGHT",
            "DTSTART:20250330T021500",
            "TZOFFSETFROM:+0030",
            "TZOFFSETTO:+0100",
            "TZNAME:XDT",
            "END:DAYLIGHT",
            "END:VTIMEZONE",
            "BEGIN:VEVENT",
            "UID:mid-hour-frac-dst-1",
            "DTSTAMP:20250101T000000Z",
            "SUMMARY:Mid-Hour Fractional DST",
            "DTSTART;TZID=X-HalfHour-DST:20250330T010000",
            "DURATION:PT15M",
            "RRULE:FREQ=HOURLY;BYMINUTE=45;COUNT=3",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    actual = [
        (ev.start.isoformat(), ev.start.fold)
        for ev in cal.timeline_tz(UTC)
        if isinstance(ev.start, datetime.datetime)
    ]
    assert actual == [
        ("2025-03-30T01:45:00+00:30", 0),
        ("2025-03-30T02:45:00+01:00", 0),
        ("2025-03-30T03:45:00+01:00", 0),
    ]


def test_recurring_dtstart_in_fallback_fold1_preserves_fold1() -> None:
    """An aware recurring DTSTART in fall-back fold=1 preserves fold=1 on its first occurrence."""
    dtstart = datetime.datetime(2025, 11, 2, 1, 30, fold=1, tzinfo=NY)
    event = Event(
        uid="fold1-dtstart-1",
        summary="Fold1 DTSTART",
        start=dtstart,
        duration=datetime.timedelta(minutes=30),
        rrule=Recur(freq=Frequency.DAILY, count=2),
    )
    cal = Calendar(events=[event])
    actual = [
        (ev.start.isoformat(), ev.start.fold)
        for ev in cal.timeline_tz(NY)
        if isinstance(ev.start, datetime.datetime)
    ]
    assert actual == [
        ("2025-11-02T01:30:00-05:00", 1),
        ("2025-11-03T01:30:00-05:00", 0),
    ]
