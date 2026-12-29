"""Tests for RFC 9073 VRESOURCE component support."""

from __future__ import annotations

import datetime

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.resource import Resource, ResourceType
from ical.todo import Todo
from ical.types import (
    ExtraProperty,
    ExtraPropertyParameter,
    Geo,
    Link,
    LinkValueType,
    StructuredData,
    StructuredDataValueType,
)
from ical._store_recur import find_unused_timezones
from ical.timezone import Timezone


def _event_with_vresource(
    *vresource_lines: str, extra_event_lines: tuple[str, ...] = ()
) -> str:
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Test//Test//EN",
            "BEGIN:VEVENT",
            "UID:evt-1",
            "DTSTAMP:20250315T120000Z",
            "DTSTART:20250315T150000Z",
            *extra_event_lines,
            "BEGIN:VRESOURCE",
            *vresource_lines,
            "END:VRESOURCE",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def test_resource_full_roundtrip_on_event() -> None:
    """VRESOURCE with all modeled properties round-trips cleanly on VEVENT."""
    ics = _event_with_vresource(
        "UID:res-1",
        "NAME:Main Projector",
        "DESCRIPTION:4K laser projector",
        "GEO:37.386013;-122.082932",
        "RESOURCE-TYPE:projector",
        "STRUCTURED-DATA;VALUE=URI:https://dir.example.com/projectors/3d.vcf",
        "CONCEPT:https://example.com/concepts/av-equipment",
        "REFID:av-group-1",
        "LINK;VALUE=URI;LINKREL=describedby:https://example.com/manual.pdf",
        "X-ASSET-TAG:PROJ-42",
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    resources = calendar.events[0].structured_resources
    assert len(resources) == 1
    resource = resources[0]
    assert resource.uid == "res-1"
    assert resource.name == "Main Projector"
    assert resource.description == "4K laser projector"
    assert resource.geo == Geo(lat=37.386013, lng=-122.082932)
    assert resource.resource_type == ResourceType.PROJECTOR
    assert resource.structured_data == [
        StructuredData(
            value="https://dir.example.com/projectors/3d.vcf",
            value_type=StructuredDataValueType.URI,
        )
    ]
    assert resource.concept == ["https://example.com/concepts/av-equipment"]
    assert resource.refid == ["av-group-1"]
    assert resource.link == [
        Link(
            value="https://example.com/manual.pdf",
            value_type=LinkValueType.URI,
            linkrel="describedby",
        )
    ]
    assert resource.extras == [ExtraProperty(name="x-asset-tag", value="PROJ-42")]

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "BEGIN:VRESOURCE\r\n" in serialized
    assert "RESOURCE-TYPE:PROJECTOR\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].structured_resources == resources


def test_resource_coexists_with_rfc5545_resources_property() -> None:
    """RFC 9073 VRESOURCE subcomponents coexist with RFC 5545 RESOURCES property."""
    ics = _event_with_vresource(
        "UID:res-1",
        "NAME:4K Projector",
        "RESOURCE-TYPE:PROJECTOR",
        extra_event_lines=("RESOURCES:EASEL,PROJECTOR",),
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    event = calendar.events[0]
    assert event.resources == ["EASEL", "PROJECTOR"]
    assert len(event.structured_resources) == 1
    assert event.structured_resources[0].uid == "res-1"

    reparsed = IcsCalendarStream.calendar_from_ics(
        IcsCalendarStream.calendar_to_ics(calendar, options=EncodeOptions(crlf=True))
    )
    assert reparsed.events[0].resources == ["EASEL", "PROJECTOR"]
    assert reparsed.events[0].structured_resources == event.structured_resources


def test_resource_type_accepts_custom_iana_token() -> None:
    """RESOURCE-TYPE accepts valid non-standard IANA tokens via ExtensibleEnum."""
    ics = _event_with_vresource("UID:res-custom", "RESOURCE-TYPE:X-WHITEBOARD")
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    resource = calendar.events[0].structured_resources[0]
    assert resource.resource_type == "X-WHITEBOARD"
    assert isinstance(resource.resource_type, ResourceType)


def test_resource_direct_construction_on_all_parent_components() -> None:
    """Resource subcomponents serialize and parse on Event, Todo, Journal, and FreeBusy."""
    res = Resource(
        uid="res-room-1",
        name="Room 101",
        resource_type=ResourceType.ROOM,
    )
    start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)
    cal = Calendar(
        events=[
            Event(
                summary="Meeting", dtstart=start, dtend=end, structured_resources=[res]
            )
        ],
        todos=[Todo(summary="Setup", structured_resources=[res])],
        journal=[Journal(summary="Notes", dtstart=start, structured_resources=[res])],
        freebusy=[FreeBusy(dtstart=start, dtend=end, structured_resources=[res])],
    )
    ics = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    reparsed = IcsCalendarStream.calendar_from_ics(ics)
    assert reparsed.events[0].structured_resources == [res]
    assert reparsed.todos[0].structured_resources == [res]
    assert reparsed.journal[0].structured_resources == [res]
    assert reparsed.freebusy[0].structured_resources == [res]


def test_resource_uid_valid_target_for_link_value_uid() -> None:
    """Calendar LINK VALUE=UID validation recognizes nested VRESOURCE UIDs."""
    ics = _event_with_vresource(
        "UID:res-target-1",
        "NAME:Projector",
        extra_event_lines=("LINK;VALUE=UID;LINKREL=related:res-target-1",),
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.events[0].link[0].value == "res-target-1"


@pytest.mark.parametrize(
    "vresource_lines",
    [
        pytest.param(("NAME:Missing UID",), id="missing-uid"),
        pytest.param(("UID:",), id="empty-uid"),
        pytest.param(("UID:   ",), id="whitespace-uid"),
        pytest.param(
            ("UID:res-1", "RESOURCE-TYPE:bad type!"), id="invalid-resource-type"
        ),
        pytest.param(("UID:res-1", "GEO:95.0;0.0"), id="invalid-geo"),
        pytest.param(("UID:res-1", "NAME:A", "NAME:B"), id="duplicate-name"),
        pytest.param(
            ("UID:res-1", "DESCRIPTION:A", "DESCRIPTION:B"),
            id="duplicate-description",
        ),
        pytest.param(
            ("UID:res-1", "GEO:1.0;2.0", "GEO:3.0;4.0"),
            id="duplicate-geo",
        ),
        pytest.param(
            ("UID:res-1", "RESOURCE-TYPE:ROOM", "RESOURCE-TYPE:PROJECTOR"),
            id="duplicate-resource-type",
        ),
        pytest.param(
            ("UID:res-1", "RESOURCE-TYPE;ORDER=1:ROOM"),
            id="order-on-single-valued-resource-type",
        ),
        pytest.param(
            ("UID:res-1", "NAME;ORDER=1:Main Projector"),
            id="order-on-single-valued-name",
        ),
    ],
)
def test_resource_rejects_invalid_wire(vresource_lines: tuple[str, ...]) -> None:
    """Malformed VRESOURCE components raise CalendarParseError."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(_event_with_vresource(*vresource_lines))


@pytest.mark.parametrize("bad_value", [123, None, "", "bad type!"])
def test_resource_type_rejects_invalid_values(bad_value: object) -> None:
    """ResourceType rejects non-strings and malformed tokens."""
    with pytest.raises(ValueError):
        ResourceType(bad_value)


def test_resource_copy_and_validate_preserves_fields() -> None:
    """copy_and_validate preserves VRESOURCE fields including custom ResourceType tokens."""
    ics = _event_with_vresource(
        "UID:res-1",
        "NAME:Whiteboard",
        "RESOURCE-TYPE:X-WHITEBOARD",
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    copied = calendar.events[0].copy_and_validate({"summary": "Updated"})
    assert copied.structured_resources == calendar.events[0].structured_resources


def test_resource_extras_tzid_prevents_timezone_pruning() -> None:
    """TZID parameters inside VRESOURCE extras keep their VTIMEZONE in use."""
    tz = Timezone.from_tzif("America/Los_Angeles")
    res_with_tz = Resource(
        uid="res-tz",
        extras=[
            ExtraProperty(
                name="x-available-from",
                value="20250501T090000",
                params=[
                    ExtraPropertyParameter(name="TZID", values=["America/Los_Angeles"])
                ],
            )
        ],
    )
    start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)
    cal_event = Calendar(
        timezones=[tz],
        events=[Event(dtstart=start, dtend=end, structured_resources=[res_with_tz])],
    )
    assert find_unused_timezones(cal_event, {"America/Los_Angeles"}) == set()

    cal_fb = Calendar(
        timezones=[tz],
        freebusy=[
            FreeBusy(dtstart=start, dtend=end, structured_resources=[res_with_tz])
        ],
    )
    assert find_unused_timezones(cal_fb, {"America/Los_Angeles"}) == set()


def test_resource_strict_rejects_nested_subcomponent() -> None:
    """CompatOptions.strict() rejects disallowed subcomponents nested inside VRESOURCE."""
    ics = _event_with_vresource(
        "UID:res-1",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "TRIGGER:-PT15M",
        "DESCRIPTION:Hi",
        "END:VALARM",
    )
    with (
        with_compat_options(CompatOptions.strict()),
        pytest.raises(CalendarParseError, match="Unsupported component VALARM"),
    ):
        IcsCalendarStream.calendar_from_ics(ics)
