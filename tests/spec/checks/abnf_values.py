"""Clean-room RFC 5545 Section 3.3 value-type ABNF grammar oracle.

Uses ONLY the Python standard library (zero imports from `ical`) so it serves
as a single independent specification oracle shared by wire invariants,
reference oracles, and property-based tests.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import re

# ---------------------------------------------------------------------------
# RFC 5545 §3.1 / §3.3.13 / §3.3.7 / §3.8.1.6 primitive tokens
# ---------------------------------------------------------------------------

# iana-token = 1*(ALPHA / DIGIT / "-")
RFC5545_IANA_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")

# RFC 3986 URI (scheme ":" hier-part ...), disallowing whitespace and ASCII CTLs.
RFC5545_URI_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s\x00-\x1f\x7f]+$")

# float = (["+"] / "-") 1*DIGIT ["." 1*DIGIT]
_FLOAT_PATTERN = r"[+-]?\d+(?:\.\d+)?"
RFC5545_FLOAT_RE = re.compile(rf"^{_FLOAT_PATTERN}$")

# geovalue = float ";" float (RFC 5545 §3.8.1.6)
RFC5545_GEO_RE = re.compile(rf"^{_FLOAT_PATTERN};{_FLOAT_PATTERN}$")

# ---------------------------------------------------------------------------
# RFC 5545 §3.3.4 DATE & §3.3.5 DATE-TIME
# ---------------------------------------------------------------------------

# date-value = date-fullyear date-month date-mday
RFC5545_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")

# date-time = date "T" time
RFC5545_DATETIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z?)$")
RFC5545_UTC_DATETIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$", re.IGNORECASE
)
RFC5545_LOCAL_DATETIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$", re.IGNORECASE
)


def is_valid_date(raw: str) -> bool:
    """Return True if `raw` is a syntactically and calendrically valid RFC 5545 DATE."""
    match = RFC5545_DATE_RE.fullmatch(raw)
    if match is None:
        return False
    year, month, day = (int(part) for part in match.groups())
    try:
        datetime.date(year, month, day)
    except ValueError:
        return False
    return True


def is_valid_datetime(raw: str, *, require_utc: bool = False) -> bool:
    """Return True if `raw` is a valid RFC 5545 DATE-TIME (allowing leap second 60)."""
    pattern = RFC5545_UTC_DATETIME_RE if require_utc else RFC5545_DATETIME_RE
    match = pattern.fullmatch(raw)
    if match is None:
        return False
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    try:
        datetime.date(year, month, day)
    except ValueError:
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 60


# ---------------------------------------------------------------------------
# RFC 5545 §3.3.6 DURATION
# ---------------------------------------------------------------------------

# dur-value  = (["+"] / "-") "P" (dur-date / dur-time / dur-week)
# dur-date   = dur-day [dur-time]
# dur-time   = "T" (dur-hour / dur-minute / dur-second)
# dur-week   = 1*DIGIT "W"
# dur-hour   = 1*DIGIT "H" [dur-minute]
# dur-minute = 1*DIGIT "M" [dur-second]
# dur-second = 1*DIGIT "S"
# dur-day    = 1*DIGIT "D"
_DUR_SECOND = r"\d+S"
_DUR_MINUTE = rf"\d+M(?:{_DUR_SECOND})?"
_DUR_HOUR = rf"\d+H(?:{_DUR_MINUTE})?"
_DUR_TIME = rf"T(?:{_DUR_HOUR}|{_DUR_MINUTE}|{_DUR_SECOND})"
_DUR_DAY = r"\d+D"
_DUR_DATE = rf"{_DUR_DAY}(?:{_DUR_TIME})?"
_DUR_WEEK = r"\d+W"

RFC5545_DURATION_RE = re.compile(rf"^[+-]?P(?:{_DUR_WEEK}|{_DUR_DATE}|{_DUR_TIME})$")

_DURATION_PARTS_RE = re.compile(
    r"^(?P<sign>[+-])?P(?:"
    r"(?P<weeks>\d+)W"
    r"|(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
    r")$"
)


def is_valid_duration(raw: str) -> bool:
    """Return True if `raw` matches the strict RFC 5545 §3.3.6 `dur-value` ABNF."""
    return RFC5545_DURATION_RE.fullmatch(raw) is not None


def parse_duration_parts(raw: str) -> tuple[int, int, int, int, int, int] | None:
    """Validate and split an RFC 5545 §3.3.6 `dur-value` into `(sign, weeks, days, hours, minutes, seconds)`."""
    if not is_valid_duration(raw):
        return None
    match = _DURATION_PARTS_RE.fullmatch(raw)
    if match is None:
        return None
    sign = -1 if match.group("sign") == "-" else 1
    return (
        sign,
        int(match.group("weeks") or 0),
        int(match.group("days") or 0),
        int(match.group("hours") or 0),
        int(match.group("minutes") or 0),
        int(match.group("seconds") or 0),
    )


# ---------------------------------------------------------------------------
# RFC 5545 §3.3.14 UTC-OFFSET
# ---------------------------------------------------------------------------

# time-numzone = ("+" / "-") time-hour time-minute [time-second]
RFC5545_UTC_OFFSET_RE = re.compile(
    r"^([+-])([01][0-9]|2[0-3])([0-5][0-9])([0-5][0-9])?$"
)


def is_valid_utc_offset(raw: str) -> bool:
    """Return True if `raw` matches RFC 5545 §3.3.14 UTC-OFFSET (forbidding -0000/-000000)."""
    match = RFC5545_UTC_OFFSET_RE.fullmatch(raw)
    if match is None:
        return False
    sign, hh, mm, ss = match.groups()
    return not (sign == "-" and int(hh) == 0 and int(mm) == 0 and int(ss or 0) == 0)


# ---------------------------------------------------------------------------
# RFC 5545 §3.3.9 PERIOD
# ---------------------------------------------------------------------------


def _parse_datetime_comparable(
    raw: str, *, require_utc: bool
) -> tuple[datetime.datetime, bool] | None:
    pattern = RFC5545_UTC_DATETIME_RE if require_utc else RFC5545_DATETIME_RE
    match = pattern.fullmatch(raw)
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 60):
        return None
    try:
        # Clamp leap second 60 to 59 for ordering comparison only.
        dt = datetime.datetime(year, month, day, hour, minute, min(second, 59))
    except ValueError:
        return None
    return dt, raw.upper().endswith("Z")


def is_valid_period(raw: str, *, require_utc: bool = False) -> bool:
    """Return True if `raw` matches RFC 5545 §3.3.9 `period-explicit` or `period-start`."""
    parts = raw.split("/")
    if len(parts) != 2:
        return False
    start, end_or_dur = parts
    start_parsed = _parse_datetime_comparable(start, require_utc=require_utc)
    if start_parsed is None:
        return False
    if end_or_dur.startswith(("P", "+P")):
        dur_parts = parse_duration_parts(end_or_dur)
        if dur_parts is None:
            return False
        sign, weeks, days, hours, minutes, seconds = dur_parts
        return sign > 0 and any((weeks, days, hours, minutes, seconds))
    end_parsed = _parse_datetime_comparable(end_or_dur, require_utc=require_utc)
    if end_parsed is None:
        return False
    start_dt, start_utc = start_parsed
    end_dt, end_utc = end_parsed
    return start_utc == end_utc and start_dt < end_dt


# ---------------------------------------------------------------------------
# RFC 5545 §3.3.11 TEXT
# ---------------------------------------------------------------------------

# text = *(TSAFE-CHAR / ":" / DQUOTE / ESCAPED-CHAR)
# ESCAPED-CHAR = ("\\" / "\;" / "\," / "\N" / "\n")
# Disallowed unescaped chars: CTLs (0x00-0x08, 0x0A-0x1F, 0x7F), ",", ";", "\".
_TEXT_VALID_RE = re.compile(r"^(?:\\[,;\\nN]|[^\x00-\x08\x0a-\x1f\x7f,;\\])*$")


def is_valid_text(raw: str) -> bool:
    """Return True if `raw` matches the RFC 5545 §3.3.11 `text` ABNF."""
    return _TEXT_VALID_RE.fullmatch(raw) is not None


# ---------------------------------------------------------------------------
# RFC 5545 §3.8.1.6 GEO
# ---------------------------------------------------------------------------


def is_valid_geo(raw: str) -> bool:
    """Return True if `raw` matches the RFC 5545 §3.8.1.6 `geovalue` ABNF."""
    return RFC5545_GEO_RE.fullmatch(raw) is not None


# ---------------------------------------------------------------------------
# RFC 5545 §3.3.10 RECUR
# ---------------------------------------------------------------------------

_RECUR_FREQS = frozenset(
    {"SECONDLY", "MINUTELY", "HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
)
_RECUR_WEEKDAYS = frozenset({"SU", "MO", "TU", "WE", "TH", "FR", "SA"})
_POS_INT_RE = re.compile(r"^[1-9]\d*$")
_NONNEG_INT_RE = re.compile(r"^\d+$")
_SIGNED_NONZERO_INT_RE = re.compile(r"^[+-]?[1-9]\d*$")
_RECUR_BYDAY_ITEM_RE = re.compile(r"^([+-]?[1-9]\d*)?(SU|MO|TU|WE|TH|FR|SA)$")


def _is_int_list_in_range(
    raw: str, *, low: int, high: int, allow_zero: bool, allow_sign: bool
) -> bool:
    items = raw.split(",")
    pattern = (
        _SIGNED_NONZERO_INT_RE
        if allow_sign
        else (_NONNEG_INT_RE if allow_zero else _POS_INT_RE)
    )
    for item in items:
        if pattern.fullmatch(item) is None:
            return False
        val = int(item)
        if not (low <= val <= high) or (not allow_zero and val == 0):
            return False
    return True


def _is_valid_byday_list(raw: str) -> bool:
    for item in raw.split(","):
        match = _RECUR_BYDAY_ITEM_RE.fullmatch(item)
        if match is None:
            return False
        ordwk = match.group(1)
        if ordwk is not None and not (1 <= abs(int(ordwk)) <= 53):
            return False
    return True


def _is_valid_recur_part(key: str, val: str) -> bool:
    if key == "FREQ":
        return val in _RECUR_FREQS
    if key == "UNTIL":
        return is_valid_date(val) or is_valid_datetime(val)
    if key in {"COUNT", "INTERVAL"}:
        return _POS_INT_RE.fullmatch(val) is not None
    if key == "BYSECOND":
        return _is_int_list_in_range(
            val, low=0, high=60, allow_zero=True, allow_sign=False
        )
    if key == "BYMINUTE":
        return _is_int_list_in_range(
            val, low=0, high=59, allow_zero=True, allow_sign=False
        )
    if key == "BYHOUR":
        return _is_int_list_in_range(
            val, low=0, high=23, allow_zero=True, allow_sign=False
        )
    if key == "BYDAY":
        return _is_valid_byday_list(val)
    if key == "BYMONTHDAY":
        return _is_int_list_in_range(
            val, low=-31, high=31, allow_zero=False, allow_sign=True
        )
    if key == "BYYEARDAY":
        return _is_int_list_in_range(
            val, low=-366, high=366, allow_zero=False, allow_sign=True
        )
    if key == "BYWEEKNO":
        return _is_int_list_in_range(
            val, low=-53, high=53, allow_zero=False, allow_sign=True
        )
    if key == "BYMONTH":
        return _is_int_list_in_range(
            val, low=1, high=12, allow_zero=False, allow_sign=False
        )
    if key == "BYSETPOS":
        return _is_int_list_in_range(
            val, low=-366, high=366, allow_zero=False, allow_sign=True
        )
    if key == "WKST":
        return val in _RECUR_WEEKDAYS
    return False


def is_valid_recur(raw: str) -> bool:
    """Return True if `raw` matches the RFC 5545 §3.3.10 `recur` ABNF."""
    if not raw:
        return False
    seen: set[str] = set()
    for part in raw.split(";"):
        if "=" not in part:
            return False
        raw_key, raw_val = part.split("=", 1)
        key = raw_key.upper()
        val = raw_val if key == "UNTIL" else raw_val.upper()
        if key in seen or not _is_valid_recur_part(key, val):
            return False
        seen.add(key)
    if "FREQ" not in seen:
        return False
    return not ("UNTIL" in seen and "COUNT" in seen)


RFC5545_FMTTYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)


def is_valid_base64(raw: str) -> bool:
    """Return True if `raw` is a non-empty valid RFC 4648 base64 string."""
    if not raw:
        return False
    try:
        base64.b64decode(raw.encode("ascii"), validate=True)
    except (ValueError, binascii.Error):
        return False
    return True


def validate_opaque_uid(raw: str, prop_path: str) -> list[str]:
    """Validate RFC 7986 §5.3 / RFC 9074 §4 opaque UID (<255 octets, iana-token syntax)."""
    if not raw:
        return [f"{prop_path}: UID must be non-empty"]
    errors: list[str] = []
    if len(raw.encode("utf-8")) >= 255:
        errors.append(
            f"{prop_path}: UID must be less than 255 octets, "
            f"got {len(raw.encode('utf-8'))}"
        )
    if not RFC5545_IANA_TOKEN_RE.fullmatch(raw):
        errors.append(
            f"{prop_path}: UID must conform to opaque iana-token/UUID syntax "
            f"(no user/host/domain identifiers), got {raw!r}"
        )
    return errors
