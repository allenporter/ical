"""Tests for URI data type."""

from __future__ import annotations

import pytest

from ical.component import ComponentModel
from ical.exceptions import CalendarParseError
from ical.types import Uri


class FakeModel(ComponentModel):
    """Model under test."""

    url: Uri


@pytest.mark.parametrize(
    "raw_uri",
    [
        pytest.param("https://example.com/\nfoo", id="newline"),
        pytest.param("mailto:a@b.com\r\nX-BAD:1", id="crlf"),
        pytest.param("https://example.com/\x00foo", id="nul"),
    ],
)
def test_uri_rejects_control_characters(raw_uri: str) -> None:
    """RFC 5545 §3.1: URIs containing newlines or control characters are rejected."""
    with pytest.raises((CalendarParseError, ValueError)):
        FakeModel(url=raw_uri)
