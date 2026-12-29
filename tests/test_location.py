"""Tests for RFC 9073 VLOCATION component support."""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.location import Location
from ical.todo import Todo
from ical.types import ExtraProperty, ExtraPropertyParameter, Geo


def _event_with_vlocation(*vlocation_lines: str) -> str:
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//Test//EN",
            "BEGIN:VEVENT",
            "UID:evt-1",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            "BEGIN:VLOCATION",
            *vlocation_lines,
            "END:VLOCATION",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def test_construct_location() -> None:
    """Constructing Location programmatically preserves all fields including name."""
    location = Location(
        uid="123456-abcdef-98765432",
        name="The venue",
        description="Main concert hall, 2nd floor",
        geo=Geo(lat=40.7651, lng=-73.9799),
        location_type=["auditorium"],
        extras=[ExtraProperty(name="X-FLOOR", value="2")],
    )
    assert location.uid == "123456-abcdef-98765432"
    assert location.name == "The venue"
    assert location.description == "Main concert hall, 2nd floor"
    assert location.geo == Geo(lat=40.7651, lng=-73.9799)
    assert location.location_type == ["auditorium"]
    assert location.extras == [ExtraProperty(name="X-FLOOR", value="2")]


def test_location_requires_uid() -> None:
    """RFC 9073 §7.2 requires UID on VLOCATION."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(_event_with_vlocation())


@pytest.mark.parametrize(
    "vlocation_lines",
    [
        pytest.param(("UID:loc-1", "UID:loc-2"), id="duplicate-uid"),
        pytest.param(
            ("UID:loc-1", "LOCATION-TYPE:hotel", "LOCATION-TYPE:restaurant"),
            id="duplicate-location-type",
        ),
    ],
)
def test_duplicate_single_valued_property_rejected(
    vlocation_lines: tuple[str, ...],
) -> None:
    """RFC 9073 §7.2 forbids repeating single-valued properties on VLOCATION."""
    with pytest.raises(CalendarParseError, match="Expected one value for field"):
        IcsCalendarStream.calendar_from_ics(_event_with_vlocation(*vlocation_lines))


def test_vevent_multiple_vlocations_and_legacy_location() -> None:
    """Multiple VLOCATIONs coexist with RFC 5545 LOCATION and round-trip cleanly."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//Test//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:evt-concert\r\n"
        "DTSTAMP:20250315T120000Z\r\n"
        "SUMMARY:Beethoven Piano Sonatas\r\n"
        "DTSTART:20250315T150000Z\r\n"
        "DTEND:20250315T163000Z\r\n"
        "LOCATION:123 Main St\\, Springfield\r\n"
        "BEGIN:VLOCATION\r\n"
        "UID:123456-abcdef-98765432\r\n"
        "NAME:The venue\r\n"
        "DESCRIPTION:Main concert hall\\, 2nd floor\r\n"
        "GEO:40.7651;-73.9799\r\n"
        "LOCATION-TYPE:AUDITORIUM\r\n"
        "END:VLOCATION\r\n"
        "BEGIN:VLOCATION\r\n"
        "UID:123456-abcdef-87654321\r\n"
        "NAME:Parking for the venue\r\n"
        "LOCATION-TYPE:PARKING\r\n"
        "END:VLOCATION\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    event = calendar.events[0]
    assert event.location == "123 Main St, Springfield"
    assert event.locations == [
        Location(
            uid="123456-abcdef-98765432",
            name="The venue",
            description="Main concert hall, 2nd floor",
            geo=Geo(lat=40.7651, lng=-73.9799),
            location_type=["AUDITORIUM"],
        ),
        Location(
            uid="123456-abcdef-87654321",
            name="Parking for the venue",
            location_type=["PARKING"],
        ),
    ]

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert serialized.count("BEGIN:VLOCATION\r\n") == 2
    assert "LOCATION:123 Main St\\, Springfield\r\n" in serialized
    assert "GEO:40.7651;-73.9799\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].location == event.location
    assert reparsed.events[0].locations == event.locations


