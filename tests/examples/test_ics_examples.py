"""Test that parses .ics files from known good repositories."""

import datetime
import zoneinfo
from pathlib import Path
from itertools import islice

import pytest
from syrupy import SnapshotAssertion

from ical.calendar_stream import IcsCalendarStream

TEST_DIR = Path("tests/examples")
TEST_FILES = sorted(TEST_DIR.glob("testdata/*.ics"))
TEST_IDS = [x.stem for x in TEST_FILES]


@pytest.mark.parametrize("filename", TEST_FILES, ids=TEST_IDS)
def test_parse(filename: Path, snapshot: SnapshotAssertion) -> None:
    """Test to read golden files and verify they are parsed."""
    with filename.open(encoding="utf-8") as ics_file:
        calendar = IcsCalendarStream.calendar_from_ics(ics_file.read())

    assert IcsCalendarStream.calendar_to_ics(calendar) == snapshot


@pytest.mark.parametrize("filename", TEST_FILES, ids=TEST_IDS)
def test_iterate_events(filename: Path, snapshot: SnapshotAssertion) -> None:
    """Test to read golden files and verify they are parsed."""
    with filename.open(encoding="utf-8") as ics_file:
        calendar = IcsCalendarStream.calendar_from_ics(ics_file.read())

    assert list(islice(iter(calendar.timeline), 5)) == snapshot


def test_recurring_with_single_change() -> None:
    """Test recurring event where one instance has been edited via RECURRENCE-ID."""
    filename = Path("tests/examples/testdata/recurring_with_single_change.ics")
    calendar = IcsCalendarStream.calendar_from_ics(filename.read_text())

    tz = zoneinfo.ZoneInfo("America/New_York")
    timeline = calendar.timeline
    events = list(islice(iter(timeline), 3))

    # Feb 1 - original title
    assert events[0].summary == "Initial Title"
    assert events[0].recurrence_id == "20260201T100000"
    assert events[0].dtstart == datetime.datetime(2026, 2, 1, 10, 0, tzinfo=tz)

    # Feb 2 - edited instance with RECURRENCE-ID
    assert events[1].summary == "Edited Title"
    assert events[1].recurrence_id == "20260202T100000"
    assert events[1].dtstart == datetime.datetime(2026, 2, 2, 10, 0, tzinfo=tz)

    # Feb 3 - original title
    assert events[2].summary == "Initial Title"
    assert events[2].recurrence_id == "20260203T100000"
    assert events[2].dtstart == datetime.datetime(2026, 2, 3, 10, 0, tzinfo=tz)


def test_icloud_stray_rrule_overrides() -> None:
    """iCloud series with stray RRULEs on 7 overrides terminates at master UNTIL (#710)."""
    filename = Path("tests/examples/testdata/icloud_stray_rrule_overrides.ics")
    calendar = IcsCalendarStream.calendar_from_ics(filename.read_text(encoding="utf-8"))

    tz = zoneinfo.ZoneInfo("Europe/Amsterdam")
    all_events = list(calendar.timeline_tz(tz))
    assert all_events
    assert max(ev.start for ev in all_events) <= datetime.datetime(
        2026, 5, 25, 23, 59, 59, tzinfo=tz
    )
    # Overridden Oct 21 slot moves to Oct 20 and does not duplicate Oct 21.
    oct_window = [
        (ev.recurrence_id, ev.start)
        for ev in calendar.timeline_tz(tz).overlapping(
            datetime.datetime(2025, 10, 18, 0, 0, tzinfo=tz),
            datetime.datetime(2025, 10, 25, 0, 0, tzinfo=tz),
        )
    ]
    assert oct_window == [
        ("20251021T180000", datetime.datetime(2025, 10, 20, 18, 0, tzinfo=tz)),
    ]


def test_icloud_calendar_quirks() -> None:
    """iCloud CALDAVJ patterns: first/last-slot overrides at SEQUENCE:0 and multi-EXDATE."""
    filename = Path("tests/examples/testdata/icloud_calendar_quirks.ics")
    calendar = IcsCalendarStream.calendar_from_ics(filename.read_text(encoding="utf-8"))

    tz = zoneinfo.ZoneInfo("Asia/Shanghai")
    events = [
        (ev.uid, ev.recurrence_id, ev.start, ev.summary)
        for ev in calendar.timeline_tz(tz)
    ]
    assert events == [
        (
            "00000000-0000-4000-8000-000000000001",
            "20250222T100000",
            datetime.datetime(2025, 2, 22, 10, 0, tzinfo=tz),
            "Weekly Sync (Kickoff)",
        ),
        (
            "00000000-0000-4000-8000-000000000001",
            "20250301T100000",
            datetime.datetime(2025, 3, 1, 10, 0, tzinfo=tz),
            "Weekly Sync",
        ),
        (
            "00000000-0000-4000-8000-000000000002",
            "20250303T140000",
            datetime.datetime(2025, 3, 3, 14, 0, tzinfo=tz),
            "Design Review",
        ),
        (
            "00000000-0000-4000-8000-000000000001",
            "20250308T100000",
            datetime.datetime(2025, 3, 8, 10, 30, tzinfo=tz),
            "Weekly Sync (Final)",
        ),
        (
            "00000000-0000-4000-8000-000000000002",
            "20250324T140000",
            datetime.datetime(2025, 3, 25, 15, 30, tzinfo=tz),
            "Design Review (Moved)",
        ),
        (
            "00000000-0000-4000-8000-000000000002",
            "20250331T140000",
            datetime.datetime(2025, 3, 31, 14, 0, tzinfo=tz),
            "Design Review",
        ),
    ]
