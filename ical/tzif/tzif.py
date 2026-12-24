"""Library for reading python tzdata files.

An rfc5545 calendar references timezones in an unambiguous way, defined
by a set of specific transitions. As a result, a calendar must have
complete information about the timezones it references.

Python's zoneinfo package does not expose a full representation of system
supported timezones. It will use the system defined timezone, but then also
may fallback to the tzdata package as a fallback.

This package uses the tzdata package as a definition for timezones, under
the assumption that it should be similar to existing python supported
timezones.

Note: This implementation is more verbose than the zoneinfo implementation
and contains more documentation and references to the file format to serve
as a resource for understanding the format. See rfc8536 for TZif file format.
"""

import calendar
import datetime
import enum
import io
import logging
import struct
from dataclasses import dataclass

from .model import LeapSecond, TimezoneInfo, Transition
from .tz_rule import Rule, RuleDate, RuleDay, _rule_date_for_year, parse_tz_rule

_LOGGER = logging.getLogger(__name__)

# Records specifying the local time type
_LOCAL_TIME_TYPE_STRUCT_FORMAT = "".join(
    [
        ">",  # Use standard size of packed value bytes
        "l",  # utoff (4 bytes): Number of seconds to add to UTC to determine local time
        "B",  # dst (1 byte): Indicates the time is DST (1) or standard (0)
        "B",  # idx (1 byte): Offset index into the time zone designation octets (0-charcnt-1)
    ]
)
_LOCAL_TIME_RECORD_SIZE = 6
_MIN_INT32 = -(2**31)
_MIN_LEAP_SPACING = 2_419_199  # 28 days minus a potential negative leap second
_UNIX_EPOCH_DATE = datetime.date(1970, 1, 1)


class _TZifVersion(enum.Enum):
    """Defines information related to _TZifVersions."""

    V1 = (b"\x00", 4, "l")  # 32-bit in v1
    V2 = (b"2", 8, "q")  # 64-bit in v2+
    V3 = (b"3", 8, "q")

    def __init__(self, version: bytes, time_size: int, time_format: str):
        self._version = version
        self._time_size = time_size
        self._time_format = time_format

    @property
    def version(self) -> bytes:
        """Return the version byte string."""
        return self._version

    @property
    def time_size(self) -> int:
        """Return the TIME_SIZE used in the data block parsing."""
        return self._time_size

    @property
    def time_format(self) -> str:
        """Return the struct unpack format string for TIME_SIZE objects."""
        return self._time_format


_SUPPORTED_VERSIONS = frozenset(v.version for v in _TZifVersion)


def _read_exact(buf: io.BytesIO, size: int) -> bytes:
    """Read exactly size bytes from buf or raise ValueError."""
    remaining = buf.getbuffer().nbytes - buf.tell()
    if size > remaining:
        raise ValueError(
            f"Unexpected end of TZif data: expected {size} bytes, got {remaining}"
        )
    return buf.read(size)


def _skip_exact(buf: io.BytesIO, size: int) -> None:
    """Advance buf by exactly size bytes or raise ValueError if truncated."""
    remaining = buf.getbuffer().nbytes - buf.tell()
    if size > remaining:
        raise ValueError(
            f"Unexpected end of TZif data: expected {size} bytes, got {remaining}"
        )
    buf.seek(size, io.SEEK_CUR)


def _ensure_eof(buf: io.BytesIO) -> None:
    """Raise ValueError if a version 1 TZif payload contains trailing bytes."""
    remaining = buf.getbuffer().nbytes - buf.tell()
    if remaining != 0:
        raise ValueError(f"Version 1 TZif file contains {remaining} trailing bytes")


def _datablock_size(header: "_Header", version: _TZifVersion) -> int:
    """Return the byte length of a TZif datablock (RFC 8536 §3.2)."""
    return (
        header.timecnt * (version.time_size + 1)
        + header.typecnt * _LOCAL_TIME_RECORD_SIZE
        + header.charcnt
        + header.leapcnt * (version.time_size + 4)
        + header.isstdcnt
        + header.isutccnt
    )


