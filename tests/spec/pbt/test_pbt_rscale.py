"""Hypothesis property-based tests for RFC 7529 (`RSCALE`) recurrence rules.

Exercises `I-W-022` (RSCALE, SKIP, leap-month `L` syntax and wire round-trip),
`I-W-023` (Gregorian boundary, SKIP expansion, monotonicity/deduplication,
COUNT/UNTIL bounds, and fast-path `iter_after`/`start_after` parity), and
`I-W-024` (CLDR calendar naming and deprecated alias equivalence).
"""

from __future__ import annotations

import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st
import pytest

from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.util import to_utc

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_RSCALE_SKIP = _INV_BY_ID["I-W-022"]
_INV_BOUNDARY_EXPANSION = _INV_BY_ID["I-W-023"]
_INV_CLDR_COMPAT_ITIP = _INV_BY_ID["I-W-024"]

_CRLF = EncodeOptions(crlf=True)

_RSCALES = ("GREGORIAN", "HEBREW", "ISLAMIC-CIVIL", "ISLAMIC-TBLA")
_SKIPS = (None, "OMIT", "BACKWARD", "FORWARD")
_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

# Include weird calendar geometry: 30-min DST (Lord Howe) and half-hour offset (St. John's).
_TZID_NAMES = (
    "America/New_York",
    "Australia/Lord_Howe",
    "America/St_Johns",
)


class _RscaleCase(NamedTuple):
    """Generated RFC 7529 recurrence scenario."""

    rscale: str
    dtstart_kind: str  # "DATE" | "UTC" | "TZID"
    dtstart_date: datetime.date
    dtstart_time: datetime.time
    tzid: str | None
    rrule_str: str
    count: int | None
    until_date: datetime.date | None
    until_utc: datetime.datetime | None


def _format_dtstart_line(case: _RscaleCase) -> str:
    d = case.dtstart_date
    if case.dtstart_kind == "DATE":
        return f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}"
    t = case.dtstart_time
    ts = f"{d.strftime('%Y%m%d')}T{t.strftime('%H%M%S')}"
    if case.dtstart_kind == "UTC":
        return f"DTSTART:{ts}Z"
    assert case.tzid is not None
    return f"DTSTART;TZID={case.tzid}:{ts}"


def _build_ics(case: _RscaleCase, *, uid: str = "rscale-pbt-1") -> str:
    dtstart_line = _format_dtstart_line(case)
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//SpecPBT//EN\r\n"
        "CALSCALE:GREGORIAN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        "DTSTAMP:20250101T000000Z\r\n"
        f"{dtstart_line}\r\n"
        f"RRULE:{case.rrule_str}\r\n"
        "SUMMARY:RSCALE PBT\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


def _materialize_event_dates_ics(uid: str, dates: list[datetime.date]) -> str:
    """Serialize expanded dates as materialized VEVENTs for I-W-023 verification."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SpecPBT//EN",
        "CALSCALE:GREGORIAN",
    ]
    for dt in dates:
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                "DTSTAMP:20250101T000000Z",
                f"DTSTART;VALUE=DATE:{dt.strftime('%Y%m%d')}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _occurrence_sort_key(
    val: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Return a comparable chronological key (UTC datetime or date)."""
    if isinstance(val, datetime.datetime):
        return to_utc(val)
    return val


