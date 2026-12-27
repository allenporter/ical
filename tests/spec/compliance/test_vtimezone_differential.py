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
from ical.exceptions import CalendarParseError
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty
from ical.timezone import (
    IcsTimezoneInfo,
    Observance,
    Timezone,
    TimezoneModel,
    build_tzinfos,
    tzinfo_tz_id,
)
from ical.types import Recur, UtcOffset
from ical.tzif.timezoneinfo import TimezoneInfoError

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


def _custom_timezone(tz_id: str = "X-Spec/Custom-Zone") -> Timezone:
    """Build a synthetic VTIMEZONE with annual standard and daylight observances."""
    return Timezone(
        tzid=tz_id,
        standard=[
            Observance(
                dtstart=datetime.datetime(2020, 11, 1, 2, 0),
                tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-4)),
                tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-5)),
                rrule=Recur.from_rrule("FREQ=YEARLY;BYMONTH=11;BYDAY=1SU"),
                tzname=["CSTX"],
            )
        ],
        daylight=[
            Observance(
                dtstart=datetime.datetime(2020, 3, 8, 2, 0),
                tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
                tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
                rrule=Recur.from_rrule("FREQ=YEARLY;BYMONTH=3;BYDAY=2SU"),
                tzname=["CDTX"],
            )
        ],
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


def test_get_observance_rejects_aware_datetime() -> None:
    """`Timezone.get_observance` requires a naive local wall-clock datetime."""
    tz = Timezone.from_tzinfo(ZoneInfo("America/New_York"))
    with pytest.raises(ValueError, match="local time"):
        tz.get_observance(datetime.datetime(2026, 6, 1, 12, 0, tzinfo=datetime.UTC))


def test_from_tzinfo_returns_independent_copy_for_ics_timezone_info() -> None:
    """`Timezone.from_tzinfo` deep-copies an `IcsTimezoneInfo`'s backing `Timezone`."""
    original = _custom_timezone()
    ics_tz = IcsTimezoneInfo.from_timezone(original)

    copied = Timezone.from_tzinfo(ics_tz)
    assert copied == original
    assert copied is not original

    copied.standard[0].tz_name.append("MUTATED")
    assert original.standard[0].tz_name == ["CSTX"]


