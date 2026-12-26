"""Implementation of recurrence rules for calendar components.

This library handles the parsing of the rules from a pydantic model and
relies on the `dateutil.rrule` implementation for the actual implementation
of the date and time repetition. Rules with an `RSCALE` part are expanded in
the calendar systems of `ical.rscale`.

Many existing libraries, such as UI components, support directly creating or
modifying recurrence rule strings. This is an example of creating a recurring
weekly event using a string RRULE, then printing out all of the start dates
of the expanded event timeline:

```python
from ical.calendar import Calendar
from ical.event import Event
from ical.types.recur import Recur

event = Event(
    summary='Monday meeting',
    start="2022-08-29T09:00:00",
    end="2022-08-29T09:30:00",
    recur=Recur.from_rrule("FREQ=WEEKLY;COUNT=3")
)
calendar = Calendar(events=[event])
print([ev.dtstart for ev in list(calendar.timeline)])
```

The above example will output something like this:
```
[datetime.datetime(2022, 8, 29, 9, 0),
 datetime.datetime(2022, 9, 5, 9, 0),
 datetime.datetime(2022, 9, 12, 9, 0)]
```
"""

from __future__ import annotations

import datetime
import enum
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from dateutil import rrule
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FieldSerializationInfo,
    GetCoreSchemaHandler,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_core import CoreSchema, core_schema

from ical.exceptions import CalendarParseError
from ical.parse_context import get_parse_context
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.util import parse_date_and_datetime, to_utc
from ical.tzif import timezoneinfo

from .const import CaseInsensitiveEnum
from .data_types import DATA_TYPE, serialize_field
from .date import DATE_REGEX, DateEncoder
from .date_time import DATETIME_REGEX, DateTimeEncoder

_LOGGER = logging.getLogger(__name__)


# Note: This can be StrEnum in python 3.11 and higher
class Weekday(CaseInsensitiveEnum):
    """Corresponds to a day of the week."""

    SUNDAY = "SU"
    MONDAY = "MO"
    TUESDAY = "TU"
    WEDNESDAY = "WE"
    THURSDAY = "TH"
    FRIDAY = "FR"
    SATURDAY = "SA"

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


@dataclass
class WeekdayValue:
    """Holds a weekday value and optional occurrence value."""

    weekday: Weekday
    """Day of the week value."""

    occurrence: int | None = None
    """The occurrence value indicates the nth occurrence.
    Indicates the nth occurrence of a specific day within the MONTHLY or
    YEARLY "RRULE". For example +1 represents the first Monday of the
    month, or -1 represents the last Monday of the month.
    """

    def __post_init__(self) -> None:
        """Validate properties."""
        if self.occurrence is not None and (
            self.occurrence < -53 or self.occurrence > 53 or self.occurrence == 0
        ):
            raise ValueError(
                f"Weekday occurrence must be between -53 and 53 (excluding 0): {self.occurrence}"
            )

    def __str__(self) -> str:
        """Return the WeekdayValue as an encoded string."""
        return f"{self.occurrence or ''}{self.weekday}"

    def as_rrule_weekday(self) -> rrule.weekday:
        """Convert the occurrence to a weekday value."""
        wd = RRULE_WEEKDAY[self.weekday]
        if self.occurrence is None:
            return wd
        return wd(self.occurrence)


@dataclass(frozen=True)
class MonthValue:
    """Holds a BYMONTH value that may name a leap month (RFC 7529 `monthnum`)."""

    month: int
    """Month number, starting at 1. Its upper bound depends on the calendar."""

    leap: bool = False
    """True when the month is a leap month, written with an `L` suffix."""

    def __post_init__(self) -> None:
        """Validate properties."""
        if self.month < 1:
            raise ValueError(f"Month must be at least 1: {self.month}")

    def __str__(self) -> str:
        """Return the MonthValue as an encoded string."""
        return f"{self.month}{'L' if self.leap else ''}"


