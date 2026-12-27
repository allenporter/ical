"""Property-based tests for binary TZif parsing, POSIX TZ rules, and Timezone.from_tzif."""

from __future__ import annotations

import datetime
import importlib.resources
import string
import struct
import zoneinfo

from hypothesis import given, strategies as st
import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.timezone import IcsTimezoneInfo, Timezone
from ical.tzif import timezoneinfo, tz_rule, tzif
from ical.tzif.model import TimezoneInfo
from ical.tzif.timezoneinfo import TimezoneInfoError, TzInfo

from ..checks.tzif import (
    check_tzif_datablock_and_footer,
    check_tzif_format_and_header,
)
from ..checks.wire import WirePair, wire_vtimezone_internal_validity

_IANA_ZONES: tuple[str, ...] = tuple(
    sorted(z for z in zoneinfo.available_timezones() if z != "localtime")
)
_DST_IANA_ZONES: tuple[str, ...] = tuple(
    z
    for z in _IANA_ZONES
    if (rule := timezoneinfo.read_rule(z)) is not None
    and rule.dst is not None
    and isinstance(rule.dst_start, tz_rule.RuleDate)
    and isinstance(rule.dst_end, tz_rule.RuleDate)
)

_EXTREME_U32 = (0, 1, 2, 4, 8, 255, 65535, 0x7FFFFFFF, 0xFFFFFFFF)
_ASCII_LETTERS = string.ascii_letters
_QUOTED_NAME_ALPHABET = string.ascii_letters + string.digits + "+-"


def _build_minimal_v1(designation: bytes) -> bytes:
    """Build a minimal V1 TZif buffer with one local time type and given designation."""
    header = struct.pack(">4sc15x6I", b"TZif", b"\x00", 0, 0, 0, 0, 1, len(designation))
    body = struct.pack(">l?B", 0, False, 0) + designation
    return header + body


def _build_minimal_v2(footer: bytes) -> bytes:
    """Build a minimal V2 TZif buffer with valid V1/V2 datablocks and given footer."""
    v1_header = struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
    v1_body = struct.pack(">l?B", 0, False, 0) + b"UTC\x00"
    v2_header = struct.pack(">4sc15x6I", b"TZif", b"2", 0, 0, 0, 0, 1, 4)
    v2_body = struct.pack(">l?B", 0, False, 0) + b"UTC\x00"
    return v1_header + v1_body + v2_header + v2_body + footer


@st.composite
def _structured_tzif_header(draw: st.DrawFn) -> bytes:
    """Generate a 44-byte TZif-magic-prefixed header with plausible or extreme counts."""
    version = draw(
        st.one_of(
            st.sampled_from([b"\x00", b"2", b"3"]),
            st.binary(min_size=1, max_size=1),
        )
    )
    use_extreme = draw(st.booleans())
    count_st = (
        st.sampled_from(_EXTREME_U32)
        if use_extreme
        else st.integers(min_value=0, max_value=4)
    )
    typecnt = draw(count_st)
    isutccnt = draw(st.sampled_from([0, typecnt]) if not use_extreme else count_st)
    isstdcnt = draw(st.sampled_from([0, typecnt]) if not use_extreme else count_st)
    leapcnt = draw(count_st)
    timecnt = draw(count_st)
    charcnt = draw(
        st.integers(min_value=0, max_value=16) if not use_extreme else count_st
    )
    return struct.pack(
        ">4sc15x6I",
        b"TZif",
        version,
        isutccnt,
        isstdcnt,
        leapcnt,
        timecnt,
        typecnt,
        charcnt,
    )


