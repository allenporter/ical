"""Clean-room RFC 5545 Section 3.1 ABNF grammar and wire-format verifier.

Uses ONLY the Python standard library and dev-only `pyparsing` (zero imports
from `ical`) so it serves as an independent specification oracle for:

1. Strict RFC 5545 Section 3.1 contentline ABNF parsing (`name`, `param`,
   `param-value`, `quoted-string`, `paramtext`, `value`).
2. Wire-format compliance checks: CRLF (`\\r\\n`) line delimiters, 75-octet
   UTF-8 line folding, line unfolding, and balanced `BEGIN`/`END` component
   nesting.
3. Differential testing against `ical.parsing.property.parse_contentlines`
   and round-trip verification of `ical`'s serialized `.ics` output.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from functools import cache, lru_cache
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
_PHYSICAL_LINE_RE = re.compile(r"([^\r\n]*)(\r\n|\r|\n)")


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
    quoted: tuple[bool, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class AbnfProperty:
    """A parsed RFC 5545 content line from the ABNF grammar."""

    name: str
    value: str
    params: tuple[AbnfParameter, ...] = ()


@dataclass(frozen=True)
class ParameterLossViolation:
    """A property parameter present in the input ICS that was lost or altered on round-trip."""

    component_path: str
    property_name: str
    missing_params: tuple[AbnfParameter, ...]
    actual_params: tuple[AbnfParameter, ...] | None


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

    Every ParserElement uses `.leave_whitespace()` so whitespace is handled
    explicitly per RFC 5545 without mutating pyparsing's global defaults.
    """
    # x-name is syntactically a subset of iana-token, so one token regex covers both.
    token = Regex(r"[A-Za-z0-9-]+").leave_whitespace()
    name = token
    param_name = token

    # CONTROL = %x00-08 / %x0A-1F / %x7F (HTAB %x09 is WSP and allowed).
    qsafe_chars = Regex(r'[^\x00-\x08\x0a-\x1f\x7f"]*').leave_whitespace()
    quoted_string = (
        Suppress('"').leave_whitespace()
        + qsafe_chars
        + Suppress('"').leave_whitespace()
    ).leave_whitespace()
    quoted_string.set_parse_action(lambda t: (str(t[0]), True))
    paramtext = Regex(r'[^\x00-\x08\x0a-\x1f\x7f";:,]*').leave_whitespace()
    paramtext.set_parse_action(lambda t: (str(t[0]), False))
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


@lru_cache(maxsize=8192)
def parse_contentline_abnf(
    line: str, *, decode_caret_escapes: bool = False
) -> AbnfProperty:
    """Parse a single unfolded content line using the RFC 5545 §3.1 ABNF grammar.

    Raises `ValueError` if the line does not conform to the ABNF grammar.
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
            decode_rfc6868(val) if decode_caret_escapes else val
            for val, _ in raw_param["param_values"]
        )
        p_quoted = tuple(is_quoted for _, is_quoted in raw_param["param_values"])
        params.append(AbnfParameter(name=p_name, values=p_vals, quoted=p_quoted))

    return AbnfProperty(name=prop_name, value=prop_value, params=tuple(params))


def _split_physical_lines(ics: str) -> list[tuple[int, str, str]]:
    """Split raw ICS text into `(line_number, body, line_ending)` tuples.

    Preserves the exact line ending (`"\\r\\n"`, `"\\n"`, `"\\r"`, or
    `""` for the final line if unterminated) so CRLF compliance can be checked.
    """
    result: list[tuple[int, str, str]] = []
    pos = 0
    for line_num, match in enumerate(_PHYSICAL_LINE_RE.finditer(ics), start=1):
        result.append((line_num, match.group(1), match.group(2)))
        pos = match.end()
    if pos < len(ics):
        result.append((len(result) + 1, ics[pos:], ""))
    return result


def unfold_ics_lines(ics: str) -> list[tuple[int, str]]:
    """Unfold physical lines per RFC 5545 Section 3.1, returning `(start_line, line)`."""
    unfolded: list[tuple[int, str]] = []
    for line_num, body, _ending in _split_physical_lines(ics):
        if body.startswith((" ", "\t")) and unfolded:
            prev_start, prev_body = unfolded[-1]
            unfolded[-1] = (prev_start, prev_body + body[1:])
            continue
        if body:
            unfolded.append((line_num, body))
    return unfolded


def parse_ics_abnf(
    ics: str,
    *,
    decode_caret_escapes: bool = False,
) -> list[AbnfProperty]:
    """Unfold and parse all content lines in an ICS stream via the ABNF grammar."""
    return [
        parse_contentline_abnf(line, decode_caret_escapes=decode_caret_escapes)
        for _line_num, line in unfold_ics_lines(ics)
    ]


def validate_ics_wire_format(
    ics: str,
    *,
    require_crlf: bool = True,
    max_octets: int | None = RFC5545_MAX_LINE_OCTETS,
) -> list[WireFormatViolation]:
    """Validate an ICS string against RFC 5545 Section 3.1 wire-format rules.

    Checks:
    1. Line delimiters are CRLF (`\\r\\n`) when `require_crlf=True`.
    2. Physical line lengths do not exceed `max_octets` UTF-8 bytes when set.
    3. Every unfolded content line parses under the RFC 5545 §3.1 ABNF grammar.
    4. `BEGIN`/`END` component tags are balanced and non-empty.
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
    for start_line, line in unfold_ics_lines(ics):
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


