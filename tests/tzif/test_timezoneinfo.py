"""Tests for the tzif library."""

import datetime
from importlib import resources
from pathlib import Path
import subprocess
import sys
from typing import Any
from unittest.mock import patch
import zoneinfo

import pytest

from ical.compat import timezone_compat
from ical.tzif import timezoneinfo, tz_rule


IGNORED_TIMEZONES = {
    "Asia/Hanoi",  # Not in tzdata
}


def test_invalid_zoneinfo() -> None:
    """Verify exception handling for an invalid timezone."""

    with pytest.raises(timezoneinfo.TimezoneInfoError, match="Unable to find timezone"):
        timezoneinfo.read("invalid")


@pytest.mark.parametrize(
    "key,dtstarts,expected_tzname,expected_offset",
    [
        (
            "America/Los_Angeles",
            [
                datetime.datetime(2021, 3, 14, 1, 59, 0),
                datetime.datetime(2021, 3, 14, 2, 0, 0),
                datetime.datetime(2021, 11, 7, 2, 0, 0),
                datetime.datetime(2022, 3, 13, 1, 59, 0),
                datetime.datetime(2022, 3, 13, 2, 0, 0),
                datetime.datetime(2022, 11, 6, 2, 0, 0),
                datetime.datetime(2023, 3, 12, 1, 59, 0),
                datetime.datetime(2023, 3, 12, 2, 0, 0),
                datetime.datetime(2023, 11, 5, 2, 0, 0),
            ],
            "PST",
            datetime.timedelta(hours=-8),
        ),
        (
            "America/Los_Angeles",
            [
                datetime.datetime(2021, 3, 14, 2, 0, 0, fold=1),
                datetime.datetime(2021, 3, 14, 3, 0, 0),
                datetime.datetime(2021, 11, 7, 1, 59, 0),
                datetime.datetime(2022, 3, 13, 2, 0, 0, fold=1),
                datetime.datetime(2022, 3, 13, 3, 0, 0),
                datetime.datetime(2022, 11, 6, 1, 59, 0),
                datetime.datetime(2023, 3, 12, 2, 0, 0, fold=1),
                datetime.datetime(2023, 3, 12, 3, 0, 0),
                datetime.datetime(2023, 11, 5, 1, 59, 0),
            ],
            "PDT",
            datetime.timedelta(hours=-7),
        ),
        (
            "Europe/Warsaw",
            [
                datetime.datetime(2021, 3, 28, 1, 59, 0),
                datetime.datetime(2021, 3, 28, 2, 0, 0),
                datetime.datetime(2021, 10, 31, 3, 0, 0),
                datetime.datetime(2022, 3, 27, 1, 59, 0),
                datetime.datetime(2022, 3, 27, 2, 0, 0),
                datetime.datetime(2022, 10, 30, 3, 0, 0),
                datetime.datetime(2023, 3, 26, 1, 59, 0),
                datetime.datetime(2023, 3, 26, 2, 0, 0),
                datetime.datetime(2023, 10, 29, 3, 0, 0),
                datetime.datetime(2024, 3, 31, 1, 59, 0),
                datetime.datetime(2024, 3, 31, 2, 0, 0),
                datetime.datetime(2024, 10, 27, 3, 0, 0),
            ],
            "CET",
            datetime.timedelta(hours=1),
        ),
        (
            "Europe/Warsaw",
            [
                datetime.datetime(2021, 3, 28, 2, 0, 0, fold=1),
                datetime.datetime(2021, 3, 28, 3, 0, 0),
                datetime.datetime(2021, 10, 31, 2, 59, 0),
                datetime.datetime(2022, 3, 27, 2, 0, 0, fold=1),
                datetime.datetime(2022, 3, 27, 3, 0, 0),
                datetime.datetime(2022, 10, 30, 2, 59, 0),
                datetime.datetime(2023, 3, 26, 2, 0, 0, fold=1),
                datetime.datetime(2023, 3, 26, 3, 0, 0),
                datetime.datetime(2023, 10, 29, 2, 59, 0),
                datetime.datetime(2024, 3, 31, 2, 0, 0, fold=1),
                datetime.datetime(2024, 3, 31, 3, 0, 0),
                datetime.datetime(2024, 10, 27, 2, 59, 0),
            ],
            "CEST",
            datetime.timedelta(hours=2),
        ),
        (
            "Asia/Tokyo",
            [
                # Fixed offset anytime of year
                datetime.datetime(2021, 1, 1, 0, 0, 0),
                datetime.datetime(2022, 3, 1, 0, 0, 0),
                datetime.datetime(2022, 6, 1, 0, 0, 0),
                datetime.datetime(2023, 7, 1, 0, 0, 0),
                datetime.datetime(2023, 12, 1, 0, 0, 0),
            ],
            "JST",
            datetime.timedelta(hours=9),
        ),
        (
            "America/St_Thomas",
            [
                # Fixed offset anytime of year
                datetime.datetime(2021, 1, 1, 0, 0, 0),
                datetime.datetime(2022, 3, 1, 0, 0, 0),
                datetime.datetime(2022, 6, 1, 0, 0, 0),
                datetime.datetime(2023, 7, 1, 0, 0, 0),
                datetime.datetime(2023, 12, 1, 0, 0, 0),
            ],
            "AST",
            datetime.timedelta(hours=-4),
        ),
        (
            "Pacific/Auckland",
            [
                # NZST (standard time, April-September)
                datetime.datetime(2025, 7, 1, 9, 0, 0),
                datetime.datetime(2025, 4, 7, 9, 0, 0),
            ],
            "NZST",
            datetime.timedelta(hours=12),
        ),
        (
            "Pacific/Auckland",
            [
                # NZDT (daylight time, September-April)
                datetime.datetime(2025, 10, 8, 9, 0, 0),
                datetime.datetime(2025, 12, 8, 15, 0, 0),
                datetime.datetime(2026, 2, 1, 9, 0, 0),
            ],
            "NZDT",
            datetime.timedelta(hours=13),
        ),
        (
            "Europe/Dublin",
            [
                # GMT (winter time, explicit 0 offset in IST-1GMT0)
                datetime.datetime(2024, 1, 15, 12, 0, 0),
                datetime.datetime(2024, 10, 27, 2, 0, 0),
                datetime.datetime(2024, 3, 31, 0, 59, 0),
            ],
            "GMT",
            datetime.timedelta(hours=0),
        ),
        (
            "Atlantic/Azores",
            [
                datetime.datetime(2024, 1, 15, 12, 0, 0),
                datetime.datetime(2024, 3, 30, 23, 59, 0),
                datetime.datetime(2024, 10, 27, 1, 0, 0),
            ],
            "-01",
            datetime.timedelta(hours=-1),
        ),
        (
            "Atlantic/Azores",
            [
                datetime.datetime(2024, 3, 31, 0, 0, 0, fold=1),
                datetime.datetime(2024, 7, 15, 12, 0, 0),
                datetime.datetime(2024, 10, 27, 0, 59, 0),
            ],
            "+00",
            datetime.timedelta(hours=0),
        ),
    ],
)
def test_tzinfo(
    key: str,
    dtstarts: list[datetime.datetime],
    expected_tzname: str,
    expected_offset: datetime.timedelta,
) -> None:
    """Test TzInfo implementation for known date/times."""
    tz_info = timezoneinfo.read_tzinfo(key)
    for dtstart in dtstarts:
        value = dtstart.replace(tzinfo=tz_info)
        assert tz_info.tzname(value) == expected_tzname, f"For {dtstart}"
        assert tz_info.utcoffset(value) == expected_offset, f"For {dtstart}"

    assert tz_info.utcoffset(None) is None
    assert tz_info.tzname(None) is None
    assert tz_info.dst(None) is None