@st.composite
def _structured_tzif_payload(draw: st.DrawFn) -> bytes:
    """Generate structured TZif-header-prefixed payloads with arbitrary body/footer bytes."""
    mode = draw(st.integers(min_value=0, max_value=3))
    raw_bytes = st.binary(min_size=0, max_size=160)
    if mode == 0:
        header = draw(_structured_tzif_header())
        body = draw(raw_bytes)
        return header + body
    if mode == 1:
        v1_header = draw(_structured_tzif_header())
        v1_body = draw(raw_bytes)
        v2_header = draw(_structured_tzif_header())
        v2_body = draw(raw_bytes)
        return v1_header + v1_body + v2_header + v2_body
    if mode == 2:
        footer = draw(raw_bytes)
        return _build_minimal_v2(footer)
    # Truncated valid V2 payload
    full = _build_minimal_v2(b"\nEST5EDT,M3.2.0,M11.1.0\n")
    cut = draw(st.integers(min_value=0, max_value=len(full)))
    return full[:cut]


@st.composite
def _tz_name(draw: st.DrawFn) -> str:
    """Generate a valid POSIX TZ designation (unquoted letters or `<...>`)."""
    if draw(st.booleans()):
        return draw(st.text(alphabet=_ASCII_LETTERS, min_size=3, max_size=5))
    inner = draw(st.text(alphabet=_QUOTED_NAME_ALPHABET, min_size=3, max_size=5))
    return f"<{inner}>"


@st.composite
def _offset_str(draw: st.DrawFn, *, min_hours: int = -22, max_hours: int = 22) -> str:
    """Generate a POSIX TZ offset `[+-]?hh[:mm[:ss]]` within Python datetime bounds."""
    hours = draw(st.integers(min_value=min_hours, max_value=max_hours))
    if hours < 0:
        sign = "-"
        abs_h = -hours
    else:
        sign = draw(st.sampled_from(["", "+"]))
        abs_h = hours
    precision = draw(st.integers(min_value=0, max_value=2))
    if precision == 0:
        return f"{sign}{abs_h}"
    minutes = draw(st.integers(min_value=0, max_value=59))
    if precision == 1:
        return f"{sign}{abs_h}:{minutes:02d}"
    seconds = draw(st.integers(min_value=0, max_value=59))
    return f"{sign}{abs_h}:{minutes:02d}:{seconds:02d}"


@st.composite
def _rule_date_str(
    draw: st.DrawFn,
    *,
    month: int,
    min_hour: int = 0,
    max_hour: int = 23,
) -> str:
    """Generate a POSIX `Mm.w.d[/time]` transition spec."""
    week = draw(st.integers(min_value=1, max_value=5))
    dow = draw(st.integers(min_value=0, max_value=6))
    base = f"M{month}.{week}.{dow}"
    if draw(st.booleans()):
        return base
    time_part = draw(_offset_str(min_hours=min_hour, max_hours=max_hour))
    return f"{base}/{time_part}"


@st.composite
def _std_only_tz_str(draw: st.DrawFn) -> str:
    """Generate a valid standard-only POSIX TZ rule string."""
    name = draw(_tz_name())
    offset = draw(_offset_str())
    return f"{name}{offset}"


@st.composite
def _dst_tz_str(
    draw: st.DrawFn,
    *,
    min_trans_hour: int = -167,
    max_trans_hour: int = 167,
) -> str:
    """Generate a valid POSIX TZ rule string with distinct-month DST transitions."""
    std_name = draw(_tz_name())
    std_offset = draw(_offset_str(min_hours=-21, max_hours=21))
    dst_name = draw(_tz_name())
    dst_offset = (
        draw(_offset_str(min_hours=-21, max_hours=21)) if draw(st.booleans()) else ""
    )
    start_month, end_month = draw(
        st.tuples(
            st.integers(min_value=1, max_value=12),
            st.integers(min_value=1, max_value=12),
        ).filter(lambda pair: pair[0] != pair[1])
    )
    start_spec = draw(
        _rule_date_str(
            month=start_month,
            min_hour=min_trans_hour,
            max_hour=max_trans_hour,
        )
    )
    end_spec = draw(
        _rule_date_str(
            month=end_month,
            min_hour=min_trans_hour,
            max_hour=max_trans_hour,
        )
    )
    return f"{std_name}{std_offset}{dst_name}{dst_offset},{start_spec},{end_spec}"


