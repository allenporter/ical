"""Tests for the tzif library."""

import datetime
import random
import struct
from unittest.mock import patch

import pytest

from ical.tzif import timezoneinfo, tzif

V1_HEADER = b"".join(
    [
        b"\x54\x5a\x69\x66",  # magic
        b"\x00",  # version
        b"\x00\x00\x00\x00",  # pad
        b"\x00\x00\x00\x00",
        b"\x00\x00\x00\x00",
        b"\x00\x00\x00",
        b"\x00\x00\x00\x01"  # isutccnt
        b"\x00\x00\x00\x01"  # isstdcnt
        b"\x00\x00\x00\x1b"  # isleapcnt
        b"\x00\x00\x00\x00"  # timecnt
        b"\x00\x00\x00\x01"  # typecnt
        b"\x00\x00\x00\x04",  # charcnt
    ]
)


@pytest.mark.parametrize(
    "header,match",
    [
        (
            b"\x00" + V1_HEADER[1:],
            "did not contain magic",
        ),
        (
            V1_HEADER[0:23] + b"\x07" + V1_HEADER[24:],
            "UTC/local indicators in datablock mismatched",
        ),
        (
            V1_HEADER[0:27] + b"\x07" + V1_HEADER[28:],
            "standard/wall indicators in datablock mismatched",
        ),
        (
            V1_HEADER[0:23]
            + b"\x00"
            + V1_HEADER[24:27]
            + b"\x00"
            + V1_HEADER[28:39]
            + b"\x00"
            + V1_HEADER[40:],
            "Local time records in block is zero",
        ),
        (
            V1_HEADER[0:43] + b"\x00",
            "octets is zero",
        ),
    ],
)
def test_invalid_header(header: bytes, match: str) -> None:
    """Tests a TZif header with an invalid typecnt."""
    assert len(header) == len(V1_HEADER)
    with pytest.raises(ValueError, match=match):
        tzif.read_tzif(header)


def test_tzif() -> None:
    """Tests for tzif parser."""
    result = timezoneinfo.read("America/Los_Angeles")
    assert len(result.transitions) > 0
    assert result.rule
    assert result.rule.std
    assert result.rule.std.name == "PST"
    assert result.rule.std.offset == datetime.timedelta(hours=-8)
    assert result.rule.dst
    assert result.rule.dst.name == "PDT"
    assert result.rule.dst.offset == datetime.timedelta(hours=-7)


def test_isstdcnt_isutccnt_indexed_by_transition_type() -> None:
    """Verify isstdcnt and isutccnt are indexed by local time type (0..typecnt-1)."""
    # V1 TZif with timecnt=3, typecnt=2, isstdcnt=2, isutccnt=2, charcnt=8
    header = struct.pack(
        ">4sc15x6l",
        b"TZif",
        b"\x00",
        2,  # isutccnt
        2,  # isstdcnt
        0,  # leapcnt
        3,  # timecnt
        2,  # typecnt
        8,  # charcnt
    )
    transition_times = struct.pack(">3l", 100, 200, 300)
    # Transition types: [1, 0, 1]
    transition_types = struct.pack(">3B", 1, 0, 1)
    # Local time types: type 0 ("STD\0"), type 1 ("DST\0")
    local_time_types = struct.pack(">l?B", -18000, False, 0) + struct.pack(
        ">l?B", -14400, True, 4
    )
    designations = b"STD\x00DST\x00"
    # Type 0 has isstd=True, isutc=True; Type 1 has isstd=False, isutc=False
    isstd = struct.pack(">2?", True, False)
    isutc = struct.pack(">2?", True, False)

    info = tzif.read_tzif(
        header
        + transition_times
        + transition_types
        + local_time_types
        + designations
        + isstd
        + isutc
    )
    assert len(info.transitions) == 3
    # Transition 0 uses type 1 -> False, False
    assert info.transitions[0].isstdcnt is False
    assert info.transitions[0].isutccnt is False
    # Transition 1 uses type 0 -> True, True
    assert info.transitions[1].isstdcnt is True
    assert info.transitions[1].isutccnt is True
    # Transition 2 uses type 1 -> False, False
    assert info.transitions[2].isstdcnt is False
    assert info.transitions[2].isutccnt is False