# RSCALE values that name the Gregorian calendar: the RFC 7529 name and its
# CLDR alias. `ical.rscale` keeps the full alias map; this module cannot
# import it without an import cycle.
_GREGORIAN_NAMES = frozenset({"GREGORIAN", "GREGORY"})


def is_dateutil_expandable(
    rscale: str | None, skip: str | None, by_month: Sequence[int | object]
) -> bool:
    """Return True if `dateutil` can expand a rule with these parts exactly.

    Rules without RSCALE, and Gregorian rules (including the GREGORY alias)
    that omit invalid dates and have no leap months, follow the RFC 5545
    semantics `dateutil` implements.
    """
    if rscale is None:
        return True
    return (
        rscale in _GREGORIAN_NAMES
        and skip in (None, "OMIT")
        and all(isinstance(val, int) for val in by_month)
    )


class Skip(CaseInsensitiveEnum):
    """How to handle recurrence instances that do not exist in the calendar.

    See RFC 7529 §4.1. Only valid when the rule has an RSCALE part.
    """

    OMIT = "OMIT"
    """Drop instances that do not exist."""

    BACKWARD = "BACKWARD"
    """Move the instance to the previous valid date."""

    FORWARD = "FORWARD"
    """Move the instance to the next valid date."""

    def __str__(self) -> str:
        """Return string representation."""
        return self.value


class Frequency(CaseInsensitiveEnum):
    """Type of recurrence rule."""

    DAILY = "DAILY"
    """Repeating events based on an interval of a day or more."""

    WEEKLY = "WEEKLY"
    """Repeating events based on an interval of a week or more."""

    MONTHLY = "MONTHLY"
    """Repeating events based on an interval of a month or more."""

    YEARLY = "YEARLY"
    """Repeating events based on an interval of a year or more."""

    HOURLY = "HOURLY"
    """Repeating events based on an interval of an hour or more."""

    MINUTELY = "MINUTELY"
    """Repeating events based on an interval of a minute or more."""

    SECONDLY = "SECONDLY"
    """Repeating events based on an interval of a second or more."""


class Range(CaseInsensitiveEnum):
    """Specifies an effective range of recurrence instances for a recurrence id.

    This is used when modifying a recurrence rule and specifying that the action
    applies to all events following the specified event.
    """

    NONE = "NONE"
    """No range is specified, just a single instance."""

    THIS_AND_FUTURE = "THISANDFUTURE"
    """The range of the recurrence identifier and all subsequent values."""


def _parse_inline_recurrence_id(value: str) -> ParsedProperty | None:
    """Parse an inline-parameter RECURRENCE-ID string, or return None if plain."""
    if ":" not in value or "=" not in value.split(":", 1)[0]:
        return None
    return ParsedProperty.from_ics(f"RECURRENCE-ID;{value}")