def test_rrule_str() -> None:
    """Test rule implementations for std and dst."""
    result = timezoneinfo.read("America/New_York")
    assert result.rule
    assert result.rule.dst_start
    assert isinstance(result.rule.dst_start, tz_rule.RuleDate)
    assert result.rule.dst_start.rrule_str == "FREQ=YEARLY;BYMONTH=3;BYDAY=2SU"
    assert result.rule.dst_end
    assert isinstance(result.rule.dst_end, tz_rule.RuleDate)
    assert result.rule.dst_end.rrule_str == "FREQ=YEARLY;BYMONTH=11;BYDAY=1SU"


@pytest.mark.parametrize("key", sorted(zoneinfo.available_timezones()))
def test_all_zoneinfo(key: str) -> None:
    """Verify that all available timezones in the system have valid tzdata."""
    if key.startswith("System") or key == "localtime" or key in IGNORED_TIMEZONES:
        return

    result = timezoneinfo.read(key)
    assert result.rule

    if result.rule.dst_start:
        assert result.rule.dst_end
        assert isinstance(result.rule.dst_start, tz_rule.RuleDate)
        assert isinstance(result.rule.dst_end, tz_rule.RuleDate)
        # Verify a rule can be constructed
        assert next(iter(result.rule.dst_start.as_rrule()))
        assert next(iter(result.rule.dst_end.as_rrule()))
    else:
        # Fixed offset
        assert result.rule
        assert result.rule.std
        assert result.rule.std.name
        assert not result.rule.dst

    # Verify there is a paresable tz rule
    timezoneinfo.TzInfo.from_timezoneinfo(result)


