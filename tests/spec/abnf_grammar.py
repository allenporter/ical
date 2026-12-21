"""Clean-room RFC 5545 Section 3.1 ABNF grammar and wire-format verifier.

Uses ONLY the Python standard library and dev-only ``pyparsing`` (zero imports
from ``ical``) so it serves as an independent specification oracle for:

1. Strict RFC 5545 Section 3.1 contentline ABNF parsing (``name``, ``param``,
   ``param-value``, ``quoted-string``, ``paramtext``, ``value``).
2. Wire-format compliance checks: CRLF (``\\r\\n``) line delimiters, 75-octet
   UTF-8 line folding, line unfolding, and balanced ``BEGIN``/``END`` component
   nesting.
3. Differential testing against ``ical.parsing.property.parse_contentlines``
   and round-trip verification of ``ical``'s serialized ``.ics`` output.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from functools import cache
from typing import Any

from pyparsing import (
    DelimitedList,
    Group,
    ParseException,
    ParserElement,
    Regex,
    Suppress,
    ZeroOrMore,
)

# RFC 5545 Section 3.1 line-folding maximum line length in UTF-8 octets
# (excluding the trailing CRLF).
RFC5545_MAX_LINE_OCTETS = 75

# RFC 6868 Section 3 circumflex-escaping pattern for parameter values.
_RFC6868_DECODE_RE = re.compile(r"\^(.)")


class WireViolationKind(enum.Enum):
    """Categories of RFC 5545 Section 3.1 wire-format violations."""

    LINE_ENDING_NOT_CRLF = "LINE_ENDING_NOT_CRLF"
    LINE_EXCEEDS_MAX_OCTETS = "LINE_EXCEEDS_MAX_OCTETS"
    ABNF_SYNTAX_ERROR = "ABNF_SYNTAX_ERROR"
    UNBALANCED_COMPONENT = "UNBALANCED_COMPONENT"


@dataclass(frozen=True)
class WireFormatViolation:
    """A single RFC 5545 Section 3.1 wire-format violation."""

    kind: WireViolationKind
    line_number: int
    detail: str


@dataclass(frozen=True)
class AbnfParameter:
    """A parsed RFC 5545 property parameter from the ABNF grammar."""

    name: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class AbnfProperty:
    """A parsed RFC 5545 content line from the ABNF grammar."""

    name: str
    value: str
    params: tuple[AbnfParameter, ...] = ()


def decode_rfc6868(value: str) -> str:
    """Decode RFC 6868 caret-escaped sequences in a parameter value."""
    if "^" not in value:
        return value

    def _replace(match: re.Match[str]) -> str:
        ch = match.group(1)
        if ch == "n":
            return "\n"
        if ch == "^":
            return "^"
        if ch == "'":
            return '"'
        return match.group(0)

    return _RFC6868_DECODE_RE.sub(_replace, value)


@cache
def _build_contentline_grammar() -> ParserElement:
    """Build the RFC 5545 Section 3.1 contentline grammar using pyparsing.

    Grammar rules from RFC 5545 Section 3.1:
        contentline   = name *(";" param ) ":" value
        name          = iana-token / x-name
        iana-token    = 1*(ALPHA / DIGIT / "-")
        x-name        = "X-" [vendorid "-"] 1*(ALPHA / DIGIT / "-")
        vendorid      = 3*(ALPHA / DIGIT)
        param         = param-name "=" param-value *("," param-value)
        param-name    = iana-token / x-name
        param-value   = paramtext / quoted-string
        paramtext     = *SAFE-CHAR
        value         = *VALUE-CHAR
        quoted-string = DQUOTE *QSAFE-CHAR DQUOTE
        QSAFE-CHAR    = WSP / %x21 / %x23-7E / NON-US-ASCII
        SAFE-CHAR     = WSP / %x21 / %x23-2B / %x2D-39 / %x3C-7E / NON-US-ASCII
        VALUE-CHAR    = WSP / %x21-7E / NON-US-ASCII
        CONTROL       = %x00-08 / %x0A-1F / %x7F

    Every ParserElement uses ``.leave_whitespace()`` so whitespace is handled
    explicitly per RFC 5545 without mutating pyparsing's global defaults.
    """
    # Note: x-name is syntactically a subset of iana-token, so matching x-name
    # first preserves the ABNF structure while accepting all valid tokens.
    x_name = Regex(r"[Xx]-(?:[A-Za-z0-9]{3,}-)?[A-Za-z0-9-]+").leave_whitespace()
    iana_token = Regex(r"[A-Za-z0-9-]+").leave_whitespace()
    name = (x_name | iana_token).leave_whitespace()
    param_name = (x_name | iana_token).leave_whitespace()

    # CONTROL = %x00-08 / %x0A-1F / %x7F (HTAB %x09 is WSP and allowed).
    qsafe_chars = Regex(r'[^\x00-\x08\x0a-\x1f\x7f"]*').leave_whitespace()
    quoted_string = (
        Suppress('"').leave_whitespace()
        + qsafe_chars
        + Suppress('"').leave_whitespace()
    ).leave_whitespace()
    paramtext = Regex(r'[^\x00-\x08\x0a-\x1f\x7f";:,]*').leave_whitespace()
    param_value = (quoted_string | paramtext).leave_whitespace()

    param_values = Group(
        DelimitedList(param_value, delim=",").leave_whitespace()
    ).leave_whitespace()
    param = Group(
        param_name.set_results_name("param_name")
        + Suppress("=").leave_whitespace()
        + param_values.set_results_name("param_values")
    ).leave_whitespace()

    params = Group(
        ZeroOrMore((Suppress(";").leave_whitespace() + param).leave_whitespace())
    ).leave_whitespace()

    value_chars = Regex(r"[^\x00-\x08\x0a-\x1f\x7f]*").leave_whitespace()

    contentline = (
        name.set_results_name("name")
        + params.set_results_name("params")
        + Suppress(":").leave_whitespace()
        + value_chars.set_results_name("value")
    ).leave_whitespace()
    contentline.parse_with_tabs()
    return contentline


def parse_contentline_abnf(
    line: str, *, decode_caret_escapes: bool = False
) -> AbnfProperty:
    """Parse a single unfolded content line using the RFC 5545 §3.1 ABNF grammar.

    Raises ``ValueError`` if the line does not conform to the ABNF grammar.
    """
    grammar = _build_contentline_grammar()
    try:
        parsed: Any = grammar.parse_string(line, parse_all=True)
    except ParseException as err:
        raise ValueError(f"RFC 5545 ABNF parse error: {err}") from err

    prop_name = str(parsed["name"]).lower()
    prop_value = str(parsed["value"])
    raw_params = parsed["params"]
    params: list[AbnfParameter] = []
    for raw_param in raw_params:
        p_name = str(raw_param["param_name"]).upper()
        p_vals = tuple(
            decode_rfc6868(str(v)) if decode_caret_escapes else str(v)
            for v in raw_param["param_values"]
        )
        params.append(AbnfParameter(name=p_name, values=p_vals))

    return AbnfProperty(name=prop_name, value=prop_value, params=tuple(params))


def _split_physical_lines(ics: str) -> list[tuple[int, str, str]]:
    """Split raw ICS text into ``(line_number, body, line_ending)`` tuples.

    Preserves the exact line ending (``"\\r\\n"``, ``"\\n"``, ``"\\r"``, or
    ``""`` for the final line if unterminated) so CRLF compliance can be checked.
    """
    result: list[tuple[int, str, str]] = []
    pos = 0
    line_num = 1
    length = len(ics)
    while pos < length:
        cr = ics.find("\r", pos)
        lf = ics.find("\n", pos)
        if cr == -1 and lf == -1:
            result.append((line_num, ics[pos:], ""))
            break
        if cr != -1 and (lf == -1 or cr < lf):
            if cr + 1 < length and ics[cr + 1] == "\n":
                result.append((line_num, ics[pos:cr], "\r\n"))
                pos = cr + 2
            else:
                result.append((line_num, ics[pos:cr], "\r"))
                pos = cr + 1
        else:
            result.append((line_num, ics[pos:lf], "\n"))
            pos = lf + 1
        line_num += 1
    return result


def unfold_ics_lines(ics: str, *, strict_crlf: bool = False) -> list[tuple[int, str]]:
    """Unfold physical lines per RFC 5545 Section 3.1, returning ``(start_line, line)``."""
    physical = _split_physical_lines(ics)
    unfolded: list[tuple[int, str]] = []
    for line_num, body, _ending in physical:
        if body.startswith((" ", "\t")) and unfolded:
            # RFC 5545 §3.1: unfolding removes CRLF + single linear whitespace.
            # When strict_crlf=True, only fold continuations preceded by CRLF
            # are unfolded; otherwise LF continuations are also unfolded.
            prev_ending = physical[line_num - 2][2]
            if not strict_crlf or prev_ending == "\r\n":
                prev_start, prev_body = unfolded[-1]
                unfolded[-1] = (prev_start, prev_body + body[1:])
                continue
        if body:
            unfolded.append((line_num, body))
    return unfolded


def parse_ics_abnf(
    ics: str,
    *,
    strict_crlf: bool = False,
    decode_caret_escapes: bool = False,
) -> list[AbnfProperty]:
    """Unfold and parse all content lines in an ICS stream via the ABNF grammar."""
    return [
        parse_contentline_abnf(line, decode_caret_escapes=decode_caret_escapes)
        for _line_num, line in unfold_ics_lines(ics, strict_crlf=strict_crlf)
    ]


def validate_ics_wire_format(
    ics: str,
    *,
    require_crlf: bool = True,
    max_octets: int | None = RFC5545_MAX_LINE_OCTETS,
) -> list[WireFormatViolation]:
    """Validate an ICS string against RFC 5545 Section 3.1 wire-format rules.

    Checks:
    1. Line delimiters are CRLF (``\\r\\n``) when ``require_crlf=True``.
    2. Physical line lengths do not exceed ``max_octets`` UTF-8 bytes when set.
    3. Every unfolded content line parses under the RFC 5545 §3.1 ABNF grammar.
    4. ``BEGIN``/``END`` component tags are balanced and non-empty.
    """
    violations: list[WireFormatViolation] = []
    physical = _split_physical_lines(ics)

    for line_num, body, ending in physical:
        if require_crlf and ending != "\r\n":
            violations.append(
                WireFormatViolation(
                    kind=WireViolationKind.LINE_ENDING_NOT_CRLF,
                    line_number=line_num,
                    detail=f"Expected CRLF line ending, got {ending!r}",
                )
            )
        if max_octets is not None:
            octet_len = len(body.encode("utf-8"))
            if octet_len > max_octets:
                violations.append(
                    WireFormatViolation(
                        kind=WireViolationKind.LINE_EXCEEDS_MAX_OCTETS,
                        line_number=line_num,
                        detail=(
                            f"Line is {octet_len} UTF-8 octets "
                            f"(exceeds {max_octets}-octet limit): {body!r}"
                        ),
                    )
                )

    stack: list[tuple[int, str]] = []
    for start_line, line in unfold_ics_lines(ics, strict_crlf=False):
        try:
            prop = parse_contentline_abnf(line)
        except ValueError as err:
            violations.append(
                WireFormatViolation(
                    kind=WireViolationKind.ABNF_SYNTAX_ERROR,
                    line_number=start_line,
                    detail=f"{err} (line={line!r})",
                )
            )
            continue

        if prop.name == "begin":
            stack.append((start_line, prop.value.upper()))
        elif prop.name == "end":
            end_name = prop.value.upper()
            if not stack:
                violations.append(
                    WireFormatViolation(
                        kind=WireViolationKind.UNBALANCED_COMPONENT,
                        line_number=start_line,
                        detail=f"Unexpected END:{end_name} without matching BEGIN",
                    )
                )
            else:
                begin_line, begin_name = stack.pop()
                if begin_name != end_name:
                    violations.append(
                        WireFormatViolation(
                            kind=WireViolationKind.UNBALANCED_COMPONENT,
                            line_number=start_line,
                            detail=(
                                f"Mismatched END:{end_name} for "
                                f"BEGIN:{begin_name} (opened at line {begin_line})"
                            ),
                        )
                    )

    for begin_line, begin_name in stack:
        violations.append(
            WireFormatViolation(
                kind=WireViolationKind.UNBALANCED_COMPONENT,
                line_number=begin_line,
                detail=f"Unclosed BEGIN:{begin_name}",
            )
        )

    return violations