def test_isstd_isutc_flags_mixed_presence() -> None:
    """Verify isutccnt defaults to False when only isstdcnt is present."""
    header = struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 2, 0, 2, 2, 8)
    body = (
        struct.pack(">2l", 100, 200)
        + struct.pack(">2B", 0, 1)
        + struct.pack(">l?B", -18000, False, 0)
        + struct.pack(">l?B", -14400, True, 4)
        + b"STD\x00DST\x00"
        + struct.pack(">2?", True, False)
    )
    info = tzif.read_tzif(header + body)
    assert [(t.isstdcnt, t.isutccnt) for t in info.transitions] == [
        (True, False),
        (False, False),
    ]


def test_isstd_isutc_flags_omitted_default_false() -> None:
    """Verify omitted isstdcnt and isutccnt both default to False."""
    header = struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 0, 0, 1, 1, 4)
    body = struct.pack(">lB", 100, 0) + struct.pack(">l?B", 0, False, 0) + b"UTC\x00"
    info = tzif.read_tzif(header + body)
    assert (info.transitions[0].isstdcnt, info.transitions[0].isutccnt) == (
        False,
        False,
    )


def _build_v1_tzif(
    *,
    version: bytes = b"\x00",
    designations: bytes = b"STD\x00",
    idx: int = 0,
    timecnt: int = 1,
) -> bytes:
    """Build a minimal valid V1 TZif payload for mutation in parser hardening tests."""
    header = struct.pack(
        ">4sc15x6I",
        b"TZif",
        version,
        0,  # isutccnt
        0,  # isstdcnt
        0,  # leapcnt
        timecnt,
        1,  # typecnt
        len(designations),
    )
    transition_times = struct.pack(f">{timecnt}l", *range(timecnt))
    transition_types = struct.pack(f">{timecnt}B", *([0] * timecnt))
    local_time_types = struct.pack(">l?B", 0, False, idx)
    return (
        header + transition_times + transition_types + local_time_types + designations
    )


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        pytest.param(
            b"TZif2\x00", "Unexpected end of TZif data", id="truncated-header"
        ),
        pytest.param(b"", "Unexpected end of TZif data", id="empty-buffer"),
        pytest.param(
            _build_v1_tzif()[:-1],
            "Unexpected end of TZif data",
            id="truncated-designations",
        ),
        pytest.param(
            _build_v1_tzif(timecnt=1)[:50],
            "Unexpected end of TZif data",
            id="truncated-datablock",
        ),
        pytest.param(
            struct.pack(">4sc15x6l", b"TZif", b"\x00", 0, 0, 0, -1, 1, 4),
            "Unexpected end of TZif data",
            id="negative-signed-timecnt",
        ),
        pytest.param(
            _build_v1_tzif(version=b"9"),
            "Unsupported TZif version",
            id="unknown-version",
        ),
        pytest.param(
            _build_v1_tzif(designations=b"STDX"),
            "not NUL-terminated",
            id="missing-nul-terminator",
        ),
        pytest.param(
            _build_v1_tzif(designations=b"STD\x00", idx=10),
            "out of bounds",
            id="designation-index-oob",
        ),
        pytest.param(
            struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 0, 0, 1, 1, 4)
            + struct.pack(">lB", 100, 1)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00",
            "transition_type out of bounds",
            id="transition-type-oob",
        ),
        pytest.param(
            struct.pack(">4sc15x6I", b"TZif", b"\x00", 1, 1, 0, 1, 1, 4)
            + struct.pack(">lB", 100, 0)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00"
            + struct.pack(">?", False)
            + struct.pack(">?", True),
            "isutccnt was True but isstdcnt was False",
            id="isutc-without-isstd-referenced",
        ),
        pytest.param(
            struct.pack(">4sc15x6I", b"TZif", b"\x00", 1, 1, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00"
            + struct.pack(">?", False)
            + struct.pack(">?", True),
            "isutccnt was True but isstdcnt was False",
            id="isutc-without-isstd-unreferenced",
        ),
        pytest.param(
            _build_v1_tzif(designations=b"\xff\xfe\x00"),
            "not valid UTF-8",
            id="invalid-utf8-designation",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00\n\xff\xfe\n",
            "Failed to decode TZ footer as UTF-8",
            id="invalid-utf8-footer",
        ),
    ],
)
def test_malformed_tzif_raises_value_error(payload: bytes, match: str) -> None:
    """Verify truncated, corrupted, or malformed TZif buffers raise ValueError (#704)."""
    with pytest.raises(ValueError, match=match) as exc_info:
        tzif.read_tzif(payload)
    assert not isinstance(exc_info.value, UnicodeDecodeError)


