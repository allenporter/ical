"""Clean-room temporal, timezone/DST, and RRULE expansion helpers for ReferenceStore.

Uses ONLY the Python standard library and `dateutil.rrule` (zero imports from `ical`).
"""

from __future__ import annotations

import dataclasses
import datetime
import itertools
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil import rrule as du_rrule

from .duration import ParsedDuration, parse_rfc5545_duration
from .policy import StoreError

IANA_BRACKET_RE = re.compile(
    r"^(?P<iso>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?P<offset>[+-]\d{2}:\d{2}|Z))\[(?P<tzid>[^\]]+)\]$"
)
ICAL_PROP_TZID_RE = re.compile(
    r"^(?:(?P<prop>DTSTART|DTEND|DUE|RECURRENCE-ID);)?TZID=(?P<tzid>[^:]+):(?P<val>\d{8}(?:T\d{6})?)$"
)
COMPACT_DT_RE = re.compile(r"^(?P<val>\d{8}(?:T\d{6})?)(?P<utc>Z)?$")


def is_ambiguous_fold1(dt: datetime.datetime) -> bool:
    """Return True iff dt sits on the second (fold=1) pass of an ambiguous DST fall-back hour."""
    return (
        isinstance(dt.tzinfo, ZoneInfo)
        and dt.fold == 1
        and dt.utcoffset() != dt.replace(fold=0).utcoffset()
    )


def attach_zone_folding_gaps(
    naive: datetime.datetime, tz: ZoneInfo
) -> datetime.datetime:
    """Attach ZoneInfo to a naive wall-clock datetime, folding non-existent DST gap times forward (R-L1-008)."""
    return naive.replace(tzinfo=tz).astimezone(datetime.UTC).astimezone(tz)


def attach_zone_preserving_fold(
    naive: datetime.datetime, tz: ZoneInfo, fold: int = 0
) -> datetime.datetime:
    """Attach ZoneInfo preserving fold (0/1) on valid times and folding DST gaps forward."""
    cand = naive.replace(tzinfo=tz, fold=fold)
    roundtrip = cand.astimezone(datetime.UTC).astimezone(tz)
    if roundtrip.replace(tzinfo=None) != naive:
        return attach_zone_folding_gaps(naive, tz)
    return roundtrip


@dataclasses.dataclass(frozen=True)
class ParsedTemporal:
    """Represents a parsed DATE or DATE-TIME with full timezone and offset metadata."""

    raw: str
    value: datetime.date | datetime.datetime
    is_date: bool
    kind: str  # "DATE", "FLOATING", "UTC", "TZID", "OFFSET"
    tzid: str | None = None
    prop_prefix: str | None = None

    @property
    def dt_utc_or_naive(self) -> datetime.datetime:
        """Return a comparable UTC or naive datetime for chronological sorting (R-L2-008)."""
        if self.is_date and not isinstance(self.value, datetime.datetime):
            return datetime.datetime(
                self.value.year, self.value.month, self.value.day, 0, 0, 0
            )
        assert isinstance(self.value, datetime.datetime)
        if self.value.tzinfo is not None:
            return self.value.astimezone(datetime.UTC).replace(tzinfo=None)
        return self.value


def temporal_class(pt: ParsedTemporal) -> str:
    """Classify a ParsedTemporal into DATE, FLOATING, or AWARE (R-L1-004)."""
    return pt.kind if pt.kind in ("DATE", "FLOATING") else "AWARE"


def compute_temporal_duration(
    pt_start: ParsedTemporal, pt_end: ParsedTemporal
) -> datetime.timedelta:
    """Compute physical elapsed duration between two ParsedTemporals across DST boundaries."""
    return pt_end.dt_utc_or_naive - pt_start.dt_utc_or_naive


