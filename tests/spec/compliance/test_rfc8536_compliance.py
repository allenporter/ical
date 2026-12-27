"""RFC 8536 (TZif) live compliance tests (`I-W-012`, `I-W-013`, `I-W-014`)."""

from __future__ import annotations

import datetime
import struct
import zoneinfo

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.timezone import IcsTimezoneInfo, Timezone
from ical.tzif import tzif

from ..checks.tzif import (
    check_tzif_datablock_and_footer,
    check_tzif_format_and_header,
)


def _pack_header(
    *,
    magic: bytes = b"TZif",
    version: bytes = b"\x00",
    isutcnt: int = 0,
    isstdcnt: int = 0,
    leapcnt: int = 0,
    timecnt: int = 0,
    typecnt: int = 1,
    charcnt: int = 4,
) -> bytes:
    """Pack a 44-octet big-endian TZif header."""
    return struct.pack(
        ">4sc15x6I",
        magic,
        version,
        isutcnt,
        isstdcnt,
        leapcnt,
        timecnt,
        typecnt,
        charcnt,
    )


def _build_v1_payload(
    *,
    utoff: int = 0,
    isdst: int = 0,
    desigidx: int = 0,
    designation: bytes = b"UTC\x00",
    times: tuple[int, ...] = (),
    ttypes: tuple[int, ...] = (),
    leaps: bytes = b"",
    isstd: bytes = b"",
    isutc: bytes = b"",
) -> bytes:
    """Build a version 1 TZif binary payload with configurable data block fields."""
    header = _pack_header(
        version=b"\x00",
        isutcnt=len(isutc),
        isstdcnt=len(isstd),
        leapcnt=len(leaps) // 8,
        timecnt=len(times),
        typecnt=1,
        charcnt=len(designation),
    )
    body = (
        b"".join(struct.pack(">l", t) for t in times)
        + bytes(ttypes)
        + struct.pack(">lBB", utoff, isdst, desigidx)
        + designation
        + leaps
        + isstd
        + isutc
    )
    return header + body


def _build_v2_payload(
    *,
    version: bytes = b"2",
    v2_version: bytes | None = None,
    v2_utoff: int = 0,
    v2_isdst: int = 0,
    v2_desigidx: int = 0,
    v2_designation: bytes = b"UTC\x00",
    v2_times: tuple[int, ...] = (),
    v2_ttypes: tuple[int, ...] = (),
    v2_leaps: bytes = b"",
    v2_isstd: bytes = b"",
    v2_isutc: bytes = b"",
    footer: bytes = b"\n\n",
) -> bytes:
    """Build a version 2 or 3 TZif binary payload with configurable V2+ block and footer."""
    v1_header = _pack_header(version=version, typecnt=1, charcnt=4)
    v1_body = struct.pack(">lBB", 0, 0, 0) + b"UTC\x00"
    v2_header = _pack_header(
        version=v2_version if v2_version is not None else version,
        isutcnt=len(v2_isutc),
        isstdcnt=len(v2_isstd),
        leapcnt=len(v2_leaps) // 12,
        timecnt=len(v2_times),
        typecnt=1,
        charcnt=len(v2_designation),
    )
    v2_body = (
        b"".join(struct.pack(">q", t) for t in v2_times)
        + bytes(v2_ttypes)
        + struct.pack(">lBB", v2_utoff, v2_isdst, v2_desigidx)
        + v2_designation
        + v2_leaps
        + v2_isstd
        + v2_isutc
    )
    return v1_header + v1_body + v2_header + v2_body + footer


@pytest.mark.spec_invariant("I-W-013")
def test_read_tzif_valid_ascii_designation_and_footer_control() -> None:
    """Minimal valid V1 and V2 TZif payloads parse cleanly."""
    v1_info = tzif.read_tzif(_build_v1_payload(designation=b"UTC\x00"))
    assert v1_info.rule is None

    v2_payload = _build_v2_payload(footer=b"\nEST5\n")
    v2_info = tzif.read_tzif(v2_payload)
    assert v2_info.rule is not None
    assert v2_info.rule.std.name == "EST"
    assert tzif.read_tzif_rule(v2_payload) == v2_info.rule