@st.composite
def _rscale_case_strategy(
    draw: st.DrawFn,
    *,
    rscales: tuple[str, ...] = _RSCALES,
    allow_until: bool = True,
) -> _RscaleCase:
    """Generate a valid bounded RFC 7529 RSCALE recurrence rule."""
    rscale = draw(st.sampled_from(rscales))
    freq = draw(st.sampled_from(["YEARLY", "MONTHLY", "WEEKLY", "DAILY"]))
    interval = draw(st.integers(min_value=1, max_value=2))
    skip = draw(st.sampled_from(_SKIPS))

    dtstart_kind = draw(st.sampled_from(["DATE", "UTC", "TZID"]))
    # Include leap-day / month-end boundary dates alongside arbitrary dates.
    dtstart_date = draw(
        st.one_of(
            st.dates(
                min_value=datetime.date(2012, 1, 1),
                max_value=datetime.date(2030, 12, 31),
            ),
            st.sampled_from(
                [
                    datetime.date(2012, 2, 29),
                    datetime.date(2014, 2, 8),  # Hebrew 5L (Adar I) day 8
                    datetime.date(2016, 2, 29),
                    datetime.date(2024, 1, 31),
                    datetime.date(2025, 3, 30),
                ]
            ),
        )
    )
    dtstart_time = datetime.time(
        hour=draw(st.sampled_from([0, 2, 9, 14, 23])),
        minute=draw(st.sampled_from([0, 30])),
        second=0,
    )
    tzid = draw(st.sampled_from(_TZID_NAMES)) if dtstart_kind == "TZID" else None

    parts: list[str] = [f"RSCALE={rscale}", f"FREQ={freq}"]
    if interval > 1:
        parts.append(f"INTERVAL={interval}")
    if skip is not None:
        parts.append(f"SKIP={skip}")

    # Bound rule via COUNT or UNTIL so expansion is always fast and finite.
    use_count = True if not allow_until else draw(st.booleans())
    count: int | None = None
    until_date: datetime.date | None = None
    until_utc: datetime.datetime | None = None

    if use_count:
        count = draw(st.integers(min_value=1, max_value=8))
        parts.append(f"COUNT={count}")
    else:
        span_days = draw(st.integers(min_value=0, max_value=1460))
        until_date = dtstart_date + datetime.timedelta(days=span_days)
        if dtstart_kind == "DATE":
            parts.append(f"UNTIL={until_date.strftime('%Y%m%d')}")
        else:
            if dtstart_kind == "UTC":
                base_utc = datetime.datetime.combine(
                    dtstart_date, dtstart_time, tzinfo=datetime.UTC
                )
            else:
                assert tzid is not None
                base_utc = datetime.datetime.combine(
                    dtstart_date, dtstart_time, tzinfo=ZoneInfo(tzid)
                ).astimezone(datetime.UTC)
            until_utc = base_utc + datetime.timedelta(days=span_days)
            parts.append(f"UNTIL={until_utc.strftime('%Y%m%dT%H%M%SZ')}")

    # Optional BYMONTH (including Hebrew leap month 5L)
    if draw(st.booleans()):
        if rscale == "HEBREW":
            month_pool: list[str] = [*(str(m) for m in range(1, 13)), "5L"]
        else:
            month_pool = [str(m) for m in range(1, 13)]
        months = draw(
            st.lists(
                st.sampled_from(month_pool),
                min_size=1,
                max_size=2,
                unique=True,
            )
        )
        parts.append(f"BYMONTH={','.join(months)}")

    # Optional BYMONTHDAY (including 29..31 and negative -1)
    if draw(st.booleans()):
        day_pool = [1, 8, 15, 28, 29, 30, 31, -1]
        days = draw(
            st.lists(
                st.sampled_from(day_pool),
                min_size=1,
                max_size=2,
                unique=True,
            )
        )
        parts.append(f"BYMONTHDAY={','.join(str(d) for d in days)}")

    # Optional BYDAY (plain weekday codes, keeping evaluation fast & compatible with I-W-023)
    if draw(st.booleans()):
        weekdays = draw(
            st.lists(
                st.sampled_from(_WEEKDAYS),
                min_size=1,
                max_size=2,
                unique=True,
            )
        )
        parts.append(f"BYDAY={','.join(weekdays)}")

    return _RscaleCase(
        rscale=rscale,
        dtstart_kind=dtstart_kind,
        dtstart_date=dtstart_date,
        dtstart_time=dtstart_time,
        tzid=tzid,
        rrule_str=";".join(parts),
        count=count,
        until_date=until_date,
        until_utc=until_utc,
    )