def test_read_tzinfo_value_error() -> None:
    """Test TzInfo implementation for known date/times."""
    with (
        patch("ical.tzif.timezoneinfo._read_tzdata_timezones", return_value=["X/Y"]),
        patch("ical.tzif.timezoneinfo._find_tzfile"),
        patch(
            "ical.tzif.timezoneinfo.read_tzif_rule",
            side_effect=ValueError("zoneinfo file did not contain magic header"),
        ),
        pytest.raises(
            timezoneinfo.TimezoneInfoError, match="Unable to load tzdata file: X/Y"
        ),
    ):
        timezoneinfo.read_tzinfo("X/Y")


def test_read_tzinfo_missing_rule_raises_error() -> None:
    """Verify read_tzinfo raises TimezoneInfoError when a zone has no POSIX rule."""
    with (
        patch("ical.tzif.timezoneinfo._read_tzdata_timezones", return_value=["X/V1"]),
        patch("ical.tzif.timezoneinfo._find_tzfile"),
        patch("ical.tzif.timezoneinfo.read_tzif_rule", return_value=None),
        pytest.raises(
            timezoneinfo.TimezoneInfoError, match="Unable create TzInfo: X/V1"
        ),
    ):
        timezoneinfo.read_tzinfo("X/V1")


def test_read_rule_tzdata_file_not_found_raises_error() -> None:
    """Verify missing tzdata zone files fall through and raise when absent on disk."""
    with (
        patch(
            "ical.tzif.timezoneinfo._read_tzdata_timezones",
            return_value={"America/Nonexistent_Zone"},
        ),
        pytest.raises(
            timezoneinfo.TimezoneInfoError,
            match="Unable to find timezone data for America/Nonexistent_Zone",
        ),
    ):
        timezoneinfo.read_rule("America/Nonexistent_Zone")


@pytest.mark.parametrize(
    "key",
    [
        pytest.param("America/Custom_Fallback", id="existing-tzdata-subpackage"),
        pytest.param("Custom/Fallback", id="missing-tzdata-subpackage"),
    ],
)
def test_read_falls_back_to_tzpath_when_missing_from_tzdata(
    key: str, tmp_path: Path
) -> None:
    """Verify zones absent from tzdata fall back to local TZPATH files."""
    tzfile = tmp_path / key
    tzfile.parent.mkdir(parents=True, exist_ok=True)
    tzfile.write_bytes(
        resources.files("tzdata.zoneinfo.America").joinpath("New_York").read_bytes()
    )

    original_tzpath = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(tmp_path)])
    timezoneinfo._read_system_timezones.cache_clear()
    timezoneinfo._find_tzfile.cache_clear()
    timezoneinfo._read_cache.cache_clear()
    try:
        result = timezoneinfo.read(key)
    finally:
        zoneinfo.reset_tzpath(original_tzpath)
        timezoneinfo._read_system_timezones.cache_clear()
        timezoneinfo._find_tzfile.cache_clear()
        timezoneinfo._read_cache.cache_clear()

    assert result.rule is not None
    assert result.rule.std.name == "EST"
    assert result.rule.dst is not None
    assert result.rule.dst.name == "EDT"


def test_read_tzdata_value_error_raises_error() -> None:
    """Verify corrupt tzdata payloads still raise a tzdata module error."""
    timezoneinfo._read_cache.cache_clear()
    try:
        with (
            patch(
                "ical.tzif.timezoneinfo.read_tzif",
                side_effect=ValueError("bad tzif"),
            ),
            pytest.raises(
                timezoneinfo.TimezoneInfoError,
                match="Unable to load tzdata module: America/New_York",
            ),
        ):
            timezoneinfo.read("America/New_York")
    finally:
        timezoneinfo._read_cache.cache_clear()


