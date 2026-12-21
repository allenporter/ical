"""Unit tests for the `tests/spec/ical_store_adapter.py` bridge itself.

Verifies round-trip fidelity, deterministic dtstamp handling, public-API usage,
fixed-offset formatting, and strict rejection of invalid cross-type or unknown fields.
"""

from __future__ import annotations

import datetime

import pytest

from ical.exceptions import StoreError as IcalStoreError

from .ical_store_adapter import (
    IcalStoreBackend,
    _dict_to_model,
    _format_py_temporal,
)
from .oracle_canonical import DEFAULT_DTSTAMP


@pytest.mark.parametrize(
    ("raw", "expected_fields"),
    [
        (
            {
                "type": "VEVENT",
                "uid": "date-1",
                "summary": "All day",
                "dtstart": "2025-05-01",
                "dtend": "2025-05-02",
                "rrule": "FREQ=DAILY;COUNT=3",
                "exdate": ["2025-05-02"],
                "sequence": 1,
            },
            {
                "type": "VEVENT",
                "uid": "date-1",
                "summary": "All day",
                "dtstart": "2025-05-01",
                "dtend": "2025-05-02",
                "rrule": "FREQ=DAILY;COUNT=3",
                "exdate": ["2025-05-02"],
                "sequence": 1,
                "dtstamp": DEFAULT_DTSTAMP,
            },
        ),
        (
            {
                "type": "VEVENT",
                "uid": "tz-1",
                "summary": "Zoned",
                "dtstart": "2025-11-02T01:30:00-05:00[America/New_York]",
                "duration": "PT45M",
                "recurrence_id": "2025-11-02T01:30:00-04:00[America/New_York]",
                "categories": ["work", "sync"],
            },
            {
                "type": "VEVENT",
                "uid": "tz-1",
                "summary": "Zoned",
                "dtstart": "2025-11-02T01:30:00-05:00[America/New_York]",
                "duration": "PT45M",
                "recurrence_id": "2025-11-02T01:30:00-04:00[America/New_York]",
                "categories": ["work", "sync"],
                "dtstamp": DEFAULT_DTSTAMP,
            },
        ),
        (
            {
                "type": "VTODO",
                "uid": "todo-1",
                "summary": "Task",
                "dtstart": "2025-05-01T09:00:00Z",
                "due": "2025-05-02T09:00:00Z",
                "status": "COMPLETED",
                "completed": "2025-05-01T12:00:00Z",
                "related_to": [{"uid": "parent-1", "reltype": "PARENT"}],
            },
            {
                "type": "VTODO",
                "uid": "todo-1",
                "summary": "Task",
                "dtstart": "2025-05-01T09:00:00Z",
                "due": "2025-05-02T09:00:00Z",
                "status": "COMPLETED",
                "completed": "2025-05-01T12:00:00Z",
                "related_to": [{"uid": "parent-1", "reltype": "PARENT"}],
                "dtstamp": DEFAULT_DTSTAMP,
            },
        ),
    ],
)
def test_round_trip_fidelity_and_deterministic_dtstamp(
    raw: dict[str, object], expected_fields: dict[str, object]
) -> None:
    """Components round-trip through IcalStoreBackend without wall-clock dtstamp leakage."""
    backend = IcalStoreBackend([raw])
    items = [c for c in backend.components if c["type"] != "VTIMEZONE"]
    assert len(items) == 1
    assert items[0] == expected_fields


def test_fixed_offset_datetime_not_disguised_as_tzid() -> None:
    """A bare fixed-offset datetime.timezone formats without a fake [TZID] bracket."""
    dt = datetime.datetime(
        2025, 5, 1, 9, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=3))
    )
    assert _format_py_temporal(dt) == "2025-05-01T09:00:00+03:00"


def test_rejects_cross_type_and_unknown_fields() -> None:
    """Invalid cross-type fields or unknown keys fail loudly instead of being dropped."""
    with pytest.raises(IcalStoreError, match="VTODO component cannot carry dtend"):
        _dict_to_model({"type": "VTODO", "uid": "t1", "dtend": "2025-05-01"})

    with pytest.raises(IcalStoreError, match="VEVENT component cannot carry due"):
        _dict_to_model({"type": "VEVENT", "uid": "e1", "due": "2025-05-01"})

    with pytest.raises(IcalStoreError, match="Unsupported field 'bogus_prop'"):
        _dict_to_model({"type": "VEVENT", "uid": "e1", "bogus_prop": "value"})


def test_registers_vtimezone_for_exdate_and_recurrence_id() -> None:
    """Initial components register VTIMEZONE for TZIDs in dtstart, exdate, and recurrence_id."""
    backend = IcalStoreBackend(
        [
            {
                "type": "VEVENT",
                "uid": "u1",
                "dtstart": "2025-05-01T09:00:00-04:00[America/New_York]",
                "dtend": "2025-05-01T10:00:00-04:00[America/New_York]",
                "exdate": ["2025-05-02T09:00:00-04:00[America/New_York]"],
            },
            {
                "type": "VEVENT",
                "uid": "u1",
                "recurrence_id": "2025-05-03T09:00:00-07:00[America/Los_Angeles]",
                "dtstart": "2025-05-03T11:00:00-07:00[America/Los_Angeles]",
                "dtend": "2025-05-03T12:00:00-07:00[America/Los_Angeles]",
            },
        ]
    )
    tz_ids = {c["tz_id"] for c in backend.components if c["type"] == "VTIMEZONE"}
    assert tz_ids == {"America/New_York", "America/Los_Angeles"}
