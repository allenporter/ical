"""Library for parsing and encoding PERIOD values."""

import dataclasses
import datetime
import logging
import re
from typing import Any, Self

from pydantic import (
    ConfigDict,
    Field,
    SerializationInfo,
    field_serializer,
    model_validator,
)

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.util import (
    disambiguate_fall_back_end,
    elapsed_duration,
    is_ambiguous_fold1,
)

from .const import ExtensibleEnum
from .data_types import (
    DATA_TYPE,
    PropertyModel,
    encode_model_property_params,
    serialize_field,
)
from .date_time import DateTimeEncoder, encode_datetime_property
from .duration import DurationEncoder, add_duration
from .parsing import parse_parameter_values

_LOGGER = logging.getLogger(__name__)
_PERIOD_VALUE_FIELDS = frozenset({"start", "end", "duration"})
_FBTYPE_TOKEN_RE = re.compile(r"^[A-Za-z0-9-]+$")


@DATA_TYPE.register("FBTYPE")
class FreeBusyType(ExtensibleEnum):
    """Specifies the free/busy time type."""

    FREE = "FREE"
    """The time interval is free for scheduling."""

    BUSY = "BUSY"
    """One or more events have been scheduled for the interval."""

    BUSY_UNAVAILABLE = "BUSY-UNAVAILABLE"
    """The interval can not be scheduled."""

    BUSY_TENTATIVE = "BUSY-TENTATIVE"
    """One or more events have been tentatively scheduled for the interval."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Accept valid RFC 5545 iana-token/x-name values and reject malformed tokens."""
        if not isinstance(value, str) or not _FBTYPE_TOKEN_RE.fullmatch(value):
            return None
        return super()._missing_(value)

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> Self:
        """Parse value into enum."""
        return cls(prop.value)


