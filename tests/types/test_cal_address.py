"""Tests for RELATED-TO data types."""

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.component import ComponentModel
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import CalAddress, CalendarUserType, ParticipationStatus, Role, Uri


class FakeModel(ComponentModel):
    """Model under test."""

    example: CalAddress


def test_caladdress_role() -> None:
    """Test for no explicit reltype specified."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="attendee",
                    value="mailto:mrbig@example.com",
                    params=[
                        ParsedPropertyParameter(name="ROLE", values=["CHAIR"]),
                        ParsedPropertyParameter(name="CUTYPE", values=["INDIVIDUAL"]),
                    ],
                )
            ]
        },
    )
    assert model.example
    assert model.example.uri == "mailto:mrbig@example.com"
    assert model.example.role == Role.CHAIR
    assert model.example.user_type == "INDIVIDUAL"


def test_caladdress_role_parse_failure() -> None:
    """Test for no explicit reltype specified."""
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="attendee",
                    value="mailto:mrbig@example.com",
                    params=[
                        ParsedPropertyParameter(name="ROLE", values=["OTHER-ROLE"]),
                        ParsedPropertyParameter(name="CUTYPE", values=["OTHER-CUTYPE"]),
                    ],
                )
            ]
        },
    )
    assert model.example
    assert model.example.uri == "mailto:mrbig@example.com"
    assert model.example.role == "OTHER-ROLE"
    assert model.example.user_type == "OTHER-CUTYPE"


def test_caladdress_enums_case_insensitive() -> None:
    """Test case-insensitive lookup on CalendarUserType, ParticipationStatus, and Role."""
    assert CalendarUserType("individual") == CalendarUserType.INDIVIDUAL
    assert CalendarUserType("Group") == CalendarUserType.GROUP
    assert ParticipationStatus("needs-action") == ParticipationStatus.NEEDS_ACTION
    assert ParticipationStatus("Accepted") == ParticipationStatus.ACCEPTED
    assert Role("req-participant") == Role.REQUIRED
    assert Role("Chair") == Role.CHAIR


def test_encode_caladdress_rsvp_false_and_repeated_uri_params() -> None:
    """RSVP=FALSE is preserved and repeated URI parameter lists are not aliased."""
    addr = CalAddress(
        uri=Uri("mailto:a@example.com"),
        RSVP=False,
        **{
            "DELEGATED-FROM": [Uri("mailto:b@example.com"), Uri("mailto:c@example.com")]
        },
    )
    encoded = FakeModel(example=addr).__encode_component_root__().properties[0]
    assert encoded.value == "mailto:a@example.com"
    assert encoded.params == [
        ParsedPropertyParameter(
            name="DELEGATED-FROM",
            values=["mailto:b@example.com", "mailto:c@example.com"],
        ),
        ParsedPropertyParameter(name="RSVP", values=["FALSE"]),
    ]
    assert addr.delegator is not None
    assert encoded.params[0].values is not addr.delegator


@pytest.mark.parametrize(
    ("line", "field", "value"),
    [
        (
            "ATTENDEE;EMAIL=user@example.com:urn:uuid:1",
            "email",
            "user@example.com",
        ),
        (
            "ATTENDEE;SCHEDULE-AGENT=CLIENT:mailto:user@example.com",
            "schedule_agent",
            "CLIENT",
        ),
        (
            "ATTENDEE;SCHEDULE-FORCE-SEND=REQUEST:mailto:user@example.com",
            "schedule_force_send",
            "REQUEST",
        ),
        (
            'ATTENDEE;SCHEDULE-STATUS="2.0,2.4":mailto:user@example.com',
            "schedule_status",
            "2.0,2.4",
        ),
    ],
    ids=["email", "schedule-agent", "schedule-force-send", "schedule-status"],
)
def test_caladdress_contact_and_scheduling_params_round_trip(
    line: str, field: str, value: str
) -> None:
    """RFC 7986 `EMAIL` and RFC 6638 `SCHEDULE-*` parameters are readable and survive encoding."""
    calendar = IcsCalendarStream.calendar_from_ics(
        "BEGIN:VCALENDAR\r\n"
        "PRODID:-//Test//EN\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:scheduling-params\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        f"{line}\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )

    assert getattr(calendar.events[0].attendees[0], field) == value
    assert line in IcsCalendarStream.calendar_to_ics(calendar).splitlines()
