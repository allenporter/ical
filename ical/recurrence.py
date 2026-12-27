"""A grouping of component properties for describing recurrence rules.

This is a standalone component used for defining recurrence rules for
any other component. This is a faster performance library than invoking
the full rfc5545 parser for the same data. As a result, it does not support
the full rfc5545 specification, but only a subset of it.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Self

from pydantic import ConfigDict, Field, model_validator

from .parsing.property import parse_contentlines
from .parsing.component import ParsedComponent

from .types.period import Period
from .types.recur import Frequency, Recur, RecurrenceId, is_dateutil_expandable
from .component import (
    ComponentModel,
    DateOrDateTime,
    ExDateList,
    RDateList,
    add_rdate_period_value_param,
    adjust_rule_until,
    align_recurrence_dates,
    validate_recurrence_dates,
    validate_until_dtstart,
)
from .exceptions import CalendarParseError, RecurrenceError
from .rrule import NativeRuleIterable, RulesetIterable
from .rrule.rscale import get_calendar_system
from .rrule.ruleset import has_occurrence
from .rrule.types import CalendarSystem
from .util import resolve_dst_gap

if TYPE_CHECKING:
    from .event import Event


_LOGGER = logging.getLogger(__name__)

__all__ = ["Recurrences"]

_RSCALE_PERIOD_FREQS = frozenset({Frequency.YEARLY, Frequency.MONTHLY})
_RSCALE_DAY_FREQS = frozenset({Frequency.WEEKLY, Frequency.DAILY})
_RSCALE_FREQS = _RSCALE_PERIOD_FREQS | _RSCALE_DAY_FREQS


def _rscale_supports(rule: Recur) -> bool:
    """Return True if the rule parts can be expanded in a non-Gregorian system."""
    if rule.freq not in _RSCALE_FREQS:
        return False
    if (
        rule.by_year_day
        or rule.by_week_no
        or rule.by_hour
        or rule.by_minute
        or rule.by_second
    ):
        return False
    return not (rule.by_setpos and rule.freq in _RSCALE_DAY_FREQS)


def _calendar_system(rule: Recur, rscale: str) -> CalendarSystem | None:
    """Return the built-in calendar system that expands an RSCALE rule, if any."""
    if _rscale_supports(rule):
        return get_calendar_system(rscale)
    return None


def rule_is_expandable(rule: Recur) -> bool:
    """Return True if the rule produces more than its first occurrence."""
    rscale = rule.rscale
    if rscale is None or is_dateutil_expandable(rscale, rule.skip, rule.by_month):
        return True
    return _calendar_system(rule, rscale) is not None


def build_rrule(
    rule: Recur, dtstart: datetime.datetime | datetime.date
) -> Iterable[datetime.datetime | datetime.date]:
    """Build a seekable recurrence iterable for `rule` anchored at `dtstart`."""
    rscale = rule.rscale
    if rscale is not None and not is_dateutil_expandable(
        rscale, rule.skip, rule.by_month
    ):
        if (system := _calendar_system(rule, rscale)) is None:
            return (dtstart,)
        return NativeRuleIterable(
            rule.freq,
            dtstart,
            interval=rule.interval,
            count=rule.count,
            until=rule.until,
            wkst=rule.wkst,
            by_month=rule.by_month,
            by_month_day=rule.by_month_day,
            by_weekday=rule.by_weekday,
            by_setpos=rule.by_setpos,
            calendar_system=system,
            skip=rule.skip,
        )
    try:
        return rule.as_rrule(dtstart)
    except (ValueError, OverflowError) as err:
        raise RecurrenceError(
            f"Error constructing recurrence rule ({rule.as_rrule_str()}): {err!s}"
        ) from err


def as_rrule(
    rrule: Recur | None,
    rdate: list[datetime.datetime | datetime.date | Period],
    exdate: list[datetime.datetime | datetime.date],
    start: datetime.datetime | datetime.date | None,
) -> Iterable[datetime.datetime | datetime.date] | None:
    """Return an iterable containing the occurrences of a recurring component."""
    if not rrule and not rdate:
        return None
    if not start:
        raise CalendarParseError("Event must have a start date to be recurring")
    return RulesetIterable(
        start,
        [build_rrule(rrule, start)] if rrule else [],
        rdate,
        exdate,
    )


class Recurrences(ComponentModel):
    """A common set of recurrence related properties for calendar components."""

    dtstart: DateOrDateTime | None = None
    """The start date for the event."""

    rrule: list[Recur] = Field(default_factory=list)
    """The recurrence rule for the event."""

    rdate: RDateList = Field(default_factory=list)
    """Dates for the event."""

    exdate: ExDateList = Field(default_factory=list)
    """Excluded dates for the event."""

    @classmethod
    def from_basic_contentlines(cls, contentlines: list[str]) -> Self:
        """Parse a raw component from a list of contentlines making up the body.

        This is meant to be a performance optimized version of the parsing
        that is done in the main parser. It is used for parsing recurrences
        from a calendar component only.
        """
        try:
            properties = list(parse_contentlines(contentlines))
        except ValueError as err:
            raise CalendarParseError(
                "Failed to parse recurrence", detailed_error=str(err)
            ) from err
        component = ParsedComponent(
            name="recurrences",  # Not used in the model
            properties=properties,
        )
        return cls.model_validate(component.as_dict())

    def as_rrule(
        self, dtstart: datetime.date | datetime.datetime | None = None
    ) -> Iterable[datetime.date | datetime.datetime]:
        """Return the set of recurrences as a rrule that emits start times."""
        if dtstart is None:
            if self.dtstart is None:
                raise ValueError("dtstart is required to generate recurrences")
            dtstart = self.dtstart
            rrule = self.rrule
            rdate = self.rdate
            exdate = self.exdate
        else:
            rrule = [adjust_rule_until(rule, dtstart) for rule in self.rrule]
            rdate = align_recurrence_dates(self.rdate, dtstart)
            exdate = align_recurrence_dates(self.exdate, dtstart)
        return RulesetIterable(
            dtstart,
            [build_rrule(rule, dtstart) for rule in rrule],
            rdate,
            exdate,
        )

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode recurrences component with VALUE=PERIOD on Period RDATE entries."""
        return add_rdate_period_value_param(
            super().__encode_component__(name), self.rdate
        )

    def ics(self) -> list[str]:
        """Serialize the recurrence rules as strings."""
        return [prop.ics() for prop in self.__encode_component_root__().properties]

    _validate_until_dtstart = model_validator(mode="after")(validate_until_dtstart)
    _validate_recurrence_dates = model_validator(mode="after")(
        validate_recurrence_dates
    )

    model_config = ConfigDict(
        validate_assignment=True,
        populate_by_name=True,
    )


