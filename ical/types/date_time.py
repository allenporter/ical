"""Library for parsing and encoding DATE-TIME types."""

from __future__ import annotations

import datetime
import logging
import re
from typing import Any

from ical.parse_context import get_parse_context
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.tzif import timezoneinfo
from ical.exceptions import ParameterValueError
from .data_types import DATA_TYPE

_LOGGER = logging.getLogger(__name__)


DATETIME_REGEX = re.compile(r"^([0-9]{8})T([0-9]{6})(Z)?$")
TZID = "TZID"
ATTR_VALUE = "VALUE"

# Properties whose floating DATE-TIME values are promoted by X-WR-TIMEZONE.
_X_WR_TIMEZONE_PROPERTIES = frozenset(
    {
        "dtstart",
        "dtend",
        "due",
        "exdate",
        "rdate",
        "recurrence-id",
    }
)


def parse_property_value(
    prop: ParsedProperty, allow_invalid_timezone: bool = False
) -> datetime.datetime:
    """Parse a rfc5545 into a datetime.datetime."""
    if not (match := DATETIME_REGEX.fullmatch(prop.value)):
        raise ValueError(f"Expected value to match DATE-TIME pattern: {prop.value}")

    # Example: TZID=America/New_York:19980119T020000
    ctx = get_parse_context()
    timezone: datetime.tzinfo | None = None
    if param := prop.get_parameter(TZID):
        if param.values and (value := param.values[0]):
            if (ctx_tz := ctx.tzinfos.get(value)) is not None:
                timezone = ctx_tz
            else:
                allow_invalid = bool(
                    allow_invalid_timezone or ctx.compat.allow_invalid_timezones
                )
                try:
                    timezone = timezoneinfo.resolve_tzinfo(
                        value,
                        allow_invalid=allow_invalid,
                        extended=bool(ctx.compat.extended_timezones),
                    )
                except timezoneinfo.TimezoneInfoError as err:
                    raise ParameterValueError(
                        f"Expected DATE-TIME TZID value '{value}' to be valid timezone"
                    ) from err
    elif match.group(3):  # Example: 19980119T070000Z
        timezone = datetime.UTC
    elif (
        ctx.default_tzinfo is not None
        and prop.name.lower() in _X_WR_TIMEZONE_PROPERTIES
    ):
        timezone = ctx.default_tzinfo

    # Example: 19980118T230000
    date_value = match.group(1)
    year = int(date_value[0:4])
    month = int(date_value[4:6])
    day = int(date_value[6:])
    time_value = match.group(2)
    hour = int(time_value[0:2])
    minute = int(time_value[2:4])
    second = int(time_value[4:6])

    result = datetime.datetime(year, month, day, hour, minute, second, tzinfo=timezone)
    _LOGGER.debug("DateTimeEncoder returned %s", result)
    return result


@DATA_TYPE.register("DATE-TIME", parse_order=2)
class DateTimeEncoder:
    """Class to handle encoding for a datetime.datetime."""

    @classmethod
    def __property_type__(cls) -> type:
        return datetime.datetime

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> datetime.datetime:
        """Parse a rfc5545 into a datetime.datetime."""
        return parse_property_value(prop, allow_invalid_timezone=False)

    @classmethod
    def __encode_property_json__(cls, value: datetime.datetime) -> str | dict[str, str]:
        """Encode an ICS value during json serialization."""
        if value.tzinfo is None:
            return value.strftime("%Y%m%dT%H%M%S")
        if value.tzinfo == datetime.UTC:
            return value.strftime("%Y%m%dT%H%M%SZ")
        # RFC 5545 §3.3.5 has no fold parameter: a TZID local time during a DST
        # fall-back repeat always decodes as fold=0. Encode ambiguous fold=1
        # datetimes as UTC so the instant survives ICS serialization losslessly.
        if (
            value.fold == 1
            and (offset := value.utcoffset()) is not None
            and value.replace(fold=0).utcoffset() != offset
        ):
            return value.astimezone(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        return {
            ATTR_VALUE: value.strftime("%Y%m%dT%H%M%S"),
            TZID: str(value.tzinfo),  # Timezone key
        }

    @classmethod
    def __encode_property__(cls, value: Any) -> ParsedProperty | None:
        """Encode a datetime.datetime into a ParsedProperty."""
        if not isinstance(value, datetime.datetime):
            return None
        return encode_datetime_property(value)


def encode_datetime_property(value: datetime.datetime) -> ParsedProperty:
    """Encode a datetime.datetime into a ParsedProperty."""
    encoded = DateTimeEncoder.__encode_property_json__(value)
    if isinstance(encoded, str):
        return ParsedProperty(name="", value=encoded)
    return ParsedProperty(
        name="",
        value=encoded[ATTR_VALUE],
        params=[ParsedPropertyParameter(name=TZID, values=[encoded[TZID]])],
    )
