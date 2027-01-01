"""Self-tests for the clean-room RFC 5545 §3.3 value-type ABNF oracle (`checks/abnf_values.py`)."""

from __future__ import annotations

import pytest

from ..checks.abnf_values import (
    RFC5545_FMTTYPE_RE,
    is_valid_base64,
    is_valid_date,
    is_valid_datetime,
    is_valid_duration,
    is_valid_geo,
    is_valid_period,
    is_valid_recur,
    is_valid_text,
    is_valid_utc_offset,
    parse_duration_parts,
    validate_opaque_uid,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("P15DT5H0M20S", True, id="rfc-example"),
        pytest.param("PT1H0M20S", True, id="hours-zero-minutes-seconds"),
        pytest.param("-PT1H0M1S", True, id="negative-hours-zero-minutes-seconds"),
        pytest.param("P7W", True, id="weeks"),
        pytest.param("PT20S", True, id="seconds-only"),
        pytest.param("PT1H20S", False, id="missing-minutes-between-hours-and-seconds"),
        pytest.param("P15DT5H20S", False, id="date-time-missing-minutes"),
        pytest.param("P1W2D", False, id="weeks-combined-with-days"),
        pytest.param("P", False, id="bare-p"),
        pytest.param("PT", False, id="bare-pt"),
        pytest.param("P1DT", False, id="trailing-t"),
    ],
)
def test_is_valid_duration(raw: str, expected: bool) -> None:
    """is_valid_duration enforces the strict RFC 5545 §3.3.6 dur-value ABNF."""
    assert is_valid_duration(raw) is expected
    assert (parse_duration_parts(raw) is not None) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("+0000", True, id="plus-zero"),
        pytest.param("-0500", True, id="negative-five-hours"),
        pytest.param("+053045", True, id="with-seconds"),
        pytest.param("-0000", False, id="negative-zero-forbidden"),
        pytest.param("-000000", False, id="negative-zero-seconds-forbidden"),
        pytest.param("+2400", False, id="hour-out-of-range"),
        pytest.param("+0160", False, id="minute-out-of-range"),
    ],
)
def test_is_valid_utc_offset(raw: str, expected: bool) -> None:
    """is_valid_utc_offset enforces RFC 5545 §3.3.14 bounds and forbids -0000."""
    assert is_valid_utc_offset(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("37.386013;-122.082932", True, id="decimal-coords"),
        pytest.param("0;0", True, id="integer-coords"),
        pytest.param("1e-5;0", False, id="scientific-notation"),
        pytest.param("37.386013", False, id="missing-longitude"),
    ],
)
def test_is_valid_geo(raw: str, expected: bool) -> None:
    """is_valid_geo enforces RFC 5545 §3.8.1.6 float;float without scientific notation."""
    assert is_valid_geo(raw) is expected


