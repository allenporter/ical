"""Live RFC 9073 compliance tests for `I-W-040`-`I-W-045`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VEVENT`, `VTODO`, `VJOURNAL`, and `VFREEBUSY` for RFC 9073 §5.1
`ORDER`, §5.3 `DERIVED`, §6.5 `STYLED-DESCRIPTION`, §6.6 `STRUCTURED-DATA`,
§6.2/§7.1 `PARTICIPANT`, and §7.3 `VRESOURCE`, pairing passing controls with
narrow `xfail(strict=True)` burndowns for documented `not_implemented` gaps in
`docs/rfcs/status/rfc9073.yaml`.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError

from .builders import wrap_component, wrap_vcalendar, wrap_vevent
from .conftest import IcsRoundtripFn, WireCheckFn


def _component_ics(component_kind: str, extra_lines: list[str]) -> str:
    """Build a minimal valid VCALENDAR wrapping a single component with extra lines."""
    if component_kind == "VEVENT":
        return wrap_vevent(extra_lines, uid="evt-9073-1", dtstamp="20250501T080000Z")
    uid_map = {
        "VTODO": "todo-9073-1",
        "VJOURNAL": "jour-9073-1",
        "VFREEBUSY": "fb-9073-1",
    }
    return wrap_component(
        component_kind,
        extra_lines,
        uid=uid_map[component_kind],
        dtstamp="20250501T080000Z",
    )


# ---------------------------------------------------------------------------
# I-W-040: RFC 9073 §5.1 (ORDER Parameter)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-040")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
def test_rfc9073_order_on_comment_roundtrip_control(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: ORDER>=1 on multi-instance COMMENT sorts and round-trips cleanly."""
    ics_before = _component_ics(
        component_kind,
        ["COMMENT;ORDER=2:Second note", "COMMENT;ORDER=1:First note"],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-040", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors

    components = {
        "VEVENT": cal.events,
        "VTODO": cal.todos,
        "VJOURNAL": cal.journal,
    }[component_kind]
    assert components[0].comment == ["First note", "Second note"]


@pytest.mark.spec_invariant("I-W-040")
def test_rfc9073_order_sorts_absent_last_and_preserves_ties(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §5.1: Absent ORDER sorts last and tied ORDER values preserve wire order."""
    ics_before = _component_ics(
        "VEVENT",
        [
            "COMMENT:Unordered",
            "COMMENT;ORDER=2:Second",
            "COMMENT;ORDER=1:First A",
            "COMMENT;ORDER=1:First B",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-040", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
    assert cal.events[0].comment == ["First A", "First B", "Second", "Unordered"]


@pytest.mark.spec_invariant("I-W-040")
def test_rfc9073_order_sorts_participants_by_participant_type_order(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §5.1/§6.2: PARTICIPANT-TYPE ORDER sorts PARTICIPANT components with absent last."""
    ics_before = _component_ics(
        "VEVENT",
        [
            "BEGIN:PARTICIPANT",
            "UID:p-opener",
            "PARTICIPANT-TYPE;ORDER=2:PERFORMER",
            "SUMMARY:Opener",
            "END:PARTICIPANT",
            "BEGIN:PARTICIPANT",
            "UID:p-sponsor",
            "PARTICIPANT-TYPE:SPONSOR",
            "SUMMARY:Sponsor",
            "END:PARTICIPANT",
            "BEGIN:PARTICIPANT",
            "UID:p-headliner",
            "PARTICIPANT-TYPE;ORDER=1:PERFORMER",
            "SUMMARY:Headliner",
            "END:PARTICIPANT",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-040", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
    assert [p.summary for p in cal.events[0].participants] == [
        "Headliner",
        "Opener",
        "Sponsor",
    ]
    assert [p.order for p in cal.events[0].participants] == [1, 2, None]


@pytest.mark.spec_invariant("I-W-040")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param("COMMENT;ORDER=0:Zero", id="order-zero"),
        pytest.param("COMMENT;ORDER=first:Bad", id="order-non-int"),
        pytest.param("SUMMARY;ORDER=1:Meeting", id="order-on-single-instance"),
    ],
)
def test_rfc9073_order_rejects_invalid_wire(
    bad_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §5.1: ORDER < 1, non-integer, or on single-instance properties MUST fail."""
    bad_ics = _component_ics("VEVENT", [bad_line])
    assert wire_check("I-W-040", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant("I-W-040")
def test_rfc9073_order_on_attach_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §5.1: ORDER on non-TEXT multi-instance ATTACH round-trips cleanly."""
    ics_before = _component_ics(
        "VEVENT",
        ["ATTACH;ORDER=1:https://example.com/agenda.pdf"],
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-040", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-041: RFC 9073 §5.3 (DERIVED Parameter)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-041")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL"])
def test_rfc9073_derived_true_roundtrip_control(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: DERIVED=TRUE on DESCRIPTION round-trips cleanly."""
    ics_before = _component_ics(
        component_kind,
        ["DESCRIPTION;DERIVED=TRUE:Plain text rendering"],
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-041", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-041")
def test_rfc9073_derived_rejects_invalid_value(wire_check: WireCheckFn) -> None:
    """RFC 9073 §5.3: Non-boolean DERIVED parameter value MUST raise CalendarParseError."""
    bad_ics = _component_ics("VEVENT", ["DESCRIPTION;DERIVED=YES:Plain text"])
    assert wire_check("I-W-041", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


# ---------------------------------------------------------------------------
# I-W-042: RFC 9073 §6.5 (STYLED-DESCRIPTION Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-042")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"])
def test_rfc9073_styled_description_valid_roundtrip_control(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: valid STYLED-DESCRIPTION variants round-trip without loss."""
    ics_before = _component_ics(
        component_kind,
        [
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Hello</p>",
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/plain;DERIVED=TRUE:Hello",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-042", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors

    components = {
        "VEVENT": cal.events,
        "VTODO": cal.todos,
        "VJOURNAL": cal.journal,
        "VFREEBUSY": cal.freebusy,
    }[component_kind]
    assert len(components[0].styled_description) == 2
    assert components[0].styled_description[0].value == "<p>Hello</p>"
    assert components[0].styled_description[0].fmttype == "text/html"
    assert components[0].styled_description[1].derived is True


@pytest.mark.spec_invariant("I-W-042")
def test_rfc9073_styled_description_in_valarm_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: STYLED-DESCRIPTION inside VALARM round-trips without loss."""
    ics_before = _component_ics(
        "VEVENT",
        [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "TRIGGER:-PT15M",
            "DESCRIPTION:Reminder",
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Reminder</p>",
            "END:VALARM",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-042", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
    assert len(cal.events[0].alarm[0].styled_description) == 1
    assert cal.events[0].alarm[0].styled_description[0].value == "<p>Reminder</p>"


@pytest.mark.spec_invariant("I-W-042")
def test_rfc9073_styled_description_unknown_value_type_ignored(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §6.5: Unknown future VALUE types on STYLED-DESCRIPTION are ignored."""
    ics_before = _component_ics(
        "VEVENT",
        [
            "STYLED-DESCRIPTION;VALUE=X-FUTURE;DERIVED=TRUE:opaque",
            "STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=text/html:<p>Hello</p>",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-042", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
    assert len(cal.events[0].styled_description) == 1
    assert cal.events[0].styled_description[0].value == "<p>Hello</p>"


@pytest.mark.spec_invariant("I-W-042")
@pytest.mark.parametrize(
    "bad_lines",
    [
        pytest.param(["STYLED-DESCRIPTION:<p>Hello</p>"], id="missing-value"),
        pytest.param(["STYLED-DESCRIPTION;VALUE=URI:not-a-uri"], id="invalid-uri"),
        pytest.param(
            [
                "STYLED-DESCRIPTION;VALUE=TEXT:<p>First</p>",
                "STYLED-DESCRIPTION;VALUE=TEXT:<p>Second</p>",
            ],
            id="two-non-derived",
        ),
        pytest.param(
            [
                "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=TRUE:<p>First</p>",
                "STYLED-DESCRIPTION;VALUE=TEXT;DERIVED=TRUE:<p>Second</p>",
            ],
            id="all-derived",
        ),
        pytest.param(
            ["STYLED-DESCRIPTION;VALUE=TEXT;FMTTYPE=not-mime:<p>Hi</p>"],
            id="invalid-fmttype",
        ),
    ],
)
def test_rfc9073_styled_description_rejects_invalid_wire(
    bad_lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §6.5: Invalid STYLED-DESCRIPTION MUST raise CalendarParseError."""
    bad_ics = _component_ics("VEVENT", bad_lines)
    assert wire_check("I-W-042", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


# ---------------------------------------------------------------------------
# I-W-043: RFC 9073 §6.6 (STRUCTURED-DATA Property)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-043")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"])
def test_rfc9073_structured_data_valid_roundtrip_control(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: valid STRUCTURED-DATA (URI, TEXT, BINARY) round-trips without loss."""
    ics_before = _component_ics(
        component_kind,
        [
            "STRUCTURED-DATA;VALUE=URI:https://dir.example.com/events/1.json",
            'STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/ld+json;SCHEMA="https://schema.org/Event":{}',
            'STRUCTURED-DATA;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=application/ld+json;SCHEMA="https://schema.org/Event":e30=',
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-043", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors

    components = {
        "VEVENT": cal.events,
        "VTODO": cal.todos,
        "VJOURNAL": cal.journal,
        "VFREEBUSY": cal.freebusy,
    }[component_kind]
    sdata = components[0].structured_data
    assert len(sdata) == 3
    assert sdata[0].value == "https://dir.example.com/events/1.json"
    assert sdata[1].value == "{}"
    assert sdata[2].value == b"{}"


@pytest.mark.spec_invariant("I-W-043")
def test_rfc9073_structured_data_in_vlocation_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: STRUCTURED-DATA inside VLOCATION round-trips without loss."""
    ics_before = _component_ics(
        "VEVENT",
        [
            "BEGIN:VLOCATION",
            "UID:loc-1",
            "NAME:Venue",
            "STRUCTURED-DATA;VALUE=URI:https://dir.example.com/venues/1.vcf",
            "END:VLOCATION",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-043", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors
    assert len(cal.events[0].locations[0].structured_data) == 1
    assert (
        cal.events[0].locations[0].structured_data[0].value
        == "https://dir.example.com/venues/1.vcf"
    )


@pytest.mark.spec_invariant("I-W-043")
@pytest.mark.parametrize(
    "bad_line",
    [
        pytest.param(
            "STRUCTURED-DATA:https://dir.example.com/events/1.json",
            id="missing-value",
        ),
        pytest.param(
            'STRUCTURED-DATA;VALUE=TEXT;SCHEMA="https://schema.org/Event":{}',
            id="text-missing-fmttype",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=TEXT;FMTTYPE=application/json:{}",
            id="text-missing-schema",
        ),
        pytest.param(
            'STRUCTURED-DATA;VALUE=BINARY;FMTTYPE=application/json;SCHEMA="https://schema.org/Event":e30=',
            id="binary-missing-encoding",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=URI:not-a-uri",
            id="uri-invalid",
        ),
        pytest.param(
            "STRUCTURED-DATA;VALUE=URI;ENCODING=BASE64:https://example.com/a.json",
            id="uri-with-encoding",
        ),
    ],
)
def test_rfc9073_structured_data_rejects_invalid_wire(
    bad_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §6.6: Invalid STRUCTURED-DATA MUST raise CalendarParseError."""
    bad_ics = _component_ics("VEVENT", [bad_line])
    assert wire_check("I-W-043", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


# ---------------------------------------------------------------------------
# I-W-044: RFC 9073 §6.2 & §7.1 (PARTICIPANT Component)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-044")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"])
def test_rfc9073_participant_valid_roundtrip(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §6.2/§7.1: Valid PARTICIPANT subcomponent round-trips cleanly."""
    ics_before = _component_ics(
        component_kind,
        [
            "ATTENDEE:mailto:speaker@example.com",
            "BEGIN:PARTICIPANT",
            "UID:part-1",
            "PARTICIPANT-TYPE:SPEAKER",
            "CALENDAR-ADDRESS:mailto:speaker@example.com",
            "SUMMARY:Keynote Speaker",
            "END:PARTICIPANT",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-044", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors

    components = {
        "VEVENT": cal.events,
        "VTODO": cal.todos,
        "VJOURNAL": cal.journal,
        "VFREEBUSY": cal.freebusy,
    }[component_kind]
    participants = components[0].participants
    assert len(participants) == 1
    assert participants[0].uid == "part-1"
    assert participants[0].participant_type == "SPEAKER"
    assert participants[0].calendar_address == "mailto:speaker@example.com"


@pytest.mark.spec_invariant("I-W-044")
def test_rfc9073_participant_absent_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: standard VEVENT with ATTENDEE (no PARTICIPANT) satisfies I-W-044."""
    ics_before = _component_ics("VEVENT", ["ATTENDEE:mailto:speaker@example.com"])
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-044", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-044")
@pytest.mark.parametrize(
    "participant_lines",
    [
        pytest.param(["UID:part-1"], id="missing-participant-type"),
        pytest.param(["PARTICIPANT-TYPE:SPEAKER"], id="missing-uid"),
        pytest.param(["UID:", "PARTICIPANT-TYPE:SPEAKER"], id="empty-uid"),
        pytest.param(
            ["UID:part-1", "PARTICIPANT-TYPE:SPEAKER", "PARTICIPANT-TYPE:PERFORMER"],
            id="duplicate-participant-type",
        ),
        pytest.param(
            [
                "UID:part-1",
                "PARTICIPANT-TYPE:SPEAKER",
                "CALENDAR-ADDRESS:mailto:a@example.com",
                "CALENDAR-ADDRESS:mailto:b@example.com",
            ],
            id="duplicate-calendar-address",
        ),
        pytest.param(
            ["UID:part-1", "PARTICIPANT-TYPE:bad type!"],
            id="invalid-participant-type",
        ),
        pytest.param(
            ["UID:part-1", "PARTICIPANT-TYPE:SPEAKER", "CALENDAR-ADDRESS:not-a-uri"],
            id="invalid-calendar-address",
        ),
        pytest.param(
            ["UID:part-1", "PARTICIPANT-TYPE:SPEAKER", "GEO:95.0;0.0"],
            id="invalid-geo",
        ),
    ],
)
def test_rfc9073_participant_rejects_invalid_wire(
    participant_lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §6.2/§7.1: Malformed PARTICIPANT MUST raise CalendarParseError."""
    bad_ics = _component_ics(
        "VEVENT",
        ["BEGIN:PARTICIPANT", *participant_lines, "END:PARTICIPANT"],
    )
    assert wire_check("I-W-044", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant("I-W-044")
def test_rfc9073_participant_disallowed_parent_rejected(
    strict_parse: Callable[[str], Calendar],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §7.1: PARTICIPANT directly inside VCALENDAR MUST raise CalendarParseError."""
    bad_ics = wrap_vcalendar(
        [
            "BEGIN:PARTICIPANT",
            "UID:part-1",
            "PARTICIPANT-TYPE:SPEAKER",
            "END:PARTICIPANT",
        ]
    )
    assert wire_check("I-W-044", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        strict_parse(bad_ics)


# ---------------------------------------------------------------------------
# I-W-045: RFC 9073 §7.3 (VRESOURCE Component)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-045")
def test_rfc9073_vresource_absent_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: standard VEVENT without VRESOURCE satisfies I-W-045."""
    ics_before = _component_ics("VEVENT", ["SUMMARY:Room booking"])
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-045", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-045")
@pytest.mark.parametrize("component_kind", ["VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"])
def test_rfc9073_vresource_valid_roundtrip(
    component_kind: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §7.3: Valid VRESOURCE subcomponent round-trips cleanly."""
    ics_before = _component_ics(
        component_kind,
        [
            "BEGIN:VRESOURCE",
            "UID:res-1",
            "NAME:The projector",
            "RESOURCE-TYPE:projector",
            "END:VRESOURCE",
        ],
    )
    cal, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-045", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors

    components = {
        "VEVENT": cal.events,
        "VTODO": cal.todos,
        "VJOURNAL": cal.journal,
        "VFREEBUSY": cal.freebusy,
    }[component_kind]
    resources = components[0].structured_resources
    assert len(resources) == 1
    assert resources[0].uid == "res-1"
    assert resources[0].name == "The projector"
    assert resources[0].resource_type == "PROJECTOR"


@pytest.mark.spec_invariant("I-W-045")
@pytest.mark.parametrize(
    "vresource_lines",
    [
        pytest.param(["NAME:Projector"], id="missing-uid"),
        pytest.param(["UID:"], id="empty-uid"),
        pytest.param(["UID:res-1", "RESOURCE-TYPE:bad type!"], id="invalid-type"),
        pytest.param(["UID:res-1", "GEO:95.0;0.0"], id="invalid-geo"),
        pytest.param(
            ["UID:res-1", "RESOURCE-TYPE:projector", "RESOURCE-TYPE:room"],
            id="duplicate-resource-type",
        ),
    ],
)
def test_rfc9073_vresource_rejects_invalid_wire(
    vresource_lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §7.3: Malformed VRESOURCE MUST raise CalendarParseError."""
    bad_ics = _component_ics(
        "VEVENT",
        ["BEGIN:VRESOURCE", *vresource_lines, "END:VRESOURCE"],
    )
    assert wire_check("I-W-045", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant("I-W-045")
def test_rfc9073_vresource_disallowed_parent_rejected(
    strict_parse: Callable[[str], Calendar],
    wire_check: WireCheckFn,
) -> None:
    """RFC 9073 §7.3: VRESOURCE directly inside VCALENDAR MUST raise CalendarParseError."""
    bad_ics = wrap_vcalendar(
        [
            "BEGIN:VRESOURCE",
            "UID:res-1",
            "NAME:Projector",
            "END:VRESOURCE",
        ]
    )
    assert wire_check("I-W-045", ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        strict_parse(bad_ics)