def add_temporal_duration(
    val: datetime.date | datetime.datetime,
    dur: ParsedDuration | datetime.timedelta,
    min_days: int = 0,
) -> datetime.date | datetime.datetime:
    """Add an RFC 5545 duration safely across ZoneInfo DST transitions and DATE bounds."""
    if not isinstance(val, datetime.datetime):
        days = dur.delta.days if isinstance(dur, ParsedDuration) else dur.days
        return val + datetime.timedelta(days=max(min_days, days))
    if isinstance(dur, ParsedDuration):
        cur = val
        if dur.nominal_days:
            shifted_naive = cur.replace(tzinfo=None) + datetime.timedelta(
                days=dur.nominal_days
            )
            if isinstance(cur.tzinfo, ZoneInfo):
                cur = attach_zone_preserving_fold(shifted_naive, cur.tzinfo, fold=0)
            elif cur.tzinfo is not None:
                cur = shifted_naive.replace(tzinfo=cur.tzinfo)
            else:
                cur = shifted_naive
        if dur.elapsed_seconds:
            elapsed = datetime.timedelta(seconds=dur.elapsed_seconds)
            if cur.tzinfo is not None:
                cur = (cur.astimezone(datetime.UTC) + elapsed).astimezone(cur.tzinfo)
            else:
                cur = cur + elapsed
        return cur
    if val.tzinfo is not None:
        return (val.astimezone(datetime.UTC) + dur).astimezone(val.tzinfo)
    return val + dur


def compute_wall_clock_delta(
    pt_old: ParsedTemporal, pt_new: ParsedTemporal
) -> datetime.timedelta:
    """Compute wall-clock shift between two same-value-type ParsedTemporals."""
    if not isinstance(pt_old.value, datetime.datetime) and not isinstance(
        pt_new.value, datetime.datetime
    ):
        return pt_new.value - pt_old.value
    assert isinstance(pt_old.value, datetime.datetime)
    assert isinstance(pt_new.value, datetime.datetime)
    return pt_new.value.replace(tzinfo=None) - pt_old.value.replace(tzinfo=None)


def shift_wall_clock(
    val: datetime.date | datetime.datetime,
    wall_delta: datetime.timedelta,
) -> datetime.date | datetime.datetime:
    """Shift a date or datetime in local wall-clock coordinates, folding DST gaps cleanly."""
    if not isinstance(val, datetime.datetime):
        return val + datetime.timedelta(days=wall_delta.days)
    shifted_naive = val.replace(tzinfo=None) + wall_delta
    if isinstance(val.tzinfo, ZoneInfo):
        return attach_zone_preserving_fold(shifted_naive, val.tzinfo, fold=val.fold)
    if val.tzinfo is not None:
        return shifted_naive.replace(tzinfo=val.tzinfo)
    return shifted_naive


def _strptime_checked(val: str, fmt: str, raw: str) -> datetime.datetime:
    try:
        return datetime.datetime.strptime(val, fmt)
    except ValueError as exc:
        raise StoreError(f"Malformed calendar date/time in {raw!r}: {exc}") from exc


def _parse_iana_bracket(m_iana: re.Match[str], raw: str) -> ParsedTemporal:
    tzid = m_iana.group("tzid")
    try:
        tz = ZoneInfo(tzid)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise StoreError(f"Unknown IANA timezone {tzid!r} in {raw!r}") from exc
    try:
        dt_parsed = datetime.datetime.fromisoformat(m_iana.group("iso"))
    except ValueError as exc:
        raise StoreError(f"Malformed ISO datetime in {raw!r}: {exc}") from exc
    dt_zoned = dt_parsed.astimezone(tz)
    if (
        dt_zoned.replace(tzinfo=None) != dt_parsed.replace(tzinfo=None)
        or dt_zoned.utcoffset() != dt_parsed.utcoffset()
    ):
        expected_off = attach_zone_folding_gaps(
            dt_parsed.replace(tzinfo=None), tz
        ).utcoffset()
        raise StoreError(
            f"UTC offset or nonexistent local time mismatch in {raw!r}: "
            f"got {dt_parsed.utcoffset()}, expected {expected_off}"
        )
    return ParsedTemporal(raw, dt_zoned, False, "TZID", tzid=tzid)


