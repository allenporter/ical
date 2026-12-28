"""Library for parsing TEXT values."""

import re

from ical.parse_context import get_parse_context
from ical.parsing.property import ParsedProperty, RE_CONTROL_CHARS

from .data_types import DATA_TYPE

# Match backslashes in pairs before checking for a trailing, unpaired one.
_UNESCAPE_RE = re.compile(r"\\(.?)", re.DOTALL)
_UNESCAPE_MAP = {
    "\\": "\\",
    ";": ";",
    ",": ",",
    "N": "\n",
    "n": "\n",
}
ESCAPE_CHAR = {
    "\\": "\\\\",
    ";": "\\;",
    ",": "\\,",
    "\n": "\\n",
}


def _unescape(match: re.Match[str]) -> str:
    """Decode a TEXT escape or preserve it literally in lenient mode."""
    if (value := _UNESCAPE_MAP.get(match[1])) is not None:
        return value
    if get_parse_context().compat.allow_invalid_text_escapes:
        return match[0]
    raise ValueError("Invalid TEXT escape sequence")


@DATA_TYPE.register("TEXT")
class TextEncoder:
    """Encode an rfc5545 TEXT value."""

    @classmethod
    def __property_type__(cls) -> type:
        return str

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> str:
        """Parse a rfc5545 into a text value."""
        return _UNESCAPE_RE.sub(_unescape, prop.value)

    @classmethod
    def __encode_property__(cls, value: str) -> ParsedProperty:
        """Serialize text as an ICS value."""
        for key, vin in ESCAPE_CHAR.items():
            if key not in value:
                continue
            value = value.replace(key, vin)
        value = RE_CONTROL_CHARS.sub("", value)
        return ParsedProperty(name="", value=value)