@pytest.mark.parametrize(
    ("raw", "require_utc", "expected"),
    [
        pytest.param(
            "19970101T180000Z/19970102T070000Z", True, True, id="utc-explicit"
        ),
        pytest.param("19970101T180000Z/PT5H30M", True, True, id="utc-duration"),
        pytest.param("19970101T180000/PT1H0M20S", False, True, id="local-duration"),
        pytest.param(
            "19970101T180000/PT1H0M20S",
            True,
            False,
            id="local-rejected-when-utc-required",
        ),
        pytest.param(
            "19970101T180000Z/PT1H20S", True, False, id="invalid-duration-in-period"
        ),
        pytest.param(
            "19970101T180000Z/-PT1H", True, False, id="negative-duration-in-period"
        ),
        pytest.param(
            "19970101T180000Z/PT0S", True, False, id="zero-duration-in-period"
        ),
        pytest.param(
            "19970102T180000Z/19970101T180000Z",
            True,
            False,
            id="end-before-start-in-period",
        ),
        pytest.param(
            "19970101T180000Z/19970101T190000",
            False,
            False,
            id="mixed-utc-and-local-in-period",
        ),
    ],
)
def test_is_valid_period(raw: str, require_utc: bool, expected: bool) -> None:
    """is_valid_period validates explicit and duration-based RFC 5545 §3.3.9 periods."""
    assert is_valid_period(raw, require_utc=require_utc) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(r"Hello\, world\; line1\nline2\\end", True, id="valid-escapes"),
        pytest.param('Plain: "quoted"\ttext', True, id="colon-quote-tab"),
        pytest.param("unescaped,comma", False, id="unescaped-comma"),
        pytest.param("unescaped;semi", False, id="unescaped-semicolon"),
        pytest.param("bad\\xescape", False, id="invalid-escape"),
        pytest.param("trailing\\", False, id="trailing-backslash"),
        pytest.param("raw\nnewline", False, id="raw-newline"),
    ],
)
def test_is_valid_text(raw: str, expected: bool) -> None:
    """is_valid_text enforces RFC 5545 §3.3.11 escaping and control-character rules."""
    assert is_valid_text(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(
            "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE,FR;COUNT=10", True, id="weekly-count"
        ),
        pytest.param(
            "FREQ=MONTHLY;BYDAY=-1FR;UNTIL=20261231T235959Z", True, id="monthly-until"
        ),
        pytest.param("freq=daily;interval=2", True, id="case-insensitive-rrule"),
        pytest.param("INTERVAL=2;COUNT=5", False, id="missing-freq"),
        pytest.param("FREQ=DAILY;COUNT=5;UNTIL=20261231", False, id="count-and-until"),
        pytest.param("FREQ=DAILY;FREQ=WEEKLY", False, id="duplicate-part"),
        pytest.param("FREQ=DAILY;BYDAY=0MO", False, id="zero-byday-ordinal"),
        pytest.param("FREQ=DAILY;BYMONTH=13", False, id="bymonth-out-of-range"),
    ],
)
def test_is_valid_recur(raw: str, expected: bool) -> None:
    """is_valid_recur enforces RFC 5545 §3.3.10 rule-part syntax and exclusivity."""
    assert is_valid_recur(raw) is expected


def test_date_and_datetime_calendar_bounds() -> None:
    """is_valid_date and is_valid_datetime reject impossible calendar dates and times."""
    assert is_valid_date("20240229") is True
    assert is_valid_date("20250229") is False
    assert is_valid_datetime("20261231T235960Z", require_utc=True) is True
    assert is_valid_datetime("20261231T240000Z", require_utc=True) is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("SGVsbG8=", True, id="valid"),
        pytest.param("", False, id="empty"),
        pytest.param("not!base64", False, id="bad-chars"),
        pytest.param("SGVsbG", False, id="bad-length"),
    ],
)
def test_is_valid_base64(raw: str, expected: bool) -> None:
    """is_valid_base64 validates non-empty RFC 4648 base64 payloads."""
    assert is_valid_base64(raw) is expected


def test_fmttype_regex() -> None:
    """RFC5545_FMTTYPE_RE matches valid type/subtype media types."""
    assert RFC5545_FMTTYPE_RE.fullmatch("application/ld+json") is not None
    assert RFC5545_FMTTYPE_RE.fullmatch("not-a-mime") is None
    assert RFC5545_FMTTYPE_RE.fullmatch("text/plain\n") is None


def test_validate_opaque_uid() -> None:
    """validate_opaque_uid enforces non-empty <255-octet iana-token UID syntax."""
    assert validate_opaque_uid("5FC53010-1267-4F8E-BC28-1D7AE55A7C99", "p/uid") == []
    assert validate_opaque_uid("a" * 254, "p/uid") == []
    assert validate_opaque_uid("", "p/uid")
    assert validate_opaque_uid("user@example.com", "p/uid")
    assert validate_opaque_uid("a" * 255, "p/uid")
    assert validate_opaque_uid("abc-123\n", "p/uid")
