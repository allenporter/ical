"""Tests for diagnostics."""

import pathlib
import pytest

from ical.diagnostics import redact_ics
from syrupy import SnapshotAssertion


def test_empty() -> None:
    """Test redaction of an empty ics file."""
    assert list(redact_ics("")) == []
    assert list(redact_ics("\n")) == []
    assert list(redact_ics("\r\n")) == []


@pytest.mark.parametrize(
    ("filename"),
    [
        ("tests/testdata/datetime_timezone.ics"),
        ("tests/testdata/description_altrep.ics"),
    ],
    ids=("datetime_timezone", "description_altrep"),
)
def test_redact_date_timezone(filename: str, snapshot: SnapshotAssertion) -> None:
    """Test redaction of an empty ics file."""
    ics = pathlib.Path(filename).read_text(encoding="utf-8")
    assert "\n".join(list(redact_ics(ics))) == snapshot


def test_redact_folded_continuation_with_colon_or_semicolon() -> None:
    """Test that folded continuation lines containing ':' or ';' do not leak sensitive text."""
    ics = (
        "BEGIN:VEVENT\n"
        "DESCRIPTION:Secret meeting\n"
        "  https://secret.example.com:8443/path;token=abc\n"
        "END:VEVENT"
    )
    redacted = list(redact_ics(ics))
    assert redacted == [
        "BEGIN:VEVENT",
        "DESCRIPTION:***",
        "***",
        "END:VEVENT",
    ]


def test_redact_empty_allowlist() -> None:
    """Test that passing an explicit empty allowlist redacts all lines."""
    ics = "BEGIN:VCALENDAR\nPRODID:test\nEND:VCALENDAR"
    assert list(redact_ics(ics, component_allowlist=set())) == [
        "BEGIN:***",
        "PRODID:***",
        "END:***",
    ]


def test_redact_crlf_stream() -> None:
    """Test that CRLF-delimited ICS streams redact without leaving stray CR characters."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "PRODID:-//example//1.0\r\n"
        "BEGIN:VEVENT\r\n"
        "SUMMARY:Private meeting\r\n"
        "  https://secret.example.com:8443/path;token=abc\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    assert list(redact_ics(ics)) == [
        "BEGIN:VCALENDAR",
        "PRODID:-//example//1.0",
        "BEGIN:VEVENT",
        "SUMMARY:***",
        "***",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