def test_import_preloads_rules_only_without_runtime_disk_io() -> None:
    """Importing timezoneinfo preloads footer rules for zero-I/O runtime lookups.

    Verifies in a fresh interpreter (independent of test order) that after
    import, `read_rule`, `read_tzinfo`, and `Timezone.from_tzif` perform
    no filesystem or package-resource reads, while full `read` still loads
    transitions on demand.
    """
    script = """
import builtins
from importlib import resources
from ical.timezone import Timezone
from ical.tzif import timezoneinfo

def _block_io(*args, **kwargs):
    raise RuntimeError("unexpected runtime disk I/O")

builtins.open = _block_io
resources.files = _block_io

rule = timezoneinfo.read_rule("America/Los_Angeles")
assert rule is not None and rule.std.name == "PST"

tz_info = timezoneinfo.read_tzinfo("America/Los_Angeles")
assert str(tz_info) == "America/Los_Angeles"

vtimezone = Timezone.from_tzif("America/Los_Angeles")
assert vtimezone.tz_id == "America/Los_Angeles"

try:
    timezoneinfo.read("America/Los_Angeles")
except RuntimeError as err:
    assert "unexpected runtime disk I/O" in str(err)
else:
    raise AssertionError("expected full read() to load transitions on demand")
"""
    subprocess.run([sys.executable, "-c", script], check=True)


def test_dst_caches_transitions_per_year() -> None:
    """TzInfo.dst() should compute year transitions at most once per (rule_date, year)."""
    tz = timezoneinfo.read_tzinfo("America/Los_Angeles")
    timezoneinfo._get_rule_date_transition.cache_clear()
    try:
        # Hammer dst() with many datetimes in only two distinct years.
        for _ in range(1000):
            tz.dst(datetime.datetime(2024, 3, 15, 12, 0, 0))
            tz.dst(datetime.datetime(2024, 11, 15, 12, 0, 0))
            tz.dst(datetime.datetime(2025, 3, 15, 12, 0, 0))
            tz.dst(datetime.datetime(2025, 11, 15, 12, 0, 0))
        info = timezoneinfo._get_rule_date_transition.cache_info()
    finally:
        timezoneinfo._get_rule_date_transition.cache_clear()

    # Two distinct years * two transition rules (dst_start + dst_end) = 4 misses;
    # 1000 iterations * 4 dst() calls * 2 transitions = 8000 total lookups.
    assert info.misses == 4
    assert info.hits == 7996


@pytest.mark.parametrize(
    ("tz_str", "transition"),
    [
        pytest.param(
            "STD0DST-1,M2.5.4/2,M10.5.0/2",
            datetime.datetime(2024, 2, 29, 2, 0),
            id="leap-feb-5th-thursday",
        ),
        pytest.param(
            "STD0DST-1,M2.5.0/2,M10.5.0/2",
            datetime.datetime(2024, 2, 25, 2, 0),
            id="leap-feb-4th-sunday",
        ),
        pytest.param(
            "STD0DST-1,M2.5.6/2,M10.5.0/2",
            datetime.datetime(2025, 2, 22, 2, 0),
            id="non-leap-feb-4th-saturday",
        ),
        pytest.param(
            "STD0DST-1,M3.3.1/2,M10.5.0/2",
            datetime.datetime(2024, 3, 18, 2, 0),
            id="week-3-monday",
        ),
    ],
)
def test_tzinfo_rule_date_calendar_edges(
    tz_str: str,
    transition: datetime.datetime,
) -> None:
    """Verify TzInfo DST transitions for February leap/non-leap and week-3 rules."""
    tz = timezoneinfo.TzInfo(tz_rule.parse_tz_rule(tz_str))
    before = transition - datetime.timedelta(minutes=1)
    after = transition + datetime.timedelta(hours=1)
    assert tz.utcoffset(before) == datetime.timedelta(0)
    assert tz.utcoffset(after) == datetime.timedelta(hours=1)


