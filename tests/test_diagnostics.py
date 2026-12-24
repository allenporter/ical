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


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("begin:vcalendar", "begin:vcalendar"),
        ("Begin:VEvent", "Begin:VEvent"),
        ("end:vcalendar", "end:vcalendar"),
        ("dtstart:20250101T120000Z", "dtstart:20250101T120000Z"),
        (
            "DtStart;tzid=America/New_York:20250101T120000",
            "DtStart;tzid=America/New_York:20250101T120000",
        ),
        ("last-modified:20250101T120000Z", "last-modified:20250101T120000Z"),
        ("summary:Private meeting", "summary:***"),
        (
            'Description;altrep="https://secret.example.com":Details',
            "Description:***",
        ),
    ],
    ids=[
        "lowercase-begin",
        "mixed-case-begin",
        "lowercase-end",
        "lowercase-dtstart",
        "mixed-case-dtstart-param",
        "lowercase-last-modified",
        "lowercase-summary-redacted",
        "mixed-case-description-param-redacted",
    ],
)
def test_redact_case_insensitive_property_names(line: str, expected: str) -> None:
    """Test that allowlist matching is case-insensitive for property names."""
    assert list(redact_ics(line)) == [expected]


def test_redact_case_insensitive_custom_allowlist() -> None:
    """Test that custom allowlists match property names regardless of case."""
    ics = (
        "BEGIN:VCALENDAR\n"
        "dtstart:20250101T120000Z\n"
        "DTEND:20250101T130000Z\n"
        "summary:Private meeting\n"
        "END:VCALENDAR"
    )
    assert list(redact_ics(ics, component_allowlist={"begin", "DtStart", "end"})) == [
        "BEGIN:VCALENDAR",
        "dtstart:20250101T120000Z",
        "DTEND:***",
        "summary:***",
        "END:VCALENDAR",
    ]


@pytest.mark.parametrize(
    ("line", "allowlist", "expected"),
    [
        ("beg\u0131n:secret", None, "beg\u0131n:***"),
        ("dt\u017ftart:secret", None, "dt\u017ftart:***"),
        ("dt\ufb05art:secret", None, "dt\ufb05art:***"),
        ("last-modi\ufb01ed:secret", None, "last-modi\ufb01ed:***"),
        ("cla\u00df:secret", {"CLASS"}, "cla\u00df:***"),
        ("CLASS:secret", {"cla\u00df"}, "CLASS:***"),
    ],
    ids=[
        "turkish-dotless-i",
        "long-s",
        "ligature-st",
        "ligature-fi",
        "sharp-s-line",
        "sharp-s-allowlist",
    ],
)
def test_redact_non_ascii_names_do_not_match_allowlist(
    line: str, allowlist: set[str] | None, expected: str
) -> None:
    """Test that non-ASCII characters cannot fold onto ASCII allowlist names."""
    assert list(redact_ics(line, component_allowlist=allowlist)) == [expected]
