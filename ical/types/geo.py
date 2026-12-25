"""Library for parsing and encoding GEO values."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from ical.parsing.property import ParsedProperty

from .data_types import DATA_TYPE

_FLOAT_RE = re.compile(r"^[+-]?[0-9]+(?:\.[0-9]+)?$")


def _format_geo_float(coord: float) -> str:
    """Format a coordinate without scientific notation for RFC 5545 §3.3.7."""
    text = str(coord)
    if "e" not in text and "E" not in text:
        return text
    return format(Decimal(text), "f")


@DATA_TYPE.register("GEO")
@dataclass
class Geo:
    """Information related to the global position for an activity."""

    lat: float
    lng: float

    def __post_init__(self) -> None:
        """Validate latitude and longitude coordinate bounds."""
        if not (-90.0 <= self.lat <= 90.0):
            raise ValueError(f"GEO latitude out of range [-90, 90]: {self.lat}")
        if not (-180.0 <= self.lng <= 180.0):
            raise ValueError(f"GEO longitude out of range [-180, 180]: {self.lng}")

    @classmethod
    def __parse_property_value__(cls, value: ParsedProperty) -> Geo:
        """Parse a rfc5545 lat long geo values."""
        # Parse raw wire text so escaped semicolons cannot act as field delimiters.
        parts = value.value.split(";", 2)
        if (
            len(parts) != 2
            or not _FLOAT_RE.fullmatch(parts[0])
            or not _FLOAT_RE.fullmatch(parts[1])
        ):
            raise ValueError(f"Value was not valid geo lat;long: {value}")
        return Geo(lat=float(parts[0]), lng=float(parts[1]))

    @classmethod
    def __encode_property_json__(cls, value: Geo) -> str:
        """Serialize as an ICS value."""
        return f"{_format_geo_float(value.lat)};{_format_geo_float(value.lng)}"

    @classmethod
    def __encode_property__(cls, value: Geo) -> ParsedProperty:
        """Encode a Geo value as a ParsedProperty."""
        return ParsedProperty(name="", value=cls.__encode_property_json__(value))
