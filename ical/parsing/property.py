"""Library for handling rfc5545 properties and parameters.

A property is the definition of an individual attribute describing a
calendar object or a calendar component. A property is also really
just a "contentline", however properties in this file are the
output of the parser and are provided in the context of where
they live on a component hierarchy (e.g. attached to a component,
or sub component).

This is a very simple parser that converts lines in an iCalendar file into a an object
structure with necessary relationships to interpret the meaning of the contentlines and
how the parts break down into properties and parameters. This library does not attempt
to interpret the meaning of the properties or types themselves.

For example, given a content line of:

  DUE;VALUE=DATE:20070501

This library would create a ParseResults object with this structure:

  ParsedProperty(
    name='due',
    value='20070501',
    params=[
        ParsedPropertyParameter(
            name='VALUE',
            values=['DATE']
        )
    ]
  }

Note: This specific example may be a bit confusing because one of the property parameters is named
"VALUE" which refers to the value type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Generator, Iterable, Sequence

from ical.exceptions import CalendarParseError


# Characters that should be encoded in quotes
_UNSAFE_CHAR_RE = re.compile(r"[,:;]")
RE_CONTROL_CHARS = re.compile("[\x00-\x08\x0a-\x1f\x7f]")
# Control characters plus lone UTF-16 surrogates rejected during parsing in one pass.
_RE_INVALID_CHARS = re.compile("[\x00-\x08\x0a-\x1f\x7f\ud800-\udfff]")
_RE_NAME = re.compile("[A-Z0-9-]+")
_NAME_DELIMITERS = (";", ":")
_PARAM_DELIMITERS = (",", ";", ":")
_QUOTE = '"'
# Caps total parameter values per property line to prevent O(N^2) scanning on
# pathological inputs while keeping the hot path free of regex overhead.
_MAX_PROPERTY_PARAM_VALUES = 1000


_DECODE_RE = re.compile(r"\^(.)")


def _decode_replace(match: re.Match) -> str:
    match match.group(1):
        case "n":
            return "\n"
        case "^":
            return "^"
        case "'":
            return '"'
        case _:
            return match.group(0)


def _decode_parameter_value(value: str) -> str:
    """Decode caret-escaped parameter values according to RFC 6868."""
    if "^" not in value:
        return value
    return _DECODE_RE.sub(_decode_replace, value)


def _encode_parameter_value(value: str) -> str:
    """Encode parameter values using caret escaping according to RFC 6868."""
    value = value.replace("^", "^^")
    value = value.replace("\r\n", "^n")
    value = value.replace("\r", "^n")
    value = value.replace("\n", "^n")
    value = value.replace('"', "^'")
    return RE_CONTROL_CHARS.sub("", value)


def _find_first(
    line: str, chars: Sequence[str], start: int | None = None
) -> int | None:
    """Find the earliest occurrence of any of the given characters in the line."""
    if not chars:
        raise ValueError("At least one character must be provided to search for.")
    earliest: int | None = None
    for char in chars:
        pos = line.find(char, start)
        if pos != -1 and (earliest is None or pos < earliest):
            earliest = pos
    return earliest


@dataclass
class ParsedPropertyParameter:
    """An rfc5545 property parameter."""

    name: str
    values: Sequence[str]


@dataclass
class ParsedProperty:
    """An rfc5545 property."""

    name: str
    value: str
    params: list[ParsedPropertyParameter] | None = None

    def get_parameter(self, name: str) -> ParsedPropertyParameter | None:
        """Return a single ParsedPropertyParameter with the specified name."""
        if not self.params:
            return None
        for param in self.params:
            if param.name.lower() != name.lower():
                continue
            return param
        return None

    def get_parameter_value(self, name: str) -> str | None:
        """Return the property parameter value."""
        if not (param := self.get_parameter(name)):
            return None
        if len(param.values) > 1:
            raise ValueError(
                f"Expected only a single parameter string value, got {param.values}"
            )
        if not param.values:
            return None
        return param.values[0]

    def ics(self) -> str:
        """Encode a ParsedProperty into the serialized format."""
        result = [self.name.upper()]
        if self.params:
            result.append(";")
            result_params = []
            for parameter in self.params:
                result_param_values = []
                for value in parameter.values:
                    # Encode value using RFC 6868 caret-escaping
                    encoded_value = _encode_parameter_value(value)

                    # Property parameters with values contain a colon, semicolon,
                    # or a comma character must be placed in quoted text
                    if _UNSAFE_CHAR_RE.search(encoded_value):
                        result_param_values.append(f'"{encoded_value}"')
                    else:
                        result_param_values.append(encoded_value)
                values = ",".join(result_param_values)
                result_params.append(f"{parameter.name.upper()}={values}")
            result.append(";".join(result_params))
        result.append(":")
        result.append(str(self.value))
        return "".join(result)

    @classmethod
    def from_ics(cls, contentline: str) -> ParsedProperty:
        """Decode a ParsedProperty from an rfc5545 iCalendar content line.

        Will raise a CalendarParseError on failure.
        """
        return _parse_line(contentline)


def _parse_param_value(line: str, pos: int, line_len: int) -> tuple[str, str, int]:
    """Parse one quoted or unquoted parameter value and its trailing delimiter."""
    if pos >= line_len:
        raise CalendarParseError(
            "Unexpected end of line. Expected parameter value or delimiter.",
            detailed_error=line,
        )
    if line[pos] == _QUOTE:
        if (end_quote_pos := line.find(_QUOTE, pos + 1)) == -1:
            raise CalendarParseError(
                "Unexpected end of line: unclosed quoted parameter value.",
                detailed_error=line,
            )
        param_value = line[pos + 1 : end_quote_pos]
        pos = end_quote_pos + 1
    else:
        if (end_pos := _find_first(line, _PARAM_DELIMITERS, pos)) is None:
            raise CalendarParseError(
                "Unexpected end of line: missing parameter value delimiter.",
                detailed_error=line,
            )
        param_value = line[pos:end_pos]
        pos = end_pos

    if pos >= line_len:
        # Quoted value ended right at EOL without a following delimiter.
        raise CalendarParseError(
            f"Unexpected end of line after parameter value '{param_value}'. Expected delimiter {_PARAM_DELIMITERS}.",
            detailed_error=line,
        )

    if (delimiter := line[pos]) not in _PARAM_DELIMITERS:
        raise CalendarParseError(
            f"Expected {_PARAM_DELIMITERS} after parameter value, got '{delimiter}'",
            detailed_error=line,
        )
    return param_value, delimiter, pos + 1


def _parse_params(line: str, pos: int) -> tuple[list[tuple[str, list[str]]], int]:
    """Parse semicolon-delimited property parameters up to the value colon."""
    line_len = len(line)
    raw_params: list[tuple[str, list[str]]] = []
    total_param_values = 0
    while pos < line_len:
        if (param_name_end_pos := line.find("=", pos)) == -1:
            raise CalendarParseError(
                f"Invalid parameter format: missing '=' after parameter name part '{line[pos:]}'",
                detailed_error=line,
            )
        param_name = line[pos:param_name_end_pos]
        pos = param_name_end_pos + 1

        param_values: list[str] = []
        delimiter = ","
        while delimiter == ",":
            total_param_values += 1
            if total_param_values > _MAX_PROPERTY_PARAM_VALUES:
                raise CalendarParseError(
                    f"Property exceeds maximum of {_MAX_PROPERTY_PARAM_VALUES} parameter values",
                    detailed_error=line,
                )
            param_value, delimiter, pos = _parse_param_value(line, pos, line_len)
            param_values.append(param_value)

        raw_params.append((param_name, param_values))

        if delimiter == ":":
            return raw_params, pos

    raise CalendarParseError(
        "Unexpected end of line: missing ':' value delimiter.",
        detailed_error=line,
    )


def _validate_and_decode_params(
    line: str, raw_params: list[tuple[str, list[str]]]
) -> list[ParsedPropertyParameter]:
    """Validate parameter names/values and decode RFC 6868 caret escapes."""
    params: list[ParsedPropertyParameter] = []
    for raw_name, raw_values in raw_params:
        param_name = raw_name.upper()
        if not _RE_NAME.fullmatch(param_name):
            raise CalendarParseError(
                f"Invalid parameter name '{param_name}'", detailed_error=line
            )
        decoded_values: list[str] = []
        for value in raw_values:
            if _QUOTE in value:
                raise CalendarParseError(
                    f"Parameter value '{value}' for parameter '{param_name}' is improperly quoted",
                    detailed_error=line,
                )
            if _RE_INVALID_CHARS.search(value):
                raise CalendarParseError(
                    f"Invalid parameter value '{value}' for parameter '{param_name}'",
                    detailed_error=line,
                )
            # Validate before RFC 6868 decoding so ^' (quote) and ^n (newline) are allowed.
            decoded_values.append(_decode_parameter_value(value))
        params.append(ParsedPropertyParameter(name=param_name, values=decoded_values))
    return params


def _parse_line(line: str) -> ParsedProperty:
    """Parse a single property line."""
    if (name_end_pos := _find_first(line, _NAME_DELIMITERS)) is None:
        raise CalendarParseError(
            f"Invalid property line, expected {_NAME_DELIMITERS} after property name",
            detailed_error=line,
        )
    property_name = line[0:name_end_pos]
    has_params = line[name_end_pos] == ";"
    pos = name_end_pos + 1

    raw_params: list[tuple[str, list[str]]] | None = None
    if has_params:
        raw_params, pos = _parse_params(line, pos)

    property_name = property_name.upper()
    if not _RE_NAME.fullmatch(property_name):
        raise CalendarParseError(
            f"Invalid property name '{property_name}'", detailed_error=line
        )
    params = _validate_and_decode_params(line, raw_params) if raw_params else None

    property_value = line[pos:]
    if _RE_INVALID_CHARS.search(property_value):
        raise CalendarParseError(
            f"Property value contains control characters: {property_value}",
            detailed_error=line,
        )

    return ParsedProperty(
        name=property_name.lower(),
        value=property_value,
        params=params,
    )


def parse_contentlines(
    contentlines: Iterable[str],
) -> Generator[ParsedProperty, None, None]:
    """Parse a contentlines into ParsedProperty objects."""
    for contentline in contentlines:
        if not contentline:
            continue
        try:
            yield ParsedProperty.from_ics(contentline)
        except CalendarParseError as err:
            detailed_error = str(err)
            if err.detailed_error:
                detailed_error = f"{detailed_error}: {err.detailed_error}"
            raise CalendarParseError(
                "Calendar contents are not valid ICS format, see the detailed_error for more information",
                detailed_error=detailed_error,
            ) from err