@dataclass
class _Header:
    """TZif _Header information."""

    SIZE = 44  # Total size of the header to read
    STRUCT_FORMAT = "".join(
        [
            ">",  # Use standard size of packed value bytes
            "4s",  # magic (4 bytes)
            "c",  # version (1 byte)
            "15x",  # unused
            "6I",  # isutccnt, isstdcnt, leapcnt, timecnt, typecnt, charcnt
        ]
    )
    MAGIC = b"TZif"

    version: bytes
    """The version of the files format."""

    isutccnt: int
    """The number of UTC/local indicators in the data block."""

    isstdcnt: int
    """The number of standard/wall indicators in the data block."""

    leapcnt: int
    """The number of leap second records in the data block."""

    timecnt: int
    """The number of time transitions in the data block."""

    typecnt: int
    """The number of local time type records in the data block."""

    charcnt: int
    """The number of characters for time zone designations in the data block."""

    @classmethod
    def from_bytes(cls, header_bytes: bytes) -> "_Header":
        """Parse the header bytes into a file."""
        (
            magic,
            version,
            isutccnt,
            isstdcnt,
            leapcnt,
            timecnt,
            typecnt,
            charcnt,
        ) = struct.unpack(_Header.STRUCT_FORMAT, header_bytes)
        if magic != _Header.MAGIC:
            raise ValueError("zoneinfo file did not contain magic header")
        if version not in _SUPPORTED_VERSIONS:
            raise ValueError(f"Unsupported TZif version: {version!r}")
        if isutccnt not in (0, typecnt):
            raise ValueError(
                f"UTC/local indicators in datablock mismatched ({isutccnt}, {typecnt})"
            )
        if isstdcnt not in (0, typecnt):
            raise ValueError(
                f"standard/wall indicators in datablock mismatched ({isstdcnt}, {typecnt})"
            )
        if typecnt == 0:
            raise ValueError("Local time records in block is zero")
        if charcnt == 0:
            raise ValueError("Total number of octets is zero")
        return _Header(version, isutccnt, isstdcnt, leapcnt, timecnt, typecnt, charcnt)


def _read_flags(
    buf: io.BytesIO, count: int, total: int, label: str
) -> tuple[bool, ...]:
    """Read `count` boolean (0 or 1) indicator bytes, or default to `total` False values."""
    if count == 0:
        return (False,) * total
    raw = struct.unpack(f">{count}B", _read_exact(buf, count))
    for val in raw:
        if val not in (0, 1):
            raise ValueError(f"{label} indicator byte must be 0 or 1, got {val}")
    return tuple(val == 1 for val in raw)


def _validate_leap_seconds(leap_seconds: list[LeapSecond]) -> None:
    """Validate RFC 8536 §3.2 leap-second occurrence and correction invariants."""
    if not leap_seconds:
        return
    first = leap_seconds[0]
    if first.occurrence < 0:
        raise ValueError(
            f"First leap-second occurrence must be nonnegative, got {first.occurrence}"
        )
    if first.correction not in (-1, 1):
        raise ValueError(
            f"First leap-second correction must be -1 or 1, got {first.correction}"
        )
    prev = first
    for curr in leap_seconds[1:]:
        if curr.occurrence - prev.occurrence < _MIN_LEAP_SPACING:
            raise ValueError(
                f"Leap-second occurrence {curr.occurrence} must be at least "
                f"{_MIN_LEAP_SPACING} seconds after {prev.occurrence}"
            )
        if abs(curr.correction - prev.correction) != 1:
            raise ValueError(
                f"Leap-second correction {curr.correction} must differ by 1 "
                f"from {prev.correction}"
            )
        prev = curr


def _decode_designation(tz_designations: bytes, idx: int) -> str:
    """Decode the NUL-terminated UTF-8 designation starting at `idx`."""
    if idx >= len(tz_designations):
        raise ValueError(
            f"Timezone designation index out of bounds: {idx} >= {len(tz_designations)}"
        )
    end = tz_designations.find(b"\x00", idx)
    if end == -1:
        raise ValueError(f"Timezone designation at index {idx} is not NUL-terminated")
    try:
        return tz_designations[idx:end].decode("UTF-8")
    except UnicodeDecodeError as err:
        raise ValueError(
            f"Timezone designation at index {idx} is not valid UTF-8"
        ) from err


