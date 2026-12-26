"""Clean-room, zero-dateutil brute-force evaluator for bounded RFC 5545 RRULEs.

Uses ONLY the Python standard library (`calendar`, `dataclasses`, `datetime`,
`enum`, `re`) with zero imports from `ical` or `dateutil`.

Provides a structurally asymmetric reference model for bounded `DAILY`,
`WEEKLY`, `MONTHLY`, and `HOURLY` recurrence rules (`INTERVAL`, `COUNT`,
`UNTIL`, `BYDAY`, `BYMONTHDAY`, `BYHOUR`, `BYMINUTE`, `WKST`) over `DATE`,
floating `DATE-TIME`, UTC `DATE-TIME`, and IANA `TZID` `DATE-TIME` values,
implementing RFC 5545 §3.3.5 DST gap/overlap resolution and UTC elapsed-hour
stepping for `HOURLY` recurrences.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
import datetime
import enum
import re


class OracleFreq(enum.StrEnum):
    """Supported recurrence frequencies."""

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    HOURLY = "HOURLY"


class OracleWeekday(enum.IntEnum):
    """RFC 5545 weekdays mapped to `datetime.date.weekday()` integers."""

    MO = 0
    TU = 1
    WE = 2
    TH = 3
    FR = 4
    SA = 5
    SU = 6


_WEEKDAY_BY_NAME: dict[str, OracleWeekday] = {wd.name: wd for wd in OracleWeekday}
_BYDAY_RE = re.compile(r"^([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)$")
_UNTIL_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_UNTIL_DT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?$")


@dataclass(frozen=True)
class OracleByDay:
    """Single BYDAY entry with optional ordinal prefix (e.g., `2MO`, `-1FR`)."""

    weekday: OracleWeekday
    nth: int | None = None


@dataclass(frozen=True)
class OracleRule:
    """Parsed bounded RFC 5545 recurrence rule."""

    freq: OracleFreq
    interval: int = 1
    count: int | None = None
    until: datetime.date | datetime.datetime | None = None
    byday: tuple[OracleByDay, ...] = ()
    bymonthday: tuple[int, ...] = ()
    byhour: tuple[int, ...] = ()
    byminute: tuple[int, ...] = ()
    wkst: OracleWeekday = OracleWeekday.MO


def _parse_until(raw: str) -> datetime.date | datetime.datetime:
    if m := _UNTIL_DT_RE.fullmatch(raw):
        year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
        tz = datetime.UTC if m.group(7) == "Z" else None
        return datetime.datetime(year, month, day, hour, minute, second, tzinfo=tz)
    if m := _UNTIL_DATE_RE.fullmatch(raw):
        return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    raise ValueError(f"Unsupported UNTIL format: {raw!r}")


def _parse_byday(raw: str) -> tuple[OracleByDay, ...]:
    items: list[OracleByDay] = []
    for token in raw.split(","):
        m = _BYDAY_RE.fullmatch(token)
        if m is None:
            raise ValueError(f"Invalid BYDAY token: {token!r}")
        nth_str, wd_name = m.groups()
        nth = int(nth_str) if nth_str is not None else None
        if nth == 0:
            raise ValueError("BYDAY ordinal cannot be 0")
        items.append(OracleByDay(weekday=_WEEKDAY_BY_NAME[wd_name], nth=nth))
    return tuple(items)


def _parse_int_list(
    raw: str, *, low: int, high: int, allow_zero: bool
) -> tuple[int, ...]:
    values: list[int] = []
    for token in raw.split(","):
        val = int(token)
        if val < low or val > high or (not allow_zero and val == 0):
            raise ValueError(f"Out-of-range integer {val} in {raw!r}")
        values.append(val)
    return tuple(values)


def parse_rrule(rrule_str: str) -> OracleRule:
    """Parse an RFC 5545 RRULE string into an `OracleRule`."""
    parts: dict[str, str] = {}
    for segment in rrule_str.strip().split(";"):
        if "=" not in segment:
            raise ValueError(f"Malformed RRULE segment: {segment!r}")
        key, value = segment.split("=", 1)
        key_upper = key.upper()
        if key_upper in parts:
            raise ValueError(f"Duplicate RRULE part: {key_upper}")
        parts[key_upper] = value

    if "FREQ" not in parts:
        raise ValueError("RRULE missing required FREQ part")

    supported = {
        "FREQ",
        "INTERVAL",
        "COUNT",
        "UNTIL",
        "BYDAY",
        "BYMONTHDAY",
        "BYHOUR",
        "BYMINUTE",
        "WKST",
    }
    unknown = set(parts) - supported
    if unknown:
        raise ValueError(f"Unsupported RRULE part(s): {sorted(unknown)}")

    freq = OracleFreq(parts["FREQ"].upper())
    interval = int(parts["INTERVAL"]) if "INTERVAL" in parts else 1
    if interval < 1:
        raise ValueError(f"INTERVAL must be >= 1, got {interval}")

    count = int(parts["COUNT"]) if "COUNT" in parts else None
    if count is not None and count < 1:
        raise ValueError(f"COUNT must be >= 1, got {count}")

    until = _parse_until(parts["UNTIL"]) if "UNTIL" in parts else None
    byday = _parse_byday(parts["BYDAY"].upper()) if "BYDAY" in parts else ()
    bymonthday = (
        _parse_int_list(parts["BYMONTHDAY"], low=-31, high=31, allow_zero=False)
        if "BYMONTHDAY" in parts
        else ()
    )
    byhour = (
        _parse_int_list(parts["BYHOUR"], low=0, high=23, allow_zero=True)
        if "BYHOUR" in parts
        else ()
    )
    byminute = (
        _parse_int_list(parts["BYMINUTE"], low=0, high=59, allow_zero=True)
        if "BYMINUTE" in parts
        else ()
    )
    wkst = (
        _WEEKDAY_BY_NAME[parts["WKST"].upper()] if "WKST" in parts else OracleWeekday.MO
    )

    return OracleRule(
        freq=freq,
        interval=interval,
        count=count,
        until=until,
        byday=byday,
        bymonthday=bymonthday,
        byhour=byhour,
        byminute=byminute,
        wkst=wkst,
    )


def resolve_local_time(
    naive: datetime.datetime, tz: datetime.tzinfo | None
) -> datetime.datetime:
    """Resolve a naive local wall-clock time in `tz` per RFC 5545 §3.3.5.

    - Floating (`tz is None`): returns `naive` unchanged.
    - Fixed offset / UTC (`datetime.timezone`): attaches `tz`.
    - ZoneInfo / DST-aware `tzinfo`:
      - Ambiguous fall-back times use `fold=0` (pre-transition offset).
      - Non-existent spring-forward gap times are reinterpreted using the
        pre-transition offset, shifting forward by the gap duration.
    """
    if tz is None:
        return naive
    if isinstance(tz, datetime.timezone):
        return naive.replace(tzinfo=tz)
    return naive.replace(tzinfo=tz, fold=0).astimezone(datetime.UTC).astimezone(tz)


def _is_date_only(value: datetime.date | datetime.datetime) -> bool:
    return type(value) is datetime.date


def _comparison_key(
    value: datetime.date | datetime.datetime,
) -> datetime.date | datetime.datetime:
    """Return a strictly ordered comparison key (UTC instant for aware datetimes)."""
    if isinstance(value, datetime.datetime) and value.tzinfo is not None:
        return value.astimezone(datetime.UTC)
    return value


def _month_days_matching(
    year: int, month: int, bymonthday: tuple[int, ...]
) -> set[int]:
    dim = calendar.monthrange(year, month)[1]
    result: set[int] = set()
    for d in bymonthday:
        resolved = d if d > 0 else dim + 1 + d
        if 1 <= resolved <= dim:
            result.add(resolved)
    return result


def _monthly_byday_days(
    year: int, month: int, byday: tuple[OracleByDay, ...]
) -> set[int]:
    dim = calendar.monthrange(year, month)[1]
    by_wd: dict[int, list[int]] = {wd: [] for wd in range(7)}
    for day_num in range(1, dim + 1):
        by_wd[datetime.date(year, month, day_num).weekday()].append(day_num)

    result: set[int] = set()
    for entry in byday:
        days = by_wd[int(entry.weekday)]
        if entry.nth is None:
            result.update(days)
        elif entry.nth > 0:
            if entry.nth <= len(days):
                result.add(days[entry.nth - 1])
        else:
            if -entry.nth <= len(days):
                result.add(days[entry.nth])
    return result


def _expand_times_for_days(
    days: list[datetime.date],
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule,
) -> list[datetime.date | datetime.datetime]:
    if _is_date_only(dtstart):
        return list(days)

    assert isinstance(dtstart, datetime.datetime)
    hours = sorted(set(rule.byhour)) if rule.byhour else [dtstart.hour]
    minutes = sorted(set(rule.byminute)) if rule.byminute else [dtstart.minute]
    second = dtstart.second
    tz = dtstart.tzinfo

    candidates: list[datetime.date | datetime.datetime] = []
    for day in days:
        for hour in hours:
            for minute in minutes:
                naive = datetime.datetime(
                    day.year, day.month, day.day, hour, minute, second
                )
                candidates.append(resolve_local_time(naive, tz))
    return candidates


def _daily_period_candidates(
    step: int,
    start_date: datetime.date,
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule,
) -> list[datetime.date | datetime.datetime]:
    day = start_date + datetime.timedelta(days=step * rule.interval)
    if rule.bymonthday and day.day not in _month_days_matching(
        day.year, day.month, rule.bymonthday
    ):
        return []
    if rule.byday:
        allowed_wds = {int(bd.weekday) for bd in rule.byday}
        if day.weekday() not in allowed_wds:
            return []
    return _expand_times_for_days([day], dtstart, rule)


def _weekly_period_candidates(
    step: int,
    week0_start: datetime.date,
    start_weekday: int,
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule,
) -> list[datetime.date | datetime.datetime]:
    week_start = week0_start + datetime.timedelta(days=7 * step * rule.interval)
    allowed_wds = (
        {int(bd.weekday) for bd in rule.byday} if rule.byday else {start_weekday}
    )
    days = [
        day
        for offset in range(7)
        if (day := week_start + datetime.timedelta(days=offset)).weekday()
        in allowed_wds
    ]
    return _expand_times_for_days(days, dtstart, rule)


def _monthly_period_candidates(
    step: int,
    start_date: datetime.date,
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule,
) -> list[datetime.date | datetime.datetime]:
    total_months = (
        start_date.year * 12 + (start_date.month - 1)
    ) + step * rule.interval
    year, month_zero = divmod(total_months, 12)
    month = month_zero + 1
    dim = calendar.monthrange(year, month)[1]

    if rule.bymonthday and rule.byday:
        day_nums = _month_days_matching(
            year, month, rule.bymonthday
        ) & _monthly_byday_days(year, month, rule.byday)
    elif rule.bymonthday:
        day_nums = _month_days_matching(year, month, rule.bymonthday)
    elif rule.byday:
        day_nums = _monthly_byday_days(year, month, rule.byday)
    else:
        day_nums = {start_date.day} if start_date.day <= dim else set()

    days = [datetime.date(year, month, d) for d in sorted(day_nums)]
    return _expand_times_for_days(days, dtstart, rule)


def _hourly_period_candidates(
    step: int,
    dtstart: datetime.datetime,
    rule: OracleRule,
) -> list[datetime.datetime]:
    minutes = sorted(set(rule.byminute)) if rule.byminute else [dtstart.minute]
    allowed_hours = set(rule.byhour) if rule.byhour else None
    allowed_wds = {int(bd.weekday) for bd in rule.byday} if rule.byday else None

    tz = dtstart.tzinfo
    if tz is not None and not isinstance(tz, datetime.timezone):
        # Step in elapsed UTC hours so DST spring-forward never drops/collides
        # and fall-back visits both fold=0 and fold=1 passes.
        dtstart_utc = dtstart.astimezone(datetime.UTC)
        base_utc = dtstart_utc - datetime.timedelta(minutes=dtstart.minute)
        step_utc = base_utc + datetime.timedelta(hours=step * rule.interval)
        candidates: list[datetime.datetime] = []
        for minute in minutes:
            cand_utc = step_utc + datetime.timedelta(minutes=minute)
            cand_local = cand_utc.astimezone(tz)
            if allowed_hours is not None and cand_local.hour not in allowed_hours:
                continue
            if rule.bymonthday and cand_local.day not in _month_days_matching(
                cand_local.year, cand_local.month, rule.bymonthday
            ):
                continue
            if allowed_wds is not None and cand_local.weekday() not in allowed_wds:
                continue
            candidates.append(cand_local)
        return candidates

    base_hour = dtstart.replace(minute=0)
    step_hour = base_hour + datetime.timedelta(hours=step * rule.interval)
    if allowed_hours is not None and step_hour.hour not in allowed_hours:
        return []
    if rule.bymonthday and step_hour.day not in _month_days_matching(
        step_hour.year, step_hour.month, rule.bymonthday
    ):
        return []
    if allowed_wds is not None and step_hour.weekday() not in allowed_wds:
        return []
    return [step_hour.replace(minute=minute) for minute in minutes]


def _validate_inputs(
    dtstart: datetime.date | datetime.datetime, rule: OracleRule
) -> None:
    if rule.count is None and rule.until is None:
        raise ValueError("Oracle requires a bounded RRULE with COUNT or UNTIL")
    if rule.count is not None and rule.until is not None:
        raise ValueError("RRULE cannot specify both COUNT and UNTIL")
    if rule.freq == OracleFreq.WEEKLY and rule.bymonthday:
        raise ValueError("BYMONTHDAY is not valid with FREQ=WEEKLY")
    if rule.freq in (OracleFreq.DAILY, OracleFreq.WEEKLY, OracleFreq.HOURLY) and any(
        bd.nth is not None for bd in rule.byday
    ):
        raise ValueError(f"Ordinal BYDAY is not valid with FREQ={rule.freq.value}")

    if _is_date_only(dtstart):
        if rule.freq == OracleFreq.HOURLY:
            raise ValueError("FREQ=HOURLY requires a DATE-TIME DTSTART")
        if rule.byhour or rule.byminute:
            raise ValueError("BYHOUR/BYMINUTE are not valid for DATE DTSTART")
        if rule.until is not None and not _is_date_only(rule.until):
            raise ValueError("DATE DTSTART requires a DATE UNTIL")
    else:
        assert isinstance(dtstart, datetime.datetime)
        if rule.until is not None:
            if _is_date_only(rule.until):
                raise ValueError("DATE-TIME DTSTART requires a DATE-TIME UNTIL")
            assert isinstance(rule.until, datetime.datetime)
            if (dtstart.tzinfo is None) != (rule.until.tzinfo is None):
                raise ValueError("Floating/aware mismatch between DTSTART and UNTIL")


def _period_past_until(
    step: int,
    start_date: datetime.date,
    week0_start: datetime.date,
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule,
    until_key: datetime.date | datetime.datetime,
) -> bool:
    """Conservative upper-bound check proving no future period can be <= UNTIL."""
    if rule.freq == OracleFreq.DAILY:
        period_day = start_date + datetime.timedelta(days=step * rule.interval)
        if _is_date_only(dtstart):
            assert isinstance(until_key, datetime.date)
            return period_day > until_key
        assert isinstance(until_key, datetime.datetime)
        return period_day > until_key.date() + datetime.timedelta(days=1)

    if rule.freq == OracleFreq.WEEKLY:
        week_start = week0_start + datetime.timedelta(days=7 * step * rule.interval)
        if _is_date_only(dtstart):
            assert isinstance(until_key, datetime.date)
            return week_start > until_key
        assert isinstance(until_key, datetime.datetime)
        return week_start > until_key.date() + datetime.timedelta(days=1)

    if rule.freq == OracleFreq.MONTHLY:
        total_months = (
            start_date.year * 12 + (start_date.month - 1)
        ) + step * rule.interval
        year, month_zero = divmod(total_months, 12)
        month_start = datetime.date(year, month_zero + 1, 1)
        if _is_date_only(dtstart):
            assert isinstance(until_key, datetime.date)
            return month_start > until_key
        assert isinstance(until_key, datetime.datetime)
        return month_start > until_key.date() + datetime.timedelta(days=1)

    assert isinstance(dtstart, datetime.datetime)
    assert isinstance(until_key, datetime.datetime)
    dtstart_key = _comparison_key(dtstart)
    assert isinstance(dtstart_key, datetime.datetime)
    # Subtract 1 hour margin to account for BYMINUTE < dtstart.minute.
    period_floor = dtstart_key + datetime.timedelta(hours=step * rule.interval - 1)
    return period_floor > until_key


def expand_rrule(
    dtstart: datetime.date | datetime.datetime,
    rule: OracleRule | str,
    *,
    max_periods: int = 5000,
) -> list[datetime.date | datetime.datetime]:
    """Expand a bounded RFC 5545 RRULE using pure-stdlib brute-force stepping.

    Returns occurrences in chronological order (sorted by UTC instant for aware
    datetimes, deduplicating identical instants).
    """
    parsed = parse_rrule(rule) if isinstance(rule, str) else rule
    _validate_inputs(dtstart, parsed)

    dtstart_key = _comparison_key(dtstart)
    until_key = _comparison_key(parsed.until) if parsed.until is not None else None
    if until_key is not None and until_key < dtstart_key:
        return []

    start_date = dtstart.date() if isinstance(dtstart, datetime.datetime) else dtstart
    offset_from_wkst = (start_date.weekday() - int(parsed.wkst)) % 7
    week0_start = start_date - datetime.timedelta(days=offset_from_wkst)

    results: list[datetime.date | datetime.datetime] = []
    seen_keys: set[datetime.date | datetime.datetime] = set()

    for step in range(max_periods):
        if until_key is not None and _period_past_until(
            step, start_date, week0_start, dtstart, parsed, until_key
        ):
            break

        if parsed.freq == OracleFreq.DAILY:
            raw_candidates = _daily_period_candidates(step, start_date, dtstart, parsed)
        elif parsed.freq == OracleFreq.WEEKLY:
            raw_candidates = _weekly_period_candidates(
                step, week0_start, start_date.weekday(), dtstart, parsed
            )
        elif parsed.freq == OracleFreq.MONTHLY:
            raw_candidates = _monthly_period_candidates(
                step, start_date, dtstart, parsed
            )
        else:
            assert isinstance(dtstart, datetime.datetime)
            raw_candidates = list(_hourly_period_candidates(step, dtstart, parsed))

        # Sort period candidates by comparison key so DST gap shifts stay monotonic.
        raw_candidates.sort(key=_comparison_key)

        for cand in raw_candidates:
            cand_key = _comparison_key(cand)
            if cand_key < dtstart_key:
                continue
            if until_key is not None and cand_key > until_key:
                continue
            if cand_key in seen_keys:
                continue
            seen_keys.add(cand_key)
            results.append(cand)
            if parsed.count is not None and len(results) >= parsed.count:
                return results

    return results
