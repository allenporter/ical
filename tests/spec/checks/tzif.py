"""Clean-room RFC 8536 (TZif) binary format, header, data block, and footer predicates.

All predicates operate exclusively on raw TZif bytes (or hex-encoded `WirePair.ics_after`
payloads) with zero imports from the implementation package.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import datetime
import re
import struct

from .wire import WirePair

_HEADER_SIZE = 44
_HEADER_STRUCT = struct.Struct(">4sc15x6I")
_LOCAL_TIME_TYPE_STRUCT = struct.Struct(">lBB")
_LOCAL_TIME_TYPE_SIZE = 6
_MAGIC = b"TZif"
_VALID_VERSIONS = frozenset({b"\x00", b"2", b"3"})
_MIN_INT32 = -(2**31)
_MIN_LEAP_SPACING = 2_419_199  # 28 days minus 1 potential negative leap second

# Clean-room POSIX / RFC 8536 §3.3.1 TZ string grammar.
_TZ_NAME_RE = r"(?:<(?P<qname>[A-Za-z0-9+\-]+)>|(?P<uname>[A-Za-z]+))"
_TZ_OFFSET_RE = (
    r"(?P<sign>[+-])?(?P<hh>\d{1,3})(?::(?P<mm>\d{1,2})(?::(?P<ss>\d{1,2}))?)?"
)
_TZ_RULE_DATE_RE = (
    r"(?:"
    r"M(?P<month>\d{1,2})\.(?P<week>\d)\.(?P<dow>\d)"
    r"|J(?P<jday>\d{1,3})"
    r"|(?P<zday>\d{1,3})"
    r")"
    r"(?:/(?P<tsign>[+-])?(?P<thh>\d{1,3})(?::(?P<tmm>\d{1,2})(?::(?P<tss>\d{1,2}))?)?)?"
)
_TZ_STD_RE = re.compile(
    r"^(?:<(?P<std_q>[A-Za-z0-9+\-]+)>|(?P<std_u>[A-Za-z]+))"
    r"(?P<std_off>[+-]?\d{1,2}(?::\d{1,2}(?::\d{1,2})?)?)"
    r"(?:(?:<(?P<dst_q>[A-Za-z0-9+\-]+)>|(?P<dst_u>[A-Za-z]+))"
    r"(?P<dst_off>[+-]?\d{1,2}(?::\d{1,2}(?::\d{1,2})?)?)?"
    r"(?:,(?P<start>[^,]+),(?P<end>[^,]+))?)?$"
)
_OFFSET_PART_RE = re.compile(rf"^{_TZ_OFFSET_RE}$")
_RULE_DATE_PART_RE = re.compile(rf"^{_TZ_RULE_DATE_RE}$")


@dataclass(frozen=True)
class _TzifHeader:
    """Decoded 44-octet RFC 8536 §3.1 TZif header."""

    version: bytes
    isutcnt: int
    isstdcnt: int
    leapcnt: int
    timecnt: int
    typecnt: int
    charcnt: int


@dataclass(frozen=True)
class _RulePoint:
    """One POSIX / RFC 8536 §3.3.1 annual transition specification."""

    kind: str  # "M", "J", or "Z" (0-based Julian)
    a: int  # month (M) or day (J/Z)
    b: int  # week (M) or 0
    c: int  # dow (M) or 0
    time_seconds: int


@dataclass(frozen=True)
class _ParsedTzFooter:
    """Clean-room parsed POSIX / V3 TZ footer string."""

    std_name: str
    std_utoff: int
    dst_name: str | None
    dst_utoff: int | None
    start: _RulePoint | None
    end: _RulePoint | None


def _decode_wire_bytes(pair: WirePair) -> tuple[bytes | None, list[str]]:
    """Decode hex-encoded TZif bytes from `WirePair.ics_after`."""
    raw = pair.ics_after.strip()
    if not raw:
        return None, ["TZif wire payload is empty"]
    try:
        return bytes.fromhex(raw), []
    except ValueError as err:
        return None, [f"TZif wire payload is not valid hex: {err}"]


def _datablock_size(header: _TzifHeader, time_size: int) -> int:
    """Return byte length of a TZif data block per RFC 8536 §3.2."""
    return (
        header.timecnt * (time_size + 1)
        + header.typecnt * _LOCAL_TIME_TYPE_SIZE
        + header.charcnt
        + header.leapcnt * (time_size + 4)
        + header.isstdcnt
        + header.isutcnt
    )


def _parse_header(
    data: bytes, offset: int, label: str
) -> tuple[_TzifHeader | None, list[str]]:
    """Parse and validate a 44-octet TZif header at `offset`."""
    remaining = len(data) - offset
    if remaining < _HEADER_SIZE:
        return None, [
            f"{label} header truncated: need {_HEADER_SIZE} octets, got {remaining}"
        ]
    (
        magic,
        version,
        isutcnt,
        isstdcnt,
        leapcnt,
        timecnt,
        typecnt,
        charcnt,
    ) = _HEADER_STRUCT.unpack_from(data, offset)

    violations: list[str] = []
    if magic != _MAGIC:
        violations.append(f"{label} header magic must be b'TZif', got {magic!r}")
    if version not in _VALID_VERSIONS:
        violations.append(
            f"{label} header version must be NUL, '2', or '3', got {version!r}"
        )
    if typecnt == 0:
        violations.append(f"{label} header typecnt MUST NOT be zero")
    if charcnt == 0:
        violations.append(f"{label} header charcnt MUST NOT be zero")
    if isutcnt not in (0, typecnt):
        violations.append(
            f"{label} header isutcnt ({isutcnt}) MUST be 0 or equal to typecnt ({typecnt})"
        )
    if isstdcnt not in (0, typecnt):
        violations.append(
            f"{label} header isstdcnt ({isstdcnt}) MUST be 0 or equal to typecnt ({typecnt})"
        )

    header = _TzifHeader(
        version=version,
        isutcnt=isutcnt,
        isstdcnt=isstdcnt,
        leapcnt=leapcnt,
        timecnt=timecnt,
        typecnt=typecnt,
        charcnt=charcnt,
    )
    return header, violations


def check_tzif_format_and_header(data: bytes) -> list[str]:
    """I-W-013: Validate RFC 8536 §3 & §3.1 TZif format, big-endian headers, and block framing."""
    v1_header, violations = _parse_header(data, 0, "V1")
    if v1_header is None:
        return violations
    if v1_header.version not in _VALID_VERSIONS:
        return violations

    v1_block_size = _datablock_size(v1_header, time_size=4)
    v1_end = _HEADER_SIZE + v1_block_size
    if len(data) < v1_end:
        violations.append(
            f"V1 data block truncated: need {v1_end} total octets, got {len(data)}"
        )
        return violations

    if v1_header.version == b"\x00":
        if len(data) > v1_end:
            violations.append(
                f"V1 TZif file MUST NOT contain trailing V2+ data ({len(data) - v1_end} extra octets)"
            )
        return violations

    # Version 2 or 3: must contain V2+ header, V2+ data block, and LF-framed footer.
    v2_header, v2_violations = _parse_header(data, v1_end, "V2+")
    violations.extend(v2_violations)
    if v2_header is None:
        return violations

    if v2_header.version != v1_header.version:
        violations.append(
            f"V2+ header version {v2_header.version!r} does not match V1 header version {v1_header.version!r}"
        )

    v2_block_size = _datablock_size(v2_header, time_size=8)
    v2_end = v1_end + _HEADER_SIZE + v2_block_size
    if len(data) < v2_end:
        violations.append(
            f"V2+ data block truncated: need {v2_end} total octets, got {len(data)}"
        )
        return violations

    footer = data[v2_end:]
    if len(footer) < 2 or not footer.startswith(b"\n") or not footer.endswith(b"\n"):
        violations.append(
            "V2+ TZif file MUST end with a footer enclosed in leading and trailing LF (0x0A)"
        )
    elif b"\n" in footer[1:-1]:
        violations.append("V2+ TZif footer contains embedded LF (0x0A)")
    return violations


def wire_tzif_format_and_header(pair: WirePair) -> list[str]:
    """I-W-013: Wire wrapper over `check_tzif_format_and_header` for hex-encoded payloads."""
    data, errors = _decode_wire_bytes(pair)
    if data is None:
        return errors
    return check_tzif_format_and_header(data)


def _parse_posix_offset_seconds(text: str, *, max_hours: int) -> int | None:
    """Parse `[+-]?hh[:mm[:ss]]` into signed seconds, or None if invalid."""
    match = _OFFSET_PART_RE.match(text)
    if match is None:
        return None
    sign = -1 if match.group("sign") == "-" else 1
    hh = int(match.group("hh"))
    mm = int(match.group("mm") or "0")
    ss = int(match.group("ss") or "0")
    if hh > max_hours or mm > 59 or ss > 59:
        return None
    return sign * (hh * 3600 + mm * 60 + ss)


def _parse_rule_point(text: str, *, allow_v3_ext: bool) -> _RulePoint | None:
    """Parse a POSIX / RFC 8536 §3.3.1 transition date/time specification."""
    match = _RULE_DATE_PART_RE.match(text)
    if match is None:
        return None

    if match.group("thh") is not None:
        tsign_str = match.group("tsign")
        if tsign_str is not None and not allow_v3_ext:
            return None
        thh = int(match.group("thh"))
        tmm = int(match.group("tmm") or "0")
        tss = int(match.group("tss") or "0")
        max_th = 167 if allow_v3_ext else 24
        if thh > max_th or tmm > 59 or tss > 59:
            return None
        tsign = -1 if tsign_str == "-" else 1
        time_seconds = tsign * (thh * 3600 + tmm * 60 + tss)
    else:
        time_seconds = 2 * 3600

    if match.group("month") is not None:
        month = int(match.group("month"))
        week = int(match.group("week"))
        dow = int(match.group("dow"))
        if not (1 <= month <= 12 and 1 <= week <= 5 and 0 <= dow <= 6):
            return None
        return _RulePoint("M", month, week, dow, time_seconds)

    if match.group("jday") is not None:
        jday = int(match.group("jday"))
        if not 1 <= jday <= 365:
            return None
        return _RulePoint("J", jday, 0, 0, time_seconds)

    zday = int(match.group("zday"))
    if not 0 <= zday <= 365:
        return None
    return _RulePoint("Z", zday, 0, 0, time_seconds)


def _parse_tz_footer(tz_str: str, *, allow_v3_ext: bool) -> _ParsedTzFooter | None:
    """Parse a non-empty POSIX / V3 TZ footer string."""
    match = _TZ_STD_RE.match(tz_str)
    if match is None:
        return None
    std_name = match.group("std_q") or match.group("std_u")
    std_posix = _parse_posix_offset_seconds(match.group("std_off"), max_hours=24)
    if std_name is None or std_posix is None:
        return None
    # POSIX TZ sign is inverted relative to TZif utoff (EST5 => utoff = -18000).
    std_utoff = -std_posix

    dst_name = match.group("dst_q") or match.group("dst_u")
    if dst_name is None:
        return _ParsedTzFooter(std_name, std_utoff, None, None, None, None)

    dst_off_str = match.group("dst_off")
    if dst_off_str is not None:
        dst_posix = _parse_posix_offset_seconds(dst_off_str, max_hours=24)
        if dst_posix is None:
            return None
        dst_utoff = -dst_posix
    else:
        dst_utoff = std_utoff + 3600

    start_str = match.group("start")
    end_str = match.group("end")
    if start_str is None or end_str is None:
        return _ParsedTzFooter(std_name, std_utoff, dst_name, dst_utoff, None, None)

    start_pt = _parse_rule_point(start_str, allow_v3_ext=allow_v3_ext)
    end_pt = _parse_rule_point(end_str, allow_v3_ext=allow_v3_ext)
    if start_pt is None or end_pt is None:
        return None
    return _ParsedTzFooter(std_name, std_utoff, dst_name, dst_utoff, start_pt, end_pt)


def _is_leap_year(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _days_in_month(year: int, month: int) -> int:
    if month == 2:
        return 29 if _is_leap_year(year) else 28
    if month in (4, 6, 9, 11):
        return 30
    return 31


def _rule_point_utc_seconds(point: _RulePoint, year: int, prior_utoff: int) -> int:
    """Compute the UTC UNIX timestamp of `point` in `year` given `prior_utoff`."""
    if point.kind == "M":
        month, week, dow = point.a, point.b, point.c
        # Python weekday: Mon=0..Sun=6; POSIX dow: Sun=0..Sat=6.
        first_posix_dow = (datetime.date(year, month, 1).weekday() + 1) % 7
        first_match_day = 1 + (dow - first_posix_dow) % 7
        day = first_match_day + (week - 1) * 7
        max_day = _days_in_month(year, month)
        if day > max_day:
            day -= 7
        base_date = datetime.date(year, month, day)
    elif point.kind == "J":
        # J1..J365: Feb 29 is never counted; day >= 60 shifts by +1 in leap years.
        ordinal = point.a + (1 if _is_leap_year(year) and point.a >= 60 else 0)
        base_date = datetime.date(year, 1, 1) + datetime.timedelta(days=ordinal - 1)
    else:
        # 0..365: 0-based Julian day counting Feb 29 in leap years.
        base_date = datetime.date(year, 1, 1) + datetime.timedelta(days=point.a)

    epoch_days = (base_date - datetime.date(1970, 1, 1)).days
    local_seconds = epoch_days * 86400 + point.time_seconds
    return local_seconds - prior_utoff


def _evaluate_footer_at(
    parsed: _ParsedTzFooter, unix_seconds: int
) -> tuple[int, bool, str] | None:
    """Evaluate a parsed TZ footer at `unix_seconds` -> `(utoff, isdst, designation)`."""
    if parsed.dst_name is None or parsed.dst_utoff is None:
        return (parsed.std_utoff, False, parsed.std_name)
    if parsed.start is None or parsed.end is None:
        return None

    # Determine civil year around the timestamp (bounded to Python datetime range).
    try:
        approx_year = datetime.datetime.fromtimestamp(
            unix_seconds, tz=datetime.UTC
        ).year
    except (OverflowError, OSError, ValueError):
        return None

    # Check transitions in [approx_year - 1, approx_year + 1] to handle year-boundary rules.
    events: list[tuple[int, bool]] = []
    for yr in (approx_year - 1, approx_year, approx_year + 1):
        if yr < 1 or yr > 9999:
            continue
        start_utc = _rule_point_utc_seconds(parsed.start, yr, parsed.std_utoff)
        end_utc = _rule_point_utc_seconds(parsed.end, yr, parsed.dst_utoff)
        events.append((start_utc, True))
        events.append((end_utc, False))
    events.sort(key=lambda item: item[0])

    # All-year DST shortcut (e.g. EST5EDT,0/0,J365/25 where start <= end covers full year).
    in_dst = False
    for ts, target_dst in events:
        if ts <= unix_seconds:
            in_dst = target_dst
        else:
            break
    if in_dst:
        return (parsed.dst_utoff, True, parsed.dst_name)
    return (parsed.std_utoff, False, parsed.std_name)


def check_tzif_datablock_and_footer(data: bytes) -> list[str]:
    """I-W-014: Validate RFC 8536 §3.2 data block records and §3.3 V2+ POSIX TZ footer."""
    header_errors = check_tzif_format_and_header(data)
    if header_errors:
        return header_errors

    v1_header, _ = _parse_header(data, 0, "V1")
    assert v1_header is not None

    if v1_header.version == b"\x00":
        active_header = v1_header
        block_offset = _HEADER_SIZE
        time_size = 4
        time_fmt = "l"
        footer_bytes: bytes | None = None
    else:
        v1_end = _HEADER_SIZE + _datablock_size(v1_header, time_size=4)
        v2_header, _ = _parse_header(data, v1_end, "V2+")
        assert v2_header is not None
        active_header = v2_header
        block_offset = v1_end + _HEADER_SIZE
        time_size = 8
        time_fmt = "q"
        v2_end = block_offset + _datablock_size(v2_header, time_size=8)
        footer_bytes = data[v2_end:]

    violations: list[str] = []
    pos = block_offset

    # 1. Transition times (strictly ascending)
    transition_times: tuple[int, ...] = ()
    if active_header.timecnt > 0:
        transition_times = struct.unpack_from(
            f">{active_header.timecnt}{time_fmt}", data, pos
        )
        pos += active_header.timecnt * time_size
        for idx in range(1, len(transition_times)):
            if transition_times[idx] <= transition_times[idx - 1]:
                violations.append(
                    f"transition times MUST be strictly ascending: "
                    f"t[{idx - 1}]={transition_times[idx - 1]} >= t[{idx}]={transition_times[idx]}"
                )
                break

    # 2. Transition types (each in [0, typecnt - 1])
    transition_types: tuple[int, ...] = ()
    if active_header.timecnt > 0:
        transition_types = struct.unpack_from(f">{active_header.timecnt}B", data, pos)
        pos += active_header.timecnt
        for idx, ttype in enumerate(transition_types):
            if ttype >= active_header.typecnt:
                violations.append(
                    f"transition type[{idx}]={ttype} out of range [0, {active_header.typecnt - 1}]"
                )

    # 3. Local time type records (utoff != -2**31, isdst in {0, 1}, desigidx valid + NUL-terminated)
    local_types: list[tuple[int, int, int]] = []
    for idx in range(active_header.typecnt):
        utoff, isdst, desigidx = _LOCAL_TIME_TYPE_STRUCT.unpack_from(data, pos)
        pos += _LOCAL_TIME_TYPE_SIZE
        local_types.append((utoff, isdst, desigidx))
        if utoff == _MIN_INT32:
            violations.append(
                f"local time type[{idx}] utoff MUST NOT be -2**31 ({_MIN_INT32})"
            )
        if isdst not in (0, 1):
            violations.append(
                f"local time type[{idx}] isdst MUST be 0 or 1, got {isdst}"
            )
        if desigidx >= active_header.charcnt:
            violations.append(
                f"local time type[{idx}] desigidx ({desigidx}) out of range [0, {active_header.charcnt - 1}]"
            )

    # 4. Time zone designations (NUL-terminated at or after desigidx)
    designations = data[pos : pos + active_header.charcnt]
    pos += active_header.charcnt
    decoded_designations: list[str | None] = []
    for idx, (_utoff, _isdst, desigidx) in enumerate(local_types):
        if desigidx < active_header.charcnt:
            nul_pos = designations.find(b"\x00", desigidx)
            if nul_pos == -1:
                violations.append(
                    f"local time type[{idx}] designation at index {desigidx} is missing NUL terminator"
                )
                decoded_designations.append(None)
            else:
                decoded_designations.append(
                    designations[desigidx:nul_pos].decode("ascii", errors="replace")
                )
        else:
            decoded_designations.append(None)

    # 5. Leap-second records (occur >= 0, spacing >= 2419199, corr[0] in {-1, 1}, |diff| == 1)
    prev_occur: int | None = None
    prev_corr: int | None = None
    leap_struct = struct.Struct(f">{time_fmt}l")
    for idx in range(active_header.leapcnt):
        occur, corr = leap_struct.unpack_from(data, pos)
        pos += time_size + 4
        if idx == 0:
            if occur < 0:
                violations.append(
                    f"first leap-second occurrence MUST be nonnegative, got {occur}"
                )
            if corr not in (-1, 1):
                violations.append(
                    f"first leap-second correction MUST be -1 or 1, got {corr}"
                )
        else:
            assert prev_occur is not None and prev_corr is not None
            if occur - prev_occur < _MIN_LEAP_SPACING:
                violations.append(
                    f"leap-second occurrence[{idx}] ({occur}) must be at least "
                    f"{_MIN_LEAP_SPACING} greater than previous ({prev_occur})"
                )
            if abs(corr - prev_corr) != 1:
                violations.append(
                    f"leap-second correction[{idx}] ({corr}) must differ by 1 from previous ({prev_corr})"
                )
        prev_occur = occur
        prev_corr = corr

    # 6. Standard/wall indicators (each in {0, 1})
    if active_header.isstdcnt > 0:
        isstd_vals = struct.unpack_from(f">{active_header.isstdcnt}B", data, pos)
        pos += active_header.isstdcnt
        for idx, val in enumerate(isstd_vals):
            if val not in (0, 1):
                violations.append(
                    f"standard/wall indicator[{idx}] MUST be 0 or 1, got {val}"
                )
    else:
        isstd_vals = (0,) * active_header.typecnt

    # 7. UT/local indicators (each in {0, 1}, and isutc == 1 => isstd == 1)
    if active_header.isutcnt > 0:
        isutc_vals = struct.unpack_from(f">{active_header.isutcnt}B", data, pos)
        pos += active_header.isutcnt
        for idx, val in enumerate(isutc_vals):
            if val not in (0, 1):
                violations.append(
                    f"UT/local indicator[{idx}] MUST be 0 or 1, got {val}"
                )
            elif val == 1 and isstd_vals[idx] != 1:
                violations.append(
                    f"UT/local indicator[{idx}] is 1, so standard/wall indicator[{idx}] MUST also be 1"
                )

    # 8. V2+ Footer (LF-framed, no NUL octets, ASCII POSIX/V3 TZ string, consistent with last transition)
    if footer_bytes is not None:
        tz_bytes = footer_bytes[1:-1]
        if b"\x00" in tz_bytes:
            violations.append("V2+ TZif footer TZ string MUST NOT contain NUL octets")
        elif tz_bytes:
            if any(b >= 0x80 for b in tz_bytes):
                violations.append("V2+ TZif footer TZ string MUST be ASCII-encoded")
            else:
                tz_str = tz_bytes.decode("ascii")
                parsed = _parse_tz_footer(
                    tz_str, allow_v3_ext=(active_header.version == b"3")
                )
                if parsed is None:
                    violations.append(
                        f"V2+ TZif footer TZ string {tz_str!r} is not a valid "
                        f"version {active_header.version.decode('ascii')} POSIX TZ string"
                    )
                elif (
                    transition_times
                    and transition_types
                    and transition_types[-1] < len(local_types)
                ):
                    last_ttype = transition_types[-1]
                    last_utoff, last_isdst, _ = local_types[last_ttype]
                    last_desig = decoded_designations[last_ttype]
                    # Adjust UNIX leap time to UNIX time by subtracting final LEAPCORR.
                    final_leapcorr = prev_corr if prev_corr is not None else 0
                    eval_result = _evaluate_footer_at(
                        parsed, transition_times[-1] - final_leapcorr
                    )
                    if eval_result is not None:
                        f_utoff, f_isdst, f_desig = eval_result
                        if (
                            f_utoff != last_utoff
                            or f_isdst != bool(last_isdst)
                            or (last_desig is not None and f_desig != last_desig)
                        ):
                            violations.append(
                                f"V2+ footer TZ string {tz_str!r} evaluates to "
                                f"(utoff={f_utoff}, isdst={int(f_isdst)}, designation={f_desig!r}) "
                                f"at last transition {transition_times[-1]}, inconsistent with "
                                f"last transition type (utoff={last_utoff}, isdst={last_isdst}, designation={last_desig!r})"
                            )

    return violations


def wire_tzif_datablock_and_footer(pair: WirePair) -> list[str]:
    """I-W-014: Wire wrapper over `check_tzif_datablock_and_footer` for hex-encoded payloads."""
    data, errors = _decode_wire_bytes(pair)
    if data is None:
        return errors
    return check_tzif_datablock_and_footer(data)


TZIF_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_tzif_format_and_header": wire_tzif_format_and_header,
    "wire_tzif_datablock_and_footer": wire_tzif_datablock_and_footer,
}
