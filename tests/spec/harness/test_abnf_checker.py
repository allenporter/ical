"""Self-tests for the standalone clean-room RFC 5545 §3.1 ABNF & wire checker (`checks/abnf.py`)."""

from __future__ import annotations

import pytest

from ..checks.abnf import (
    AbnfParameter,
    AbnfProperty,
    WireViolationKind,
    parse_contentline_abnf,
    validate_ics_wire_format,
)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param(
            "SUMMARY:Team meeting",
            AbnfProperty(name="summary", value="Team meeting"),
            id="simple-property",
        ),
        pytest.param(
            "DUE;VALUE=DATE:20070501",
            AbnfProperty(
                name="due",
                value="20070501",
                params=(AbnfParameter(name="VALUE", values=("DATE",)),),
            ),
            id="single-param",
        ),
        pytest.param(
            'ATTENDEE;CN="Doe, Jane";ROLE=REQ-PARTICIPANT:mailto:jane@example.com',
            AbnfProperty(
                name="attendee",
                value="mailto:jane@example.com",
                params=(
                    AbnfParameter(name="CN", values=("Doe, Jane",)),
                    AbnfParameter(name="ROLE", values=("REQ-PARTICIPANT",)),
                ),
            ),
            id="quoted-and-unquoted-params",
        ),
        pytest.param(
            'PROP;PARAM=val1,"val:2",val3:BODY',
            AbnfProperty(
                name="prop",
                value="BODY",
                params=(AbnfParameter(name="PARAM", values=("val1", "val:2", "val3")),),
            ),
            id="multi-value-param",
        ),
        pytest.param(
            "X-ACME-CUSTOM;X-EMPTY=:value\twith\ttabs",
            AbnfProperty(
                name="x-acme-custom",
                value="value\twith\ttabs",
                params=(AbnfParameter(name="X-EMPTY", values=("",)),),
            ),
            id="x-name-empty-param-and-htab",
        ),
        pytest.param(
            "SUMMARY:会議 🎉 café",
            AbnfProperty(name="summary", value="会議 🎉 café"),
            id="non-us-ascii-utf8",
        ),
        pytest.param(
            "DESCRIPTION:",
            AbnfProperty(name="description", value=""),
            id="empty-value",
        ),
    ],
)
def test_abnf_valid_contentlines(line: str, expected: AbnfProperty) -> None:
    """Valid RFC 5545 §3.1 content lines parse into the expected structure."""
    assert parse_contentline_abnf(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("NO-COLON", id="missing-colon"),
        pytest.param(":value", id="empty-name"),
        pytest.param("BAD_NAME:value", id="underscore-in-name"),
        pytest.param("PROP;PARAM:value", id="param-missing-equals"),
        pytest.param("PROP;BAD_PARAM=1:value", id="underscore-in-param-name"),
        pytest.param('PROP;PARAM="unclosed:value', id="unclosed-quote"),
        pytest.param('PROP;PARAM=bad"quote:value', id="dquote-in-unquoted-param"),
        pytest.param("SUMMARY:bad\x00control", id="nul-control-in-value"),
        pytest.param("SUMMARY:bad\x0bcontrol", id="vt-control-in-value"),
        pytest.param("SUMMARY:bad\x7fdel", id="del-control-in-value"),
        pytest.param("PROP;PARAM=bad\x07bell:value", id="control-in-param"),
    ],
)
def test_abnf_invalid_contentlines(line: str) -> None:
    """Lines violating RFC 5545 §3.1 ABNF are rejected."""
    with pytest.raises(ValueError, match="ABNF"):
        parse_contentline_abnf(line)


def test_wire_format_accepts_valid_crlf_and_folded_utf8() -> None:
    """A CRLF-delimited stream with <=75-octet UTF-8 lines has zero violations."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:123\r\n"
        "SUMMARY:A folded line that stays well within the\r\n"
        " 75-octet limit even with emoji 🎉\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert validate_ics_wire_format(ics) == []


def test_wire_format_catches_lf_only_line_endings() -> None:
    """LF-only line endings are flagged as LINE_ENDING_NOT_CRLF."""
    ics = "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"
    violations = validate_ics_wire_format(ics, require_crlf=True)
    assert [v.kind for v in violations] == [
        WireViolationKind.LINE_ENDING_NOT_CRLF,
        WireViolationKind.LINE_ENDING_NOT_CRLF,
        WireViolationKind.LINE_ENDING_NOT_CRLF,
    ]
    assert [v.line_number for v in violations] == [1, 2, 3]


def test_wire_format_catches_bare_cr_and_missing_trailing_crlf() -> None:
    """Bare CR and missing final CRLF are flagged as LINE_ENDING_NOT_CRLF."""
    ics = "BEGIN:VCALENDAR\rEND:VCALENDAR"
    violations = validate_ics_wire_format(ics, require_crlf=True)
    assert [v.kind for v in violations] == [
        WireViolationKind.LINE_ENDING_NOT_CRLF,
        WireViolationKind.LINE_ENDING_NOT_CRLF,
    ]


def test_wire_format_catches_utf8_octet_overflow() -> None:
    """A line <=75 characters but >75 UTF-8 octets is flagged."""
    # 30 emoji * 4 UTF-8 bytes = 120 octets (+ 8 ASCII bytes = 128 octets),
    # even though len(line) is only 38 characters.
    line = "SUMMARY:" + ("🎉" * 30)
    assert len(line) < 75
    assert len(line.encode("utf-8")) > 75
    ics = f"BEGIN:VCALENDAR\r\n{line}\r\nEND:VCALENDAR\r\n"
    violations = validate_ics_wire_format(ics, require_crlf=True, max_octets=75)
    assert len(violations) == 1
    assert violations[0].kind == WireViolationKind.LINE_EXCEEDS_MAX_OCTETS
    assert violations[0].line_number == 2


def test_wire_format_catches_unbalanced_components() -> None:
    """Mismatched or unclosed BEGIN/END pairs are flagged."""
    ics = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nEND:VTODO\r\n"
    violations = validate_ics_wire_format(ics, require_crlf=True)
    assert {v.kind for v in violations} == {WireViolationKind.UNBALANCED_COMPONENT}
    assert len(violations) == 2