@pytest.mark.parametrize(
    ("raw_line", "expected_parsed"),
    [
        pytest.param("LOCATION-TYPE:AUDITORIUM", ["AUDITORIUM"], id="single"),
        pytest.param(
            "LOCATION-TYPE:hotel,restaurant",
            ["hotel", "restaurant"],
            id="comma-separated",
        ),
        pytest.param(
            r"LOCATION-TYPE:hotel\,suite,path\\dir,cafe",
            ["hotel,suite", "path\\dir", "cafe"],
            id="escaped-comma-and-backslash",
        ),
        pytest.param("LOCATION-TYPE:", [""], id="empty-value"),
        pytest.param(
            "LOCATION-TYPE;LANGUAGE=en;X-CUSTOM=1:hotel,restaurant",
            ["hotel", "restaurant"],
            id="with-params",
        ),
    ],
)
def test_location_type_roundtrip(raw_line: str, expected_parsed: list[str]) -> None:
    """LOCATION-TYPE preserves delimiters, escapes, and parameters on a single line."""
    ics = _event_with_vlocation("UID:loc-1", raw_line)
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    location = calendar.events[0].locations[0]
    assert location.name is None
    assert location.location_type == expected_parsed

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert serialized.count("LOCATION-TYPE") == 1
    assert f"{raw_line}\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].locations[0].location_type == expected_parsed


def test_location_structured_data_and_unknown_props_in_extras() -> None:
    """STRUCTURED-DATA and unknown properties are captured in extras and round-trip."""
    ics = _event_with_vlocation(
        "UID:loc-1",
        'STRUCTURED-DATA;VALUE=URI;SCHEMA="https://schema.org/Place":'
        "https://example.com/venue.jsonld",
        "X-ROOM-NUMBER:402",
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    location = calendar.events[0].locations[0]
    assert location.extras == [
        ExtraProperty(
            name="structured-data",
            value="https://example.com/venue.jsonld",
            params=[
                ExtraPropertyParameter(name="VALUE", values=["URI"]),
                ExtraPropertyParameter(
                    name="SCHEMA", values=["https://schema.org/Place"]
                ),
            ],
        ),
        ExtraProperty(name="x-room-number", value="402", params=None),
    ]

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].locations[0] == location


def test_location_copy_and_validate_preserves_fields() -> None:
    """copy_and_validate preserves name, location_type, and untouched params."""
    ics = _event_with_vlocation(
        "UID:loc-1",
        "NAME:Main Hall",
        "LOCATION-TYPE;LANGUAGE=en:auditorium,theater",
    )
    location = IcsCalendarStream.calendar_from_ics(ics).events[0].locations[0]
    copied = location.copy_and_validate({"description": "Updated"})
    assert isinstance(copied, Location)
    assert copied.name == "Main Hall"
    assert copied.description == "Updated"
    assert copied.location_type == ["auditorium", "theater"]

    serialized = IcsCalendarStream.calendar_to_ics(
        Calendar(
            events=[
                Event(
                    uid="evt-copy",
                    dtstart=datetime.datetime(2025, 3, 15, 15, 0, tzinfo=datetime.UTC),
                    locations=[copied],
                )
            ]
        ),
        options=EncodeOptions(crlf=True),
    )
    assert "LOCATION-TYPE;LANGUAGE=en:auditorium,theater\r\n" in serialized


def test_programmatic_locations_on_all_components() -> None:
    """All four RFC 9073 parent models accept Location instances and omit empty LOCATION-TYPE."""
    loc = Location(uid="loc-shared", name="HQ")
    calendar = Calendar(
        events=[Event(uid="e1", dtstart=datetime.date(2025, 3, 15), locations=[loc])],
        todos=[Todo(uid="t1", locations=[loc])],
        journal=[Journal(uid="j1", locations=[loc])],
        freebusy=[FreeBusy(uid="f1", locations=[loc])],
    )
    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "LOCATION-TYPE" not in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].locations == [loc]
    assert reparsed.todos[0].locations == [loc]
    assert reparsed.journal[0].locations == [loc]
    assert reparsed.freebusy[0].locations == [loc]


def test_location_type_rejects_order_param() -> None:
    """ORDER on single-instance VLOCATION LOCATION-TYPE is rejected."""
    ics = _event_with_vlocation("UID:loc-1", "LOCATION-TYPE;ORDER=1:hotel")
    with pytest.raises(CalendarParseError, match="single-instance property"):
        IcsCalendarStream.calendar_from_ics(ics)