@pytest.mark.spec_invariant("I-W-022", "I-W-023", "I-W-024")
@settings(max_examples=60, deadline=None)
@given(case=_rscale_case_strategy())
def test_pbt_rscale_wire_roundtrip_and_invariants(case: _RscaleCase) -> None:
    """RSCALE rules round-trip cleanly and satisfy I-W-022, I-W-023, and I-W-024."""
    ics_before = _build_ics(case)
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)

    pair = WirePair(ics_before=ics_before, ics_after=ics_after)
    assert not run_wire_check(_INV_RSCALE_SKIP, pair)
    assert not run_wire_check(_INV_BOUNDARY_EXPANSION, pair)
    assert not run_wire_check(_INV_CLDR_COMPAT_ITIP, pair)

    # Second round-trip is stable on the parsed Recur model.
    cal2 = IcsCalendarStream.calendar_from_ics(ics_after)
    assert cal2.events[0].rrule == cal.events[0].rrule


@pytest.mark.spec_invariant("I-W-023")
@settings(max_examples=60, deadline=None)
@given(case=_rscale_case_strategy())
def test_pbt_rscale_expansion_monotonicity_bounds_and_gregorian_oracle(
    case: _RscaleCase,
) -> None:
    """Expanded RSCALE occurrences are strictly monotonic, deduplicated, and bounded."""
    ics_before = _build_ics(case)
    cal = IcsCalendarStream.calendar_from_ics(ics_before)
    starts = [ev.start for ev in cal.timeline]

    # Strict chronological monotonicity + deduplication, and >= DTSTART.
    keys = [_occurrence_sort_key(s) for s in starts]
    assert all(keys[i] < keys[i + 1] for i in range(len(keys) - 1)), starts
    assert cal.events[0].dtstart is not None
    start_key = _occurrence_sort_key(cal.events[0].dtstart)
    assert all(k >= start_key for k in keys), starts

    # Type fidelity: DATE stays date (not datetime); DATE-TIME stays aware datetime.
    if case.dtstart_kind == "DATE":
        assert all(
            isinstance(s, datetime.date) and not isinstance(s, datetime.datetime)
            for s in starts
        )
    else:
        assert all(
            isinstance(s, datetime.datetime) and s.tzinfo is not None for s in starts
        )

    # COUNT / UNTIL bounds.
    if case.count is not None:
        assert len(starts) <= case.count
    if case.until_date is not None and case.dtstart_kind == "DATE":
        assert all(
            isinstance(s, datetime.date)
            and not isinstance(s, datetime.datetime)
            and s <= case.until_date
            for s in starts
        )
    if case.until_utc is not None:
        assert all(
            isinstance(s, datetime.datetime) and to_utc(s) <= case.until_utc
            for s in starts
        )

    # Materialized DATE occurrences satisfy I-W-023 (including clean-room Gregorian oracle).
    if case.dtstart_kind == "DATE" and starts:
        materialized = _materialize_event_dates_ics(
            "rscale-pbt-1",
            [s for s in starts if isinstance(s, datetime.date)],
        )
        errors = run_wire_check(
            _INV_BOUNDARY_EXPANSION,
            WirePair(ics_before=ics_before, ics_after=materialized),
        )
        assert not errors, errors


