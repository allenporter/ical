"""Library for parsing TZ rules.

TZ supports these two formats

No DST: std offset
  - std: Name of the timezone
  - offset: Time added to local time to get UTC
  Example: EST+5

DST: std offset dst [offset],start[/time],end[/time]
  - dst: Name of the Daylight savings time timezone
  - offset: Defaults to 1 hour ahead of STD offset if not specified
  - start & end: Time period when DST is in effect. The start/end have
    the following formats:
      Jn: A julian day between 1 and 365 (Feb 29th never counted)
      n: A julian day between 0 and 364 (Feb 29th is counted in leap years)
      Mm.w.d:
          m: Month between 1 and 12
          d: Between 0 (Sunday) and 6 (Saturday)
          w: Between 1 and 5. Week 1 is first week d occurs
      The time field is in hh:mm:ss. The hour can be 167 to -167.
"""

from __future__ import annotations


from collections.abc import Iterable, Iterator
from dataclasses import dataclass
import datetime
import logging
import re
from typing import Any

from dateutil import rrule


_LOGGER = logging.getLogger(__name__)

_ZERO = datetime.timedelta(seconds=0)
_DEFAULT_TIME_DELTA = datetime.timedelta(hours=2)
_DAYS_IN_MONTH = (0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _add_clamped(dt: datetime.datetime, delta: datetime.timedelta) -> datetime.datetime:
    """Return `dt + delta`, clamped to `[datetime.min, datetime.max]`."""
    try:
        return dt + delta
    except OverflowError:
        return datetime.datetime.max if delta > _ZERO else datetime.datetime.min


def _parse_time(values: dict[str, Any], *, max_hours: int) -> datetime.timedelta | None:
    """Convert an offset from [+/-]hh[:mm[:ss]] to a valid timedelta.

    The parse tree dict expects fields of hour, minutes, seconds (see tz_time rule in parser).
    """
    if (hour := values["hour"]) is None:
        return None
    sign = 1
    if hour.startswith("+"):
        hour = hour[1:]
    elif hour.startswith("-"):
        sign = -1
        hour = hour[1:]
    minutes = values.get("minutes") or "0"
    seconds = values.get("seconds") or "0"
    int_hour = int(hour)
    int_minutes = int(minutes)
    int_seconds = int(seconds)
    if int_hour > max_hours or int_minutes > 59 or int_seconds > 59:
        raise ValueError(f"TZ rule offset out of range: {values}")
    return datetime.timedelta(
        seconds=sign * (int_hour * 60 * 60 + int_minutes * 60 + int_seconds)
    )


@dataclass
class RuleDay:
    """A date referenced in a timezone rule for a julian day."""

    day_of_year: int
    """A day of the year between 1 and 365, leap days never supported."""

    time: datetime.timedelta
    """Offset of time in current local time when the rule goes into effect, default of 02:00:00."""

    def __post_init__(self) -> None:
        """Validate Julian day bounds per RFC 8536 §3.3.1."""
        if not 1 <= self.day_of_year <= 365:
            raise ValueError(
                f"TZ rule Julian day must be between 1 and 365: {self.day_of_year}"
            )


@dataclass(frozen=True)
class _OffsetRRule(Iterable[datetime.datetime]):
    """Reusable iterable shifting midnight rrule occurrences by a timedelta."""

    base_rule: rrule.rrule
    offset: datetime.timedelta

    def __iter__(self) -> Iterator[datetime.datetime]:
        for dt in self.base_rule:
            yield _add_clamped(
                dt.replace(hour=0, minute=0, second=0, microsecond=0), self.offset
            )


@dataclass(frozen=True)
class RuleDate:
    """A date referenced in a timezone rule."""

    month: int
    """A month between 1 and 12."""

    day_of_week: int
    """A day of the week between 0 (Sunday) and 6 (Saturday)."""

    week_of_month: int
    """A week number of the month (1 to 5) based on the first occurrence of day_of_week."""

    time: datetime.timedelta
    """Offset of time in current local time when the rule goes into effect, default of 02:00:00."""

    def __post_init__(self) -> None:
        """Validate month, week, and weekday bounds per RFC 8536 §3.3.1."""
        if not 1 <= self.month <= 12:
            raise ValueError(f"TZ rule month must be between 1 and 12: {self.month}")
        if not 1 <= self.week_of_month <= 5:
            raise ValueError(
                f"TZ rule week of month must be between 1 and 5: {self.week_of_month}"
            )
        if not 0 <= self.day_of_week <= 6:
            raise ValueError(
                f"TZ rule day of week must be between 0 and 6: {self.day_of_week}"
            )

    def as_rrule(
        self, dtstart: datetime.datetime | None = None
    ) -> Iterable[datetime.datetime]:
        """Return a recurrence iterable for this timezone occurrence.

        POSIX TZ transition times may be negative (e.g. `-1:00`) or >= 24h
        (e.g. `26:00` or `50:00`). Because `dateutil.rrule` only copies
        wall time-of-day from `dtstart` and discards day offsets, we expand
        midnight dates and add `self.time` to each occurrence.
        """
        dst_start_weekday = self._rrule_byday(self._rrule_week_of_month)
        if dtstart:
            dtstart = dtstart.replace(hour=0, minute=0, second=0, microsecond=0)
        base_rule = rrule.rrule(
            freq=rrule.YEARLY,
            bymonth=self.month,
            byweekday=dst_start_weekday,
            dtstart=dtstart,
        )
        return _OffsetRRule(base_rule, self.time)

    @property
    def rrule_str(self) -> str:
        """Return a recurrence rule string for this timezone occurrence."""
        return ";".join(
            [
                "FREQ=YEARLY",
                f"BYMONTH={self.month}",
                f"BYDAY={self._rrule_week_of_month}{self._rrule_byday}",
            ]
        )

    def rrule_observances(
        self, start: datetime.datetime
    ) -> list[tuple[datetime.datetime, str]]:
        """Return `(dtstart, rrule_str)` pairs representing this transition in RFC 5545.

        When `self.time` falls within `[00:00, 24:00)`, a single `BYDAY=nWW`
        rule suffices. When POSIX extended hours shift the transition across day
        or month boundaries (e.g. `M3.4.4/26`, `M10.5.4/24`, `M3.5.0/-1`),
        the shifted 7-day calendar window is expressed with `BYDAY` +
        `BYMONTHDAY` (splitting into two observances when it straddles a month
        boundary), or `BYDAY` + `BYYEARDAY` for February rules extending past
        day 28 so leap years and common years both match the exact transition day.
        """
        base_start = start.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + datetime.timedelta(seconds=self.time.seconds)
        day_shift = self.time.days
        if day_shift == 0:
            dtstart = next(
                iter(
                    rrule.rrule(
                        freq=rrule.YEARLY,
                        bymonth=self.month,
                        byweekday=self._rrule_byday(self._rrule_week_of_month),
                        dtstart=base_start,
                    )
                )
            )
            return [(dtstart, self.rrule_str)]

        shifted_weekday = rrule.weekdays[((self.day_of_week + day_shift) - 1) % 7]
        prev_month = 12 if self.month == 1 else self.month - 1
        next_month = 1 if self.month == 12 else self.month + 1
        buckets: dict[int, list[int]] = {}
        if self.week_of_month == 5:
            # Last weekday of any month always falls on negative days -7..-1,
            # regardless of month length (28, 29, 30, or 31).
            for offset in range(-7 + day_shift, day_shift):
                if offset < 0:
                    buckets.setdefault(self.month, []).append(offset)
                else:
                    buckets.setdefault(next_month, []).append(offset + 1)
        else:
            month_len = _DAYS_IN_MONTH[self.month]
            lo = 7 * (self.week_of_month - 1) + 1 + day_shift
            hi = 7 * self.week_of_month + day_shift
            if self.month == 2 and hi > 28:
                # Feb's length varies by leap year, so a fixed BYMONTHDAY misses
                # Feb 29 or double-fires on Mar 1. Yearday 60 tracks Feb 29 in
                # leap years and Mar 1 in common years automatically.
                yeardays = list(range(31 + lo, 31 + hi + 1))
                dtstart = next(
                    iter(
                        rrule.rrule(
                            freq=rrule.YEARLY,
                            byweekday=shifted_weekday,
                            byyearday=yeardays,
                            dtstart=base_start,
                        )
                    )
                )
                return [
                    (
                        dtstart,
                        f"FREQ=YEARLY;BYDAY={shifted_weekday};"
                        f"BYYEARDAY={','.join(str(d) for d in yeardays)}",
                    )
                ]
            for day in range(lo, hi + 1):
                if day < 1:
                    buckets.setdefault(prev_month, []).append(day - 1)
                elif day <= month_len:
                    buckets.setdefault(self.month, []).append(day)
                else:
                    buckets.setdefault(next_month, []).append(day - month_len)

        return [
            (
                next(
                    iter(
                        rrule.rrule(
                            freq=rrule.YEARLY,
                            bymonth=bymonth,
                            byweekday=shifted_weekday,
                            bymonthday=bymonthday,
                            dtstart=base_start,
                        )
                    )
                ),
                (
                    f"FREQ=YEARLY;BYMONTH={bymonth};BYDAY={shifted_weekday};"
                    f"BYMONTHDAY={','.join(str(d) for d in bymonthday)}"
                ),
            )
            for bymonth, bymonthday in buckets.items()
        ]

    @property
    def _rrule_byday(self) -> rrule.weekday:
        """Return the dateutil weekday for this rule based on day_of_week."""
        return rrule.weekdays[(self.day_of_week - 1) % 7]

    @property
    def _rrule_week_of_month(self) -> int:
        """Return the byday modifier for the week of the month."""
        if self.week_of_month == 5:
            return -1
        return self.week_of_month


@dataclass
class RuleOccurrence:
    """A TimeZone rule occurrence."""

    name: str
    """The name of the timezone occurrence e.g. EST."""

    offset: datetime.timedelta
    """UTC offset for this timezone occurrence (not time added to local time)."""


@dataclass
class Rule:
    """A rule for evaluating future timezone transitions."""

    std: RuleOccurrence
    """An occurrence of a timezone transition for standard time."""

    dst: RuleOccurrence | None = None
    """An occurrence of a timezone transition for daylight saving time."""

    dst_start: RuleDate | RuleDay | None = None
    """Describes when dst goes into effect."""

    dst_end: RuleDate | RuleDay | None = None
    """Describes when dst ends (std starts)."""


# Regexp for parsing the TZ string
_OFFSET_RE_PATTERN: re.Pattern[str] = re.compile(
    r"(?P<name>(<[a-zA-Z0-9+\-]+>|[a-zA-Z]+))"  # name
    r"((?P<hour>[+-]?\d+)(?::(?P<minutes>\d{1,2})(?::(?P<seconds>\d{1,2}))?)?)?"  # offset
)
_START_END_RE_PATTERN = re.compile(
    # days in either julian (J prefix) or month.week.day (M prefix) format
    r",(J(?P<day_of_year>\d+)|M(?P<month>\d{1,2})\.(?P<week_of_month>\d)\.(?P<day_of_week>\d))"
    # time
    r"(\/(?P<hour>[+-]?\d+)(?::(?P<minutes>\d{1,2})(?::(?P<seconds>\d{1,2}))?)?)?"
)


def _rule_occurrence_from_match(
    match: re.Match[str], default_offset: datetime.timedelta
) -> RuleOccurrence:
    """Create a rule occurrence from a regex match."""
    offset = _parse_time(match.groupdict(), max_hours=24)
    name = match.group("name")
    # RFC 8536 §3.3.1 / POSIX TZ: <...> are quoting delimiters around
    # alphanumeric/signed designations, not part of the timezone abbreviation.
    if name.startswith("<") and name.endswith(">"):
        name = name[1:-1]
    return RuleOccurrence(
        name=name,
        offset=(_ZERO - offset) if offset is not None else default_offset,
    )


def _rule_date_from_match(match: re.Match[str]) -> RuleDay | RuleDate:
    """Create a rule date from a regex match."""
    time = _parse_time(match.groupdict(), max_hours=167)
    if time is None:
        time = _DEFAULT_TIME_DELTA
    if match["day_of_year"] is not None:
        return RuleDay(
            day_of_year=int(match.group("day_of_year")),
            time=time,
        )
    return RuleDate(
        month=int(match.group("month")),
        week_of_month=int(match.group("week_of_month")),
        day_of_week=int(match.group("day_of_week")),
        time=time,
    )


def parse_tz_rule(tz_str: str) -> Rule:
    """Parse the TZ string into a Rule object."""
    buffer = tz_str
    if (std_match := _OFFSET_RE_PATTERN.match(buffer)) is None:
        raise ValueError(f"Unable to parse TZ string: {tz_str}")
    buffer = buffer[std_match.end() :]
    dst_start: re.Match[str] | None = None
    dst_end: re.Match[str] | None = None
    if (dst_match := _OFFSET_RE_PATTERN.match(buffer)) is not None:
        buffer = buffer[dst_match.end() :]
        if (dst_start := _START_END_RE_PATTERN.match(buffer)) is not None:
            buffer = buffer[dst_start.end() :]
        if (dst_end := _START_END_RE_PATTERN.match(buffer)) is not None:
            buffer = buffer[dst_end.end() :]
        if (dst_start is None) != (dst_end is None):
            raise ValueError(
                f"Unable to parse TZ string, should have both or neither start and end dates: {tz_str}"
            )
    if buffer:
        raise ValueError(
            f"Unable to parse TZ string, unexpected trailing data: {tz_str}"
        )
    std = _rule_occurrence_from_match(std_match, _ZERO)
    return Rule(
        std=std,
        dst=(
            _rule_occurrence_from_match(
                dst_match, default_offset=std.offset + datetime.timedelta(hours=1)
            )
            if dst_match
            else None
        ),
        dst_start=_rule_date_from_match(dst_start) if dst_start else None,
        dst_end=_rule_date_from_match(dst_end) if dst_end else None,
    )
