"""Tests for ical.util."""

from __future__ import annotations

import datetime
import uuid
import zoneinfo
from unittest.mock import patch

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.util import comparable_in_series, is_ambiguous_fold1, uid_factory


def test_uid_factory_returns_uuid4() -> None:
    """Test that uid_factory generates unique RFC 4122 version 4 UUIDs."""
    first = uid_factory()
    second = uid_factory()

    assert uuid.UUID(first).version == 4
    assert uuid.UUID(second).version == 4
    assert first != second


def test_event_default_uid_serialized_as_uuid4() -> None:
    """Test that default Event UIDs serialize as version 4 UUIDs."""
    calendar = Calendar()
    event = Event(
        summary="Test",
        dtstart=datetime.date(2025, 5, 1),
        dtend=datetime.date(2025, 5, 2),
    )
    calendar.events.append(event)

    ics = IcsCalendarStream.calendar_to_ics(calendar)
    uid_lines = [line for line in ics.splitlines() if line.startswith("UID:")]
    assert len(uid_lines) == 1
    assert uuid.UUID(uid_lines[0].removeprefix("UID:")).version == 4


def test_comparable_in_series_floating_ignores_host_dst() -> None:
    """Floating datetimes straddling host spring-forward remain distinct."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    gap_time = datetime.datetime(2025, 3, 9, 2, 30)
    post_gap = datetime.datetime(2025, 3, 9, 3, 30)
    with patch("ical.util.local_timezone", return_value=ny):
        assert comparable_in_series(gap_time, None) < comparable_in_series(
            post_gap, None
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=1
            ),
            True,
            id="ambiguous-fallback-fold1",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=0
            ),
            False,
            id="ambiguous-fallback-fold0",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 2, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=1
            ),
            False,
            id="unambiguous-fold1",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 1, 30, fold=1),
            False,
            id="naive-fold1",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 1, 30, tzinfo=datetime.UTC, fold=1),
            False,
            id="utc-fold1",
        ),
    ],
)
def test_is_ambiguous_fold1(value: datetime.datetime, expected: bool) -> None:
    """Detect fold=1 datetimes whose UTC offset differs from fold=0."""
    assert is_ambiguous_fold1(value) is expected