@pytest.mark.spec_invariant("I-W-012")
@pytest.mark.parametrize(
    ("tz_key", "local_dt"),
    [
        pytest.param(
            "America/New_York",
            datetime.datetime(2025, 1, 15, 12, 0),
            id="ny_winter",
        ),
        pytest.param(
            "America/New_York",
            datetime.datetime(2025, 7, 15, 12, 0),
            id="ny_summer",
        ),
        pytest.param(
            "Europe/London",
            datetime.datetime(2025, 1, 15, 12, 0),
            id="london_winter",
        ),
        pytest.param(
            "Europe/London",
            datetime.datetime(2025, 7, 15, 12, 0),
            id="london_summer",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime.datetime(2025, 1, 15, 12, 0),
            id="lord_howe_summer",
        ),
        pytest.param(
            "Australia/Lord_Howe",
            datetime.datetime(2025, 7, 15, 12, 0),
            id="lord_howe_winter",
        ),
    ],
)
def test_from_tzif_dst_matches_zoneinfo_across_seasons(
    tz_key: str,
    local_dt: datetime.datetime,
) -> None:
    """IcsTimezoneInfo.dst() matches ZoneInfo.dst() in both standard and daylight time."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_key))
    zi = zoneinfo.ZoneInfo(tz_key)
    assert ics_tz.dst(local_dt.replace(tzinfo=ics_tz)) == zi.dst(
        local_dt.replace(tzinfo=zi)
    )


@pytest.mark.spec_invariant("I-W-007")
def test_vtimezone_historical_observance_utc_until_transitions() -> None:
    """Multi-era VTIMEZONE with UTC UNTIL on a historical observance switches cleanly."""
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Spec//MultiEraVtimezone//EN",
            "BEGIN:VTIMEZONE",
            "TZID:X-Spec-MultiEra-Eastern",
            "BEGIN:STANDARD",
            "DTSTART:19701101T020000",
            "TZOFFSETFROM:-0400",
            "TZOFFSETTO:-0500",
            "TZNAME:EST",
            "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
            "END:STANDARD",
            "BEGIN:DAYLIGHT",
            "DTSTART:19870405T020000",
            "TZOFFSETFROM:-0500",
            "TZOFFSETTO:-0400",
            "TZNAME:EDT",
            "RRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=1SU;UNTIL=20060402T070000Z",
            "END:DAYLIGHT",
            "BEGIN:DAYLIGHT",
            "DTSTART:20070311T020000",
            "TZOFFSETFROM:-0500",
            "TZOFFSETTO:-0400",
            "TZNAME:EDT",
            "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
            "END:DAYLIGHT",
            "END:VTIMEZONE",
            "END:VCALENDAR",
            "",
        ]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert len(cal.timezones) == 1
    ics_tz = IcsTimezoneInfo.from_timezone(cal.timezones[0])

    mar_2006 = datetime.datetime(2006, 3, 20, 12, 0, tzinfo=ics_tz)
    assert mar_2006.utcoffset() == datetime.timedelta(hours=-5)
    assert mar_2006.dst() == datetime.timedelta(0)

    apr_2006 = datetime.datetime(2006, 4, 10, 12, 0, tzinfo=ics_tz)
    assert apr_2006.utcoffset() == datetime.timedelta(hours=-4)
    assert apr_2006.dst() == datetime.timedelta(hours=1)

    mar_2007 = datetime.datetime(2007, 3, 20, 12, 0, tzinfo=ics_tz)
    assert mar_2007.utcoffset() == datetime.timedelta(hours=-4)
    assert mar_2007.dst() == datetime.timedelta(hours=1)


@pytest.mark.spec_invariant("I-W-013")
def test_tzif_big_endian_twos_complement_decoding() -> None:
    """I-W-013: V1, V2, and V3 big-endian two's complement integers decode accurately."""
    v1_raw = _build_v1_payload(
        utoff=-18000,
        designation=b"EST\x00",
        times=(-86400, 86400),
        ttypes=(0, 0),
    )
    assert check_tzif_format_and_header(v1_raw) == []
    v1_info = tzif.read_tzif(v1_raw)
    assert [t.transition_time for t in v1_info.transitions] == [-86400, 86400]
    assert [t.utoff for t in v1_info.transitions] == [-18000, -18000]

    v3_raw = _build_v2_payload(
        version=b"3",
        v2_utoff=-10800,
        v2_designation=b"-03\x00",
        v2_times=(-3_000_000_000, 3_000_000_000),
        v2_ttypes=(0, 0),
        footer=b"\n<-03>3<-02>,M3.5.0/-2,M10.5.0/-1\n",
    )
    assert check_tzif_format_and_header(v3_raw) == []
    v3_info = tzif.read_tzif(v3_raw)
    assert [t.transition_time for t in v3_info.transitions] == [
        -3_000_000_000,
        3_000_000_000,
    ]
    assert v3_info.transitions[0].utoff == -10800
    assert v3_info.rule is not None