def _read_datablock(
    header: _Header, version: _TZifVersion, buf: io.BytesIO
) -> tuple[list[Transition], list[LeapSecond]]:
    """Read records from the buffer."""
    # A series of leap-time values in sorted order
    transition_times = struct.unpack(
        f">{header.timecnt}{version.time_format}",
        _read_exact(buf, header.timecnt * version.time_size),
    )

    # A series of integers specifying the type of local time of the corresponding
    # transition time. These are zero-based indices into the array of local
    # time type records. (from 0 to typecnt-1)
    transition_types: tuple[int, ...] = ()
    if header.timecnt > 0:
        transition_types = struct.unpack(
            f">{header.timecnt}B", _read_exact(buf, header.timecnt)
        )

    # A series of records specifying the local time type
    local_time_types: list[tuple[int, int, int]] = [
        struct.unpack(
            _LOCAL_TIME_TYPE_STRUCT_FORMAT,
            _read_exact(buf, _LOCAL_TIME_RECORD_SIZE),
        )
        for _ in range(header.typecnt)
    ]

    # An array of NUL-terminated time zone designation strings
    tz_designations = _read_exact(buf, header.charcnt)

    leap_seconds: list[LeapSecond] = [
        LeapSecond._make(
            struct.unpack(
                f">{version.time_format}l",
                _read_exact(buf, version.time_size + 4),  # occur + corr
            )
        )
        for _ in range(header.leapcnt)
    ]
    _validate_leap_seconds(leap_seconds)

    # Standard/wall indicators determine if the transition times are standard time (1)
    # or wall clock time (0). Indexed by local time type (0 .. typecnt - 1).
    isstd_flags = _read_flags(buf, header.isstdcnt, header.typecnt, "standard/wall")

    # UTC/local indicators determine if the transition times are UTC (1) or local time (0).
    # Indexed by local time type (0 .. typecnt - 1).
    isutc_flags = _read_flags(buf, header.isutccnt, header.typecnt, "UT/local")

    # Resolve each local time type once rather than re-validating and decoding per transition.
    resolved_types: list[tuple[int, bool, bool, bool, str]] = []
    for (utoff, dst, idx), isstd, isutc in zip(
        local_time_types, isstd_flags, isutc_flags, strict=True
    ):
        if utoff == _MIN_INT32:
            raise ValueError(f"Local time type utoff must not be {_MIN_INT32}")
        if dst not in (0, 1):
            raise ValueError(f"Local time type isdst must be 0 or 1, got {dst}")
        if isutc and not isstd:
            raise ValueError("isutccnt was True but isstdcnt was False")
        resolved_types.append(
            (utoff, dst == 1, isstd, isutc, _decode_designation(tz_designations, idx))
        )

    if transition_types and (bad := max(transition_types)) >= header.typecnt:
        raise ValueError(f"transition_type out of bounds {bad} >= {header.typecnt}")

    transitions = [
        Transition(transition_time, *resolved_types[transition_type])
        for transition_time, transition_type in zip(
            transition_times, transition_types, strict=True
        )
    ]

    return (transitions, leap_seconds)


def _read_v2_header(buf: io.BytesIO, v1_header: _Header) -> _Header:
    """Skip the V1 datablock and read and validate the V2+ header (RFC 8536 §3.2)."""
    _skip_exact(buf, _datablock_size(v1_header, _TZifVersion.V1))
    v2_header = _Header.from_bytes(_read_exact(buf, _Header.SIZE))
    if v2_header.version != v1_header.version:
        raise ValueError(
            f"Mismatched TZif V2+ header version: {v2_header.version!r} != {v1_header.version!r}"
        )
    return v2_header


def _parse_v2_footer(buf: io.BytesIO) -> Rule | None:
    """Parse the V2+ POSIX TZ footer (RFC 8536 §3.3 requires leading and trailing '\\n')."""
    footer = buf.read()
    try:
        decoded = footer.decode("UTF-8")
    except UnicodeDecodeError as err:
        raise ValueError("Failed to decode TZ footer as UTF-8") from err
    parts = decoded.split("\n")
    if len(parts) != 3 or parts[0] != "" or parts[2] != "":
        raise ValueError("Failed to read TZ footer")
    if parts[1]:
        return parse_tz_rule(parts[1])
    return None


def _timedelta_seconds(delta: datetime.timedelta) -> int:
    """Return exact integer seconds for `delta` without floating-point rounding."""
    return delta.days * 86400 + delta.seconds


def _rule_point_utc_seconds(
    point: RuleDate | RuleDay, year: int, prior_utoff: int
) -> int:
    """Return the UTC Unix timestamp when `point` fires in `year`."""
    if isinstance(point, RuleDate):
        base_date = _rule_date_for_year(point, year)
    else:
        # Jn (1..365): Feb 29 is never counted, so days >= 60 shift by +1 in leap years.
        ordinal = point.day_of_year + (
            1 if calendar.isleap(year) and point.day_of_year >= 60 else 0
        )
        base_date = datetime.date(year, 1, 1) + datetime.timedelta(days=ordinal - 1)
    epoch_days = (base_date - _UNIX_EPOCH_DATE).days
    return epoch_days * 86400 + _timedelta_seconds(point.time) - prior_utoff