@st.composite
def _malformed_tz_str(draw: st.DrawFn) -> str:
    """Generate malformed or orphaned POSIX TZ rule strings that must be rejected."""
    kind = draw(st.integers(min_value=0, max_value=7))
    std_name = draw(_tz_name())
    std_offset = draw(_offset_str(min_hours=-12, max_hours=12))
    dst_name = draw(_tz_name())
    if kind == 0:
        # Orphaned transition dates without a DST designation
        return f"{std_name}{std_offset},M3.2.0,M11.1.0"
    if kind == 1:
        # Half-specified DST transition (start without end)
        return f"{std_name}{std_offset}{dst_name},M3.2.0"
    if kind == 2:
        # Trailing garbage after a valid rule
        tail = draw(st.sampled_from([",", ",M1.1.0", "!", " extra", "/2/3"]))
        return f"{std_name}{std_offset}{dst_name},M3.2.0,M11.1.0{tail}"
    if kind == 3:
        # Out-of-range month (0 or 13..99)
        bad_month = draw(st.one_of(st.just(0), st.integers(min_value=13, max_value=99)))
        return f"{std_name}{std_offset}{dst_name},M{bad_month}.1.0,M11.1.0"
    if kind == 4:
        # Out-of-range week (0 or 6..9) or day-of-week (7..9)
        if draw(st.booleans()):
            bad_week = draw(
                st.one_of(st.just(0), st.integers(min_value=6, max_value=9))
            )
            return f"{std_name}{std_offset}{dst_name},M3.{bad_week}.0,M11.1.0"
        bad_dow = draw(st.integers(min_value=7, max_value=9))
        return f"{std_name}{std_offset}{dst_name},M3.2.{bad_dow},M11.1.0"
    if kind == 5:
        # Out-of-range Julian day (J0 or J366..J999)
        bad_j = draw(st.one_of(st.just(0), st.integers(min_value=366, max_value=999)))
        return f"{std_name}{std_offset}{dst_name},J{bad_j},J300"
    if kind == 6:
        # Out-of-range offset hours/minutes/seconds
        bad_h = draw(st.integers(min_value=25, max_value=99))
        return f"{std_name}{bad_h}"
    # Out-of-range transition time hour (> 167 or < -167)
    bad_th = draw(
        st.one_of(
            st.integers(min_value=168, max_value=300),
            st.integers(min_value=-300, max_value=-168),
        )
    )
    return f"{std_name}{std_offset}{dst_name},M3.2.0/{bad_th},M11.1.0"


# ---------------------------------------------------------------------------
# 1. Binary TZif crash-freedom
# ---------------------------------------------------------------------------


@given(payload=st.binary(max_size=512))
def test_read_tzif_arbitrary_bytes_crash_free(payload: bytes) -> None:
    """Arbitrary byte streams only return TimezoneInfo or raise ValueError/TimezoneInfoError."""
    try:
        result = tzif.read_tzif(payload)
    except UnicodeDecodeError as err:
        pytest.fail(f"read_tzif raised unhandled UnicodeDecodeError: {err}")
    except (ValueError, TimezoneInfoError):
        return
    assert isinstance(result, TimezoneInfo)


@given(payload=st.binary(max_size=512))
def test_read_tzif_rule_arbitrary_bytes_crash_free(payload: bytes) -> None:
    """Arbitrary byte streams only return Rule|None or raise ValueError/TimezoneInfoError."""
    try:
        result = tzif.read_tzif_rule(payload)
    except UnicodeDecodeError as err:
        pytest.fail(f"read_tzif_rule raised unhandled UnicodeDecodeError: {err}")
    except (ValueError, TimezoneInfoError):
        return
    assert result is None or isinstance(result, tz_rule.Rule)


@given(payload=_structured_tzif_payload())
def test_read_tzif_structured_payload_crash_free(payload: bytes) -> None:
    """Structured TZif-header-prefixed payloads never crash with struct/index/unicode errors."""
    try:
        result = tzif.read_tzif(payload)
    except UnicodeDecodeError as err:
        pytest.fail(f"read_tzif raised unhandled UnicodeDecodeError: {err}")
    except (ValueError, TimezoneInfoError):
        return
    assert isinstance(result, TimezoneInfo)
    assert tzif.read_tzif_rule(payload) == result.rule