@pytest.mark.spec_invariant("I-W-013")
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            _pack_header(magic=b"NOPE") + struct.pack(">lBB", 0, 0, 0) + b"UTC\x00",
            id="bad_magic",
        ),
        pytest.param(
            _pack_header(version=b"4") + struct.pack(">lBB", 0, 0, 0) + b"UTC\x00",
            id="unsupported_version",
        ),
        pytest.param(
            _pack_header(typecnt=0, charcnt=4) + b"UTC\x00",
            id="zero_typecnt",
        ),
        pytest.param(
            _pack_header(typecnt=1, charcnt=0) + struct.pack(">lBB", 0, 0, 0),
            id="zero_charcnt",
        ),
        pytest.param(
            _pack_header(isutcnt=2, typecnt=1, charcnt=4)
            + struct.pack(">lBB", 0, 0, 0)
            + b"UTC\x00\x00\x00",
            id="mismatched_isutcnt",
        ),
        pytest.param(
            _pack_header(isstdcnt=2, typecnt=1, charcnt=4)
            + struct.pack(">lBB", 0, 0, 0)
            + b"UTC\x00\x00\x00",
            id="mismatched_isstdcnt",
        ),
        pytest.param(b"TZif\x00" + b"\x00" * 10, id="truncated_v1_header"),
        pytest.param(_build_v1_payload()[:-2], id="truncated_v1_datablock"),
        pytest.param(
            _pack_header(version=b"2") + struct.pack(">lBB", 0, 0, 0) + b"UTC\x00",
            id="v2_missing_v2_header",
        ),
        pytest.param(
            _build_v2_payload(version=b"2", v2_version=b"3"),
            id="v2_mismatched_v2_version",
        ),
        pytest.param(
            _build_v2_payload(version=b"2", footer=b""),
            id="v2_missing_footer",
        ),
    ],
)
def test_tzif_rejects_invalid_header_and_structure(payload: bytes) -> None:
    """I-W-013: Malformed headers, counts, and block framing fail both predicate and parser."""
    assert check_tzif_format_and_header(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)


@pytest.mark.spec_invariant("I-W-013")
def test_tzif_rejects_v1_with_trailing_v2_data() -> None:
    """I-W-013: Version 1 files MUST NOT contain a trailing version 2+ header, block, or footer."""
    payload = _build_v1_payload() + _pack_header(version=b"2")
    assert check_tzif_format_and_header(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)


@pytest.mark.spec_invariant("I-W-014")
def test_tzif_datablock_and_footer_valid_controls() -> None:
    """I-W-014: Valid V1 flags, V2 leap seconds, and consistent footers pass predicate and parser."""
    v1_raw = _build_v1_payload(
        utoff=-18000,
        isdst=0,
        designation=b"EST\x00",
        times=(-1000, 1000),
        ttypes=(0, 0),
        isstd=b"\x01",
        isutc=b"\x01",
    )
    assert check_tzif_datablock_and_footer(v1_raw) == []
    v1_info = tzif.read_tzif(v1_raw)
    assert len(v1_info.transitions) == 2
    assert v1_info.transitions[0].isstdcnt is True
    assert v1_info.transitions[0].isutccnt is True

    v2_raw = _build_v2_payload(
        version=b"2",
        v2_utoff=0,
        v2_designation=b"UTC\x00",
        v2_times=(1000,),
        v2_ttypes=(0,),
        v2_leaps=struct.pack(">qlql", 78_796_800, 1, 94_694_401, 2),
        footer=b"\nUTC0\n",
    )
    assert check_tzif_datablock_and_footer(v2_raw) == []
    v2_info = tzif.read_tzif(v2_raw)
    assert len(v2_info.leap_seconds) == 2
    assert v2_info.rule is not None
    assert v2_info.rule.std.name == "UTC"


