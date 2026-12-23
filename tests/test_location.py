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
from ical.parsing.component import parse_content
from ical.todo import Todo
from ical.types import ExtraProperty, ExtraPropertyParameter, Geo


def _wrap_calendar(component_lines: list[str]) -> str:
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//Test//EN",
            *component_lines,
            "END:VCALENDAR",
            "",
        ]
    )


def _location_lines(
    *extra_lines: str,
    uid: str | None = "loc-1",
) -> list[str]:
    lines = ["BEGIN:VLOCATION"]
    if uid is not None:
        lines.append(f"UID:{uid}")
    lines.extend(extra_lines)
    lines.append("END:VLOCATION")
    return lines


def test_construct_location() -> None:
    """Constructing Location programmatically preserves all fields including name."""
    location = Location(
        uid="123456-abcdef-98765432",
        name="The venue",
        description="Main concert hall, 2nd floor",
        geo=Geo(lat=40.7651, lng=-73.9799),
        location_type=["auditorium"],
        extras=[
            ExtraProperty(
                name="X-FLOOR",
                value="2",
            )
        ],
    )
    assert location.uid == "123456-abcdef-98765432"
    assert location.name == "The venue"
    assert location.description == "Main concert hall, 2nd floor"
    assert location.geo == Geo(lat=40.7651, lng=-73.9799)
    assert location.location_type == ["auditorium"]
    assert location.extras == [ExtraProperty(name="X-FLOOR", value="2")]


def test_construct_location_name_matches_component_tag() -> None:
    """A literal name equal to the component tag is not dropped."""
    location = Location(uid="loc-tag", name="vlocation")
    assert location.name == "vlocation"


def test_location_missing_name_parses_as_none() -> None:
    """A VLOCATION without a NAME property leaves name as None."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-no-name",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            "DTEND:20250315T163000Z",
            *_location_lines(),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.events[0].locations[0].name is None


def test_calendar_without_name_parses_empty_list() -> None:
    """Removing component tag injection from as_dict keeps Calendar.name empty."""
    ics = _wrap_calendar([])
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.name == []


@pytest.mark.parametrize(
    "uid_line",
    [
        pytest.param(None, id="missing-uid"),
        pytest.param("", id="empty-uid"),
        pytest.param("   ", id="whitespace-uid"),
    ],
)
def test_location_requires_non_empty_uid(uid_line: str | None) -> None:
    """RFC 9073 §7.2 requires exactly one non-empty, non-blank UID on VLOCATION."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-bad-loc",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(uid=uid_line),
            "END:VEVENT",
        ]
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.parametrize(
    "duplicate_line",
    [
        pytest.param("UID:loc-1", id="duplicate-uid"),
        pytest.param("NAME:Hall", id="duplicate-name"),
        pytest.param("DESCRIPTION:Desc", id="duplicate-description"),
        pytest.param("GEO:40.7651;-73.9799", id="duplicate-geo"),
        pytest.param("LOCATION-TYPE:hotel", id="duplicate-location-type"),
    ],
)
def test_duplicate_single_valued_property_rejected(duplicate_line: str) -> None:
    """RFC 9073 §7.2 forbids repeating UID, NAME, DESCRIPTION, GEO, or LOCATION-TYPE."""
    base = [duplicate_line] if not duplicate_line.startswith("UID:") else []
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-dup-prop",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(*base, duplicate_line),
            "END:VEVENT",
        ]
    )
    with pytest.raises(CalendarParseError, match="Expected one value for field"):
        IcsCalendarStream.calendar_from_ics(ics)


