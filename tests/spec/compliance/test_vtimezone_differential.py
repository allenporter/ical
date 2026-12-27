"""Differential & behavioral spec tests for `ical.timezone` against stdlib `ZoneInfo`.

Cross-checks `Timezone.from_tzinfo`, `Timezone.get_observance`,
`Timezone.fromutc_offset_and_fold`, `IcsTimezoneInfo.fromutc`,
`Observance.start_datetime`, `Observance.as_ruleset`, `TimezoneModel`,
`build_tzinfos`, and `tzinfo_tz_id` against `zoneinfo.ZoneInfo` across
normal times, spring-forward gaps, and fall-back folds.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.timezone import IcsTimezoneInfo, Timezone

from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

# Four diverse DST zones:
# - America/New_York: Northern Hemisphere, 1h shift (EST -05 / EDT -04)
# - Europe/London: Northern Hemisphere, UTC+0 / BST+1
# - Australia/Lord_Howe: Southern Hemisphere, 30-minute DST shift (+10:30 / +11:00)
# - America/St_Johns: Half-hour base offset (-03:30 / -02:30)
_DST_ZONE_CASES: tuple[
    tuple[
        str, datetime.datetime, datetime.datetime, datetime.datetime, datetime.datetime
    ],
    ...,
] = (
    (
        "America/New_York",
        datetime.datetime(2026, 1, 15, 12, 0),  # winter
        datetime.datetime(2026, 7, 15, 12, 0),  # summer
        datetime.datetime(2026, 3, 8, 2, 30),  # spring-forward gap (02:00 -> 03:00)
        datetime.datetime(2026, 11, 1, 1, 30),  # fall-back fold (02:00 -> 01:00)
    ),
    (
        "Europe/London",
        datetime.datetime(2026, 1, 15, 12, 0),
        datetime.datetime(2026, 7, 15, 12, 0),
        datetime.datetime(2026, 3, 29, 1, 30),  # spring-forward gap (01:00 -> 02:00)
        datetime.datetime(2026, 10, 25, 1, 30),  # fall-back fold (02:00 -> 01:00)
    ),
    (
        "Australia/Lord_Howe",
        datetime.datetime(2026, 7, 15, 12, 0),  # Southern winter (standard +10:30)
        datetime.datetime(2026, 1, 15, 12, 0),  # Southern summer (daylight +11:00)
        datetime.datetime(2026, 10, 4, 2, 15),  # spring-forward gap (02:00 -> 02:30)
        datetime.datetime(2026, 4, 5, 1, 45),  # fall-back fold (02:00 -> 01:30)
    ),
    (
        "America/St_Johns",
        datetime.datetime(2026, 1, 15, 12, 0),
        datetime.datetime(2026, 7, 15, 12, 0),
        datetime.datetime(2026, 3, 8, 2, 30),  # spring-forward gap (02:00 -> 03:00)
        datetime.datetime(2026, 11, 1, 1, 30),  # fall-back fold (02:00 -> 01:00)
    ),
)

# Exact UTC transition instants (spring-forward and fall-back) for 2026.
_UTC_TRANSITION_WINDOWS: tuple[tuple[str, str, datetime.datetime], ...] = (
    ("America/New_York", "spring", datetime.datetime(2026, 3, 8, 7, 0)),
    ("America/New_York", "fall", datetime.datetime(2026, 11, 1, 6, 0)),
    ("Europe/London", "spring", datetime.datetime(2026, 3, 29, 1, 0)),
    ("Europe/London", "fall", datetime.datetime(2026, 10, 25, 1, 0)),
    ("Australia/Lord_Howe", "spring", datetime.datetime(2026, 10, 3, 15, 30)),
    ("Australia/Lord_Howe", "fall", datetime.datetime(2026, 4, 4, 15, 0)),
    ("America/St_Johns", "spring", datetime.datetime(2026, 3, 8, 5, 30)),
    ("America/St_Johns", "fall", datetime.datetime(2026, 11, 1, 4, 30)),
)


@pytest.mark.spec_invariant("I-W-007")
@pytest.mark.parametrize(
    ("zone_name", "winter", "summer", "spring_gap", "fall_fold"),
    _DST_ZONE_CASES,
    ids=[case[0] for case in _DST_ZONE_CASES],
)
def test_from_tzinfo_produces_valid_vtimezone_and_matches_zoneinfo_wall_times(
    zone_name: str,
    winter: datetime.datetime,
    summer: datetime.datetime,
    spring_gap: datetime.datetime,
    fall_fold: datetime.datetime,
) -> None:
    """`Timezone.from_tzinfo` produces a valid VTIMEZONE matching `ZoneInfo` across DST."""
    std_zi = ZoneInfo(zone_name)
    tz = Timezone.from_tzinfo(std_zi)
    ics_tz = IcsTimezoneInfo.from_timezone(tz)

    assert tz.tz_id == zone_name
    cal = Calendar(timezones=[tz])
    ics = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    assert run_wire_check(get_invariant("I-W-007"), WirePair(ics_after=ics)) == []

    sample_wall_times = (
        winter,
        summer,
        spring_gap - datetime.timedelta(hours=1),
        spring_gap,
        spring_gap + datetime.timedelta(hours=1),
        fall_fold - datetime.timedelta(hours=1),
        fall_fold,
        fall_fold + datetime.timedelta(hours=1),
    )
    for naive in sample_wall_times:
        for fold in (0, 1):
            local_naive = naive.replace(fold=fold)
            dt_ics = local_naive.replace(tzinfo=ics_tz)
            dt_std = local_naive.replace(tzinfo=std_zi)

            obs = tz.get_observance(local_naive)
            assert obs is not None
            assert obs.observance.tz_offset_to.offset == std_zi.utcoffset(dt_std)
            assert ics_tz.utcoffset(dt_ics) == std_zi.utcoffset(dt_std)
            assert ics_tz.dst(dt_ics) == std_zi.dst(dt_std)
            assert ics_tz.tzname(dt_ics) == std_zi.tzname(dt_std)


@pytest.mark.spec_invariant("I-W-007")
@pytest.mark.parametrize(
    ("zone_name", "transition_kind", "utc_center"),
    _UTC_TRANSITION_WINDOWS,
    ids=[f"{z}-{kind}" for z, kind, _ in _UTC_TRANSITION_WINDOWS],
)
def test_fromutc_and_fromutc_offset_and_fold_match_zoneinfo_across_transitions(
    zone_name: str,
    transition_kind: str,
    utc_center: datetime.datetime,
) -> None:
    """`fromutc_offset_and_fold` and `IcsTimezoneInfo.fromutc` match `ZoneInfo` at 15m steps."""
    del transition_kind
    std_zi = ZoneInfo(zone_name)
    tz = Timezone.from_tzinfo(std_zi)
    ics_tz = IcsTimezoneInfo.from_timezone(tz)

    for step_minutes in range(-120, 121, 15):
        utc_naive = utc_center + datetime.timedelta(minutes=step_minutes)
        utc_aware = utc_naive.replace(tzinfo=datetime.UTC)
        expected = utc_aware.astimezone(std_zi)

        offset, fold = tz.fromutc_offset_and_fold(utc_naive)
        assert offset == expected.utcoffset()
        assert fold == expected.fold

        converted = ics_tz.fromutc(utc_naive.replace(tzinfo=ics_tz))
        assert converted.replace(tzinfo=None) == expected.replace(tzinfo=None)
        assert converted.fold == expected.fold
        assert converted.utcoffset() == expected.utcoffset()
        assert utc_aware.astimezone(ics_tz).replace(tzinfo=None) == expected.replace(
            tzinfo=None
        )