@DATA_TYPE.register(disable_value_param=True)
class RecurrenceId(str):
    """Identifies a specific instance of a recurring calendar component.

    A property type used in conjunction with the "UID" and "SEQUENCE" properties
    to specify a specific instance of a recurrent calendar component.

    The full range of a recurrence set is referenced by the "UID". The
    recurrence id can reference a specific instance within the set.

    The string value of a RecurrenceId is always the plain date/datetime string
    (e.g. `"20250511T020000"`), keeping full backwards compatibility with code
    that compares or serialises the value as a plain string.  Additional RFC 5545
    property parameters are exposed through the :attr:`tzinfo` and :attr:`range`
    attributes.
    """

    tzinfo: datetime.tzinfo | None
    """Timezone parsed from the TZID property parameter, or None."""

    range: Range
    """Effective range parsed from the RANGE property parameter."""

    def __new__(
        cls,
        value: str,
        tzinfo: datetime.tzinfo | None = None,
        range: Range = Range.NONE,
    ) -> RecurrenceId:
        """Create a new RecurrenceId, optionally attaching TZID/RANGE metadata."""
        obj = super().__new__(cls, value)
        obj.tzinfo = tzinfo
        obj.range = range
        return obj

    @classmethod
    def from_value(cls, value: datetime.date | datetime.datetime) -> RecurrenceId:
        """Build a RecurrenceId from a date or datetime value.

        Preserves timezone metadata on the returned RecurrenceId (its string
        value remains the plain local timestamp while `tzinfo` is serialized
        as TZID). For ambiguous DST fall-back `fold=1` occurrences,
        normalizes to UTC so the identifier uniquely distinguishes `fold=1`
        from `fold=0`.
        """
        return cls.__parse_property_value__(value)

    @classmethod
    def to_value(
        cls,
        recurrence_id: str,
        tzinfo: datetime.tzinfo | None = None,
    ) -> datetime.datetime | datetime.date:
        """Convert a string RecurrenceId into a date or time value.

        Accepts the following formats:

        - Plain date: '20250511'
        - Plain datetime (naive or UTC): '20250511T020000' or '20250511T020000Z'
        - Inline parameters: 'TZID=America/New_York:20250511T020000',
          'VALUE=DATE:20250511', 'RANGE=THISANDFUTURE:20250511T020000'

        When `tzinfo` is provided and the parsed value is a naive datetime,
        `tzinfo` is attached.
        """
        if isinstance(recurrence_id, RecurrenceId) and recurrence_id.tzinfo is not None:
            tzinfo = recurrence_id.tzinfo

        try:
            prop = _parse_inline_recurrence_id(recurrence_id)
        except CalendarParseError as err:
            raise ValueError(
                f"Unable to parse inline RECURRENCE-ID parameters: {err}"
            ) from err
        if prop is None:
            prop = ParsedProperty(name="", value=recurrence_id)

        if "T" not in prop.value:
            return DateEncoder.__parse_property_value__(prop)
        # Clear name so ambient X-WR-TIMEZONE does not override caller/instance tzinfo.
        dt_val = DateTimeEncoder.__parse_property_value__(
            ParsedProperty(name="", value=prop.value, params=prop.params)
        )
        if dt_val.tzinfo is None and tzinfo is not None:
            dt_val = dt_val.replace(tzinfo=tzinfo)
        return dt_val

    @classmethod
    def __encode_property_json__(cls, value: RecurrenceId) -> str | dict[str, str]:
        """Encode a RecurrenceId for ICS serialization, preserving TZID and RANGE."""
        raw = str(value)
        has_tzid = (
            value.tzinfo is not None
            and value.tzinfo != datetime.UTC
            and "T" in raw
            and not raw.endswith("Z")
        )
        has_range = value.range != Range.NONE
        if not has_tzid and not has_range:
            return raw
        data: dict[str, str] = {"VALUE": raw}
        if has_tzid:
            data["TZID"] = str(value.tzinfo)
        if has_range:
            data["RANGE"] = value.range.value
        return data

    @classmethod
    def __encode_property__(cls, value: RecurrenceId) -> ParsedProperty:
        """Encode a RecurrenceId into a ParsedProperty with VALUE/TZID/RANGE parameters."""
        encoded = cls.__encode_property_json__(value)
        params: list[ParsedPropertyParameter] = []
        if isinstance(encoded, str):
            raw_val = encoded
        else:
            raw_val = encoded["VALUE"]
            if tzid := encoded.get("TZID"):
                params.append(ParsedPropertyParameter(name="TZID", values=[tzid]))
            if range_val := encoded.get("RANGE"):
                params.append(ParsedPropertyParameter(name="RANGE", values=[range_val]))
        # RFC 5545 §3.8.4.4: RECURRENCE-ID defaults to DATE-TIME, so DATE values
        # must specify VALUE=DATE.
        if DATE_REGEX.fullmatch(raw_val):
            params.insert(0, ParsedPropertyParameter(name="VALUE", values=["DATE"]))
        return ParsedProperty(
            name="",
            value=raw_val,
            params=params or None,
        )

    @classmethod
    def __parse_property_value__(cls, value: Any) -> RecurrenceId:
        """Parse a recurrence-id property value, preserving TZID and RANGE params."""
        # When Pydantic's before-validator runs after ComponentModel._parse_component
        # has already invoked this method directly (via DATA_TYPE.parse_field), the
        # value will already be a fully-populated RecurrenceId.  Pass it through
        # unchanged so that tzinfo/range metadata is not lost.
        if isinstance(value, RecurrenceId):
            return value

        tzinfo: datetime.tzinfo | None = None
        range_val: Range = Range.NONE

        # Handle datetime/date objects directly (e.g. from RecurrenceId.from_value).
        # Convert to the canonical ICS string first; datetime must be checked before date
        # since datetime is a subclass of date.
        if isinstance(value, datetime.datetime):
            encoded = DateTimeEncoder.__encode_property_json__(value)
            if isinstance(encoded, dict):
                raw_str = encoded["VALUE"]
                tzinfo = value.tzinfo
            else:
                raw_str = encoded
                # DateTimeEncoder emits UTC "Z" for UTC and ambiguous fold=1 datetimes.
                tzinfo = datetime.UTC if raw_str.endswith("Z") else value.tzinfo
        elif isinstance(value, datetime.date):
            raw_str = DateEncoder.__encode_property_json__(value)
        elif isinstance(value, ParsedProperty):
            raw_str = value.value
        elif isinstance(value, str):
            try:
                parsed_prop = _parse_inline_recurrence_id(value)
            except CalendarParseError:
                parsed_prop = None
            if parsed_prop is not None:
                value = parsed_prop
                raw_str = parsed_prop.value
            else:
                raw_str = value
        else:
            raw_str = str(value)

        if isinstance(value, ParsedProperty):
            ctx = get_parse_context()
            has_tzid = False
            # Extract TZID and RANGE from property parameters before discarding them.
            for param in value.params or []:
                if param.name.upper() == "TZID" and param.values:
                    has_tzid = True
                    raw_tz = param.values[0]
                    if (ctx_tz := ctx.tzinfos.get(raw_tz)) is not None:
                        tzinfo = ctx_tz
                    else:
                        try:
                            tzinfo = timezoneinfo.resolve_tzinfo(
                                raw_tz,
                                allow_invalid=bool(ctx.compat.allow_invalid_timezones),
                                extended=bool(ctx.compat.extended_timezones),
                            )
                        except timezoneinfo.TimezoneInfoError:
                            _LOGGER.warning(
                                "RecurrenceId: unrecognised TZID '%s', ignoring", raw_tz
                            )
                elif (
                    param.name.upper() == "RANGE"
                    and param.values
                    and any(v.upper() == "THISANDFUTURE" for v in param.values)
                ):
                    range_val = Range.THIS_AND_FUTURE

            if (
                not has_tzid
                and tzinfo is None
                and ctx.default_tzinfo is not None
                and value.name.lower() == "recurrence-id"
                and DATETIME_REGEX.fullmatch(raw_str)
                and not raw_str.endswith("Z")
            ):
                tzinfo = ctx.default_tzinfo

        if (
            tzinfo is None
            and raw_str.endswith("Z")
            and DATETIME_REGEX.fullmatch(raw_str)
        ):
            tzinfo = datetime.UTC

        # The string value is always the plain ICS datetime without TZID
        # (e.g. "20250511T020000") for backward compatibility.  The timezone
        # is accessible via the .tzinfo attribute.  Unparsable values are
        # stored as-is.
        return RecurrenceId(raw_str, tzinfo=tzinfo, range=range_val)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_before_validator_function(
            cls.__parse_property_value__, handler(source_type)
        )