def test_vevent_multiple_vlocations_and_legacy_location() -> None:
    """Multiple VLOCATIONs coexist with RFC 5545 LOCATION and round-trip cleanly."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-concert",
            "DTSTAMP:20250315T120000Z",
            "SUMMARY:Beethoven Piano Sonatas",
            "DTSTART:20250315T150000Z",
            "DTEND:20250315T163000Z",
            "LOCATION:123 Main St\\, Springfield",
            *_location_lines(
                "NAME:The venue",
                "DESCRIPTION:Main concert hall\\, 2nd floor",
                "GEO:40.7651;-73.9799",
                "LOCATION-TYPE:AUDITORIUM",
                uid="123456-abcdef-98765432",
            ),
            *_location_lines(
                "NAME:Parking for the venue",
                "LOCATION-TYPE:PARKING",
                uid="123456-abcdef-87654321",
            ),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    event = calendar.events[0]
    assert event.location == "123 Main St, Springfield"
    assert len(event.locations) == 2
    assert event.locations[0] == Location(
        uid="123456-abcdef-98765432",
        name="The venue",
        description="Main concert hall, 2nd floor",
        geo=Geo(lat=40.7651, lng=-73.9799),
        location_type=["AUDITORIUM"],
    )
    assert event.locations[1] == Location(
        uid="123456-abcdef-87654321",
        name="Parking for the venue",
        location_type=["PARKING"],
    )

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
    ("component_lines", "attr_name"),
    [
        pytest.param(
            [
                "BEGIN:VEVENT",
                "UID:ev-1",
                "DTSTAMP:20250315T120000Z",
                "DTSTART:20250315T150000Z",
                "DTEND:20250315T160000Z",
                *_location_lines("NAME:Hall", uid="loc-ev"),
                "END:VEVENT",
            ],
            "events",
            id="vevent",
        ),
        pytest.param(
            [
                "BEGIN:VTODO",
                "UID:td-1",
                "DTSTAMP:20250315T120000Z",
                "SUMMARY:Pick up keys",
                *_location_lines("NAME:Front desk", uid="loc-td"),
                "END:VTODO",
            ],
            "todos",
            id="vtodo",
        ),
        pytest.param(
            [
                "BEGIN:VJOURNAL",
                "UID:jr-1",
                "DTSTAMP:20250315T120000Z",
                "SUMMARY:Site visit notes",
                *_location_lines("NAME:Field office", uid="loc-jr"),
                "END:VJOURNAL",
            ],
            "journal",
            id="vjournal",
        ),
        pytest.param(
            [
                "BEGIN:VFREEBUSY",
                "UID:fb-1",
                "DTSTAMP:20250315T120000Z",
                "DTSTART:20250315T150000Z",
                "DTEND:20250315T170000Z",
                *_location_lines("NAME:Studio A", uid="loc-fb"),
                "END:VFREEBUSY",
            ],
            "freebusy",
            id="vfreebusy",
        ),
    ],
)
def test_vlocation_supported_parent_components(
    component_lines: list[str], attr_name: str
) -> None:
    """VLOCATION parses and round-trips inside VEVENT, VTODO, VJOURNAL, and VFREEBUSY."""
    calendar = IcsCalendarStream.calendar_from_ics(_wrap_calendar(component_lines))
    parent = getattr(calendar, attr_name)[0]
    assert len(parent.locations) == 1
    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "BEGIN:VLOCATION\r\n" in serialized
    assert "END:VLOCATION\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert getattr(reparsed, attr_name)[0].locations == parent.locations


@pytest.mark.parametrize(
    ("raw_value", "expected_parsed", "expected_wire"),
    [
        pytest.param("AUDITORIUM", ["AUDITORIUM"], "AUDITORIUM", id="single"),
        pytest.param(
            "hotel,restaurant",
            ["hotel", "restaurant"],
            "hotel,restaurant",
            id="comma-separated",
        ),
        pytest.param(
            r"hotel\,suite,path\\dir,cafe",
            ["hotel,suite", "path\\dir", "cafe"],
            r"hotel\,suite,path\\dir,cafe",
            id="escaped-comma-and-backslash",
        ),
        pytest.param("", [""], "", id="empty-value"),
    ],
)
def test_location_type_roundtrip(
    raw_value: str, expected_parsed: list[str], expected_wire: str
) -> None:
    """LOCATION-TYPE preserves comma delimiters and escaped TEXT characters on a single line."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-loctype",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(f"LOCATION-TYPE:{raw_value}"),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    location = calendar.events[0].locations[0]
    assert location.location_type == expected_parsed

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert serialized.count("LOCATION-TYPE") == 1
    assert f"LOCATION-TYPE:{expected_wire}\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].locations[0].location_type == expected_parsed


def test_empty_location_type_list_omitted_on_serialize() -> None:
    """An empty location_type list does not emit a LOCATION-TYPE line."""
    calendar = Calendar(
        events=[
            Event(
                uid="evt-empty-lt",
                dtstart=datetime.datetime(2025, 3, 15, 15, 0, tzinfo=datetime.UTC),
                locations=[Location(uid="loc-1", name="Room 1")],
            )
        ]
    )
    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "LOCATION-TYPE" not in serialized


def test_location_type_accepts_value_text() -> None:
    """LOCATION-TYPE;VALUE=TEXT parses comma-separated values cleanly."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-lt-text",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines("LOCATION-TYPE;VALUE=TEXT:hotel,restaurant"),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.events[0].locations[0].location_type == ["hotel", "restaurant"]


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("LOCATION-TYPE;VALUE=DATE:20250101", id="value-date"),
        pytest.param("LOCATION-TYPE;VALUE=URI:https://example.com", id="value-uri"),
        pytest.param("LOCATION-TYPE;VALUE=BINARY:e30=", id="value-binary"),
        pytest.param("LOCATION-TYPE;VALUE=TEXT,URI:hotel", id="multi-value-param"),
    ],
)
def test_location_type_rejects_invalid_value_param(line: str) -> None:
    """LOCATION-TYPE rejects non-TEXT and multi-valued VALUE parameters."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-lt-bad-value",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(line),
            "END:VEVENT",
        ]
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_location_type_rejects_bare_string() -> None:
    """Direct construction requires a list of strings rather than a bare string."""
    with pytest.raises(CalendarParseError):
        Location.model_validate({"uid": "loc-1", "location_type": "auditorium"})