@dataclass
class ComponentNode:
    """A component node parsed from an ICS stream."""

    kind: str
    path: str
    props: list[AbnfProperty]
    children: list[ComponentNode]


@dataclass(frozen=True)
class ComponentTree:
    """Parsed ICS component hierarchy plus any stray top-level properties or balance errors."""

    roots: list[ComponentNode]
    stray_properties: list[AbnfProperty]
    errors: list[str]


def _build_component_tree(parsed: list[AbnfProperty]) -> ComponentTree:
    """Build a ComponentTree from ABNF-parsed properties, tracking BEGIN/END balance."""
    roots: list[ComponentNode] = []
    stack: list[ComponentNode] = []
    child_counts: list[dict[str, int]] = [{}]
    stray_properties: list[AbnfProperty] = []
    errors: list[str] = []

    for prop in parsed:
        if prop.name == "begin":
            comp = prop.value.upper()
            sibling = child_counts[-1]
            idx = sibling.get(comp, 0)
            sibling[comp] = idx + 1
            parent_path = stack[-1].path if stack else ""
            path = f"{parent_path}/{comp}[{idx}]" if parent_path else f"{comp}[{idx}]"
            node = ComponentNode(kind=comp, path=path, props=[], children=[])
            if stack:
                stack[-1].children.append(node)
            else:
                roots.append(node)
            stack.append(node)
            child_counts.append({})
        elif prop.name == "end":
            end_comp = prop.value.upper()
            if not stack:
                errors.append(f"unexpected END:{end_comp} with empty stack")
                continue
            top = stack.pop()
            child_counts.pop()
            if end_comp != top.kind:
                errors.append(f"mismatched END:{end_comp} for BEGIN:{top.kind}")
        elif stack:
            stack[-1].props.append(prop)
        else:
            stray_properties.append(prop)

    errors.extend(
        f"unclosed BEGIN:{unclosed.kind} missing END:{unclosed.kind}"
        for unclosed in reversed(stack)
    )
    return ComponentTree(roots=roots, stray_properties=stray_properties, errors=errors)


def parse_component_tree(ics: str) -> ComponentTree:
    """Parse raw ICS into a ComponentTree, reporting ABNF or BEGIN/END errors."""
    try:
        parsed = parse_ics_abnf(ics, decode_caret_escapes=True)
    except ValueError as err:
        return ComponentTree(
            roots=[], stray_properties=[], errors=[f"ABNF parse error: {err}"]
        )
    return _build_component_tree(parsed)


def iter_component_nodes(
    nodes: list[ComponentNode], parent: ComponentNode | None = None
) -> list[tuple[ComponentNode, ComponentNode | None]]:
    """Return `(node, parent)` pairs in pre-order traversal."""
    out: list[tuple[ComponentNode, ComponentNode | None]] = []
    for node in nodes:
        out.append((node, parent))
        out.extend(iter_component_nodes(node.children, node))
    return out