@given(payload=_structured_tzif_payload())
def test_read_tzif_rule_structured_payload_crash_free(payload: bytes) -> None:
    """Structured TZif-header-prefixed payloads never crash read_tzif_rule."""
    try:
        result = tzif.read_tzif_rule(payload)
    except UnicodeDecodeError as err:
        pytest.fail(f"read_tzif_rule raised unhandled UnicodeDecodeError: {err}")
    except (ValueError, TimezoneInfoError):
        return
    assert result is None or isinstance(result, tz_rule.Rule)


def test_read_tzif_valid_ascii_designation_and_footer_control() -> None:
    """Passing control for the minimal V1/V2 builders used in invalid UTF-8 tests."""
    v1_info = tzif.read_tzif(_build_minimal_v1(b"UTC\x00"))
    assert v1_info.rule is None

    v2_payload = _build_minimal_v2(b"\nEST5\n")
    v2_info = tzif.read_tzif(v2_payload)
    assert v2_info.rule is not None
    assert v2_info.rule.std.name == "EST"
    assert tzif.read_tzif_rule(v2_payload) == v2_info.rule


@given(bad_byte=st.integers(min_value=0x80, max_value=0xFF))
def test_read_tzif_invalid_utf8_designation_no_unicode_decode_error(
    bad_byte: int,
) -> None:
    """Non-UTF-8 designation bytes should raise plain ValueError, not UnicodeDecodeError."""
    payload = _build_minimal_v1(bytes([bad_byte]) + b"\x00")
    with pytest.raises(ValueError) as exc_info:
        tzif.read_tzif(payload)
    assert not isinstance(exc_info.value, UnicodeDecodeError)


@given(bad_byte=st.integers(min_value=0x80, max_value=0xFF))
def test_read_tzif_rule_invalid_utf8_footer_no_unicode_decode_error(
    bad_byte: int,
) -> None:
    """Non-UTF-8 V2 footer bytes should raise plain ValueError, not UnicodeDecodeError."""
    payload = _build_minimal_v2(b"\n" + bytes([bad_byte]) + b"\n")
    with pytest.raises(ValueError) as exc_info:
        tzif.read_tzif_rule(payload)
    assert not isinstance(exc_info.value, UnicodeDecodeError)


# ---------------------------------------------------------------------------
# 2. POSIX TZ rule invariants
# ---------------------------------------------------------------------------


@given(tz_str=st.one_of(_std_only_tz_str(), _dst_tz_str()))
def test_parse_tz_rule_none_datetime_returns_none(tz_str: str) -> None:
    """TzInfo.utcoffset(None), dst(None), and tzname(None) all return None."""
    rule = tz_rule.parse_tz_rule(tz_str)
    tz = TzInfo(rule)
    assert tz.utcoffset(None) is None
    assert tz.dst(None) is None
    assert tz.tzname(None) is None


@given(
    tz_str=st.one_of(_std_only_tz_str(), _dst_tz_str()),
    dt=st.datetimes(
        min_value=datetime.datetime(1970, 1, 1),
        max_value=datetime.datetime(2100, 12, 31, 23, 59, 59),
    ),
    fold=st.sampled_from([0, 1]),
)
def test_parse_tz_rule_utcoffset_and_dst_invariants(
    tz_str: str,
    dt: datetime.datetime,
    fold: int,
) -> None:
    """TzInfo preserves utcoffset == std + dst and valid dst/tzname values."""
    rule = tz_rule.parse_tz_rule(tz_str)
    tz = TzInfo(rule)

    local_dt = dt.replace(fold=fold, tzinfo=tz)
    dst_delta = tz.dst(local_dt)
    utc_offset = tz.utcoffset(local_dt)
    name = tz.tzname(local_dt)

    assert dst_delta is not None
    assert utc_offset is not None
    assert name is not None
    assert utc_offset == rule.std.offset + dst_delta

    allowed_dst = (
        (datetime.timedelta(0), rule.dst.offset - rule.std.offset)
        if rule.dst is not None
        else (datetime.timedelta(0),)
    )
    assert dst_delta in allowed_dst
    expected_name = (
        rule.dst.name if dst_delta and rule.dst is not None else rule.std.name
    )
    assert name == expected_name


