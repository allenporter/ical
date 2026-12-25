"""Implementation of the REQUEST-STATUS property."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter

from .data_types import DATA_TYPE, _split_unescaped
from .text import TextEncoder

# RFC 5545 §3.8.8.3: ASCII digits only (`1*DIGIT 1*2("." 1*DIGIT)`).
_STATCODE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,2}$")


@dataclass
@DATA_TYPE.register()
class RequestStatus:
    """Status code returned for a scheduling request."""

    statcode: str
    statdesc: str
    exdata: str | None = None
    language: str | None = None

    def __post_init__(self) -> None:
        """Validate statcode hierarchy and non-empty text/language fields."""
        if not _STATCODE_RE.fullmatch(self.statcode):
            raise ValueError(f"Invalid REQUEST-STATUS statcode: {self.statcode!r}")
        if not self.statdesc.strip():
            raise ValueError("REQUEST-STATUS statdesc must not be empty")
        if self.exdata is not None and not self.exdata.strip():
            raise ValueError("REQUEST-STATUS exdata must not be empty when present")
        if self.language is not None and not self.language.strip():
            raise ValueError("REQUEST-STATUS language must not be empty when present")

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> RequestStatus:
        """Parse a rfc5545 request status value."""
        parts = _split_unescaped(prop.value, ";")
        if len(parts) < 2 or len(parts) > 3:
            raise ValueError(f"Value was not valid Request Status: {prop}")
        lang_count = sum(1 for p in (prop.params or ()) if p.name.upper() == "LANGUAGE")
        if lang_count > 1:
            raise ValueError(
                f"REQUEST-STATUS must not specify LANGUAGE more than once: {prop}"
            )
        statdesc = TextEncoder.__parse_property_value__(
            ParsedProperty(name=prop.name, value=parts[1])
        )
        exdata: str | None = None
        if len(parts) == 3:
            exdata = TextEncoder.__parse_property_value__(
                ParsedProperty(name=prop.name, value=parts[2])
            )
        return RequestStatus(
            statcode=parts[0],
            statdesc=statdesc,
            exdata=exdata,
            language=prop.get_parameter_value("LANGUAGE"),
        )

    @classmethod
    def __encode_property_json__(cls, value: RequestStatus) -> str:
        """Encoded RequestStatus as an ICS property."""
        statdesc = TextEncoder.__encode_property__(value.statdesc).value
        result = f"{value.statcode};{statdesc}"
        if value.exdata is not None:
            exdata = TextEncoder.__encode_property__(value.exdata).value
            result += f";{exdata}"
        return result

    @classmethod
    def __encode_property__(cls, value: RequestStatus) -> ParsedProperty:
        """Encode a RequestStatus value as a ParsedProperty."""
        params = (
            [ParsedPropertyParameter(name="LANGUAGE", values=[value.language])]
            if value.language is not None
            else None
        )
        return ParsedProperty(
            name="",
            value=cls.__encode_property_json__(value),
            params=params,
        )