RRULE_FREQ: dict[Frequency, Literal[0, 1, 2, 3, 4, 5, 6]] = {
    Frequency.SECONDLY: rrule.SECONDLY,
    Frequency.MINUTELY: rrule.MINUTELY,
    Frequency.HOURLY: rrule.HOURLY,
    Frequency.DAILY: rrule.DAILY,
    Frequency.WEEKLY: rrule.WEEKLY,
    Frequency.MONTHLY: rrule.MONTHLY,
    Frequency.YEARLY: rrule.YEARLY,
}
RRULE_WEEKDAY = {
    Weekday.MONDAY: rrule.MO,
    Weekday.TUESDAY: rrule.TU,
    Weekday.WEDNESDAY: rrule.WE,
    Weekday.THURSDAY: rrule.TH,
    Weekday.FRIDAY: rrule.FR,
    Weekday.SATURDAY: rrule.SA,
    Weekday.SUNDAY: rrule.SU,
}
WEEKDAY_REGEX = re.compile(r"([-+]?[0-9]*)([A-Za-z]+)")
# A leading "+" and leading zeros are tolerated, as integer parsing did before
# leap months were supported.
MONTHNUM_REGEX = re.compile(r"\+?0*([0-9]{1,2})([Ll]?)")
RSCALE_REGEX = re.compile(r"[A-Za-z0-9-]+")