@given(
    tz_str=st.one_of(_std_only_tz_str(), _dst_tz_str()),
    utc_dt=st.datetimes(
        min_value=datetime.datetime(1970, 1, 1),
        max_value=datetime.datetime(2100, 12, 31, 23, 59, 59),
        timezones=st.just(datetime.UTC),
    ),
)
def test_parse_tz_rule_fromutc_roundtrip(
    tz_str: str,
    utc_dt: datetime.datetime,
) -> None:
    """Converting a UTC instant into TzInfo and back to UTC is lossless."""
    tz = TzInfo(tz_rule.parse_tz_rule(tz_str))
    assert utc_dt.astimezone(tz).astimezone(datetime.UTC) == utc_dt


@given(
    tz_str=_dst_tz_str(min_trans_hour=0, max_trans_hour=23),
    year=st.integers(min_value=1970, max_value=2095),
)
def test_parse_tz_rule_transitions_strictly_monotonic(tz_str: str, year: int) -> None:
    """DST start/end RuleDate transitions are strictly monotonic within and across years."""
    rule = tz_rule.parse_tz_rule(tz_str)
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert isinstance(rule.dst_end, tz_rule.RuleDate)

    start_iter = iter(rule.dst_start.as_rrule(datetime.datetime(year, 1, 1)))
    end_iter = iter(rule.dst_end.as_rrule(datetime.datetime(year, 1, 1)))
    starts = [next(start_iter) for _ in range(3)]
    ends = [next(end_iter) for _ in range(3)]

    assert starts[0] < starts[1] < starts[2]
    assert ends[0] < ends[1] < ends[2]

    timeline = sorted(
        [(ts, "dst") for ts in starts] + [(ts, "std") for ts in ends],
        key=lambda item: item[0],
    )
    assert all(timeline[i][0] < timeline[i + 1][0] for i in range(len(timeline) - 1))
    assert all(timeline[i][1] != timeline[i + 1][1] for i in range(len(timeline) - 1))


@given(bad_tz_str=_malformed_tz_str())
def test_parse_tz_rule_rejects_malformed_and_orphaned_dst(bad_tz_str: str) -> None:
    """Malformed, out-of-range, and orphaned DST POSIX TZ strings raise ValueError."""
    with pytest.raises(ValueError):
        tz_rule.parse_tz_rule(bad_tz_str)


# ---------------------------------------------------------------------------
# 3. Timezone.from_tzif consistency
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-007")
@given(tz_key=st.sampled_from(_IANA_ZONES))
def test_from_tzif_satisfies_vtimezone_wire_invariant(tz_key: str) -> None:
    """I-W-007: Sampled IANA zones converted via Timezone.from_tzif emit valid VTIMEZONEs."""
    cal = Calendar()
    cal.timezones.append(Timezone.from_tzif(tz_key))
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    errors = wire_vtimezone_internal_validity(WirePair(ics_after=ics_out))
    assert not errors, f"{tz_key}: {errors}"


@given(
    tz_key=st.sampled_from(_IANA_ZONES),
    utc_dt=st.datetimes(
        min_value=datetime.datetime(2090, 1, 1),
        max_value=datetime.datetime(2120, 12, 31, 23, 59, 59),
        timezones=st.just(datetime.UTC),
    ),
)
def test_from_tzif_agrees_with_zoneinfo_on_sampled_instants(
    tz_key: str,
    utc_dt: datetime.datetime,
) -> None:
    """Timezone.from_tzif agrees with zoneinfo.ZoneInfo on UTC offset and fold."""
    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_key))
    zi = zoneinfo.ZoneInfo(tz_key)

    ics_local = utc_dt.astimezone(ics_tz)
    zi_local = utc_dt.astimezone(zi)
    assert ics_local.utcoffset() == zi_local.utcoffset()
    assert ics_local.fold == zi_local.fold


