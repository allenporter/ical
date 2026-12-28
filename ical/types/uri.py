"""Library for parsing and encoding URI values."""

from __future__ import annotations

import re
from typing import Annotated, Any, Self
from urllib.parse import urlparse

from pydantic import AfterValidator, GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

from ical.parsing.property import ParsedProperty, RE_CONTROL_CHARS

from .data_types import DATA_TYPE

# RFC 3986 §3.1 scheme followed by a non-empty, whitespace-free body.
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$")


def has_valid_uri_scheme(value: str) -> bool:
    """Return whether `value` begins with a valid RFC 3986 URI scheme and has no whitespace."""
    return _URI_SCHEME_RE.fullmatch(value) is not None


@DATA_TYPE.register("URI")
class Uri(str):
    """A value type for a property that contains a uniform resource identifier."""

    @classmethod
    def __parse_property_value__(cls, value: ParsedProperty | str) -> Self:
        """Parse a URI value."""
        if isinstance(value, ParsedProperty):
            value = value.value
        if RE_CONTROL_CHARS.search(value):
            raise ValueError(f"URI must not contain control characters: {value!r}")
        urlparse(value)
        return cls(value)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_before_validator_function(
            cls.__parse_property_value__, handler(source_type)
        )


def _validate_strict_uri(value: Uri) -> Uri:
    """Require a valid RFC 3986 URI with a scheme and no whitespace."""
    if not has_valid_uri_scheme(value):
        raise ValueError(f"Expected a valid URI with scheme, got {value!r}")
    return value


StrictUri = Annotated[Uri, AfterValidator(_validate_strict_uri)]
