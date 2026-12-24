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

import enum
import io
import logging
import struct
from collections import namedtuple
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from collections.abc import Sequence

from .model import LeapSecond, TimezoneInfo, Transition
from .tz_rule import Rule, parse_tz_rule

_LOGGER = logging.getLogger(__name__)

# Records specifying the local time type
_LOCAL_TIME_TYPE_STRUCT_FORMAT = "".join(
    [
        ">",  # Use standard size of packed value bytes
        "l",  # utoff (4 bytes): Number of seconds to add to UTC to determine local time
        "?",  # dst (1 byte): Indicates the time is DST (1) or standard (0)
        "B",  # idx (1 byte): Offset index into the time zone designation octets (0-charcnt-1)
    ]
)
_LOCAL_TIME_RECORD_SIZE = 6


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


# A series of records specifying the local time type:
#  - utoff (4 bytes): Number of seconds to add to UTC to determine local time
#  - dst (1 byte): Indicates the time is DST (1) or standard (0)
#  - idx (1 byte):  Offset index into the time zone designation octets (0-charcnt-1)
# is the utoff (4 bytes), dst (1 byte), idx (1 byte).
_LocalTimeType = namedtuple("_LocalTimeType", ["utoff", "dst", "idx"])


def _new_transition(
    transition_time: int,
    time_type: int,
    local_time_types: list[_LocalTimeType],
    isstdcnt_types: list[bool],
    isutccnt_types: list[bool],
    get_tz_designations: Callable[[int], str],
) -> Transition:
    """Create a Transition record for a transition time and local time type."""
    if time_type >= len(local_time_types):
        raise ValueError(
            f"transition_type out of bounds {time_type} >= {len(local_time_types)}"
        )
    isstd = isstdcnt_types[time_type]
    isutc = isutccnt_types[time_type]
    if isutc and not isstd:
        raise ValueError("isutccnt was True but isstdcnt was False")
    (utoff, dst, idx) = local_time_types[time_type]
    return Transition(
        transition_time,
        utoff,
        dst,
        isstd,
        isutc,
        get_tz_designations(idx),
    )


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
    transition_types: Sequence[int] = []
    if header.timecnt > 0:
        transition_types = struct.unpack(
            f">{header.timecnt}B", _read_exact(buf, header.timecnt)
        )

    local_time_types: list[_LocalTimeType] = [
        _LocalTimeType._make(
            struct.unpack(
                _LOCAL_TIME_TYPE_STRUCT_FORMAT,
                _read_exact(buf, _LOCAL_TIME_RECORD_SIZE),
            )
        )
        for _ in range(header.typecnt)
    ]

    # An array of NUL-terminated time zone designation strings
    tz_designations = _read_exact(buf, header.charcnt)

    @cache
    def get_tz_designations(idx: int) -> str:
        """Find the null terminated string starting at the specified index."""
        if idx >= len(tz_designations):
            raise ValueError(
                f"Timezone designation index out of bounds: {idx} >= {len(tz_designations)}"
            )
        end = tz_designations.find(b"\x00", idx)
        if end == -1:
            raise ValueError(
                f"Timezone designation at index {idx} is not NUL-terminated"
            )
        return tz_designations[idx:end].decode("UTF-8")

    leap_seconds: list[LeapSecond] = [
        LeapSecond._make(
            struct.unpack(
                f">{version.time_format}l",
                _read_exact(buf, version.time_size + 4),  # occur + corr
            )
        )
        for _ in range(header.leapcnt)
    ]

    # Standard/wall indicators determine if the transition times are standard time (1)
    # or wall clock time (0). Indexed by local time type (0 .. typecnt - 1).
    isstdcnt_types: list[bool] = []
    if header.isstdcnt > 0:
        isstdcnt_types.extend(
            struct.unpack(
                f">{header.isstdcnt}?",
                _read_exact(buf, header.isstdcnt),
            )
        )
    isstdcnt_types.extend([False] * (header.typecnt - header.isstdcnt))

    # UTC/local indicators determine if the transition times are UTC (1) or local time (0).
    # Indexed by local time type (0 .. typecnt - 1).
    isutccnt_types: list[bool] = []
    if header.isutccnt > 0:
        isutccnt_types.extend(
            struct.unpack(f">{header.isutccnt}?", _read_exact(buf, header.isutccnt))
        )
    isutccnt_types.extend([False] * (header.typecnt - header.isutccnt))

    transitions = [
        _new_transition(
            transition_time,
            transition_type,
            local_time_types,
            isstdcnt_types,
            isutccnt_types,
            get_tz_designations,
        )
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
    parts = footer.decode("UTF-8").split("\n")
    if len(parts) != 3 or parts[0] != "" or parts[2] != "":
        raise ValueError("Failed to read TZ footer")
    if parts[1]:
        return parse_tz_rule(parts[1])
    return None


def read_tzif(content: bytes) -> TimezoneInfo:
    """Read the TZif file and parse and return the timezone records."""
    buf = io.BytesIO(content)

    # V1 header and block
    header = _Header.from_bytes(_read_exact(buf, _Header.SIZE))
    if header.version == _TZifVersion.V1.version:
        (transitions, leap_seconds) = _read_datablock(header, _TZifVersion.V1, buf)
        return TimezoneInfo(transitions, leap_seconds)

    # V2+ header and block (skip V1 datablock per RFC 8536 §3.2)
    v2_header = _read_v2_header(buf, header)
    (transitions, leap_seconds) = _read_datablock(v2_header, _TZifVersion.V2, buf)
    return TimezoneInfo(transitions, leap_seconds, rule=_parse_v2_footer(buf))


def read_tzif_rule(content: bytes) -> Rule | None:
    """Read only the POSIX TZ footer rule from a TZif payload.

    Returns None for V1-only files or files with an empty footer, and raises
    ValueError if the headers, datablock lengths, or footer are malformed.
    """
    buf = io.BytesIO(content)
    header = _Header.from_bytes(_read_exact(buf, _Header.SIZE))
    if header.version == _TZifVersion.V1.version:
        _skip_exact(buf, _datablock_size(header, _TZifVersion.V1))
        return None

    # Seek past V1 and V2+ transition datablocks to avoid allocating unused records.
    v2_header = _read_v2_header(buf, header)
    _skip_exact(buf, _datablock_size(v2_header, _TZifVersion.V2))
    return _parse_v2_footer(buf)