@DATA_TYPE.register("PERIOD", parse_order=3)
class Period(PropertyModel):
    """A value with a precise period of time."""

    start: datetime.datetime
    """Start of the period of time."""

    end: datetime.datetime | None = None
    """End of the period of the time (duration is implicit)."""

    duration: datetime.timedelta | None = None
    """Duration of the period of time (end time is implicit)."""

    # Context specific property parameters
    free_busy_type: FreeBusyType | None = Field(alias="FBTYPE", default=None)
    """Specifies the free or busy time type."""

    _parse_parameter_values = model_validator(mode="before")(parse_parameter_values)

    @property
    def end_value(self) -> datetime.datetime:
        """A computed end value based on either end or duration."""
        return self.end_value_in(None)

    def end_value_in(self, tzinfo: datetime.tzinfo | None = None) -> datetime.datetime:
        """Compute the period end, anchoring a floating start in `tzinfo` if given."""
        if self.end is not None:
            return self.end
        if self.duration is None:
            raise ValueError("Invalid period missing both end and duration")
        return add_duration(self.start, self.duration, tzinfo)

    @model_validator(mode="after")
    def _validate_period(self) -> Self:
        """Validate period start, end, and duration fields."""
        if self.end is None and self.duration is None:
            raise ValueError("Invalid period missing both end and duration")
        if self.end is not None and self.duration is not None:
            raise ValueError("Invalid period cannot specify both end and duration")
        if self.end is not None:
            if (self.start.tzinfo is None) != (self.end.tzinfo is None):
                raise ValueError(
                    "Period start and end must both be timezone-aware or both be naive"
                )
            if self.start.tzinfo is not None and str(self.start.tzinfo) != str(
                self.end.tzinfo
            ):
                raise ValueError(
                    f"Period start and end must have the same timezone: {self.start.tzinfo} != {self.end.tzinfo}"
                )
            if (
                fixed_end := disambiguate_fall_back_end(self.start, self.end)
            ) is not self.end:
                self.end = fixed_end
            if elapsed_duration(self.start, self.end) <= datetime.timedelta(0):
                raise ValueError(
                    f"Period end must be later than start: {self.start} >= {self.end}"
                )
        if self.duration is not None and self.duration <= datetime.timedelta(0):
            raise ValueError(f"Period duration must be positive: {self.duration}")
        return self

    @model_validator(mode="before")
    @classmethod
    def parse_period_fields(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Parse an RFC 5545 PERIOD value."""
        if not isinstance(values, dict):
            return values
        if not (value := values.pop("value", None)):
            return values
        parts = value.split("/")
        if len(parts) != 2:
            raise ValueError(f"Period did not have two time values: {value}")
        params = values.get("params")
        if (
            params
            and isinstance(params, list)
            and all(isinstance(p, dict) for p in params)
        ):
            params = [
                ParsedPropertyParameter(name=p["name"], values=p["values"])
                for p in params
            ]
        prop_name = values.get("name", "ignored")
        try:
            start = DateTimeEncoder.__parse_property_value__(
                ParsedProperty(name=prop_name, value=parts[0], params=params)
            )
        except ValueError as err:
            _LOGGER.debug("Failed to parse start date as date time: %s", parts[0])
            raise err
        values["start"] = start
        try:
            end = DateTimeEncoder.__parse_property_value__(
                ParsedProperty(name=prop_name, value=parts[1], params=params)
            )
        except ValueError:
            pass
        else:
            values["end"] = end
            return values
        try:
            duration = DurationEncoder.__parse_property_value__(
                ParsedProperty(name="ignored", value=parts[1])
            )
        except ValueError as err:
            raise err
        values["duration"] = duration
        return values

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> dict[str, Any]:
        """Convert the property into a dictionary for pydantic model."""
        if "/" not in prop.value:
            raise ValueError(f"Value does not contain a solidus: {prop.value}")
        return dataclasses.asdict(prop)

    @classmethod
    def __encode_property__(cls, value: Any) -> ParsedProperty | None:
        """Encode a Period into a ParsedProperty."""
        if not isinstance(value, cls):
            return None
        start = value.start
        if start is None:
            raise ValueError(f"Invalid period object missing start: {value}")
        end = value.end
        duration = value.duration
        if end is not None:
            # Validate timezone compatibility before coercing ambiguous fold=1
            # endpoints to UTC, so mismatched zones never collapse into UTC.
            if (
                (start.tzinfo is None) != (end.tzinfo is None)
                or (start.tzinfo is not None and str(start.tzinfo) != str(end.tzinfo))
                or (start.tzinfo == datetime.UTC) != (end.tzinfo == datetime.UTC)
            ):
                raise ValueError(
                    f"Period start and end have mismatched timezones: {start!r} vs {end!r}"
                )
            if is_ambiguous_fold1(start) or is_ambiguous_fold1(end):
                start = start.astimezone(datetime.UTC)
                end = end.astimezone(datetime.UTC)
            start_prop = encode_datetime_property(start)
            end_prop = encode_datetime_property(end)
            encoded_value = f"{start_prop.value}/{end_prop.value}"
        elif duration is not None:
            start_prop = encode_datetime_property(start)
            encoded_value = f"{start_prop.value}/{DurationEncoder.__encode_property_json__(duration)}"
        else:
            raise ValueError(f"Invalid period missing both end and duration: {value}")

        params = encode_model_property_params(value, exclude=_PERIOD_VALUE_FIELDS) or []
        if start_prop.params:
            params.extend(start_prop.params)
        return ParsedProperty(
            name="",
            value=encoded_value,
            params=params or None,
        )

    model_config = ConfigDict(populate_by_name=True)

    @field_serializer("*")
    def _serialize_fields(self, value: Any, info: SerializationInfo) -> Any:
        """Serialize fields using registered ICS property encoders."""
        # DateTimeEncoder serializes an ambiguous fold=1 datetime as UTC ('Z')
        # because RFC 5545 TZID syntax cannot represent fold=1. Since a PERIOD
        # shares one TZID across start/end, coerce both endpoints to UTC during
        # ICS encoding so they stay timezone-consistent and round-trip losslessly.
        if (
            info.context
            and info.context.get("ics")
            and isinstance(value, datetime.datetime)
            and self.end is not None
            and (is_ambiguous_fold1(self.start) or is_ambiguous_fold1(self.end))
        ):
            value = value.astimezone(datetime.UTC)
        return serialize_field(self, value, info)