@given(
    tz_key=st.sampled_from(_DST_IANA_ZONES),
    year=st.integers(min_value=2090, max_value=2110),
    delta_seconds=st.sampled_from([-7200, -3600, -60, -1, 0, 1, 60, 3600, 7200]),
)
def test_from_tzif_agrees_with_zoneinfo_around_transitions(
    tz_key: str,
    year: int,
    delta_seconds: int,
) -> None:
    """Timezone.from_tzif agrees with ZoneInfo across DST transition boundaries."""
    rule = timezoneinfo.read_rule(tz_key)
    assert rule is not None
    assert rule.dst is not None
    assert isinstance(rule.dst_start, tz_rule.RuleDate)
    assert isinstance(rule.dst_end, tz_rule.RuleDate)

    ics_tz = IcsTimezoneInfo.from_timezone(Timezone.from_tzif(tz_key))
    zi = zoneinfo.ZoneInfo(tz_key)
    delta = datetime.timedelta(seconds=delta_seconds)
    jan1 = datetime.datetime(year, 1, 1)

    for rule_date, prior_offset in (
        (rule.dst_start, rule.std.offset),
        (rule.dst_end, rule.dst.offset),
    ):
        transition_local = next(iter(rule_date.as_rrule(jan1)))
        probe_utc = (transition_local - prior_offset).replace(
            tzinfo=datetime.UTC
        ) + delta
        ics_local = probe_utc.astimezone(ics_tz)
        zi_local = probe_utc.astimezone(zi)
        assert ics_local.utcoffset() == zi_local.utcoffset()
        assert ics_local.fold == zi_local.fold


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

    # Before the 2006 April DST onset: still EST (-05:00).
    mar_2006 = datetime.datetime(2006, 3, 20, 12, 0, tzinfo=ics_tz)
    assert mar_2006.utcoffset() == datetime.timedelta(hours=-5)
    assert mar_2006.dst() == datetime.timedelta(0)

    # After the 2006 April DST onset (inclusive of UNTIL=20060402T070000Z): EDT (-04:00).
    apr_2006 = datetime.datetime(2006, 4, 10, 12, 0, tzinfo=ics_tz)
    assert apr_2006.utcoffset() == datetime.timedelta(hours=-4)
    assert apr_2006.dst() == datetime.timedelta(hours=1)

    # After the 2007 March DST rule takes over: March 20 is now EDT (-04:00).
    mar_2007 = datetime.datetime(2007, 3, 20, 12, 0, tzinfo=ics_tz)
    assert mar_2007.utcoffset() == datetime.timedelta(hours=-4)
    assert mar_2007.dst() == datetime.timedelta(hours=1)


# ---------------------------------------------------------------------------
# 4. RFC 8536 live spec compliance (I-W-013 & I-W-014)
# ---------------------------------------------------------------------------


def _read_tzdata_bytes(tz_key: str) -> bytes:
    """Load raw TZif binary payload for an IANA zone from the tzdata package."""
    parts = tz_key.split("/")
    pkg = ".".join(["tzdata.zoneinfo", *parts[:-1]])
    return importlib.resources.files(pkg).joinpath(parts[-1]).read_bytes()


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
@given(tz_key=st.sampled_from(_IANA_ZONES))
def test_iana_tzif_files_satisfy_header_and_format_invariant(tz_key: str) -> None:
    """I-W-013: Real IANA TZif v2/v3 files satisfy format/header checks and parse cleanly."""
    raw = _read_tzdata_bytes(tz_key)
    assert check_tzif_format_and_header(raw) == []
    info = tzif.read_tzif(raw)
    assert isinstance(info, TimezoneInfo)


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
@given(tz_key=st.sampled_from(_IANA_ZONES))
def test_iana_tzif_files_satisfy_datablock_and_footer_invariant(tz_key: str) -> None:
    """I-W-014: Real IANA TZif v2/v3 files satisfy data block/footer checks and parse cleanly."""
    raw = _read_tzdata_bytes(tz_key)
    assert check_tzif_datablock_and_footer(raw) == []
    info = tzif.read_tzif(raw)
    assert isinstance(info, TimezoneInfo)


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
