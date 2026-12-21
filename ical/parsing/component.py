"""Library for handling rfc5545 components.

An iCalendar object consists of one or more components, that may have
properties or sub-components. An example of a component might be the
calendar itself, an event, a to-do, a journal entry, timezone info, etc.

Components created here have no semantic meaning, but hold all the
data needed to interpret based on the type (e.g. by a pydantic model)
"""

from __future__ import annotations

import re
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


@dataclass(frozen=True)
class EncodeOptions:
    """Options controlling RFC 5545 ICS serialization.

    Attributes:
        crlf: When `True`, emit RFC 5545 §3.1 CRLF (`\\r\\n`) line endings,
            including a trailing CRLF on non-empty streams produced by
            `encode_content`.
    """

    crlf: bool = False

    @property
    def sep(self) -> str:
        """Return the line delimiter string (`\\r\\n` or `\\n`)."""
        return "\r\n" if self.crlf else "\n"


_DEFAULT_ENCODE_OPTIONS = EncodeOptions()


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

    def ics(self, *, options: EncodeOptions | None = None) -> str:
        """Encode a component as rfc5545 text.

        When `options.crlf` is `True`, joins lines with CRLF (`\\r\\n`) without
        a trailing line break (trailing CRLF is appended at stream level by
        `encode_content`).
        """
        opts = options or _DEFAULT_ENCODE_OPTIONS
        contentlines = []
        name = self.name.upper()
        contentlines.append(f"{ATTR_BEGIN}:{name}")
        for prop in self.properties:
            line = prop.ics()
            if line.isascii() and len(line) <= FOLD_LEN:
                contentlines.append(line)
            else:
                contentlines.extend(_fold(line))
        contentlines.extend(
            [component.ics(options=opts) for component in self.components]
        )
        contentlines.append(f"{ATTR_END}:{name}")
        return opts.sep.join(contentlines)


_FOLD_CONTINUATION_LEN = FOLD_LEN - len(FOLD_INDENT.encode("utf-8"))


def _fold(contentline: str) -> list[str]:
    """Fold a content line to RFC 5545 §3.1 75-octet physical lines."""
    raw = contentline.encode("utf-8")
    if len(raw) <= FOLD_LEN:
        return [contentline]
    lines: list[str] = []
    pos = 0
    limit = FOLD_LEN
    prefix = ""
    while pos < len(raw):
        end = min(pos + limit, len(raw))
        # Backtrack past UTF-8 continuation bytes (10xxxxxx) to a code-point boundary.
        while end < len(raw) and (raw[end] & 0xC0) == 0x80:
            end -= 1
        lines.append(f"{prefix}{raw[pos:end].decode('utf-8')}")
        pos = end
        prefix = FOLD_INDENT
        limit = _FOLD_CONTINUATION_LEN
    return lines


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


def encode_content(
    components: list[ParsedComponent], *, options: EncodeOptions | None = None
) -> str:
    """Encode a set of parsed properties into content.

    When `options.crlf` is `True`, lines are delimited with RFC 5545 §3.1 CRLF
    (`\\r\\n`), including a trailing CRLF on non-empty streams.
    """
    opts = options or _DEFAULT_ENCODE_OPTIONS
    encoded = opts.sep.join([component.ics(options=opts) for component in components])
    if opts.crlf and encoded:
        return f"{encoded}{opts.sep}"
    return encoded


def unfolded_lines(content: str) -> Generator[str, None, None]:
    """Read content and unfold lines."""
    content = FOLD_RE.sub("", content)
    yield from LINES_RE.split(content)