@pytest.mark.parametrize(
    "footer",
    [
        pytest.param(b"EST5\n\n", id="missing-leading-newline"),
        pytest.param(b"\n\nEST5", id="missing-trailing-newline"),
        pytest.param(b"EST5", id="no-newlines"),
    ],
)
def test_malformed_v2_footer_raises_value_error(footer: bytes) -> None:
    """Verify V2+ TZif footers without leading and trailing newlines raise ValueError."""
    v1_block = _build_v1_tzif(version=b"2", timecnt=0)
    v2_header = struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
    v2_body = struct.pack(">l?B", 0, False, 0) + b"UTC\x00"
    with pytest.raises(ValueError, match="Failed to read TZ footer"):
        tzif.read_tzif(v1_block + v2_header + v2_body + footer)


def test_v2_mismatched_header_version_and_overflow_footer_raise_value_error() -> None:
    """Verify V2+ header version mismatch and huge footer offsets raise ValueError."""
    v1_block = _build_v1_tzif(version=b"2", timecnt=0)
    mismatched_v2 = struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 0, 0, 0, 1, 4)
    v2_body = struct.pack(">l?B", 0, False, 0) + b"UTC\x00"
    with pytest.raises(ValueError, match="Mismatched TZif V2\\+ header version"):
        tzif.read_tzif(v1_block + mismatched_v2 + v2_body + b"\nEST5\n")

    valid_v2 = struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
    with pytest.raises(ValueError, match="TZ rule offset out of range"):
        tzif.read_tzif(v1_block + valid_v2 + v2_body + b"\nEST99999999999\n")


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            _build_v1_tzif(designations=b"\xff\xfe\x00\x00", timecnt=1),
            id="invalid-utf8-designation",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00\n\xff\xfe\n",
            id="invalid-utf8-footer",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00\nEST5EDT,M0.1.0,M11.1.0\n",
            id="invalid-footer-month-0",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00\nEST5EDT,M3.9.0,M11.1.0\n",
            id="invalid-footer-week-9",
        ),
    ],
)
def test_corrupted_tzif_surfaces_as_timezone_info_error(payload: bytes) -> None:
    """Malformed TZif payloads raise ValueError in read_tzif and TimezoneInfoError via timezoneinfo.read."""
    with pytest.raises(ValueError) as exc_info:
        tzif.read_tzif(payload)
    assert not isinstance(exc_info.value, UnicodeDecodeError)

    with (
        patch(
            "ical.tzif.timezoneinfo._read_tzdata_timezones", return_value={"Fuzz/Zone"}
        ),
        patch("ical.tzif.timezoneinfo._find_tzfile", return_value="/fake/tzif"),
        patch("builtins.open") as mock_open,
    ):
        mock_open.return_value.__enter__.return_value.read.return_value = payload
        timezoneinfo._read_cache.cache_clear()
        with pytest.raises(timezoneinfo.TimezoneInfoError):
            timezoneinfo.read("Fuzz/Zone")
        timezoneinfo._read_cache.cache_clear()


def test_adversarial_tzif_binary_mutation_fuzz() -> None:
    """Deterministic binary fuzzing of TZif payloads only raises ValueError, never struct.error/IndexError/OverflowError."""
    v1_block = _build_v1_tzif(version=b"2", timecnt=1)
    v2_header = struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 1, 1, 4)
    v2_body = (
        struct.pack(">qB", 1000, 0)
        + struct.pack(">l?B", -18000, False, 0)
        + b"EST\x00\nEST5EDT,M3.2.0,M11.1.0\n"
    )
    seed_payload = v1_block + v2_header + v2_body
    rng = random.Random(927)

    for _ in range(300):
        buf = bytearray(seed_payload)
        mode = rng.randrange(4)
        if mode == 0:
            # Random truncation
            buf = buf[: rng.randrange(len(buf))]
        elif mode == 1:
            # Random byte flips
            for _ in range(rng.randint(1, 8)):
                buf[rng.randrange(len(buf))] = rng.randrange(256)
        elif mode == 2:
            # Corrupt header counts with extreme values
            field_offset = rng.choice([20, 24, 28, 32, 36, 40])
            buf[field_offset : field_offset + 4] = struct.pack(
                ">I", rng.choice([0, 1, 255, 65535, 0x7FFFFFFF, 0xFFFFFFFF])
            )
        else:
            # Completely random bytes (sometimes with TZif magic prefix)
            prefix = b"TZif" if rng.random() < 0.5 else b""
            buf = bytearray(prefix + rng.randbytes(rng.randint(0, 120)))

        try:
            info = tzif.read_tzif(bytes(buf))
        except ValueError:
            continue
        if info.rule is not None:
            tz = timezoneinfo.TzInfo(info.rule)
            tz.utcoffset(datetime.datetime(2025, 6, 15, 12, 0))