def test_location_type_preserves_params_on_single_line() -> None:
    """Parameters on LOCATION-TYPE stay attached once to the single serialized line."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-lt-params",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines("LOCATION-TYPE;LANGUAGE=en;X-CUSTOM=1:hotel,restaurant"),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.events[0].locations[0].location_type == ["hotel", "restaurant"]
    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert serialized.count("LOCATION-TYPE") == 1
    assert "LOCATION-TYPE;LANGUAGE=en;X-CUSTOM=1:hotel,restaurant\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].locations[0].location_type == ["hotel", "restaurant"]


def test_location_text_escaping_and_params_roundtrip() -> None:
    """NAME and DESCRIPTION preserve TEXT escapes and LANGUAGE parameters."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-text",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(
                r"NAME;LANGUAGE=fr:Salle\, A\; 1\\B",
                r"DESCRIPTION;LANGUAGE=fr:Ligne 1\nLigne 2\, fin",
            ),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    location = calendar.events[0].locations[0]
    assert location.name == "Salle, A; 1\\B"
    assert location.description == "Ligne 1\nLigne 2, fin"

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert r"NAME;LANGUAGE=fr:Salle\, A\; 1\\B" + "\r\n" in serialized
    assert r"DESCRIPTION;LANGUAGE=fr:Ligne 1\nLigne 2\, fin" + "\r\n" in serialized


def test_location_structured_data_and_unknown_props_in_extras() -> None:
    """STRUCTURED-DATA and unknown properties are captured in extras and ordered after LOCATION-TYPE."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-extra",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(
                'STRUCTURED-DATA;VALUE=URI;SCHEMA="https://schema.org/Place":'
                "https://example.com/venue.jsonld",
                "STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=application/json:"
                "e30=",
                "X-ROOM-NUMBER:402",
                "LOCATION-TYPE:office",
            ),
            "END:VEVENT",
        ]
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    location = calendar.events[0].locations[0]
    assert location.location_type == ["office"]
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
        ExtraProperty(
            name="structured-data",
            value="e30=",
            params=[
                ExtraPropertyParameter(name="VALUE", values=["BINARY"]),
                ExtraPropertyParameter(name="ENCODING", values=["BASE64"]),
                ExtraPropertyParameter(name="FMTTYPE", values=["application/json"]),
            ],
        ),
        ExtraProperty(name="x-room-number", value="402", params=None),
    ]

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert serialized.index("LOCATION-TYPE:office") < serialized.index(
        "STRUCTURED-DATA;VALUE=URI"
    )
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].locations[0] == location


def test_location_copy_and_validate_preserves_fields() -> None:
    """copy_and_validate preserves name, location_type, and untouched params."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-copy",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *_location_lines(
                "NAME:Main Hall",
                "LOCATION-TYPE;LANGUAGE=en:auditorium,theater",
            ),
            "END:VEVENT",
        ]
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


def test_parent_copy_and_validate_preserves_locations() -> None:
    """Parent Event.copy_and_validate preserves nested Location objects and fields."""
    event = Event(
        uid="evt-1",
        dtstart=datetime.datetime(2025, 3, 15, 15, 0, tzinfo=datetime.UTC),
        locations=[
            Location(
                uid="loc-1",
                name="Hall A",
                geo=Geo(lat=37.386, lng=-122.083),
                location_type=["auditorium"],
            )
        ],
    )
    copied = event.copy_and_validate({"summary": "Renamed"})
    assert isinstance(copied, Event)
    assert copied.locations == event.locations


def test_as_dict_omits_component_name_key() -> None:
    """ParsedComponent.as_dict contains only properties and child components."""
    ics = _wrap_calendar(
        [
            "BEGIN:VEVENT",
            "UID:evt-dict",
            "DTSTAMP:20250315T120000Z",
            *_location_lines(uid="loc-dict"),
            "END:VEVENT",
        ]
    )
    parsed_dict = parse_content(ics)[0].as_dict()
    assert "name" not in parsed_dict


def test_programmatic_locations_on_all_components() -> None:
    """All four RFC 9073 parent models accept Location instances programmatically."""
    loc = Location(uid="loc-shared", name="HQ")
    calendar = Calendar(
        events=[Event(uid="e1", dtstart=datetime.date(2025, 3, 15), locations=[loc])],
        todos=[Todo(uid="t1", locations=[loc])],
        journal=[Journal(uid="j1", locations=[loc])],
        freebusy=[FreeBusy(uid="f1", locations=[loc])],
    )
    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar, options=EncodeOptions(crlf=True))
    )
    assert reparsed.events[0].locations == [loc]
    assert reparsed.todos[0].locations == [loc]
    assert reparsed.journal[0].locations == [loc]
    assert reparsed.freebusy[0].locations == [loc]