def _evaluate_rule_at(rule: Rule, unix_seconds: int) -> tuple[int, bool, str] | None:
    """Evaluate a POSIX TZ rule at `unix_seconds` -> `(utoff, isdst, designation)`."""
    std_utoff = _timedelta_seconds(rule.std.offset)
    if rule.dst is None:
        return (std_utoff, False, rule.std.name)
    if rule.dst_start is None or rule.dst_end is None:
        return None
    try:
        approx_year = datetime.datetime.fromtimestamp(
            unix_seconds, tz=datetime.UTC
        ).year
    except (OverflowError, OSError, ValueError):
        return None
    # Skip years 1 and 9999 so checking adjacent years never leaves Python's date range.
    if approx_year <= 1 or approx_year >= 9999:
        return None

    dst_utoff = _timedelta_seconds(rule.dst.offset)
    dst_start = rule.dst_start
    dst_end = rule.dst_end
    years = (approx_year - 1, approx_year, approx_year + 1)

    if _rule_point_utc_seconds(
        dst_start, approx_year, std_utoff
    ) <= _rule_point_utc_seconds(dst_end, approx_year, dst_utoff):
        # Check the union of DST intervals rather than sorting events so overlapping
        # extended-hour rules (e.g. J1/0,J365/26) cannot invert start/end order.
        in_dst = any(
            _rule_point_utc_seconds(dst_start, yr, std_utoff)
            <= unix_seconds
            < _rule_point_utc_seconds(dst_end, yr, dst_utoff)
            for yr in years
        )
    else:
        # Southern Hemisphere: DST wraps across the year boundary, so STD is [end, start).
        in_dst = not any(
            _rule_point_utc_seconds(dst_end, yr, dst_utoff)
            <= unix_seconds
            < _rule_point_utc_seconds(dst_start, yr, std_utoff)
            for yr in years
        )

    if in_dst:
        return (dst_utoff, True, rule.dst.name)
    return (std_utoff, False, rule.std.name)


def _validate_footer_consistency(
    rule: Rule, transitions: list[Transition], leap_seconds: list[LeapSecond]
) -> None:
    """Validate RFC 8536 §3.3 footer consistency with the final V2+ transition."""
    if not transitions:
        return
    last = transitions[-1]
    leapcorr = 0
    for leap in leap_seconds:
        if leap.occurrence <= last.transition_time:
            leapcorr = leap.correction
        else:
            break
    # RFC 8536 §3.2: UNIX leap time = UNIX time + LEAPCORR.
    evaluated = _evaluate_rule_at(rule, last.transition_time - leapcorr)
    if evaluated is None:
        return
    f_utoff, f_isdst, f_desig = evaluated
    if f_utoff != last.utoff or f_isdst != last.dst or f_desig != last.designation:
        raise ValueError(
            f"V2+ footer TZ rule evaluates to "
            f"(utoff={f_utoff}, isdst={int(f_isdst)}, designation={f_desig!r}) "
            f"at last transition {last.transition_time}, inconsistent with "
            f"last transition type (utoff={last.utoff}, isdst={int(last.dst)}, designation={last.designation!r})"
        )


def read_tzif(content: bytes) -> TimezoneInfo:
    """Read the TZif file and parse and return the timezone records."""
    buf = io.BytesIO(content)

    # V1 header and block
    header = _Header.from_bytes(_read_exact(buf, _Header.SIZE))
    if header.version == _TZifVersion.V1.version:
        (transitions, leap_seconds) = _read_datablock(header, _TZifVersion.V1, buf)
        _ensure_eof(buf)
        return TimezoneInfo(transitions, leap_seconds)

    # V2+ header and block (skip V1 datablock per RFC 8536 §3.2)
    v2_header = _read_v2_header(buf, header)
    (transitions, leap_seconds) = _read_datablock(v2_header, _TZifVersion.V2, buf)
    rule = _parse_v2_footer(buf)
    if rule is not None:
        _validate_footer_consistency(rule, transitions, leap_seconds)
    return TimezoneInfo(transitions, leap_seconds, rule=rule)


def read_tzif_rule(content: bytes) -> Rule | None:
    """Read only the POSIX TZ footer rule from a TZif payload.

    Returns None for V1-only files or files with an empty footer, and raises
    ValueError if the headers, datablock lengths, or footer are malformed.
    """
    buf = io.BytesIO(content)
    header = _Header.from_bytes(_read_exact(buf, _Header.SIZE))
    if header.version == _TZifVersion.V1.version:
        _skip_exact(buf, _datablock_size(header, _TZifVersion.V1))
        _ensure_eof(buf)
        return None

    # Seek past V1 and V2+ transition datablocks to avoid allocating unused records.
    v2_header = _read_v2_header(buf, header)
    _skip_exact(buf, _datablock_size(v2_header, _TZifVersion.V2))
    return _parse_v2_footer(buf)