def test_read_tzif_rule_matches_read_tzif() -> None:
    """Verify read_tzif_rule returns the same rule as read_tzif across all datablock sections."""
    # Include non-zero timecnt, typecnt, leapcnt, isstdcnt, and isutccnt in both
    # V1 and V2 blocks so every term of the datablock skip calculation is exercised.
    v1_header = struct.pack(">4sc15x6I", b"TZif", b"2", 2, 2, 1, 2, 2, 8)
    v1_body = (
        struct.pack(">2l", 100, 200)
        + struct.pack(">2B", 0, 1)
        + struct.pack(">l?B", -18000, False, 0)
        + struct.pack(">l?B", -14400, True, 4)
        + b"EST\x00EDT\x00"
        + struct.pack(">ll", 150, 1)
        + struct.pack(">2?", True, False)
        + struct.pack(">2?", True, False)
    )
    v2_header = struct.pack(">4sc15x6I", b"TZif", b"2", 2, 2, 1, 1, 2, 8)
    v2_body = (
        struct.pack(">q", 1_720_000_000)  # 2024-07-03 (EDT), consistent with footer
        + struct.pack(">B", 1)
        + struct.pack(">l?B", -18000, False, 0)
        + struct.pack(">l?B", -14400, True, 4)
        + b"EST\x00EDT\x00"
        + struct.pack(">ql", 500, 1)
        + struct.pack(">2?", True, False)
        + struct.pack(">2?", True, False)
    )
    v1_block = v1_header + v1_body
    payload = v1_block + v2_header + v2_body + b"\nEST5EDT,M3.2.0,M11.1.0\n"

    assert tzif.read_tzif_rule(payload) == tzif.read_tzif(payload).rule
    assert tzif.read_tzif_rule(_build_v1_tzif(version=b"\x00", timecnt=1)) is None
    assert tzif.read_tzif_rule(v1_block + v2_header + v2_body + b"\n\n") is None


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        pytest.param(
            b"TZif2\x00", "Unexpected end of TZif data", id="truncated-header"
        ),
        pytest.param(
            _build_v1_tzif(version=b"\x00", timecnt=1)[:-1],
            "Unexpected end of TZif data",
            id="truncated-v1-datablock",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=1)[:-1],
            "Unexpected end of TZif data",
            id="truncated-v1-in-v2",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 1, 1, 4)
            + b"\x00" * 4,
            "Unexpected end of TZif data",
            id="truncated-v2-datablock",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00\nEST5\n",
            "Mismatched TZif V2\\+ header version",
            id="mismatched-v2-version",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00EST5",
            "Failed to read TZ footer",
            id="malformed-footer",
        ),
        pytest.param(
            _build_v1_tzif(version=b"2", timecnt=0)
            + struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
            + struct.pack(">l?B", 0, False, 0)
            + b"UTC\x00\n\xff\xfe\n",
            "Failed to decode TZ footer as UTF-8",
            id="invalid-utf8-footer",
        ),
    ],
)
def test_read_tzif_rule_malformed_raises_value_error(
    payload: bytes, match: str
) -> None:
    """Verify read_tzif_rule rejects truncated or malformed TZif buffers."""
    with pytest.raises(ValueError, match=match) as exc_info:
        tzif.read_tzif_rule(payload)
    assert not isinstance(exc_info.value, UnicodeDecodeError)


def _build_v2_with_transition(
    *,
    version: bytes = b"2",
    transition_time: int,
    utoff: int,
    isdst: int,
    designation: bytes,
    footer: bytes,
    leaps: bytes = b"",
) -> bytes:
    """Build a minimal V2/V3 TZif payload with one V2+ transition and optional leap records."""
    v1_block = _build_v1_tzif(version=version, timecnt=0)
    v2_header = struct.pack(
        ">4sc15x6I",
        b"TZif",
        version,
        0,
        0,
        len(leaps) // 12,
        1,
        1,
        len(designation),
    )
    v2_body = (
        struct.pack(">qB", transition_time, 0)
        + struct.pack(">lBB", utoff, isdst, 0)
        + designation
        + leaps
    )
    return v1_block + v2_header + v2_body + footer


def test_read_tzif_rule_rejects_v1_trailing_bytes() -> None:
    """Verify read_tzif_rule rejects version 1 files with trailing bytes."""
    payload = _build_v1_tzif(version=b"\x00", timecnt=0) + b"\x00"
    with pytest.raises(ValueError, match="trailing bytes"):
        tzif.read_tzif_rule(payload)