def walk_component_properties(ics: str) -> list[tuple[str, AbnfProperty]]:
    """Parse ICS via ABNF and return `(component_path, prop)` for non-BEGIN/END props."""
    tree = _build_component_tree(parse_ics_abnf(ics, decode_caret_escapes=True))
    out: list[tuple[str, AbnfProperty]] = [("", prop) for prop in tree.stray_properties]
    for node, _ in iter_component_nodes(tree.roots):
        out.extend((node.path, prop) for prop in node.props)
    return out


def _index_component_properties(
    ics: str,
) -> dict[tuple[str, str], list[AbnfProperty]]:
    """Index ABNF-parsed properties by `(component_path, property_name)`."""
    indexed: dict[tuple[str, str], list[AbnfProperty]] = {}
    for comp_path, prop in walk_component_properties(ics):
        indexed.setdefault((comp_path, prop.name), []).append(prop)
    return indexed


def _canonical_param_key(
    param: AbnfParameter,
    *,
    case_insensitive_unquoted: bool = False,
) -> tuple[str, tuple[str, ...]]:
    """Return canonical `(UPPER_NAME, normalized_values)` for one parameter."""
    if not case_insensitive_unquoted or len(param.quoted) != len(param.values):
        return (param.name.upper(), param.values)
    norm_vals = tuple(
        val if is_quoted else val.upper()
        for val, is_quoted in zip(param.values, param.quoted, strict=True)
    )
    return (param.name.upper(), norm_vals)


def _canonical_params(
    prop: AbnfProperty,
    *,
    case_insensitive_unquoted: bool = False,
) -> set[tuple[str, tuple[str, ...]]]:
    """Return canonicalized `(UPPER_NAME, values)` tuples for a property."""
    return {
        _canonical_param_key(p, case_insensitive_unquoted=case_insensitive_unquoted)
        for p in prop.params
    }


def check_property_parameters_preserved(
    before_ics: str,
    after_ics: str,
    *,
    case_insensitive_unquoted: bool = False,
) -> list[ParameterLossViolation]:
    """Verify that every property parameter in `before_ics` survives in `after_ics`.

    Compares properties grouped by `(component_path, property_name)` using the
    clean-room ABNF parser so parameter ordering and property ordering do not
    cause false positives, while dropped or altered parameters are reported.
    """
    before_idx = _index_component_properties(before_ics)
    after_idx = _index_component_properties(after_ics)
    violations: list[ParameterLossViolation] = []

    for key, before_props in before_idx.items():
        comp_path, prop_name = key
        remaining = list(after_idx.get(key, ()))
        for b_prop in before_props:
            if not b_prop.params:
                continue
            required = _canonical_params(
                b_prop, case_insensitive_unquoted=case_insensitive_unquoted
            )
            match_idx: int | None = None
            for idx, candidate in enumerate(remaining):
                if required <= _canonical_params(
                    candidate, case_insensitive_unquoted=case_insensitive_unquoted
                ):
                    match_idx = idx
                    if candidate.value == b_prop.value:
                        break
            if match_idx is not None:
                remaining.pop(match_idx)
                continue

            best = remaining.pop(0) if remaining else None
            actual_set = (
                _canonical_params(
                    best, case_insensitive_unquoted=case_insensitive_unquoted
                )
                if best is not None
                else set()
            )
            missing = tuple(
                p
                for p in b_prop.params
                if _canonical_param_key(
                    p, case_insensitive_unquoted=case_insensitive_unquoted
                )
                not in actual_set
            )
            violations.append(
                ParameterLossViolation(
                    component_path=comp_path,
                    property_name=prop_name,
                    missing_params=missing,
                    actual_params=best.params if best is not None else None,
                )
            )

    return violations


def multi_value_single_param(
    prop: AbnfProperty, name: str, prop_path: str
) -> tuple[tuple[str, ...] | None, list[str]]:
    """Return values for a single-occurrence parameter that permits comma-separated tokens."""
    target = name.upper()
    matches = [param for param in prop.params if param.name.upper() == target]
    if not matches:
        return None, []
    if len(matches) > 1:
        return None, [f"{prop_path}: parameter {target} must not occur more than once"]
    if not matches[0].values:
        return None, [f"{prop_path}: parameter {target} must have at least one value"]
    return matches[0].values, []