RecurInputDict = dict[
    str,
    datetime.datetime | datetime.date | str | list[str] | list[dict[str, str]] | None,
]

# Integer-list BY* rule parts serialized/parsed as comma-separated values.
_INT_LIST_BY_FIELDS = (
    "bymonthday",
    "bymonth",
    "bysetpos",
    "byhour",
    "byminute",
    "bysecond",
    "byyearday",
    "byweekno",
)

# RFC 5545 bounds for numeric BY* fields: (label, low, high, exclude_zero).
_BY_RANGE_LIMITS: dict[str, tuple[str, int, int, bool]] = {
    "by_month": ("Month", 1, 12, False),
    "by_month_day": ("Month day", -31, 31, True),
    "by_setpos": ("Setpos", -366, 366, True),
    "by_hour": ("Hour", 0, 23, False),
    "by_minute": ("Minute", 0, 59, False),
    "by_year_day": ("Year day", -366, 366, True),
    "by_week_no": ("Week number", -53, 53, True),
}

# BY* fields whose bounds do not depend on the calendar system (RSCALE).
_CALENDAR_INDEPENDENT_FIELDS = frozenset({"by_hour", "by_minute"})


@DATA_TYPE.register("RECUR")
class Recur(BaseModel):
    """A type used to identify properties that contain a recurrence rule specification.

    The `by_*` properties reduce or expand the occurrences generated by `freq`
    according to RFC 5545 §3.3.10.
    """

    freq: Frequency

    until: Annotated[
        datetime.date | datetime.datetime | None,
        BeforeValidator(parse_date_and_datetime),
    ] = None
    """The inclusive end date of the recurrence, or the last instance."""

    count: int | None = None
    """The number of occurrences to bound the recurrence."""

    interval: int = 1
    """Interval at which the recurrence rule repeats."""

    by_weekday: list[WeekdayValue] = Field(alias="byday", default_factory=list)
    """Supported days of the week."""

    by_month_day: list[int] = Field(alias="bymonthday", default_factory=list)
    """Days of the month between 1 to 31."""

    by_month: list[int | MonthValue] = Field(alias="bymonth", default_factory=list)
    """Month number between 1 and 12, or a calendar specific month with RSCALE.

    A leap month (such as `5L`) is a `MonthValue` and requires RSCALE.
    """

    by_setpos: list[int] = Field(alias="bysetpos", default_factory=list)
    """Values that corresponds to the nth occurrence within the set of instances."""

    by_hour: list[int] = Field(alias="byhour", default_factory=list)
    """Hours of the day between 0 and 23."""

    by_minute: list[int] = Field(alias="byminute", default_factory=list)
    """Minutes of the hour between 0 and 59."""

    by_second: list[int] = Field(alias="bysecond", default_factory=list)
    """Seconds of the minute between 0 and 60, where 60 is a leap second."""

    by_year_day: list[int] = Field(alias="byyearday", default_factory=list)
    """Days of the year between 1 and 366, or -1 to -366 counting backwards."""

    by_week_no: list[int] = Field(alias="byweekno", default_factory=list)
    """Weeks of the year between 1 and 53, or -1 to -53 counting backwards."""

    wkst: Weekday | None = None
    """The day on which the workweek starts."""

    rscale: str | None = None
    """The calendar system the rule is evaluated in (RFC 7529), uppercased."""

    skip: Skip | None = None
    """How to handle instances missing from the calendar. Requires RSCALE."""

    @field_validator("rscale")
    @classmethod
    def validate_rscale(cls, value: str | None) -> str | None:
        """Validate the calendar name is a token and normalize its case."""
        if value is None:
            return None
        if not RSCALE_REGEX.fullmatch(value):
            raise ValueError(f"Invalid RSCALE calendar name: {value}")
        return value.upper()

    @field_validator("by_month", mode="before")
    @classmethod
    def parse_by_month(cls, values: Any) -> Any:
        """Parse `5L` style strings into leap month values."""
        if not isinstance(values, list):
            return values
        result: list[Any] = []
        for value in values:
            if isinstance(value, str):
                if not (match := MONTHNUM_REGEX.fullmatch(value)):
                    raise ValueError(
                        f"Expected value to match BYMONTH pattern: {value}"
                    )
                month, leap = match.groups()
                value = MonthValue(int(month), leap=True) if leap else int(month)
            elif isinstance(value, dict):
                try:
                    value = MonthValue(**value)
                except TypeError as err:
                    raise ValueError(f"Invalid BYMONTH value: {value}") from err
            if isinstance(value, MonthValue) and not value.leap:
                # A MonthValue in by_month always names a leap month.
                value = value.month
            result.append(value)
        return result

    @field_validator("interval")
    @classmethod
    def validate_interval(cls, value: int) -> int:
        """Validate interval is positive."""
        if value < 1:
            raise ValueError(f"Interval must be a positive integer: {value}")
        return value

    @field_validator("count")
    @classmethod
    def validate_count(cls, value: int | None) -> int | None:
        """Validate count is positive."""
        if value is not None and value < 1:
            raise ValueError(f"Count must be a positive integer: {value}")
        return value

    @field_validator("by_second")
    @classmethod
    def validate_by_second(cls, values: list[int]) -> list[int]:
        """Validate bysecond is between 0 and 60, mapping the leap second.

        rfc5545 permits 60 for a leap second, which `dateutil` rejects, so
        it is folded onto 59 rather than failing the calendar over a value
        the spec allows.
        """
        result = []
        for val in values:
            if val < 0 or val > 60:
                raise ValueError(f"Second must be between 0 and 60: {val}")
            result.append(59 if val == 60 else val)
        return result

    @model_validator(mode="after")
    def validate_rscale_parts(self) -> Self:
        """Validate SKIP, leap months and the by* ranges against RSCALE.

        Without RSCALE, or with RSCALE=GREGORIAN, the numeric by* parts use their
        RFC 5545 bounds. With any other RSCALE the upper bounds of the calendar
        dependent parts are lifted, so only the lower bound of non-negative parts
        and the zero rule are kept.
        The time-of-day parts keep their bounds.
        """
        relaxed = self.rscale is not None and self.rscale not in _GREGORIAN_NAMES
        if self.rscale is None:
            if self.skip is not None:
                raise ValueError("SKIP requires RSCALE")
            if any(isinstance(val, MonthValue) for val in self.by_month):
                raise ValueError("Leap months in BYMONTH require RSCALE")
        parts: dict[str, list[int | MonthValue]] = {
            "by_month": self.by_month,
            "by_month_day": list(self.by_month_day),
            "by_setpos": list(self.by_setpos),
            "by_hour": list(self.by_hour),
            "by_minute": list(self.by_minute),
            "by_year_day": list(self.by_year_day),
            "by_week_no": list(self.by_week_no),
        }
        for field, (label, low, high, exclude_zero) in _BY_RANGE_LIMITS.items():
            for value in parts[field]:
                val = value.month if isinstance(value, MonthValue) else value
                suffix = " (excluding 0)" if exclude_zero else ""
                if relaxed and field not in _CALENDAR_INDEPENDENT_FIELDS:
                    if (low >= 0 and val < low) or (exclude_zero and val == 0):
                        raise ValueError(
                            f"{label} is out of range for RSCALE{suffix}: {val}"
                        )
                elif val < low or val > high or (exclude_zero and val == 0):
                    raise ValueError(
                        f"{label} must be between {low} and {high}{suffix}: {val}"
                    )
        return self

    @model_validator(mode="after")
    def validate_by_weekday_occurrence(self) -> Self:
        """Reject monthly BYDAY occurrences outside -5..5.

        Within a MONTHLY rule (or a YEARLY rule scoped by BYMONTH), no month
        has more than 5 occurrences of a weekday, and larger ordinals can
        trigger an IndexError in dateutil.rrule.
        """
        if self.by_weekday and (
            self.freq == Frequency.MONTHLY
            or (self.freq == Frequency.YEARLY and self.by_month)
        ):
            for wd in self.by_weekday:
                if wd.occurrence is not None and abs(wd.occurrence) > 5:
                    raise ValueError(
                        f"Monthly BYDAY occurrence must be between -5 and 5 (excluding 0): {wd.occurrence}"
                    )
        return self

    def as_rrule(self, dtstart: datetime.datetime | datetime.date) -> rrule.rrule:
        """Create a dateutil rrule for the specified event."""
        if not is_dateutil_expandable(self.rscale, self.skip, self.by_month):
            raise ValueError(
                f"RRULE with RSCALE={self.rscale} cannot be expanded by dateutil"
            )
        if (freq := RRULE_FREQ.get(self.freq)) is None:
            raise ValueError(f"Unsupported frequency in rrule: {self.freq}")

        byweekday: list[rrule.weekday] | None = None
        if self.by_weekday:
            byweekday = [weekday.as_rrule_weekday() for weekday in self.by_weekday]

        # `is_dateutil_expandable` rejects leap months, so this drops nothing.
        bymonth = [month for month in self.by_month if isinstance(month, int)]

        wkst = None
        if self.wkst:
            wkst = RRULE_WEEKDAY[self.wkst]

        return rrule.rrule(
            freq=freq,
            dtstart=dtstart,
            interval=self.interval,
            count=self.count,
            until=self.until,
            byweekday=byweekday,
            bymonthday=self.by_month_day if self.by_month_day else None,
            bymonth=bymonth or None,
            bysetpos=self.by_setpos or None,
            byhour=self.by_hour if self.by_hour else None,
            byminute=self.by_minute if self.by_minute else None,
            bysecond=self.by_second if self.by_second else None,
            byyearday=self.by_year_day if self.by_year_day else None,
            byweekno=self.by_week_no if self.by_week_no else None,
            wkst=wkst,
            cache=True,
        )

    def as_rrule_str(self) -> str:
        """Return the Recur instance as an RRULE string."""
        return self._as_rrule_str(
            self.model_dump(by_alias=True, exclude_none=True, exclude_defaults=True)
        )

    @classmethod
    def from_rrule(cls, rrule_str: str) -> Recur:
        """Create a Recur object from an RRULE string."""
        return Recur.model_validate(cls.__parse_property_value__(rrule_str))

    model_config = ConfigDict(
        validate_assignment=True, populate_by_name=True, extra="allow"
    )

    @field_serializer("*")
    def _serialize_fields(self, value: Any, info: FieldSerializationInfo) -> Any:
        """Serialize fields using registered ICS property encoders."""
        # RFC 5545 §3.3.10 requires timezone-aware UNTIL values to be UTC ('Z').
        # Normalize before DateTimeEncoder runs so ICS and RRULE serialization
        # never emit a {VALUE, TZID} dict.
        if (
            info.context
            and info.context.get("ics")
            and info.field_name == "until"
            and isinstance(value, datetime.datetime)
            and value.tzinfo is not None
        ):
            value = to_utc(value)
        return serialize_field(self, value, info)

    @classmethod
    def _as_rrule_str(cls, data: dict[str, Any]) -> str:
        """Encode the recurrence rule in ICS format."""
        result = []
        for key, value in data.items():
            # Need to encode based on field type also using json encoders
            if key == "bymonth":
                value = ",".join(
                    str(MonthValue(**val) if isinstance(val, dict) else val)
                    for val in value
                )
            elif key in _INT_LIST_BY_FIELDS:
                if not value:
                    continue
                value = ",".join([str(val) for val in value])
            elif key == "byday":
                values = []
                for weekday_value in value:
                    if isinstance(weekday_value, dict):
                        weekday_value = WeekdayValue(**weekday_value)
                    values.append(str(weekday_value))
                value = ",".join(values)
            elif isinstance(value, datetime.datetime):
                if value.tzinfo is not None:
                    value = to_utc(value)
                value = DateTimeEncoder.__encode_property_json__(value)
            elif isinstance(value, datetime.date):
                value = DateEncoder.__encode_property_json__(value)
            elif isinstance(value, enum.Enum):
                value = value.value
            elif key == "interval" and value == 1:
                # Filter not None default value
                continue
            if not value:
                continue
            result.append(f"{key.upper()}={value}")
        return ";".join(result)

    @classmethod
    def __encode_property__(cls, value: Recur) -> ParsedProperty:
        """Encode the recurrence rule in ICS format."""
        return ParsedProperty(name="", value=value.as_rrule_str())

    @classmethod
    def __parse_property_value__(  # pylint: disable=too-many-branches
        cls, prop: Any
    ) -> RecurInputDict:
        """Parse the recurrence rule text as a dictionary as Pydantic input.
        An input rule like 'FREQ=YEARLY;BYMONTH=4' is converted
        into dictionary.
        """
        if isinstance(prop, str):
            raw_value = prop
        elif not isinstance(prop, ParsedProperty):
            raise ValueError(f"Expected recurrence rule as ParsedProperty: {prop}")
        else:
            raw_value = prop.value
        result: RecurInputDict = {}
        for part in raw_value.split(";"):
            if "=" not in part:
                raise ValueError(
                    f"Recurrence rule had unexpected format missing '=': {raw_value}"
                )
            key, part_value = part.split("=", 1)
            key = key.lower()
            if key == "until":
                new_value: datetime.datetime | datetime.date | None
                try:
                    new_value = DateTimeEncoder.__parse_property_value__(
                        ParsedProperty(name="ignored", value=part_value)
                    )
                except ValueError:
                    new_value = DateEncoder.__parse_property_value__(
                        ParsedProperty(name="ignored", value=part_value)
                    )
                result[key] = new_value
            elif key in _INT_LIST_BY_FIELDS:
                result[key] = part_value.split(",")
            elif key == "byday":
                # Build inputs for WeekdayValue dataclass
                results: list[dict[str, str]] = []
                for weekday_str in part_value.split(","):
                    if not (match := WEEKDAY_REGEX.fullmatch(weekday_str)):
                        raise ValueError(
                            f"Expected value to match BYDAY pattern: {weekday_str}"
                        )
                    occurrence, weekday = match.groups()
                    weekday_result = {"weekday": weekday}
                    if occurrence:
                        weekday_result["occurrence"] = occurrence
                    results.append(weekday_result)
                result[key] = results
            else:
                result[key] = part_value
        return result