def test_from_tzinfo_rejects_fixed_offset_and_control_char_tzids() -> None:
    """`Timezone.from_tzinfo` rejects fixed-offset `datetime.timezone` and invalid TZIDs."""
    with pytest.raises(TimezoneInfoError, match="Fixed-offset"):
        Timezone.from_tzinfo(datetime.timezone(datetime.timedelta(hours=2)))

    class _BadTzInfo(datetime.tzinfo):
        def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
            return datetime.timedelta(0)

        def dst(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
            return datetime.timedelta(0)

        def tzname(self, dt: datetime.datetime | None) -> str | None:
            return "Bad\x00Tz"

        def __str__(self) -> str:
            return "Bad\x00Tz"

    with pytest.raises(TimezoneInfoError, match="control characters"):
        Timezone.from_tzinfo(_BadTzInfo())


def test_observance_start_datetime_and_as_ruleset_utc_until_conversion() -> None:
    """`Observance.start_datetime` exposes `dtstart` and `as_ruleset` converts UTC UNTIL."""
    obs = Observance(
        dtstart=datetime.datetime(2024, 3, 10, 2, 0),
        tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
        tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
        rrule=Recur.from_rrule(
            "FREQ=YEARLY;BYMONTH=3;BYDAY=2SU;UNTIL=20260308T070000Z"
        ),
        rdate=[datetime.datetime(2025, 4, 1, 2, 0)],
        tzname=["EDT"],
    )

    assert obs.start_datetime == datetime.datetime(2024, 3, 10, 2, 0)
    onsets = list(obs.as_ruleset())
    assert onsets == [
        datetime.datetime(2024, 3, 10, 2, 0),
        datetime.datetime(2025, 3, 9, 2, 0),
        datetime.datetime(2025, 4, 1, 2, 0),
        datetime.datetime(2026, 3, 8, 2, 0),
    ]


def test_observance_rejects_aware_dtstart_and_rdate() -> None:
    """RFC 5545 §3.6.5 requires VTIMEZONE observance DTSTART and RDATE in local time."""
    with pytest.raises(CalendarParseError, match="local time"):
        Observance(
            dtstart=datetime.datetime(2024, 3, 10, 2, 0, tzinfo=datetime.UTC),
            tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
            tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
        )

    with pytest.raises(CalendarParseError, match="local time"):
        Observance(
            dtstart=datetime.datetime(2024, 3, 10, 2, 0),
            tzoffsetfrom=UtcOffset(offset=datetime.timedelta(hours=-5)),
            tzoffsetto=UtcOffset(offset=datetime.timedelta(hours=-4)),
            rdate=[datetime.datetime(2025, 3, 9, 2, 0, tzinfo=datetime.UTC)],
        )


def test_tzinfo_tz_id_and_build_tzinfos_resolution() -> None:
    """`tzinfo_tz_id` and `build_tzinfos` skip native IANA zones and map custom VTIMEZONEs."""
    custom_tz = _custom_timezone("X-Spec/Custom-Zone")
    ny_tz = Timezone.from_tzinfo(ZoneInfo("America/New_York"))
    utc_tz = Timezone(
        tzid="UTC",
        standard=[
            Observance(
                dtstart=datetime.datetime(1970, 1, 1, 0, 0),
                tzoffsetfrom=UtcOffset(offset=datetime.timedelta(0)),
                tzoffsetto=UtcOffset(offset=datetime.timedelta(0)),
                tzname=["UTC"],
            )
        ],
    )

    assert tzinfo_tz_id(ZoneInfo("America/New_York")) == "America/New_York"
    assert (
        tzinfo_tz_id(IcsTimezoneInfo.from_timezone(custom_tz)) == "X-Spec/Custom-Zone"
    )

    tzinfos = build_tzinfos([utc_tz, ny_tz, custom_tz])
    # Native IANA zones (including UTC and America/New_York) are handled directly
    # by stdlib ZoneInfo; custom VTIMEZONEs fall back to IcsTimezoneInfo.
    assert "UTC" not in tzinfos
    assert "America/New_York" not in tzinfos
    assert isinstance(tzinfos["X-Spec/Custom-Zone"], IcsTimezoneInfo)

    # Custom VTIMEZONE resolves fall-back fold via IcsTimezoneInfo.fromutc.
    custom_info = tzinfos["X-Spec/Custom-Zone"]
    first_130 = datetime.datetime(2026, 11, 1, 5, 30, tzinfo=datetime.UTC).astimezone(
        custom_info
    )
    second_130 = datetime.datetime(2026, 11, 1, 6, 30, tzinfo=datetime.UTC).astimezone(
        custom_info
    )
    assert first_130.replace(tzinfo=None) == datetime.datetime(2026, 11, 1, 1, 30)
    assert first_130.fold == 0
    assert first_130.utcoffset() == datetime.timedelta(hours=-4)
    assert second_130.replace(tzinfo=None) == datetime.datetime(2026, 11, 1, 1, 30)
    assert second_130.fold == 1
    assert second_130.utcoffset() == datetime.timedelta(hours=-5)


def test_timezone_model_first_pass_parse() -> None:
    """`TimezoneModel` extracts `VTIMEZONE` components from a parsed VCALENDAR."""
    vtz_component = ParsedComponent(
        name="vtimezone",
        properties=[ParsedProperty(name="tzid", value="X-Spec/First-Pass")],
        components=[
            ParsedComponent(
                name="standard",
                properties=[
                    ParsedProperty(name="dtstart", value="20200101T000000"),
                    ParsedProperty(name="tzoffsetfrom", value="+0200"),
                    ParsedProperty(name="tzoffsetto", value="+0200"),
                    ParsedProperty(name="tzname", value="FPST"),
                ],
            )
        ],
    )
    parsed_cal = ParsedComponent(name="vcalendar", components=[vtz_component])
    model = TimezoneModel.model_validate(parsed_cal.as_dict())
    assert len(model.timezones) == 1
    assert model.timezones[0].tz_id == "X-Spec/First-Pass"
    assert model.timezones[0].standard[0].tz_offset_to.offset == datetime.timedelta(
        hours=2
    )