def test_leap_second_valid_negative_correction_and_min_spacing() -> None:
    """Verify exact 2,419,199s spacing and -1 -> 0 correction step are accepted."""
    header = struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 0, 2, 0, 1, 4)
    body = (
        struct.pack(">lBB", 0, 0, 0)
        + b"UTC\x00"
        + struct.pack(">ll", 0, -1)
        + struct.pack(">ll", 2_419_199, 0)
    )
    info = tzif.read_tzif(header + body)
    assert [(ls.occurrence, ls.correction) for ls in info.leap_seconds] == [
        (0, -1),
        (2_419_199, 0),
    ]


@pytest.mark.parametrize(
    ("transition_time", "utoff", "isdst", "designation", "footer", "leaps"),
    [
        pytest.param(
            1_710_054_000,  # 2024-03-10 07:00:00Z (exact EST->EDT boundary)
            -18000,
            0,
            b"EST\x00",
            b"\nEST5EDT,M3.2.0,M11.1.0\n",
            struct.pack(">ql", 1_700_000_000, 1),  # leapcorr=1 => 06:59:59Z (EST)
            id="leapcorr_applied_when_occur_before_transition",
        ),
        pytest.param(
            1_710_054_000,  # 2024-03-10 07:00:00Z (exact EST->EDT boundary)
            -14400,
            1,
            b"EDT\x00",
            b"\nEST5EDT,M3.2.0,M11.1.0\n",
            struct.pack(">ql", 1_720_000_000, 1),  # leap after transition => leapcorr=0
            id="leapcorr_ignored_when_occur_after_transition",
        ),
        pytest.param(
            1_719_792_000,  # 2024-07-01 00:00:00Z (leap year, after Jn >= 60 shift)
            -14400,
            1,
            b"EDT\x00",
            b"\nEST5EDT,J60/0,J300/0\n",
            b"",
            id="julian_day_dst_leap_year",
        ),
        pytest.param(
            1_705_276_800,  # 2024-01-15 00:00:00Z (Southern Hemisphere summer DST)
            39600,
            1,
            b"AEDT\x00",
            b"\nAEST-10AEDT,M10.1.0,M4.1.0\n",
            b"",
            id="southern_hemisphere_dst",
        ),
        pytest.param(
            1_718_409_600,  # 2024-06-15 00:00:00Z (overlapping extended-hour DST)
            -14400,
            1,
            b"EDT\x00",
            b"\nEST5EDT,J1/0,J365/26\n",
            b"",
            id="overlapping_extended_hour_dst",
        ),
        pytest.param(
            1_704_067_200,  # 2024-01-01 00:00:00Z (no start/end dates skips cross-check)
            3600,
            0,
            b"CET\x00",
            b"\nEST5EDT\n",
            b"",
            id="dst_without_dates_skipped",
        ),
        pytest.param(
            int(datetime.datetime(1, 1, 15, tzinfo=datetime.UTC).timestamp()),
            3600,
            0,
            b"CET\x00",
            b"\nEST5EDT,M3.2.0,M11.1.0\n",
            b"",
            id="year_1_skipped",
        ),
        pytest.param(
            2**63 - 1,
            3600,
            0,
            b"CET\x00",
            b"\nEST5EDT,M3.2.0,M11.1.0\n",
            b"",
            id="out_of_range_timestamp_skipped",
        ),
    ],
)
def test_v2_footer_consistency_edge_cases(
    transition_time: int,
    utoff: int,
    isdst: int,
    designation: bytes,
    footer: bytes,
    leaps: bytes,
) -> None:
    """Verify RFC 8536 §3.3 footer consistency edge cases are accepted."""
    payload = _build_v2_with_transition(
        version=b"3",
        transition_time=transition_time,
        utoff=utoff,
        isdst=isdst,
        designation=designation,
        footer=footer,
        leaps=leaps,
    )
    info = tzif.read_tzif(payload)
    assert len(info.transitions) == 1
    assert info.rule is not None


def test_v2_footer_julian_day_leap_year_boundary_mismatch_rejected() -> None:
    """Verify Jn=60 shifts to March 1 (not Feb 29) in leap year 2024."""
    payload = _build_v2_with_transition(
        transition_time=1_709_208_000,  # 2024-02-29 12:00:00Z (still EST before Mar 1)
        utoff=-14400,
        isdst=1,
        designation=b"EDT\x00",
        footer=b"\nEST5EDT,J60/0,J300/0\n",
    )
    with pytest.raises(ValueError, match="inconsistent with last transition"):
        tzif.read_tzif(payload)
