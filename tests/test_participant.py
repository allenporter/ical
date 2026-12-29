"""Tests for RFC 9073 PARTICIPANT component support."""

from __future__ import annotations

import datetime

import pytest

from ical._store_recur import find_unused_timezones
from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.freebusy import FreeBusy
from ical.journal import Journal
from ical.location import Location
from ical.participant import Participant, ParticipantType
from ical.resource import Resource, ResourceType
from ical.timezone import Timezone
from ical.todo import Todo
from ical.types import (
    ExtraProperty,
    ExtraPropertyParameter,
    Geo,
    Link,
    LinkValueType,
    StructuredData,
    StructuredDataValueType,
    StyledDescription,
    StyledDescriptionValueType,
)


def _event_with_participant(
    *participant_lines: str, extra_event_lines: tuple[str, ...] = ()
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
            "BEGIN:PARTICIPANT",
            *participant_lines,
            "END:PARTICIPANT",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


def test_participant_full_roundtrip_on_event() -> None:
    """PARTICIPANT with modeled properties and nested VLOCATION/VRESOURCE round-trips cleanly."""
    ics = _event_with_participant(
        "UID:part-1",
        "PARTICIPANT-TYPE:speaker",
        "CALENDAR-ADDRESS:mailto:speaker@example.com",
        "SUMMARY:Keynote Speaker",
        "DESCRIPTION:Opening keynote",
        "GEO:37.386013;-122.082932",
        "URL:https://example.com/speakers/alice",
        "LOCATION:Main Stage",
        "LOCATION:Green Room",
        "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Keynote</p>",
        "STRUCTURED-DATA;VALUE=URI:https://example.com/speakers/alice.vcf",
        "CONCEPT:https://example.com/concepts/keynote",
        "REFID:track-1",
        "LINK;VALUE=URI;LINKREL=describedby:https://example.com/bio.html",
        "X-BADGE:VIP",
        "BEGIN:VLOCATION",
        "UID:loc-green-room",
        "NAME:Green Room",
        "END:VLOCATION",
        "BEGIN:VRESOURCE",
        "UID:res-mic-1",
        "NAME:Lapel Mic",
        "RESOURCE-TYPE:REMOTE-CONFERENCE-AUDIO",
        "END:VRESOURCE",
        extra_event_lines=("ATTENDEE:mailto:speaker@example.com",),
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    participants = calendar.events[0].participants
    assert len(participants) == 1
    part = participants[0]
    assert part.uid == "part-1"
    assert part.participant_type == ParticipantType.SPEAKER
    assert part.calendar_address == "mailto:speaker@example.com"
    assert part.summary == "Keynote Speaker"
    assert part.description == "Opening keynote"
    assert part.geo == Geo(lat=37.386013, lng=-122.082932)
    assert part.url == "https://example.com/speakers/alice"
    assert part.location == ["Main Stage", "Green Room"]
    assert part.styled_description == [
        StyledDescription(
            value="<p>Keynote</p>",
            value_type=StyledDescriptionValueType.TEXT,
            fmttype="text/html",
        )
    ]
    assert part.structured_data == [
        StructuredData(
            value="https://example.com/speakers/alice.vcf",
            value_type=StructuredDataValueType.URI,
        )
    ]
    assert part.concept == ["https://example.com/concepts/keynote"]
    assert part.refid == ["track-1"]
    assert part.link == [
        Link(
            value="https://example.com/bio.html",
            value_type=LinkValueType.URI,
            linkrel="describedby",
        )
    ]
    assert part.extras == [ExtraProperty(name="x-badge", value="VIP")]
    assert len(part.locations) == 1
    assert part.locations[0].uid == "loc-green-room"
    assert len(part.structured_resources) == 1
    assert part.structured_resources[0].uid == "res-mic-1"
    assert (
        part.structured_resources[0].resource_type
        == ResourceType.REMOTE_CONFERENCE_AUDIO
    )

    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "BEGIN:PARTICIPANT\r\n" in serialized
    assert "PARTICIPANT-TYPE:SPEAKER\r\n" in serialized
    reparsed = IcsCalendarStream.calendar_from_ics(serialized)
    assert reparsed.events[0].participants == participants


def test_participant_type_allows_order_param_roundtrip() -> None:
    """RFC 9073 §6.2 explicitly permits ORDER on single-instance PARTICIPANT-TYPE."""
    ics = _event_with_participant(
        "UID:part-ordered",
        "PARTICIPANT-TYPE;ORDER=1:SPEAKER",
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    part = calendar.events[0].participants[0]
    assert part.order == 1
    serialized = IcsCalendarStream.calendar_to_ics(
        calendar, options=EncodeOptions(crlf=True)
    )
    assert "PARTICIPANT-TYPE;ORDER=1:SPEAKER\r\n" in serialized
    assert "\r\nORDER:" not in serialized


def test_participant_direct_construction_with_order() -> None:
    """Participant.order writes ORDER onto PARTICIPANT-TYPE and equals parsed equivalent."""
    start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)
    part = Participant(uid="p-1", participant_type=ParticipantType.SPEAKER, order=2)
    cal = Calendar(events=[Event(dtstart=start, dtend=end, participants=[part])])
    ics = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    assert "PARTICIPANT-TYPE;ORDER=2:SPEAKER\r\n" in ics
    assert "\r\nORDER:" not in ics

    reparsed = IcsCalendarStream.calendar_from_ics(ics).events[0].participants[0]
    assert reparsed == part
    assert Participant.model_validate(part) == part
    assert Participant.model_validate_json(reparsed.model_dump_json()) == reparsed


def test_participant_clearing_order_omits_order_param() -> None:
    """Clearing Participant.order removes ORDER from PARTICIPANT-TYPE on serialization."""
    ics = _event_with_participant("UID:p-1", "PARTICIPANT-TYPE;ORDER=2:SPEAKER")
    cal = IcsCalendarStream.calendar_from_ics(ics)
    updated = cal.events[0].participants[0].copy_and_validate({"order": None})
    cal.events[0].participants = [updated]
    cleared_ics = IcsCalendarStream.calendar_to_ics(
        cal, options=EncodeOptions(crlf=True)
    )
    assert "PARTICIPANT-TYPE:SPEAKER\r\n" in cleared_ics
    assert "ORDER=" not in cleared_ics


def test_participant_wire_order_property_stays_in_extras() -> None:
    """A non-standard wire property named ORDER (even with params) stays in extras."""
    ics = _event_with_participant(
        "UID:p-1",
        "PARTICIPANT-TYPE;ORDER=1:SPEAKER",
        "ORDER;LABEL=custom:5",
        "BEGIN:VLOCATION",
        "UID:loc-1",
        "NAME:Stage",
        "END:VLOCATION",
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    part = cal.events[0].participants[0]
    assert part.order == 1
    assert part.extras == [
        ExtraProperty(
            name="order",
            value="5",
            params=[ExtraPropertyParameter(name="LABEL", values=["custom"])],
        )
    ]
    assert Participant.model_validate_json(part.model_dump_json()) == part
    serialized = IcsCalendarStream.calendar_to_ics(
        cal, options=EncodeOptions(crlf=True)
    )
    assert "ORDER;LABEL=custom:5\r\n" in serialized
    assert "PARTICIPANT-TYPE;ORDER=1:SPEAKER\r\n" in serialized


def test_non_component_repeated_participant_property_in_vcalendar_does_not_crash() -> (
    None
):
    """Repeated non-component PARTICIPANT properties in VCALENDAR go to extras cleanly."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "PARTICIPANT:foo\r\n"
        "PARTICIPANT:bar\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert [e.value for e in cal.extras] == ["foo", "bar"]


def test_participant_type_accepts_custom_iana_token() -> None:
    """PARTICIPANT-TYPE accepts valid non-standard IANA tokens via ExtensibleEnum."""
    ics = _event_with_participant("UID:part-custom", "PARTICIPANT-TYPE:X-MODERATOR")
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    part = calendar.events[0].participants[0]
    assert part.participant_type == "X-MODERATOR"
    assert isinstance(part.participant_type, ParticipantType)


def test_participant_direct_construction_on_all_parent_components() -> None:
    """Participant subcomponents serialize and parse on Event, Todo, Journal, and FreeBusy."""
    part = Participant(
        uid="part-1",
        participant_type=ParticipantType.SPONSOR,
        summary="Acme Corp",
        locations=[Location(uid="loc-booth", name="Booth 1")],
        structured_resources=[
            Resource(
                uid="res-screen", name="Display", resource_type=ResourceType.PROJECTOR
            )
        ],
    )
    start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)
    cal = Calendar(
        events=[Event(summary="Conf", dtstart=start, dtend=end, participants=[part])],
        todos=[Todo(summary="Prep", participants=[part])],
        journal=[Journal(summary="Log", dtstart=start, participants=[part])],
        freebusy=[FreeBusy(dtstart=start, dtend=end, participants=[part])],
    )
    ics = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    reparsed = IcsCalendarStream.calendar_from_ics(ics)
    assert reparsed.events[0].participants == [part]
    assert reparsed.todos[0].participants == [part]
    assert reparsed.journal[0].participants == [part]
    assert reparsed.freebusy[0].participants == [part]


def test_participant_uid_valid_target_for_link_value_uid() -> None:
    """Calendar LINK VALUE=UID validation recognizes nested PARTICIPANT UIDs."""
    ics = _event_with_participant(
        "UID:part-target-1",
        "PARTICIPANT-TYPE:SPEAKER",
        extra_event_lines=("LINK;VALUE=UID;LINKREL=related:part-target-1",),
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    assert calendar.events[0].link[0].value == "part-target-1"


@pytest.mark.parametrize(
    "participant_lines",
    [
        pytest.param(("UID:   ", "PARTICIPANT-TYPE:SPEAKER"), id="whitespace-uid"),
        pytest.param(
            ("UID:part-1", "PARTICIPANT-TYPE:SPEAKER", "URL:not-a-uri"),
            id="invalid-url",
        ),
        pytest.param(
            ("UID:part-1", "PARTICIPANT-TYPE:SPEAKER", "SUMMARY;ORDER=1:Alice"),
            id="order-on-single-valued-summary",
        ),
        pytest.param(
            (
                "UID:part-1",
                "PARTICIPANT-TYPE:SPEAKER",
                "CALENDAR-ADDRESS;ORDER=1:mailto:a@example.com",
            ),
            id="order-on-single-valued-calendar-address",
        ),
    ],
)
def test_participant_rejects_invalid_wire(participant_lines: tuple[str, ...]) -> None:
    """Malformed PARTICIPANT components raise CalendarParseError."""
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(_event_with_participant(*participant_lines))


@pytest.mark.parametrize("bad_value", [123, None, "", "bad type!"])
def test_participant_type_rejects_invalid_values(bad_value: object) -> None:
    """ParticipantType rejects non-strings and malformed tokens."""
    with pytest.raises(ValueError):
        ParticipantType(bad_value)


def test_participant_strict_rejects_disallowed_nested_subcomponent() -> None:
    """CompatOptions.strict() rejects disallowed subcomponents nested inside PARTICIPANT."""
    ics = _event_with_participant(
        "UID:part-1",
        "PARTICIPANT-TYPE:SPEAKER",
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


def test_participant_copy_and_validate_preserves_fields() -> None:
    """copy_and_validate preserves PARTICIPANT fields including custom ParticipantType."""
    ics = _event_with_participant(
        "UID:part-1",
        "PARTICIPANT-TYPE:X-HOST",
        "SUMMARY:Host",
    )
    calendar = IcsCalendarStream.calendar_from_ics(ics)
    copied = calendar.events[0].copy_and_validate({"summary": "Updated"})
    assert copied.participants == calendar.events[0].participants


@pytest.mark.parametrize(
    "placement",
    [
        pytest.param("direct", id="direct"),
        pytest.param("vlocation", id="nested-vlocation"),
        pytest.param("vresource", id="nested-vresource"),
    ],
)
def test_participant_extras_tzid_prevents_timezone_pruning(placement: str) -> None:
    """TZID params inside PARTICIPANT and nested VLOCATION/VRESOURCE keep VTIMEZONE in use."""
    tz = Timezone.from_tzif("America/Los_Angeles")
    tz_extra = ExtraProperty(
        name="x-checkin",
        value="20250501T090000",
        params=[ExtraPropertyParameter(name="TZID", values=["America/Los_Angeles"])],
    )
    participant = {
        "direct": Participant(
            uid="p-1", participant_type=ParticipantType.SPEAKER, extras=[tz_extra]
        ),
        "vlocation": Participant(
            uid="p-2",
            participant_type=ParticipantType.SPEAKER,
            locations=[Location(uid="l-1", extras=[tz_extra])],
        ),
        "vresource": Participant(
            uid="p-3",
            participant_type=ParticipantType.SPEAKER,
            structured_resources=[Resource(uid="r-1", extras=[tz_extra])],
        ),
    }[placement]
    start = datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC)
    end = datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC)

    cal_event = Calendar(
        timezones=[tz],
        events=[Event(dtstart=start, dtend=end, participants=[participant])],
    )
    assert find_unused_timezones(cal_event, {"America/Los_Angeles"}) == set()

    cal_fb = Calendar(
        timezones=[tz],
        freebusy=[FreeBusy(dtstart=start, dtend=end, participants=[participant])],
    )
    assert find_unused_timezones(cal_fb, {"America/Los_Angeles"}) == set()