@pytest.mark.benchmark(min_rounds=1, warmup=False)
def test_benchmark_dst_repeated_calls(benchmark: Any) -> None:
    """Benchmark TzInfo.dst() across repeated calls within the same year.

    With the per-year cache in place, `dst()` should be effectively
    O(1) after the first call for a given year. Without it, every call
    rebuilt two `dateutil.rrule.rrule` instances. This benchmark
    exercises the hot path and is intended to surface regressions in
    the cache.
    """
    tz = timezoneinfo.read_tzinfo("America/Los_Angeles")
    # Pre-generate a list of datetimes spanning two years so the cache
    # is exercised but year transitions are amortized.
    dts = [
        datetime.datetime(2024 + (i % 2), 1 + (i % 12), 1 + (i % 28), 12, 0, 0)
        for i in range(1000)
    ]

    def call_dst() -> int:
        count = 0
        for dt in dts:
            tz.dst(dt)
            count += 1
        return count

    result = benchmark(call_dst)
    assert result == len(dts)


@pytest.mark.parametrize(
    "key,spring_utc,fall_utc",
    [
        (
            "America/Los_Angeles",
            datetime.datetime(2023, 3, 12, 9, 0, tzinfo=datetime.UTC),
            datetime.datetime(2023, 11, 5, 8, 0, tzinfo=datetime.UTC),
        ),
        (
            "Europe/Warsaw",
            datetime.datetime(2023, 3, 26, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2023, 10, 29, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            "Australia/Sydney",
            datetime.datetime(2024, 10, 5, 15, 0, tzinfo=datetime.UTC),
            datetime.datetime(2024, 4, 6, 15, 0, tzinfo=datetime.UTC),
        ),
        (
            "Australia/Lord_Howe",
            datetime.datetime(2024, 10, 5, 14, 30, tzinfo=datetime.UTC),
            datetime.datetime(2024, 4, 6, 14, 0, tzinfo=datetime.UTC),
        ),
        (
            "Asia/Tokyo",
            datetime.datetime(2023, 3, 12, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2023, 12, 31, 14, 0, tzinfo=datetime.UTC),
        ),
        (
            "Europe/Dublin",
            datetime.datetime(2024, 3, 31, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2024, 10, 27, 0, 0, tzinfo=datetime.UTC),
        ),
        (
            "Atlantic/Azores",
            datetime.datetime(2024, 3, 31, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2024, 10, 27, 0, 0, tzinfo=datetime.UTC),
        ),
    ],
)
def test_tzinfo_pep495_parity_with_zoneinfo(
    key: str,
    spring_utc: datetime.datetime,
    fall_utc: datetime.datetime,
) -> None:
    """Verify TzInfo matches ZoneInfo for fold=0/fold=1 and fromutc() across transitions."""
    tz = timezoneinfo.read_tzinfo(key)
    zi = zoneinfo.ZoneInfo(key)

    # 1. Sweep UTC instants in 15-minute steps across both transitions (tests fromutc + round-trip)
    for base_utc in (spring_utc, fall_utc):
        for step in range(16):
            u = base_utc + datetime.timedelta(minutes=15 * step)
            local_tz = u.astimezone(tz)
            local_zi = u.astimezone(zi)
            assert local_tz.replace(tzinfo=None) == local_zi.replace(tzinfo=None)
            assert local_tz.fold == local_zi.fold
            assert local_tz.utcoffset() == local_zi.utcoffset()
            assert local_tz.dst() == local_zi.dst()
            assert local_tz.astimezone(datetime.UTC) == u

            # Also verify both fold=0 and fold=1 on local wall times around the transition
            for fold in (0, 1):
                wall_naive = (
                    base_utc.replace(tzinfo=None)
                    + (local_zi.utcoffset() or datetime.timedelta(0))
                ) + datetime.timedelta(minutes=15 * step - 60)
                d_tz = wall_naive.replace(tzinfo=tz, fold=fold)
                d_zi = wall_naive.replace(tzinfo=zi, fold=fold)
                assert d_tz.utcoffset() == d_zi.utcoffset()
                assert d_tz.dst() == d_zi.dst()


def test_tzinfo_fromutc_validation() -> None:
    """Verify TzInfo.fromutc validates argument type and tzinfo identity."""
    tz = timezoneinfo.read_tzinfo("America/Los_Angeles")
    other = timezoneinfo.read_tzinfo("America/New_York")
    with pytest.raises(TypeError, match="datetime argument"):
        tz.fromutc("2023-11-05")  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match=r"dt\.tzinfo is not self"):
        tz.fromutc(datetime.datetime(2023, 11, 5, 9, 0, tzinfo=other))


