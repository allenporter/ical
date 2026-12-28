"""Library for parsing TEXT values."""

import re


from ical.parsing.property import ParsedProperty, RE_CONTROL_CHARS

from .data_types import DATA_TYPE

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


def _unescape_match(match: re.Match[str]) -> str:
    """Decode a valid RFC 5545 TEXT escape sequence or reject invalid ones."""
    escaped = match.group(1)
    if (decoded := _UNESCAPE_MAP.get(escaped)) is not None:
        return decoded
    if not escaped:
        raise ValueError("Invalid trailing backslash in TEXT value")
    raise ValueError(f"Invalid escape sequence '\\{escaped}' in TEXT value")


@DATA_TYPE.register("TEXT")
class TextEncoder:
    """Encode an rfc5545 TEXT value."""

    @classmethod
    def __property_type__(cls) -> type:
        return str

    @classmethod
    def __parse_property_value__(cls, prop: ParsedProperty) -> str:
        """Parse an RFC 5545 TEXT property value."""
        if "\\" not in prop.value:
            return prop.value
        return _UNESCAPE_RE.sub(_unescape_match, prop.value)

    @classmethod
    def __encode_property__(cls, value: str) -> ParsedProperty:
        """Serialize text as an ICS value."""
        for key, vin in ESCAPE_CHAR.items():
            if key not in value:
                continue
            value = value.replace(key, vin)
        value = RE_CONTROL_CHARS.sub("", value)
        return ParsedProperty(name="", value=value)