@pytest.mark.spec_invariant("I-W-014")
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(
            _build_v1_payload(isstd=b"\x00", isutc=b"\x01"),
            id="isutc_without_isstd",
        ),
        pytest.param(
            _build_v1_payload(times=(1000,), ttypes=(1,)),
            id="transition_type_out_of_bounds",
        ),
        pytest.param(
            _build_v1_payload(desigidx=4, designation=b"UTC\x00"),
            id="designation_index_out_of_bounds",
        ),
        pytest.param(
            _build_v1_payload(designation=b"UTCA"),
            id="unterminated_designation",
        ),
        pytest.param(
            _build_v2_payload(footer=b"\nEST5\x00\n"),
            id="footer_embedded_nul",
        ),
        pytest.param(
            _build_v2_payload(footer=b"\n\x00\n"),
            id="footer_nul_only",
        ),
        pytest.param(
            _build_v2_payload(footer=b"EST5\n"),
            id="footer_missing_leading_lf",
        ),
    ],
)
def test_tzif_datablock_and_footer_rejected_controls(payload: bytes) -> None:
    """I-W-014: Defects already enforced by tzif.read_tzif fail both predicate and parser."""
    assert check_tzif_datablock_and_footer(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)


@pytest.mark.spec_invariant("I-W-014")
def test_tzif_rejects_utoff_min_int32() -> None:
    """I-W-014: utoff == -2**31 violates RFC 8536 §3.2 and must be rejected."""
    payload = _build_v1_payload(utoff=-(2**31))
    assert check_tzif_datablock_and_footer(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)


@pytest.mark.spec_invariant("I-W-014")
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(_build_v1_payload(isdst=2), id="isdst_2"),
        pytest.param(_build_v1_payload(isstd=b"\x02"), id="isstd_2"),
        pytest.param(_build_v1_payload(isstd=b"\x01", isutc=b"\x02"), id="isutc_2"),
    ],
)
def test_tzif_rejects_non_boolean_flag_bytes(payload: bytes) -> None:
    """I-W-014: isdst/isstd/isutc indicator bytes > 1 violate RFC 8536 §3.2."""
    assert check_tzif_datablock_and_footer(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)


@pytest.mark.spec_invariant("I-W-014")
@pytest.mark.parametrize(
    "leaps",
    [
        pytest.param(struct.pack(">ll", -10, 1), id="negative_first_occur"),
        pytest.param(struct.pack(">ll", 78_796_800, 0), id="zero_first_corr"),
        pytest.param(
            struct.pack(">llll", 78_796_800, 1, 78_796_810, 2),
            id="spacing_below_2419199",
        ),
        pytest.param(
            struct.pack(">llll", 78_796_800, 1, 94_694_401, 3),
            id="corr_step_not_1",
        ),
    ],
)
def test_tzif_rejects_invalid_leap_second_records(leaps: bytes) -> None:
    """I-W-014: Invalid leap-second occurrence or correction sequences violate RFC 8536 §3.2."""
    payload = _build_v1_payload(leaps=leaps)
    assert check_tzif_datablock_and_footer(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)


@pytest.mark.spec_invariant("I-W-014")
def test_tzif_rejects_footer_inconsistent_with_last_transition() -> None:
    """I-W-014: Nonempty V2+ footer inconsistent with last transition violates RFC 8536 §3.3."""
    payload = _build_v2_payload(
        version=b"2",
        v2_utoff=3600,
        v2_designation=b"CET\x00",
        v2_times=(1000,),
        v2_ttypes=(0,),
        footer=b"\nUTC0\n",
    )
    assert check_tzif_datablock_and_footer(payload)
    with pytest.raises(ValueError):
        tzif.read_tzif(payload)
