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
from ical.util import (
    comparable_in_series,
    elapsed_duration,
    is_ambiguous_fold1,
    try_to_utc,
    uid_factory,
)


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


class _NullOffsetTz(datetime.tzinfo):
    def utcoffset(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
        return None

    def dst(self, dt: datetime.datetime | None) -> datetime.timedelta | None:
        return None

    def tzname(self, dt: datetime.datetime | None) -> str | None:
        return None


def test_try_to_utc_returns_same_utc_instance() -> None:
    """try_to_utc returns UTC datetimes unchanged."""
    utc_dt = datetime.datetime(2025, 5, 1, 12, 0, tzinfo=datetime.UTC)
    assert try_to_utc(utc_dt) is utc_dt


def test_try_to_utc_converts_aware_datetime() -> None:
    """try_to_utc converts timezone-aware datetimes to UTC."""
    ny_dt = datetime.datetime(
        2025, 5, 1, 8, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
    )
    assert try_to_utc(ny_dt) == datetime.datetime(
        2025, 5, 1, 12, 0, tzinfo=datetime.UTC
    )


@pytest.mark.parametrize(
    "dt",
    [
        pytest.param(datetime.datetime(2025, 5, 1, 8, 0), id="naive"),
        pytest.param(
            datetime.datetime(2025, 5, 1, 8, 0, tzinfo=_NullOffsetTz()),
            id="null-offset",
        ),
        pytest.param(
            datetime.datetime.max.replace(
                tzinfo=datetime.timezone(datetime.timedelta(hours=-1))
            ),
            id="overflow",
        ),
    ],
)
def test_try_to_utc_returns_none_for_invalid_datetimes(dt: datetime.datetime) -> None:
    """try_to_utc returns None for naive, null-offset, or out-of-range datetimes."""
    assert try_to_utc(dt) is None


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        pytest.param(
            datetime.datetime(2026, 3, 8, 1, 0),
            datetime.datetime(2026, 3, 8, 4, 30),
            datetime.timedelta(hours=2, minutes=30),
            id="floating-spring-forward",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 0, 0),
            datetime.datetime(2026, 11, 1, 3, 0),
            datetime.timedelta(hours=4),
            id="floating-fall-back",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 1, 45),
            datetime.datetime(2026, 11, 1, 1, 15),
            datetime.timedelta(minutes=30),
            id="floating-fall-back-disambiguates-end",
        ),
    ],
)
def test_elapsed_duration_floating_with_tzinfo(
    start: datetime.datetime,
    end: datetime.datetime,
    expected: datetime.timedelta,
) -> None:
    """elapsed_duration anchors floating datetimes in tzinfo across DST transitions."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    assert elapsed_duration(start, end, ny) == expected
