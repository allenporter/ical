"""Library for handling rfc5545 components.

An iCalendar object consists of one or more components, that may have
properties or sub-components. An example of a component might be the
calendar itself, an event, a to-do, a journal entry, timezone info, etc.

Components created here have no semantic meaning, but hold all the
data needed to interpret based on the type (e.g. by a pydantic model)
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from collections.abc import Generator

from ical.exceptions import CalendarParseError

from .const import (
    ATTR_BEGIN,
    ATTR_END,
    FOLD,
    FOLD_INDENT,
    FOLD_LEN,
    ATTR_BEGIN_LOWER,
    ATTR_END_LOWER,
)
from .property import ParsedProperty, parse_contentlines

FOLD_RE = re.compile(FOLD, flags=re.MULTILINE)
LINES_RE = re.compile(r"\r?\n")


@dataclass
class ParsedComponent:
    """An rfc5545 component."""

    name: str
    properties: list[ParsedProperty] = field(default_factory=list)
    components: list[ParsedComponent] = field(default_factory=list)

    def as_dict(self) -> dict[str, str | list[ParsedProperty | dict]]:
        """Convert the component into a pydantic parseable dictionary."""
        result: dict[str, list[ParsedProperty | dict]] = {}
        for prop in self.properties:
            result.setdefault(prop.name, [])
            result[prop.name].append(prop)
        for component in self.components:
            result.setdefault(component.name, [])
            result[component.name].append(component.as_dict())
        return {
            "name": self.name,
            **result,
        }

    def ics(self) -> str:
        """Encode a component as rfc5545 text."""
        contentlines = []
        name = self.name.upper()
        contentlines.append(f"{ATTR_BEGIN}:{name}")
        for prop in self.properties:
            line = prop.ics()
            if (
                line.isascii()
                and len(line) <= FOLD_LEN
                and "\n" not in line
                and "\r" not in line
            ):
                contentlines.append(line)
            else:
                contentlines.extend(_fold(line))
        contentlines.extend([component.ics() for component in self.components])
        contentlines.append(f"{ATTR_END}:{name}")
        return "\n".join(contentlines)


_FOLD_WRAPPER = textwrap.TextWrapper(
    width=FOLD_LEN,
    subsequent_indent=FOLD_INDENT,
    drop_whitespace=False,
    replace_whitespace=False,
    expand_tabs=False,
    break_on_hyphens=False,
)


_FOLD_CONTINUATION_LEN = FOLD_LEN - len(FOLD_INDENT.encode("utf-8"))


def _utf8_char_octets(ch: str) -> int:
    """Return the UTF-8 byte length of a single Unicode code point."""
    cp = ord(ch)
    if cp < 0x80:
        return 1
    if cp < 0x800:
        return 2
    if cp < 0x10000:
        return 3
    return 4


def _fold_utf8(contentline: str) -> list[str]:
    """Fold a non-ASCII content line to RFC 5545 §3.1 75-octet UTF-8 chunks.

    Splits only on Unicode code-point boundaries so multi-byte sequences are
    never cut across folded physical lines.
    """
    lines: list[str] = []
    prefix = ""
    limit = FOLD_LEN
    start = 0
    chunk_octets = 0
    for idx, ch in enumerate(contentline):
        char_octets = _utf8_char_octets(ch)
        if chunk_octets + char_octets > limit:
            lines.append(f"{prefix}{contentline[start:idx]}")
            prefix = FOLD_INDENT
            limit = _FOLD_CONTINUATION_LEN
            start = idx
            chunk_octets = char_octets
        else:
            chunk_octets += char_octets
    lines.append(f"{prefix}{contentline[start:]}")
    return lines


def _fold(contentline: str) -> list[str]:
    if contentline.isascii():
        return _FOLD_WRAPPER.wrap(contentline)
    if len(contentline.encode("utf-8")) <= FOLD_LEN:
        return [contentline]
    return _fold_utf8(contentline)


def parse_content(content: str) -> list[ParsedComponent]:
    """Parse content into raw properties.

    This includes all necessary unfolding of long lines into full properties.

    This is fairly straight forward in that it walks through each line and uses
    a stack to associate properties with the current object. This does the absolute
    minimum possible parsing into a dictionary of objects to get the right structure.
    All the more detailed parsing of the objects is handled by pydantic, elsewhere.
    """
    lines = unfolded_lines(content)
    properties = parse_contentlines(lines)

    stack: list[ParsedComponent] = [ParsedComponent(name="stream")]
    for prop in properties:
        if prop.name == ATTR_BEGIN_LOWER:
            stack.append(ParsedComponent(name=prop.value.lower()))
        elif prop.name == ATTR_END_LOWER:
            if len(stack) <= 1:
                raise CalendarParseError(
                    "Calendar contents are not valid ICS format, see the detailed_error for more information",
                    detailed_error=f"Unexpected '{prop.ics()}' without matching BEGIN",
                )
            component = stack.pop()
            if prop.value.lower() != component.name:
                raise CalendarParseError(
                    "Calendar contents are not valid ICS format, see the detailed_error for more information",
                    detailed_error=f"Unexpected '{prop}', expected {ATTR_END}:{component.name}",
                )
            stack[-1].components.append(component)
        else:
            stack[-1].properties.append(prop)

    if len(stack) > 1:
        raise CalendarParseError(
            "Calendar contents are not valid ICS format, see the detailed_error for more information",
            detailed_error=f"Unexpected end of input, missing {ATTR_END}:{stack[-1].name.upper()}",
        )

    return stack[0].components


def encode_content(components: list[ParsedComponent]) -> str:
    """Encode a set of parsed properties into content."""
    return "\n".join([component.ics() for component in components])


def unfolded_lines(content: str) -> Generator[str, None, None]:
    """Read content and unfold lines."""
    content = FOLD_RE.sub("", content)
    yield from LINES_RE.split(content)
