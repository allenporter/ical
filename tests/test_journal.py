"""Tests for Journal component."""

from __future__ import annotations

import datetime
import zoneinfo
from unittest.mock import patch

import pytest

from ical.exceptions import CalendarParseError
from ical.journal import Journal, JournalStatus
from ical.parse_context import CompatOptions, with_compat_options
from ical.timeline import generic_timeline
from ical.types import Period, Uri
from ical.recur_adapter import merge_and_expand_items
from ical.calendar_stream import IcsCalendarStream
from pathlib import Path


def test_empty() -> None:
    """Test that in practice a Journal requires no fields."""
    journal = Journal()
    assert not journal.summary


def test_journal() -> None:
    """Test a valid Journal object."""
    journal = Journal(summary="Example")
    assert journal.summary == "Example"


def test_status() -> None:
    """Test Journal status."""
    journal = Journal.model_validate({"status": "DRAFT"})
    assert journal.status == JournalStatus.DRAFT

    journal_mixed = Journal.model_validate({"status": "Final"})
    assert journal_mixed.status == JournalStatus.FINAL

    journal_lower = Journal.model_validate({"status": "cancelled"})
    assert journal_lower.status == JournalStatus.CANCELLED

    with pytest.raises(
        CalendarParseError,
        match=r"^The calendar is not valid: Failed to parse JOURNAL component: Input should be 'DRAFT', 'FINAL' or 'CANCELLED'$",
    ):
        Journal.model_validate({"status": "invalid-status"})


def test_start_datetime() -> None:
    """Test journal start date conversions."""

    journal = Journal(start=datetime.date(2022, 8, 7))
    assert journal.start
    assert journal.start.isoformat() == "2022-08-07"

    with (
        patch(
            "ical.util.local_timezone", return_value=zoneinfo.ZoneInfo("America/Regina")
        ),
        patch(
            "ical.journal.local_timezone",
            return_value=zoneinfo.ZoneInfo("America/Regina"),
        ),
    ):
        assert journal.start_datetime.isoformat() == "2022-08-07T06:00:00+00:00"
        assert not journal.recurring

        ts = journal.timespan
        assert ts
        assert ts.start.isoformat() == "2022-08-07T00:00:00-06:00"
        assert ts.end.isoformat() == "2022-08-08T00:00:00-06:00"


def test_computed_duration_date() -> None:
    """Test computed duration for a date."""

    journal = Journal(
        start=datetime.date(
            2022,
            8,
            7,
        )
    )
    assert journal.start
    assert journal.computed_duration == datetime.timedelta(days=1)


def test_computed_duration_datetime() -> None:
    """Test computed duration for a datetime."""

    journal = Journal(start=datetime.datetime(2022, 8, 7, 0, 0, 0))
    assert journal.start
    assert journal.computed_duration == datetime.timedelta(hours=1)


def test_journal_recurrence_expansion_period() -> None:
    """Test that journal recurrence expansion works with periods."""
    journal = Journal(
        summary="Test Journal",
        dtstart=datetime.datetime(2022, 8, 7, 9, 0, 0),
        rdate=[
            Period(
                start=datetime.datetime(2022, 8, 8, 10, 0, 0),
                end=datetime.datetime(2022, 8, 8, 12, 0, 0),
            )
        ],
    )

    journals = [item.item for item in merge_and_expand_items([journal], datetime.UTC)]
    assert len(journals) == 2

    assert journals[0].dtstart == datetime.datetime(2022, 8, 7, 9, 0, 0)
    assert journals[1].dtstart == datetime.datetime(2022, 8, 8, 10, 0, 0)


def test_rfc7986_journal_properties() -> None:
    """Test parsing and serialization of journal-level RFC 7986 properties."""
    ics_path = (
        Path(__file__).parent / "parsing/testdata/valid/params_rfc7986_component.ics"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics_path.read_text())

    assert len(calendar.journal) == 1
    journal = calendar.journal[0]
    assert journal.color == "green"
    assert len(journal.image) == 1
    assert journal.image[0].uri == Uri("http://example.com/journal.jpg")
    assert journal.image[0].display == "BADGE"

    # Verify serialization
    output_ics = IcsCalendarStream.calendar_to_ics(calendar)
    assert "COLOR:green" in output_ics
    assert "IMAGE;DISPLAY=BADGE;VALUE=URI:http://example.com/journal.jpg" in output_ics


def test_journal_without_dtstart_timespan() -> None:
    """Test that a Journal without dtstart does not crash timespan or generic_timeline."""
    journal = Journal(summary="Note without start")
    assert journal.dtstart is None
    ts = journal.timespan_of(datetime.UTC)
    assert ts.duration == datetime.timedelta(days=1)
    timeline = generic_timeline([journal], datetime.UTC)
    assert list(timeline) == [journal]


def test_journal_start_without_dtstart_raises() -> None:
    """Test that Journal.start raises AttributeError when dtstart is not set."""
    journal = Journal(summary="Note without start")
    with pytest.raises(AttributeError, match="dtstart is not set"):
        _ = journal.start


def test_journal_timespan_of_honors_dst_elapsed_duration() -> None:
    """Journal.timespan_of preserves 1 elapsed hour across spring-forward."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    journal = Journal(
        summary="DST note",
        dtstart=datetime.datetime(2025, 3, 9, 1, 30, tzinfo=ny),
    )
    span = journal.timespan_of(ny)
    assert span.duration == datetime.timedelta(hours=1)
    assert span.end == datetime.datetime(2025, 3, 9, 3, 30, tzinfo=ny)


def test_journal_multiple_descriptions_roundtrip_with_params() -> None:
    """VJOURNAL preserves multiple DESCRIPTION entries, commas, and parameters."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:j-multi-desc\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "SUMMARY:Notes\r\n"
        "DESCRIPTION;LANGUAGE=en:First\\, entry\r\n"
        'DESCRIPTION;ALTREP="https://example.com/2":Second entry\r\n'
        "END:VJOURNAL\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.journal[0].description == ["First, entry", "Second entry"]

    output = IcsCalendarStream.calendar_to_ics(cal)
    assert r"DESCRIPTION;LANGUAGE=en:First\, entry" in output
    assert 'DESCRIPTION;ALTREP="https://example.com/2":Second entry' in output


@pytest.mark.xfail(
    strict=True,
    reason="Journal silently accepts forbidden DTEND, DUE, and DURATION into extras (RFC 5545 §3.6.3)",
)
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param("DTEND:20260101T100000Z", id="dtend"),
        pytest.param("DUE:20260101T100000Z", id="due"),
        pytest.param("DURATION:PT1H", id="duration"),
    ],
)
def test_journal_rejects_forbidden_temporal_properties(prop_line: str) -> None:
    """VJOURNAL must reject DTEND, DUE, and DURATION per RFC 5545 §3.6.3."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:jr-forbidden\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        f"{prop_line}\r\n"
        "END:VJOURNAL\r\n"
        "END:VCALENDAR\r\n"
    )
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)