def _parse_tzid_temporal(raw: str) -> ParsedTemporal | None:
    """Parse an IANA bracketed or iCalendar TZID=... temporal string (preserving fold=0/1)."""
    if m_iana := IANA_BRACKET_RE.match(raw):
        return _parse_iana_bracket(m_iana, raw)
    m_ical = ICAL_PROP_TZID_RE.match(raw)
    if m_ical is None:
        return None
    prop_prefix = m_ical.group("prop")
    tzid = m_ical.group("tzid")
    val = m_ical.group("val")
    try:
        tz = ZoneInfo(tzid)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise StoreError(f"Unknown IANA timezone {tzid!r} in {raw!r}") from exc
    if "T" in val:
        naive = _strptime_checked(val, "%Y%m%dT%H%M%S", raw)
        zoned = attach_zone_folding_gaps(naive, tz)
        return ParsedTemporal(
            raw, zoned, False, "TZID", tzid=tzid, prop_prefix=prop_prefix
        )
    d_val = _strptime_checked(val, "%Y%m%d", raw).date()
    return ParsedTemporal(raw, d_val, True, "DATE", tzid=tzid, prop_prefix=prop_prefix)


def _parse_compact_temporal(m_compact: re.Match[str], raw: str) -> ParsedTemporal:
    val = m_compact.group("val")
    is_utc = bool(m_compact.group("utc"))
    if "T" in val:
        naive = _strptime_checked(val, "%Y%m%dT%H%M%S", raw)
        if is_utc:
            return ParsedTemporal(raw, naive.replace(tzinfo=datetime.UTC), False, "UTC")
        return ParsedTemporal(raw, naive, False, "FLOATING")
    if is_utc:
        raise StoreError(f"DATE value cannot have Z suffix: {raw!r}")
    return ParsedTemporal(
        raw, _strptime_checked(val, "%Y%m%d", raw).date(), True, "DATE"
    )


def parse_temporal(raw: str, field_name: str = "") -> ParsedTemporal:
    """Parse a temporal string and validate timezone/offset consistency (R-L1-006, R-L5-005, R-L5-006)."""
    if not isinstance(raw, str) or not raw:
        raise StoreError(f"Invalid temporal value for {field_name}: {raw!r}")
    if (pt_tzid := _parse_tzid_temporal(raw)) is not None:
        return pt_tzid
    if m_compact := COMPACT_DT_RE.match(raw):
        return _parse_compact_temporal(m_compact, raw)
    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        try:
            return ParsedTemporal(raw, datetime.date.fromisoformat(raw), True, "DATE")
        except ValueError as exc:
            raise StoreError(
                f"Malformed temporal value for {field_name}: {raw!r}"
            ) from exc
    try:
        dt_parsed = datetime.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise StoreError(f"Malformed temporal value for {field_name}: {raw!r}") from exc
    if raw.endswith("Z"):
        return ParsedTemporal(raw, dt_parsed.astimezone(datetime.UTC), False, "UTC")
    kind = "OFFSET" if dt_parsed.tzinfo is not None else "FLOATING"
    return ParsedTemporal(raw, dt_parsed, False, kind)