_TZDATA_ZONES = sorted(
    resources.files("tzdata").joinpath("zones").read_text(encoding="utf-8").splitlines()
)


@pytest.mark.parametrize("key", _TZDATA_ZONES)
def test_tzinfo_posix_rule_parity_with_zoneinfo(key: str) -> None:
    """Verify our timezone rules agree with Python's ZoneInfo for every IANA zone.

    Checks each timezone bundled in `tzdata` around its daylight-saving
    transitions (plus four dates across the year) to catch off-by-one-day or
    offset bugs. Uses year 2090 so both implementations are running their
    recurring rule (after all hardcoded historical/Ramadan transition tables
    end), and loads `ZoneInfo` from the same `tzdata` files to avoid
    mismatches with the host OS timezone database.
    """
    result = timezoneinfo.read(key)
    assert result.rule is not None
    tz = timezoneinfo.TzInfo(result.rule, key)
    parts = key.split("/")
    package = ".".join(["tzdata.zoneinfo", *parts[:-1]])
    with resources.files(package).joinpath(parts[-1]).open("rb") as tzdata_file:
        zi = zoneinfo.ZoneInfo.from_file(tzdata_file, key=key)

    sample_utcs: list[datetime.datetime] = [
        datetime.datetime(2090, month, 15, 12, 0, tzinfo=datetime.UTC)
        for month in (1, 4, 7, 10)
    ]
    for rule_date in (result.rule.dst_start, result.rule.dst_end):
        if not isinstance(rule_date, tz_rule.RuleDate):
            continue
        trans_local = next(iter(rule_date.as_rrule(datetime.datetime(2090, 1, 1))))
        trans_approx_utc = (
            trans_local.replace(tzinfo=datetime.UTC) - result.rule.std.offset
        )
        sample_utcs.extend(
            trans_approx_utc + datetime.timedelta(hours=delta_h)
            for delta_h in range(-72, 73, 2)
        )

    for u in sample_utcs:
        local_tz = u.astimezone(tz)
        local_zi = u.astimezone(zi)
        assert (
            local_tz.utcoffset(),
            local_tz.dst(),
            local_tz.fold,
            local_tz.tzname(),
        ) == (
            local_zi.utcoffset(),
            local_zi.dst(),
            local_zi.fold,
            local_zi.tzname(),
        ), f"{key} @ {u.isoformat()}"


@pytest.mark.parametrize("key", _TZDATA_ZONES)
def test_tzinfo_local_fold_parity_with_zoneinfo(key: str) -> None:
    """Verify TzInfo matches ZoneInfo on local wall-clock fold=0/fold=1 around transitions."""
    result = timezoneinfo.read(key)
    assert result.rule is not None
    tz = timezoneinfo.TzInfo(result.rule, key)
    parts = key.split("/")
    package = ".".join(["tzdata.zoneinfo", *parts[:-1]])
    with resources.files(package).joinpath(parts[-1]).open("rb") as tzdata_file:
        zi = zoneinfo.ZoneInfo.from_file(tzdata_file, key=key)

    mismatches: list[
        tuple[str, int, datetime.timedelta | None, datetime.timedelta | None]
    ] = []
    for rule_date in (result.rule.dst_start, result.rule.dst_end):
        if not isinstance(rule_date, tz_rule.RuleDate):
            continue
        trans_local = next(iter(rule_date.as_rrule(datetime.datetime(2090, 1, 1))))
        for delta_m in (-60, -1, 0, 1, 30, 60, 120):
            wall = trans_local + datetime.timedelta(minutes=delta_m)
            for fold in (0, 1):
                d_tz = wall.replace(tzinfo=tz, fold=fold)
                d_zi = wall.replace(tzinfo=zi, fold=fold)
                if (d_tz.utcoffset(), d_tz.dst(), d_tz.tzname()) != (
                    d_zi.utcoffset(),
                    d_zi.dst(),
                    d_zi.tzname(),
                ):
                    mismatches.append(
                        (wall.isoformat(), fold, d_tz.utcoffset(), d_zi.utcoffset())
                    )
    assert mismatches == [], f"{key} local fold mismatches: {mismatches[:5]}"


