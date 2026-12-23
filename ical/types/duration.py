"""Library for parsing and encoding DURATION values."""

import datetime
import logging
import re

from ical.parse_context import get_parse_context
from ical.parsing.property import ParsedProperty

from .data_types import DATA_TYPE

_LOGGER = logging.getLogger(__name__)

DATE_PART = r"(\d+)D"
TIME_PART = r"T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?"
DATETIME_PART = f"(?:{DATE_PART})?(?:{TIME_PART})?"
WEEKS_PART = r"(?:(\d+)W)?"
DURATION_REGEX = re.compile(f"([-+]?)P(?:{WEEKS_PART}{DATETIME_PART})$")

COMPAT_DATE_PART = r"(?:-?(\d+))D"
COMPAT_TIME_PART = r"(?:T)?(?:-?(\d+)H)?(?:-?(\d+)M)?(?:-?(\d+)S)?"
COMPAT_DATETIME_PART = f"(?:{COMPAT_DATE_PART})?(?:{COMPAT_TIME_PART})?"
COMPAT_WEEKS_PART = r"(?:-?(\d+)W)?"
COMPAT_DURATION_REGEX = re.compile(
    f"([-+]?)P(?:{COMPAT_WEEKS_PART}{COMPAT_DATETIME_PART})$"
)


@DATA_TYPE.register("DURATION")
class DurationEncoder:
    """Class that can encode DURATION values."""

    @classmethod
    def __property_type__(cls) -> type:
        return datetime.timedelta

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> datetime.timedelta:
        """Parse an RFC 5545 DURATION value into a datetime.timedelta.

        Accepts exact legacy bare ``"P"`` (emitted for zero durations by
        ``ical <= 14.3.1``) as ``datetime.timedelta(0)`` with a warning.
        """
        if not isinstance(prop, ParsedProperty):
            raise ValueError(f"Expected ParsedProperty but was {prop}")
        if prop.value == "P":
            # ical <= 14.3.1 serialized datetime.timedelta(0) as bare "P" (#702).
            # Accept it by default with a warning so persisted .ics files written
            # by older versions continue to load, while re-serializing as "PT0S".
            _LOGGER.warning(
                "Accepting legacy bare 'P' duration as PT0S (emitted by ical <= 14.3.1); "
                "re-serialize to update it"
            )
            return datetime.timedelta(0)
        compat_enabled = get_parse_context().compat.duration
        match = DURATION_REGEX.fullmatch(prop.value)
        if not match and compat_enabled:
            match = COMPAT_DURATION_REGEX.fullmatch(prop.value)
        if not match:
            raise ValueError(f"Expected value to match DURATION pattern: {prop.value}")
        sign, weeks, days, hours, minutes, seconds = match.groups()
        # In compat mode, tolerate a trailing 'T' after a date part (e.g. -P1DT)
        # and repeated '-' signs on components of a negative duration (e.g.
        # -P0DT-8H-30M), but reject -P, +P, PT, -PT, +PT, or '-' inside a
        # positive duration (exact legacy bare 'P' is handled above).
        if (
            not any((weeks, days, hours, minutes, seconds))
            or (
                not compat_enabled
                and "T" in prop.value
                and not any((hours, minutes, seconds))
            )
            or (sign != "-" and "-" in prop.value[1:])
        ):
            raise ValueError(f"Expected value to match DURATION pattern: {prop.value}")
        try:
            result: datetime.timedelta = datetime.timedelta(
                weeks=int(weeks or 0),
                days=int(days or 0),
                hours=int(hours or 0),
                minutes=int(minutes or 0),
                seconds=int(seconds or 0),
            )
            if sign == "-":
                result = -result
        except OverflowError as err:
            raise ValueError(f"Duration value out of range: {prop.value}") from err
        return result

    @classmethod
    def __encode_property_json__(cls, duration: datetime.timedelta) -> str:
        """Serialize a time delta as a DURATION ICS value."""
        if duration == datetime.timedelta(0):
            return "PT0S"
        parts = []
        if duration < datetime.timedelta(days=0):
            parts.append("-")
            duration = -duration
        parts.append("P")
        days = duration.days
        # RFC 5545 §3.3.6: dur-week cannot be combined with dur-date / dur-time.
        if days > 0 and days % 7 == 0 and duration.seconds == 0:
            parts.append(f"{days // 7}W")
            return "".join(parts)
        if days > 0:
            parts.append(f"{days}D")
        if duration.seconds != 0:
            parts.append("T")
            seconds = duration.seconds
            hours = int(seconds / 3600)
            seconds %= 3600
            if hours != 0:
                parts.append(f"{hours}H")
            minutes = int(seconds / 60)
            seconds %= 60
            if minutes != 0:
                parts.append(f"{minutes}M")
            if seconds != 0:
                parts.append(f"{seconds}S")
        return "".join(parts)