def format_canonical_rid(pt: ParsedTemporal) -> str:
    """Format a ParsedTemporal into compact occurrence slot key (R-L1-005, R-L1-007)."""
    if pt.is_date and not isinstance(pt.value, datetime.datetime):
        return pt.value.strftime("%Y%m%d")
    assert isinstance(pt.value, datetime.datetime)
    if pt.kind == "UTC" or (pt.kind == "TZID" and is_ambiguous_fold1(pt.value)):
        return pt.value.astimezone(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    return pt.value.strftime("%Y%m%dT%H%M%S")


def format_stored_rid(pt: ParsedTemporal) -> str:
    """Format a ParsedTemporal as a stored component RECURRENCE-ID preserving TZID/Z (R-L1-007)."""
    if pt.kind == "TZID" and pt.tzid and isinstance(pt.value, datetime.datetime):
        if is_ambiguous_fold1(pt.value):
            return pt.value.astimezone(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        return f"TZID={pt.tzid}:{pt.value.strftime('%Y%m%dT%H%M%S')}"
    return format_canonical_rid(pt)


def format_temporal_like(
    target_val: datetime.date | datetime.datetime,
    reference_pt: ParsedTemporal,
    use_ical_prop: str | None = None,
) -> str:
    """Format a date/datetime value to match the representation of reference_pt (R-L1-004, R-L1-007, R-L5-005)."""
    if reference_pt.is_date or (
        isinstance(target_val, datetime.date)
        and not isinstance(target_val, datetime.datetime)
    ):
        d_out = (
            target_val.date()
            if isinstance(target_val, datetime.datetime)
            else target_val
        )
        return d_out.strftime("%Y-%m-%d")
    assert isinstance(target_val, datetime.datetime)
    if reference_pt.kind == "UTC":
        utc_dt = (
            target_val.astimezone(datetime.UTC)
            if target_val.tzinfo is not None
            else target_val.replace(tzinfo=datetime.UTC)
        )
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if reference_pt.kind == "TZID" and reference_pt.tzid:
        tz = ZoneInfo(reference_pt.tzid)
        zoned_dt = (
            target_val.astimezone(datetime.UTC).astimezone(tz)
            if target_val.tzinfo is not None
            else attach_zone_folding_gaps(target_val, tz)
        )
        if use_ical_prop:
            return f"{use_ical_prop};TZID={reference_pt.tzid}:{zoned_dt.strftime('%Y%m%dT%H%M%S')}"
        return f"{zoned_dt.isoformat()}[{reference_pt.tzid}]"
    return target_val.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")


def align_rid_to_master(
    rid_raw: str, master_dtstart_pt: ParsedTemporal
) -> ParsedTemporal:
    """Resolve a recurrence_id string against a master/segment DTSTART (R-L1-006, R-L1-007)."""
    pt_rid = parse_temporal(rid_raw, "recurrence_id")
    if pt_rid.is_date != master_dtstart_pt.is_date:
        raise StoreError(
            f"Value type mismatch between recurrence_id {rid_raw!r} and DTSTART {master_dtstart_pt.raw!r} (R-L1-006, R-L1-007)"
        )
    if pt_rid.is_date:
        assert isinstance(pt_rid.value, datetime.date)
        return ParsedTemporal(pt_rid.value.isoformat(), pt_rid.value, True, "DATE")
    assert isinstance(pt_rid.value, datetime.datetime)
    if master_dtstart_pt.kind == "TZID" and master_dtstart_pt.tzid:
        tz = ZoneInfo(master_dtstart_pt.tzid)
        zoned = (
            attach_zone_folding_gaps(pt_rid.value, tz)
            if pt_rid.kind == "FLOATING"
            else pt_rid.value.astimezone(tz)
        )
        return ParsedTemporal(
            f"{zoned.isoformat()}[{master_dtstart_pt.tzid}]",
            zoned,
            False,
            "TZID",
            tzid=master_dtstart_pt.tzid,
        )
    if master_dtstart_pt.kind == "UTC":
        utc_dt = (
            pt_rid.value.replace(tzinfo=datetime.UTC)
            if pt_rid.kind == "FLOATING"
            else pt_rid.value.astimezone(datetime.UTC)
        )
        return ParsedTemporal(
            utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), utc_dt, False, "UTC"
        )
    if pt_rid.kind != "FLOATING":
        raise StoreError(
            f"Timezone-aware recurrence_id {rid_raw!r} cannot target floating DTSTART {master_dtstart_pt.raw!r} (R-L1-006)"
        )
    naive = pt_rid.value.replace(tzinfo=None)
    return ParsedTemporal(naive.isoformat(), naive, False, "FLOATING")


MAX_OCCURRENCES = 2000


def compute_until_string(
    split_pt: ParsedTemporal, master_dtstart_pt: ParsedTemporal
) -> str:
    """Compute the inclusive UNTIL bound strictly preceding split_pt (R-L1-003, R-L1-007, R-L3-003)."""
    if master_dtstart_pt.is_date:
        assert isinstance(split_pt.value, datetime.date)
        prev_day = split_pt.value - datetime.timedelta(days=1)
        return prev_day.strftime("%Y%m%d")
    assert isinstance(split_pt.value, datetime.datetime)
    if master_dtstart_pt.kind in ("UTC", "TZID"):
        utc_split = split_pt.value.astimezone(datetime.UTC)
        return (utc_split - datetime.timedelta(seconds=1)).strftime("%Y%m%dT%H%M%SZ")
    naive_split = split_pt.value.replace(tzinfo=None)
    return (naive_split - datetime.timedelta(seconds=1)).strftime("%Y%m%dT%H%M%S")


def replace_rrule_until(rrule_str: str, until_str: str) -> str:
    """Truncate an RRULE string by clearing COUNT and setting UNTIL (R-L1-003, R-L3-001, R-L3-003)."""
    parts = [p for p in rrule_str.split(";") if p]
    filtered = [
        p for p in parts if not p.startswith("COUNT=") and not p.startswith("UNTIL=")
    ]
    filtered.append(f"UNTIL={until_str}")
    return ";".join(filtered)


def replace_rrule_count(rrule_str: str, new_count: int) -> str:
    """Update COUNT in an RRULE string for a forked future segment (R-L3-004)."""
    parts = [p for p in rrule_str.split(";") if p]
    return ";".join(
        f"COUNT={new_count}" if p.startswith("COUNT=") else p for p in parts
    )


def _parse_rrule_parts_checked(rrule_str: Any) -> dict[str, str]:
    """Parse NAME=VALUE tokens from an RRULE string, rejecting non-strings and bad tokens."""
    if not isinstance(rrule_str, str) or not rrule_str:
        raise StoreError(f"Invalid RRULE value: {rrule_str!r}")
    parts: dict[str, str] = {}
    for token in rrule_str.split(";"):
        if not token:
            continue
        if "=" not in token:
            raise StoreError(f"Malformed RRULE token {token!r} in {rrule_str!r}")
        k, v = token.split("=", 1)
        if not k or not v:
            raise StoreError(f"Malformed RRULE token {token!r} in {rrule_str!r}")
        parts[k.upper()] = v
    if "FREQ" not in parts:
        raise StoreError(f"RRULE missing FREQ part: {rrule_str!r}")
    if "COUNT" in parts and "UNTIL" in parts:
        raise StoreError(f"RRULE cannot contain both COUNT and UNTIL: {rrule_str!r}")
    if "COUNT" in parts and (not parts["COUNT"].isdigit() or int(parts["COUNT"]) < 1):
        raise StoreError(f"RRULE COUNT must be an integer >= 1: {rrule_str!r}")
    return parts


def validate_rrule_string(rrule_str: Any, pt_start: ParsedTemporal) -> dict[str, str]:
    """Validate RRULE syntax, COUNT/UNTIL, DATE BY* restrictions, and UNTIL alignment."""
    parts = _parse_rrule_parts_checked(rrule_str)
    if pt_start.is_date and any(k in parts for k in ("BYHOUR", "BYMINUTE", "BYSECOND")):
        raise StoreError(
            f"DATE DTSTART forbids BYHOUR/BYMINUTE/BYSECOND in RRULE: {rrule_str!r} (I-C-008)"
        )
    if "UNTIL" not in parts:
        return parts
    pt_until = parse_temporal(parts["UNTIL"], "UNTIL")
    if pt_start.is_date != pt_until.is_date:
        raise StoreError(
            f"UNTIL value type mismatch with DTSTART: {parts['UNTIL']!r} vs {pt_start.raw!r} (R-L1-003)"
        )
    if not pt_start.is_date:
        expected = "FLOATING" if pt_start.kind == "FLOATING" else "UTC"
        if pt_until.kind != expected:
            raise StoreError(
                f"UNTIL must be {expected} when DTSTART is {pt_start.kind} (R-L1-003)"
            )
    return parts


def safe_rrulestr(rrule_str: str, dtstart: datetime.datetime) -> Any:
    """Parse an RRULE string via dateutil.rrule, converting syntax errors to StoreError."""
    try:
        return du_rrule.rrulestr(rrule_str, dtstart=dtstart)
    except (ValueError, TypeError) as exc:
        raise StoreError(f"Malformed RRULE {rrule_str!r}: {exc}") from exc


def _is_utc_steppable_subdaily(
    parts: dict[str, str], dtstart: datetime.datetime
) -> bool:
    """Return True if a sub-daily RRULE can step in UTC without shifting BY* parts."""
    if parts["FREQ"].upper() not in ("HOURLY", "MINUTELY", "SECONDLY") or any(
        k in parts
        for k in ("BYHOUR", "BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO", "BYMONTH")
    ):
        return False
    granularity = 3600 if "BYMINUTE" in parts else (60 if "BYSECOND" in parts else 0)
    if not granularity:
        return True
    return all(
        (off := probe.utcoffset()) is not None
        and int(off.total_seconds()) % granularity == 0
        for probe in (
            dtstart,
            dtstart.replace(month=1, day=1),
            dtstart.replace(month=7, day=1),
        )
    )


def _expand_tzid_rrule(
    rrule_str: str, parts: dict[str, str], pt_start: ParsedTemporal
) -> dict[str, ParsedTemporal]:
    """Expand a TZID-qualified RRULE preserving fold=1 and sub-daily physical intervals."""
    assert isinstance(pt_start.value, datetime.datetime) and pt_start.tzid is not None
    tz = ZoneInfo(pt_start.tzid)
    occurrence_rids: dict[str, ParsedTemporal] = {}
    if _is_utc_steppable_subdaily(parts, pt_start.value):
        utc_seed = pt_start.value.astimezone(datetime.UTC)
        for utc_occ in itertools.islice(
            safe_rrulestr(rrule_str, utc_seed), MAX_OCCURRENCES
        ):
            zoned_occ = utc_occ.astimezone(tz)
            raw_str = format_temporal_like(
                zoned_occ, pt_start, use_ical_prop=pt_start.prop_prefix
            )
            pt_occ = ParsedTemporal(
                raw_str, zoned_occ, False, "TZID", tzid=pt_start.tzid
            )
            occurrence_rids[format_canonical_rid(pt_occ)] = pt_occ
        return occurrence_rids

    naive_seed = pt_start.value.replace(tzinfo=None)
    until_utc: datetime.datetime | None = None
    rrule_for_du = rrule_str
    if "UNTIL" in parts:
        pt_u = parse_temporal(parts["UNTIL"], "UNTIL")
        assert isinstance(pt_u.value, datetime.datetime)
        until_utc = pt_u.value.astimezone(datetime.UTC)
        rrule_for_du = ";".join(
            p for p in rrule_str.split(";") if not p.upper().startswith("UNTIL=")
        )
    for naive_occ in itertools.islice(
        safe_rrulestr(rrule_for_du, naive_seed), MAX_OCCURRENCES
    ):
        zoned_occ = attach_zone_preserving_fold(naive_occ, tz, fold=pt_start.value.fold)
        if until_utc is not None and zoned_occ.astimezone(datetime.UTC) > until_utc:
            break
        raw_str = format_temporal_like(
            zoned_occ, pt_start, use_ical_prop=pt_start.prop_prefix
        )
        pt_occ = ParsedTemporal(raw_str, zoned_occ, False, "TZID", tzid=pt_start.tzid)
        occurrence_rids[format_canonical_rid(pt_occ)] = pt_occ
    return occurrence_rids


def _expand_rrule_occurrences(
    rrule_str: str, pt_start: ParsedTemporal
) -> dict[str, ParsedTemporal]:
    """Expand RRULE occurrences into a map of canonical_rid -> ParsedTemporal."""
    parts = validate_rrule_string(rrule_str, pt_start)
    occurrence_rids: dict[str, ParsedTemporal] = {}

    if pt_start.is_date and not isinstance(pt_start.value, datetime.datetime):
        dt_seed = datetime.datetime(
            pt_start.value.year, pt_start.value.month, pt_start.value.day
        )
        for dt_occ in itertools.islice(
            safe_rrulestr(rrule_str, dt_seed), MAX_OCCURRENCES
        ):
            d_occ = dt_occ.date()
            pt_occ = ParsedTemporal(d_occ.isoformat(), d_occ, True, "DATE")
            occurrence_rids[format_canonical_rid(pt_occ)] = pt_occ
        return occurrence_rids

    assert isinstance(pt_start.value, datetime.datetime)
    if pt_start.kind in ("FLOATING", "UTC"):
        for dt_occ in itertools.islice(
            safe_rrulestr(rrule_str, pt_start.value), MAX_OCCURRENCES
        ):
            raw_occ = (
                dt_occ.strftime("%Y-%m-%dT%H:%M:%SZ")
                if pt_start.kind == "UTC"
                else dt_occ.isoformat()
            )
            pt_occ = ParsedTemporal(raw_occ, dt_occ, False, pt_start.kind)
            occurrence_rids[format_canonical_rid(pt_occ)] = pt_occ
        return occurrence_rids

    return _expand_tzid_rrule(rrule_str, parts, pt_start)


def _resolve_candidate_duration(
    comp: dict[str, Any], pt_start: ParsedTemporal
) -> ParsedDuration | datetime.timedelta | None:
    if comp.get("duration") is not None:
        return parse_rfc5545_duration(comp["duration"])
    if end_raw := (comp.get("dtend") or comp.get("due")):
        pt_end = parse_temporal(end_raw, "dtend/due")
        if pt_start.is_date == pt_end.is_date:
            return compute_temporal_duration(pt_start, pt_end)
    return None


def _align_recur_entry(
    raw: Any, field_name: str, pt_start: ParsedTemporal
) -> ParsedTemporal:
    pt = parse_temporal(raw, field_name)
    if pt.kind == "OFFSET" or temporal_class(pt) != temporal_class(pt_start):
        raise StoreError(
            f"{field_name.upper()} kind {pt.kind} does not align with DTSTART kind {pt_start.kind} (R-L1-004)"
        )
    return align_rid_to_master(raw, pt_start)


def expand_component_candidates(
    comp: dict[str, Any], include_exdates: bool = False
) -> list[tuple[str, ParsedTemporal, ParsedDuration | datetime.timedelta | None]]:
    """Expand a component's recurrence set (RRULE union RDATE, optionally minus EXDATE) (R-L1-001, R-L1-002)."""
    dtstart_raw = comp.get("dtstart")
    if not dtstart_raw:
        return []
    pt_start = parse_temporal(dtstart_raw, "dtstart")
    duration = _resolve_candidate_duration(comp, pt_start)

    rrule_str = comp.get("rrule")
    rdate_list = comp.get("rdate") or []
    exdate_list = comp.get("exdate") or []
    if not isinstance(rdate_list, list) or not isinstance(exdate_list, list):
        raise StoreError("rdate and exdate must be lists")

    occurrence_rids = (
        _expand_rrule_occurrences(rrule_str, pt_start) if rrule_str else {}
    )
    if not rrule_str:
        occurrence_rids[format_canonical_rid(pt_start)] = pt_start
    for rd_raw in rdate_list:
        pt_rd = _align_recur_entry(rd_raw, "rdate", pt_start)
        occurrence_rids[format_canonical_rid(pt_rd)] = pt_rd

    for ex_raw in exdate_list:
        pt_ex = _align_recur_entry(ex_raw, "exdate", pt_start)
        if not include_exdates:
            occurrence_rids.pop(format_canonical_rid(pt_ex), None)

    sorted_occs = sorted(occurrence_rids.items(), key=lambda kv: kv[1].dt_utc_or_naive)
    return [(rid, pt, duration) for rid, pt in sorted_occs]


def shift_this_and_future_temporal(
    pt_slot: ParsedTemporal,
    pt_bound: ParsedTemporal,
    pt_ov_start: ParsedTemporal,
) -> ParsedTemporal:
    """Shift an occurrence slot by a RANGE=THISANDFUTURE override's delta (R-L3-011).

    Preserves local wall-clock time across DST transitions using
    `attach_zone_preserving_fold` (folding spring-forward gaps forward and
    retaining `fold=1` on the override's own ambiguous fall-back slot).
    """
    if pt_slot.is_date and pt_bound.is_date and pt_ov_start.is_date:
        assert isinstance(pt_slot.value, datetime.date)
        assert isinstance(pt_bound.value, datetime.date)
        assert isinstance(pt_ov_start.value, datetime.date)
        delta = pt_ov_start.value - pt_bound.value
        return parse_temporal((pt_slot.value + delta).isoformat(), "dtstart")
    if (
        isinstance(pt_slot.value, datetime.datetime)
        and isinstance(pt_bound.value, datetime.datetime)
        and isinstance(pt_ov_start.value, datetime.datetime)
    ):
        if pt_ov_start.value.tzinfo is not None:
            tz = pt_ov_start.value.tzinfo
            if pt_bound.value.tzinfo is not None:
                bound_in_tz = pt_bound.value.astimezone(tz)
            elif isinstance(tz, ZoneInfo):
                bound_in_tz = attach_zone_preserving_fold(pt_bound.value, tz)
            else:
                bound_in_tz = pt_bound.value.replace(tzinfo=tz)

            if pt_slot.value.tzinfo is not None:
                slot_in_tz = pt_slot.value.astimezone(tz)
            elif isinstance(tz, ZoneInfo):
                slot_in_tz = attach_zone_preserving_fold(pt_slot.value, tz)
            else:
                slot_in_tz = pt_slot.value.replace(tzinfo=tz)

            wall_delta = pt_ov_start.value.replace(tzinfo=None) - bound_in_tz.replace(
                tzinfo=None
            )
            shifted_naive = slot_in_tz.replace(tzinfo=None) + wall_delta
            if isinstance(tz, ZoneInfo):
                fold = (
                    pt_ov_start.value.fold
                    if pt_slot.dt_utc_or_naive == pt_bound.dt_utc_or_naive
                    else slot_in_tz.fold
                )
                shifted_dt = attach_zone_preserving_fold(shifted_naive, tz, fold=fold)
                assert pt_ov_start.tzid is not None
                return parse_temporal(
                    f"{shifted_dt.isoformat()}[{pt_ov_start.tzid}]", "dtstart"
                )
            shifted_dt = shifted_naive.replace(tzinfo=datetime.UTC)
            return parse_temporal(shifted_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "dtstart")
        wall_delta = pt_ov_start.value - pt_bound.value.replace(tzinfo=None)
        shifted_val = shift_wall_clock(pt_slot.value, wall_delta)
        return parse_temporal(format_temporal_like(shifted_val, pt_slot), "dtstart")
    raise StoreError(
        f"Mismatched value types in RANGE=THISANDFUTURE shift: "
        f"slot={pt_slot.kind}, bound={pt_bound.kind}, start={pt_ov_start.kind}"
    )


def future_recurring_cutoff(
    rc: dict[str, Any],
    pt_rc: ParsedTemporal,
    future_rec_bounds: list[tuple[dict[str, Any], ParsedTemporal]],
) -> datetime.datetime | None:
    """Return the earliest strictly-later legacy recurring THISANDFUTURE bound for `rc`."""
    rc_own_instant: datetime.datetime | None = None
    if rc.get("recurrence_id") is not None:
        pt_own = parse_temporal(rc["recurrence_id"], "recurrence_id")
        if pt_own.is_date == pt_rc.is_date:
            rc_own_instant = align_rid_to_master(
                rc["recurrence_id"], pt_rc
            ).dt_utc_or_naive
    cutoff: datetime.datetime | None = None
    for fc, pt_fc in future_rec_bounds:
        if fc is rc or pt_fc.is_date != pt_rc.is_date:
            continue
        aligned = align_rid_to_master(fc["recurrence_id"], pt_rc).dt_utc_or_naive
        if rc_own_instant is not None and aligned <= rc_own_instant:
            continue
        if cutoff is None or aligned < cutoff:
            cutoff = aligned
    return cutoff