_SUBDAILY_FREQUENCIES = frozenset(
    {Frequency.HOURLY, Frequency.MINUTELY, Frequency.SECONDLY}
)


def _same_timezone(
    first: datetime.tzinfo | None, second: datetime.tzinfo | None
) -> bool:
    """Compare two tzinfo objects, matching custom VTIMEZONE wrappers by TZID."""
    if first == second:
        return True
    if first is None or second is None:
        return False
    return str(first) == str(second)


def _is_eligible_master(event: Event) -> bool:
    """Return True if a recurring master can unambiguously supply a wall time.

    Restrict inference to a timed master that occurs at most once per day (no
    sub-daily frequency, no BYHOUR/BYMINUTE/BYSECOND, no RDATEs) and whose own
    start time is not already midnight.
    """
    return (
        isinstance(event.dtstart, datetime.datetime)
        and event.dtstart.time() != datetime.time()
        and event.rrule is not None
        and event.rrule.freq not in _SUBDAILY_FREQUENCIES
        and not event.rrule.by_hour
        and not event.rrule.by_minute
        and not event.rrule.by_second
        and not event.rdate
    )


def _has_occurrence(master: Event, candidate: datetime.datetime) -> bool:
    """Return True if candidate matches an occurrence of the master series."""
    try:
        ruleset = master.as_rrule()
        return ruleset is not None and has_occurrence(ruleset, candidate)
    except RecurrenceError:
        return False


def normalize_recurrence_ids(events: list[Event]) -> None:
    """Match midnight exceptions to an unambiguous timed occurrence that day.

    Exchange published feeds can emit midnight rather than the original start
    time in RECURRENCE-ID. Limit inference to a single daily-or-less-frequent
    master with no extra recurrence dates. Never infer from the exception's
    DTSTART: the exception may have moved to a different day or time.
    """
    # Scan events once to index recurring masters by UID and collect midnight
    # exception candidates. Record every master (setting None for ineligible or
    # duplicate masters) so UIDs with multiple masters are skipped as ambiguous.
    masters: dict[str, Event | None] = {}
    exceptions: list[tuple[Event, RecurrenceId]] = []
    for event in events:
        if event.rrule and not event.recurrence_id:
            if event.uid in masters:
                masters[event.uid] = None
            else:
                masters[event.uid] = event if _is_eligible_master(event) else None
        elif (
            event.recurrence_id is not None
            and not event.rrule
            and ":" not in event.recurrence_id
            and event.recurrence_id.endswith(("T000000", "T000000Z"))
        ):
            exceptions.append((event, event.recurrence_id))

    if not exceptions:
        return

    # Rewrite midnight RECURRENCE-ID values on exception VEVENTs to the master's
    # wall-clock time on that day when the series actually occurs then.
    for event, recurrence_id in exceptions:
        master = masters.get(event.uid)
        if (
            master is None
            or not isinstance(master.dtstart, datetime.datetime)
            or master.rrule is None
        ):
            continue
        try:
            original = RecurrenceId.to_value(recurrence_id)
        except ValueError:
            continue
        if not isinstance(original, datetime.datetime) or not _same_timezone(
            original.tzinfo, master.dtstart.tzinfo
        ):
            continue
        candidate = resolve_dst_gap(
            original.replace(
                hour=master.dtstart.hour,
                minute=master.dtstart.minute,
                second=master.dtstart.second,
            )
        )
        # Verify this day is actually part of the series, including its bounds.
        if not _has_occurrence(master, candidate):
            continue
        suffix = "Z" if recurrence_id.endswith("Z") else ""
        event.recurrence_id = RecurrenceId(
            f"{candidate.strftime('%Y%m%dT%H%M%S')}{suffix}",
            tzinfo=recurrence_id.tzinfo,
            range=recurrence_id.range,
        )