def test_resolve_tzinfo_extended_returns_zoneinfo() -> None:
    """Extended Windows aliases resolve to historically accurate ZoneInfo."""
    tz = timezoneinfo.resolve_tzinfo("Eastern Standard Time", extended=True)
    assert isinstance(tz, zoneinfo.ZoneInfo)
    assert tz.key == "America/New_York"
    # Pre-2007 US DST ended on the last Sunday of October; a POSIX-footer-only
    # TzInfo would wrongly report EDT (-04:00) on 2005-11-01.
    historical = datetime.datetime(2005, 11, 1, 12, 0, tzinfo=tz)
    assert historical.utcoffset() == datetime.timedelta(hours=-5)


def test_resolve_tzinfo_allow_invalid() -> None:
    """resolve_tzinfo returns None when allow_invalid=True and raises otherwise."""
    assert timezoneinfo.resolve_tzinfo("Invalid/Zone", allow_invalid=True) is None
    with pytest.raises(
        timezoneinfo.TimezoneInfoError, match="Unable to resolve timezone: Invalid/Zone"
    ):
        timezoneinfo.resolve_tzinfo("Invalid/Zone")


def test_tzif_ignores_parse_context() -> None:
    """Low-level tzif functions require explicit flags rather than reading ParseContext."""
    with (
        timezone_compat.enable_extended_timezones(),
        timezone_compat.enable_allow_invalid_timezones(),
    ):
        with pytest.raises(timezoneinfo.TimezoneInfoError):
            timezoneinfo.read("Eastern Standard Time")
        with pytest.raises(timezoneinfo.TimezoneInfoError):
            timezoneinfo.read_tzinfo("Eastern Standard Time")
        with pytest.raises(timezoneinfo.TimezoneInfoError):
            timezoneinfo.resolve_tzinfo("Eastern Standard Time")
        with pytest.raises(timezoneinfo.TimezoneInfoError):
            timezoneinfo.resolve_tzinfo("Invalid/Zone")
        assert "Eastern Standard Time" not in timezoneinfo.available_timezones()

    assert timezoneinfo.read("Eastern Standard Time", extended=True).rule is not None
    assert (
        str(timezoneinfo.read_tzinfo("Eastern Standard Time", extended=True))
        == "America/New_York"
    )
    assert (
        str(
            timezoneinfo.read_tzinfo(
                "Eastern Standard Time", resolved_key_as_name=False, extended=True
            )
        )
        == "Eastern Standard Time"
    )
    assert "Eastern Standard Time" in timezoneinfo.available_timezones(
        include_extended=True
    )


def test_timezone_sets_are_cached_frozensets() -> None:
    """native_timezones and available_timezones return cached frozenset instances."""
    native = timezoneinfo.native_timezones()
    extended = timezoneinfo.available_timezones(include_extended=True)

    assert isinstance(native, frozenset)
    assert isinstance(extended, frozenset)
    assert timezoneinfo.native_timezones() is native
    assert timezoneinfo.available_timezones() is native
    assert timezoneinfo.available_timezones(include_extended=False) is native
    assert timezoneinfo.available_timezones(include_extended=True) is extended
    assert native < extended


def test_read_tzdata_timezones_missing_package_returns_empty_frozenset() -> None:
    """Missing tzdata package falls back to an empty cached frozenset."""
    timezoneinfo._read_tzdata_timezones.cache_clear()
    try:
        with patch(
            "importlib.resources.files", side_effect=ModuleNotFoundError("tzdata")
        ):
            result = timezoneinfo._read_tzdata_timezones()
    finally:
        timezoneinfo._read_tzdata_timezones.cache_clear()

    assert isinstance(result, frozenset)
    assert result == frozenset()


@pytest.mark.parametrize(
    ("windows_id", "iana_key"),
    [
        ("Alberta Standard Time", "America/Edmonton"),
        ("British Columbia Standard Time", "America/Vancouver"),
        ("Manitoba Standard Time", "America/Winnipeg"),
    ],
)
def test_resolve_tzinfo_canada_2026_windows_ids(windows_id: str, iana_key: str) -> None:
    """Windows ids added for the 2026 Canadian changes resolve to IANA zones."""
    tz = timezoneinfo.resolve_tzinfo(windows_id, extended=True)
    assert isinstance(tz, zoneinfo.ZoneInfo)
    assert tz.key == iana_key