@pytest.mark.spec_invariant("I-W-023")
@settings(max_examples=50, deadline=None)
@given(
    case=_rscale_case_strategy(),
    offset_days=st.integers(min_value=-30, max_value=1500),
    probe_exact=st.booleans(),
)
def test_pbt_rscale_fast_path_equals_slow_path(
    case: _RscaleCase,
    offset_days: int,
    probe_exact: bool,
) -> None:
    """Fast-path iter_after and timeline.start_after match full scan filtered."""
    ics = _build_ics(case)
    cal = IcsCalendarStream.calendar_from_ics(ics)
    event = cal.events[0]
    assert event.rrule is not None
    assert event.dtstart is not None

    rrule_iter = event.rrule.as_rrule(event.dtstart)
    full_rule = list(rrule_iter)

    if probe_exact and full_rule:
        mid = full_rule[len(full_rule) // 2]
        cutoff_utc = (
            to_utc(mid)
            if isinstance(mid, datetime.datetime)
            else datetime.datetime.combine(mid, datetime.time.min, tzinfo=datetime.UTC)
        )
    else:
        cutoff_utc = datetime.datetime.combine(
            case.dtstart_date + datetime.timedelta(days=offset_days),
            case.dtstart_time,
            tzinfo=datetime.UTC,
        )

    # 1. RuleIterable.iter_after(cutoff) parity against full RuleIterable scan.
    fast_rule = list(rrule_iter.iter_after(cutoff_utc))

    if case.dtstart_kind == "DATE":
        cutoff_date = cutoff_utc.date()
        expected_tail = [d for d in full_rule if d >= cutoff_date]
        actual_tail = [d for d in fast_rule if d >= cutoff_date]
    else:
        expected_tail = [
            dt
            for dt in full_rule
            if isinstance(dt, datetime.datetime) and to_utc(dt) >= cutoff_utc
        ]
        actual_tail = [
            dt
            for dt in fast_rule
            if isinstance(dt, datetime.datetime) and to_utc(dt) >= cutoff_utc
        ]
    assert actual_tail == expected_tail

    # 2. Timeline.start_after(cutoff) parity against full timeline scan.
    full_timeline = [ev.start for ev in cal.timeline]
    fast_timeline = [ev.start for ev in cal.timeline.start_after(cutoff_utc)]
    if case.dtstart_kind == "DATE":
        expected_tl = [
            s
            for s in full_timeline
            if datetime.datetime.combine(s, datetime.time.min, tzinfo=datetime.UTC)
            > cutoff_utc
        ]
    else:
        expected_tl = [
            s
            for s in full_timeline
            if isinstance(s, datetime.datetime) and to_utc(s) > cutoff_utc
        ]
    assert fast_timeline == expected_tl


@pytest.mark.spec_invariant("I-W-024")
@settings(max_examples=30, deadline=None)
@given(
    alias_pair=st.sampled_from(
        [
            ("GREGORY", "GREGORIAN"),
            ("ISLAMICC", "ISLAMIC-CIVIL"),
        ]
    ),
    case=_rscale_case_strategy(rscales=("GREGORIAN",)),
)
def test_pbt_rscale_cldr_alias_equivalence(
    alias_pair: tuple[str, str],
    case: _RscaleCase,
) -> None:
    """CLDR deprecated aliases expand identically to their canonical RSCALE and pass I-W-024."""
    alias_name, canonical_name = alias_pair
    alias_case = case._replace(
        rscale=alias_name,
        rrule_str=case.rrule_str.replace(
            f"RSCALE={case.rscale}", f"RSCALE={alias_name}", 1
        ),
    )
    canon_case = case._replace(
        rscale=canonical_name,
        rrule_str=case.rrule_str.replace(
            f"RSCALE={case.rscale}", f"RSCALE={canonical_name}", 1
        ),
    )

    alias_ics = _build_ics(alias_case, uid="alias-1")
    canon_ics = _build_ics(canon_case, uid="alias-1")

    cal_alias = IcsCalendarStream.calendar_from_ics(alias_ics)
    cal_canon = IcsCalendarStream.calendar_from_ics(canon_ics)

    assert [ev.start for ev in cal_alias.timeline] == [
        ev.start for ev in cal_canon.timeline
    ]

    alias_after = IcsCalendarStream.calendar_to_ics(cal_alias, options=_CRLF)
    errors = run_wire_check(
        _INV_CLDR_COMPAT_ITIP,
        WirePair(ics_before=alias_ics, ics_after=alias_after),
    )
    assert not errors, errors
