"""Live RFC 7986 compliance tests for `I-W-015`, `I-W-016`, `I-W-017`, and `I-W-051`.

Exercises `ical` parsing and serialization (with `EncodeOptions(crlf=True)`)
across `VCALENDAR`, `VEVENT`, `VTODO`, and `VJOURNAL` for RFC 7986 properties
and parameters, pairing passing controls with narrow `xfail(strict=True)`
burndowns for documented `partial` gaps in `docs/rfcs/status/rfc7986.yaml`.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.journal import Journal
from ical.todo import Todo
from ical.types import CalAddress, Conference, Display, Feature, Image, Uri
from ical.util import uid_factory

from .builders import wrap_vcalendar, wrap_vevent
from .conftest import CRLF_OPTIONS, IcsRoundtripFn, WireCheckFn


# ---------------------------------------------------------------------------
# I-W-015: RFC 7986 §4, §5.1-§5.3, §5.7 (Calendar Metadata, UID, NAME,
# DESCRIPTION, REFRESH-INTERVAL)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-015")
def test_rfc7986_calendar_and_component_metadata_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §4/§5.1/§5.2/§5.3 calendar and component metadata round-trips cleanly."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "UID:5FC53010-1267-4F8E-BC28-1D7AE55A7C99\r\n"
        "LAST-MODIFIED:20250501T080000Z\r\n"
        "URL:https://example.com/holidays\r\n"
        "SOURCE;VALUE=URI:https://example.com/holidays.ics\r\n"
        "COLOR:turquoise\r\n"
        'NAME;LANGUAGE=en;ALTREP="https://example.com/en":Company Vacation Days\r\n'
        "NAME;LANGUAGE=fr:Jours de Vacances\r\n"
        "DESCRIPTION;LANGUAGE=en:Observed company holidays\r\n"
        "DESCRIPTION;LANGUAGE=fr:Jours feries\r\n"
        "CATEGORIES:WORK,HOLIDAYS\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "COLOR:crimson\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "COLOR:navy\r\n"
        "END:VTODO\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:33333333-4444-4555-8666-777777777777\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "COLOR:olive\r\n"
        "END:VJOURNAL\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.uid == "5FC53010-1267-4F8E-BC28-1D7AE55A7C99"
    assert cal.color == "turquoise"
    assert cal.name == ["Company Vacation Days", "Jours de Vacances"]
    assert cal.description == ["Observed company holidays", "Jours feries"]
    assert cal.events[0].color == "crimson"
    assert cal.todos[0].color == "navy"
    assert cal.journal[0].color == "olive"

    errors = wire_check("I-W-015", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
def test_rfc7986_uid_factory_generates_opaque_uuid4(wire_check: WireCheckFn) -> None:
    """RFC 7986 §5.3: uid_factory() generates random RFC 4122 UUIDv4 values satisfying I-W-015."""
    generated = [uid_factory() for _ in range(5)]
    assert len(set(generated)) == 5
    for uid_str in generated:
        parsed = uuid.UUID(uid_str)
        assert parsed.version == 4
        assert "@" not in uid_str
        assert len(uid_str.encode("utf-8")) < 255

    cal = Calendar(
        uid=generated[0],
        events=[
            Event(
                uid=generated[1],
                summary="Sync",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
            )
        ],
        todos=[Todo(uid=generated[2], summary="Ship")],
        journal=[Journal(uid=generated[3], summary="Log")],
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-015", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param(
            "REFRESH-INTERVAL;VALUE=DURATION:P1W",
            datetime.timedelta(weeks=1),
            id="uppercase-value",
        ),
        pytest.param(
            "REFRESH-INTERVAL;value=duration:PT30M",
            datetime.timedelta(minutes=30),
            id="lowercase-value",
        ),
        pytest.param(
            "REFRESH-INTERVAL;VALUE=DURATION;X-CUSTOM=1:P1D",
            datetime.timedelta(days=1),
            id="with-x-param",
        ),
    ],
)
def test_rfc7986_refresh_interval_parses_duration_control(
    line: str,
    expected: datetime.timedelta,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: valid REFRESH-INTERVAL;VALUE=DURATION round-trips cleanly."""
    ics = wrap_vcalendar([line])
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.refresh_interval == expected
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-015", ics_before=ics, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
def test_rfc7986_refresh_interval_serializes_value_duration(
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.7: Serialized REFRESH-INTERVAL MUST include VALUE=DURATION."""
    cal = Calendar(refresh_interval=datetime.timedelta(weeks=1))
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-015", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(["REFRESH-INTERVAL:P1W"], id="missing-value-param"),
        pytest.param(
            ["REFRESH-INTERVAL;VALUE=DURATION;VALUE=DURATION:P1W"],
            id="duplicate-value-param",
        ),
        pytest.param(
            ["REFRESH-INTERVAL;VALUE=TEXT:P1W"],
            id="wrong-value-type",
        ),
        pytest.param(
            ["REFRESH-INTERVAL;VALUE=DURATION,TEXT:P1W"],
            id="multi-value-param",
        ),
        pytest.param(
            ["REFRESH-INTERVAL;VALUE=DURATION:PT0S"],
            id="zero-time-duration",
        ),
        pytest.param(
            ["REFRESH-INTERVAL;VALUE=DURATION:P0D"],
            id="zero-day-duration",
        ),
        pytest.param(
            ["REFRESH-INTERVAL;VALUE=DURATION:-PT15M"],
            id="negative-duration",
        ),
        pytest.param(
            [
                "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
                "REFRESH-INTERVAL;VALUE=DURATION:PT2H",
            ],
            id="duplicate-property",
        ),
    ],
)
def test_rfc7986_refresh_interval_invalid_inputs_rejected(
    lines: list[str],
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.7: Invalid REFRESH-INTERVAL inputs violate I-W-015 and are rejected."""
    ics = wrap_vcalendar(lines)
    assert wire_check("I-W-015", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.parametrize(
    ("prop", "first", "second"),
    [
        pytest.param("NAME", "Holidays", "Vacances", id="name"),
        pytest.param(
            "DESCRIPTION", "Company holidays", "Jours feries", id="description"
        ),
    ],
)
def test_rfc7986_multiple_localized_property_requires_distinct_language(
    prop: str,
    first: str,
    second: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.1/§5.2: Multiple NAME or DESCRIPTION properties with the same LANGUAGE MUST be rejected."""
    ics = wrap_vcalendar(
        [f"{prop};LANGUAGE=en:{first}", f"{prop};LANGUAGE=en:{second}"]
    )
    assert wire_check("I-W-015", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param(
            'NAME;ALTREP="https://a.example";ALTREP="https://b.example":Holidays',
            id="name-duplicate-altrep",
        ),
        pytest.param(
            'NAME;ALTREP="https://a.example","https://b.example":Holidays',
            id="name-multi-value-altrep",
        ),
        pytest.param(
            "NAME;LANGUAGE=en;LANGUAGE=fr:Holidays",
            id="name-duplicate-language",
        ),
        pytest.param(
            "NAME;LANGUAGE=en,fr:Holidays",
            id="name-multi-value-language",
        ),
        pytest.param(
            'DESCRIPTION;ALTREP="https://a.example";ALTREP="https://b.example":Desc',
            id="description-duplicate-altrep",
        ),
        pytest.param(
            "DESCRIPTION;LANGUAGE=en;LANGUAGE=fr:Desc",
            id="description-duplicate-language",
        ),
        pytest.param(
            "DESCRIPTION;LANGUAGE=en,fr:Desc",
            id="description-multi-value-language",
        ),
    ],
)
def test_rfc7986_localized_property_invalid_altrep_or_language_rejected(
    prop_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.1/§5.2: Duplicate or multi-valued ALTREP/LANGUAGE violates I-W-015 and is rejected."""
    ics = wrap_vcalendar([prop_line])
    assert wire_check("I-W-015", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-016: RFC 7986 §5.10 & §6.1 (IMAGE & DISPLAY Parameter)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.parametrize(
    ("display_val",),
    [
        pytest.param("BADGE", id="badge"),
        pytest.param("THUMBNAIL", id="thumbnail"),
        pytest.param("FULLSIZE", id="fullsize"),
        pytest.param("GRAPHIC", id="graphic"),
        pytest.param("X-BANNER", id="x-name"),
        pytest.param("FUTURE-DISPLAY", id="unknown-iana-token"),
    ],
)
def test_rfc7986_image_uri_and_display_tokens_roundtrip(
    display_val: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.10/§6.1: URI IMAGE with standard and unrecognized DISPLAY tokens round-trips."""
    ics_before = wrap_vcalendar(
        [
            f'IMAGE;VALUE=URI;DISPLAY={display_val};FMTTYPE=image/png;ALTREP="https://example.com/info":'
            "https://example.com/logo.png"
        ]
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.image) == 1
    assert str(cal.image[0].display) == display_val
    errors = wire_check("I-W-016", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_image_binary_and_components_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §4/§5.10: Binary and URI IMAGE properties across VCALENDAR, VEVENT, VTODO, VJOURNAL."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "IMAGE;ENCODING=BASE64;VALUE=BINARY;FMTTYPE=image/png:iVBORw0KGgo=\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "IMAGE;VALUE=URI;DISPLAY=BADGE;FMTTYPE=image/png:https://example.com/ev.png\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "IMAGE;VALUE=URI;DISPLAY=THUMBNAIL;FMTTYPE=image/jpeg:https://example.com/td.jpg\r\n"
        "END:VTODO\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:33333333-4444-4555-8666-777777777777\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "IMAGE;VALUE=URI;DISPLAY=FULLSIZE;FMTTYPE=image/webp:https://example.com/jr.webp\r\n"
        "END:VJOURNAL\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.image[0].content == b"\x89PNG\r\n\x1a\n"
    assert len(cal.events[0].image) == 1
    assert len(cal.todos[0].image) == 1
    assert len(cal.journal[0].image) == 1

    errors = wire_check("I-W-016", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_python_binary_image_emits_encoding_and_value(
    wire_check: WireCheckFn,
) -> None:
    """Passing control: Python-constructed binary Image emits ENCODING=BASE64 and VALUE=BINARY."""
    cal = Calendar(image=[Image(content=b"\x89PNG\r\n\x1a\n", format_type="image/png")])
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-016", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_python_uri_image_emits_value_uri(wire_check: WireCheckFn) -> None:
    """RFC 7986 §5.10: Python-constructed URI Image MUST emit VALUE=URI."""
    cal = Calendar(
        image=[
            Image(
                uri="https://example.com/logo.png",
                format_type="image/png",
                display=Display.BADGE,
            )
        ]
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-016", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_image_rejects_non_image_fmttype(wire_check: WireCheckFn) -> None:
    """RFC 7986 §5.10: IMAGE with a non-image/* FMTTYPE MUST be rejected."""
    ics = wrap_vcalendar(
        ["IMAGE;VALUE=URI;FMTTYPE=text/plain:https://example.com/doc.txt"]
    )
    assert wire_check("I-W-016", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_image_display_defaults_to_badge() -> None:
    """RFC 7986 §6.1: Omitted DISPLAY parameter MUST default to BADGE."""
    ics = wrap_vcalendar(
        ["IMAGE;VALUE=URI;FMTTYPE=image/png:https://example.com/logo.png"]
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.image[0].display == Display.BADGE


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_image_multi_value_display_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.1: DISPLAY accepts comma-separated displayval lists (e.g. BADGE,THUMBNAIL)."""
    ics_before = wrap_vcalendar(
        [
            "IMAGE;VALUE=URI;DISPLAY=BADGE,THUMBNAIL;FMTTYPE=image/png:"
            "https://example.com/weather.png"
        ]
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-016", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.parametrize(
    "image_line",
    [
        pytest.param(
            "IMAGE;VALUE=URI;VALUE=URI:https://example.com/logo.png",
            id="duplicate-value",
        ),
        pytest.param(
            "IMAGE;VALUE=URI;FMTTYPE=image/png;FMTTYPE=image/jpeg:https://example.com/logo.png",
            id="duplicate-fmttype",
        ),
        pytest.param(
            'IMAGE;VALUE=URI;ALTREP="https://a.example/1";ALTREP="https://a.example/2":'
            "https://example.com/logo.png",
            id="duplicate-altrep",
        ),
        pytest.param(
            "IMAGE;VALUE=BINARY;ENCODING=BASE64;ENCODING=BASE64:iVBORw0KGgo=",
            id="duplicate-encoding",
        ),
        pytest.param(
            "IMAGE;VALUE=URI;DISPLAY=BADGE;DISPLAY=THUMBNAIL:https://example.com/logo.png",
            id="duplicate-display",
        ),
        pytest.param(
            "IMAGE;VALUE=BINARY;ENCODING=BASE64:not!valid!base64!!!",
            id="binary-invalid-base64",
        ),
    ],
)
def test_rfc7986_image_duplicate_params_and_invalid_base64_rejected(
    image_line: str,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: duplicate IMAGE parameters and invalid base64 violate I-W-016 and are rejected."""
    ics = wrap_vcalendar([image_line])
    assert wire_check("I-W-016", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.parametrize(
    "image_line",
    [
        pytest.param(
            "IMAGE;FMTTYPE=image/png:https://example.com/logo.png",
            id="missing-value-param",
        ),
        pytest.param(
            "IMAGE;VALUE=TEXT:https://example.com/logo.png",
            id="wrong-value-type",
        ),
        pytest.param(
            "IMAGE;VALUE=URI,BINARY:https://example.com/logo.png",
            id="multi-value-param",
        ),
        pytest.param(
            "IMAGE;VALUE=URI;ENCODING=8BIT:https://example.com/logo.png",
            id="encoding-8bit-with-uri",
        ),
        pytest.param(
            "IMAGE;VALUE=URI;ENCODING=BASE64:aGVsbG8=",
            id="encoding-base64-with-uri",
        ),
        pytest.param(
            "IMAGE;VALUE=BINARY:iVBORw0KGgo=",
            id="binary-missing-encoding",
        ),
        pytest.param(
            "IMAGE;VALUE=BINARY;ENCODING=8BIT:iVBORw0KGgo=",
            id="binary-wrong-encoding",
        ),
        pytest.param(
            "IMAGE;VALUE=BINARY;ENCODING=BASE64,8BIT:iVBORw0KGgo=",
            id="binary-multi-value-encoding",
        ),
        pytest.param(
            "IMAGE;VALUE=URI:not-a-uri",
            id="uri-invalid-scheme",
        ),
    ],
)
def test_rfc7986_image_invalid_value_encoding_or_uri_rejected(
    image_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.10: Invalid IMAGE VALUE, ENCODING, or URI inputs violate I-W-016 and MUST be rejected."""
    ics = wrap_vcalendar([image_line])
    assert wire_check("I-W-016", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_image_invalid_display_token_rejected(
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.1: DISPLAY values with non-iana-token characters violate I-W-016 and MUST be rejected."""
    ics = wrap_vcalendar(
        ['IMAGE;VALUE=URI;DISPLAY="BAD TOKEN":https://example.com/logo.png']
    )
    assert wire_check("I-W-016", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-017: RFC 7986 §5.11 & §6.4 (CONFERENCE & LABEL Parameter)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_conference_vevent_and_vtodo_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.11: CONFERENCE with VALUE=URI, FEATURE, LABEL, and LANGUAGE on VEVENT and VTODO."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        'CONFERENCE;VALUE=URI;FEATURE=AUDIO,VIDEO;LABEL="Web video chat";LANGUAGE=en:'
        "https://chat.example.com/room\r\n"
        "CONFERENCE;VALUE=URI;FEATURE=PHONE,MODERATOR,X-CUSTOM;LABEL=Moderator dial-in:"
        "tel:+1-412-555-0123\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "CONFERENCE;VALUE=URI;FEATURE=CHAT,SCREEN;LABEL=Support room:"
        "xmpp:support@conference.example.com\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert len(cal.events[0].conference) == 2
    assert cal.events[0].conference[0].label == "Web video chat"
    assert cal.events[0].conference[0].language == "en"
    assert len(cal.todos[0].conference) == 1

    errors = wire_check("I-W-017", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_python_conference_emits_value_uri(wire_check: WireCheckFn) -> None:
    """RFC 7986 §5.11: Python-constructed Conference emits VALUE=URI and passes I-W-017."""
    cal = Calendar(
        events=[
            Event(
                uid="11111111-2222-4333-8444-555555555555",
                summary="Standup",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 9, 30, tzinfo=datetime.UTC),
                conference=[
                    Conference(
                        uri="https://meet.example.com/standup",
                        feature=[Feature.AUDIO, Feature.VIDEO],
                        label="Main meeting room",
                        language="en-US",
                    )
                ],
            )
        ]
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-017", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
@pytest.mark.parametrize(
    "conf_line",
    [
        pytest.param(
            "CONFERENCE;FEATURE=AUDIO:https://chat.example.com/room",
            id="missing-value-uri",
        ),
        pytest.param(
            "CONFERENCE;VALUE=URI;VALUE=URI:https://chat.example.com/room",
            id="duplicate-value-uri",
        ),
        pytest.param(
            "CONFERENCE;VALUE=TEXT:https://chat.example.com/room",
            id="wrong-value-type",
        ),
        pytest.param(
            "CONFERENCE;VALUE=URI;FEATURE=AUDIO;FEATURE=VIDEO:https://chat.example.com/room",
            id="duplicate-feature-param",
        ),
        pytest.param(
            "CONFERENCE;VALUE=URI;LABEL=Room A;LABEL=Room B:https://chat.example.com/room",
            id="duplicate-label-param",
        ),
        pytest.param(
            "CONFERENCE;VALUE=URI;LANGUAGE=en;LANGUAGE=fr:https://chat.example.com/room",
            id="duplicate-language-param",
        ),
        pytest.param(
            'CONFERENCE;VALUE=URI;FEATURE="BAD TOKEN":https://chat.example.com/room',
            id="invalid-feature-token",
        ),
        pytest.param(
            "CONFERENCE;VALUE=URI:not-a-uri",
            id="invalid-uri",
        ),
    ],
)
def test_rfc7986_conference_invalid_inputs_rejected(
    conf_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.11: Invalid CONFERENCE inputs on VEVENT violate I-W-017 and are rejected."""
    ics = wrap_vevent(
        [conf_line],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    assert wire_check("I-W-017", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_vtodo_conference_missing_value_uri_rejected(
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §5.11: CONFERENCE without VALUE=URI on VTODO violates I-W-017 and is rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "CONFERENCE:https://chat.example.com/room\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )
    assert wire_check("I-W-017", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_label_preserved_on_extra_property_control(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Passing control: LABEL on non-standard ExtraProperty survives round-trip."""
    ics_before = wrap_vevent(
        ["X-LINK;LABEL=Meeting Notes:https://example.com/notes"],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-017", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_label_preserved_on_non_conference_typed_property(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.4: Clients MUST expect and preserve LABEL on properties beyond CONFERENCE."""
    ics_before = wrap_vevent(
        ['URL;LABEL="Agenda, Part 1":https://example.com/agenda'],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-017", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param(
            "URL;LABEL=Agenda;LABEL=Notes:https://example.com/agenda",
            id="typed-prop-duplicate-label",
        ),
        pytest.param(
            "URL;LABEL=Agenda,Notes:https://example.com/agenda",
            id="typed-prop-multi-value-label",
        ),
        pytest.param(
            "X-LINK;LABEL=First;LABEL=Second:https://example.com/notes",
            id="extra-prop-duplicate-label",
        ),
        pytest.param(
            "X-LINK;LABEL=First,Second:https://example.com/notes",
            id="extra-prop-multi-value-label",
        ),
    ],
)
def test_rfc7986_label_invalid_cardinality_rejected(
    prop_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.4: Duplicate or multi-valued LABEL on any property violates I-W-017 and is rejected."""
    ics = wrap_vevent(
        [prop_line],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    assert wire_check("I-W-017", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


# ---------------------------------------------------------------------------
# I-W-051: RFC 7986 §6.2 (EMAIL Parameter on ATTENDEE and ORGANIZER)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-051")
@pytest.mark.parametrize(
    ("prop_line", "expected_email"),
    [
        pytest.param(
            "ATTENDEE;CN=Cyrus Daboo;EMAIL=cyrus@example.com:mailto:opaque-1234@example.com",
            "cyrus@example.com",
            id="attendee-email",
        ),
        pytest.param(
            'ATTENDEE;EMAIL="a,b@example.com":urn:uuid:1111',
            "a,b@example.com",
            id="attendee-quoted-comma-email",
        ),
        pytest.param(
            "ATTENDEE;email=lower@example.com:urn:uuid:1112",
            "lower@example.com",
            id="attendee-lowercase-param",
        ),
        pytest.param(
            'ATTENDEE;EMAIL="a^n^^^\'@example.com":urn:uuid:1113',
            'a\n^"@example.com',
            id="attendee-rfc6868-escaped-email",
        ),
        pytest.param(
            "ATTENDEE;CN=Cyrus Daboo;EMAIL=cyrus@example.com:mailto:opaque-toke\r\n"
            " n-1234@example.com",
            "cyrus@example.com",
            id="attendee-folded-75-octets",
        ),
    ],
)
def test_rfc7986_attendee_email_param_roundtrip(
    prop_line: str,
    expected_email: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.2: EMAIL parameter on ATTENDEE survives round-trip."""
    ics_before = wrap_vevent(
        [prop_line],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.events[0].attendees[0].email == expected_email
    errors = wire_check("I-W-051", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-051")
def test_rfc7986_python_constructed_email_control(
    wire_check: WireCheckFn,
) -> None:
    """Passing control: Python-constructed CalAddress with email serializes valid wire under I-W-051."""
    cal = Calendar(
        events=[
            Event(
                uid="11111111-2222-4333-8444-555555555555",
                summary="Sync",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                organizer=CalAddress(
                    uri=Uri("urn:uuid:org-1"), email="org@example.com"
                ),
                attendees=[
                    CalAddress(uri=Uri("urn:uuid:att-1"), email="att@example.com")
                ],
            )
        ]
    )
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    errors = wire_check("I-W-051", ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-051")
def test_rfc7986_organizer_email_param_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.2: EMAIL parameter on ORGANIZER survives round-trip."""
    ics_before = wrap_vevent(
        ["ORGANIZER;CN=Alice;EMAIL=alice@example.com:urn:uuid:2222"],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    cal, ics_after = ics_roundtrip(ics_before)
    assert cal.events[0].organizer is not None
    assert cal.events[0].organizer.email == "alice@example.com"
    errors = wire_check("I-W-051", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-051")
def test_rfc7986_email_param_across_components_roundtrip(
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.2: EMAIL parameter round-trips across VEVENT, VTODO, VJOURNAL, VFREEBUSY, VALARM, and VAVAILABILITY."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "ORGANIZER;EMAIL=org@example.com:urn:uuid:1\r\n"
        "ATTENDEE;EMAIL=att@example.com:urn:uuid:2\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:EMAIL\r\n"
        "TRIGGER:-PT15M\r\n"
        "SUMMARY:Reminder\r\n"
        "DESCRIPTION:Soon\r\n"
        "ATTENDEE;EMAIL=alarm@example.com:urn:uuid:8\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:22222222-3333-4444-8555-666666666666\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;EMAIL=todo-org@example.com:urn:uuid:3\r\n"
        "ATTENDEE;EMAIL=todo-att@example.com:urn:uuid:4\r\n"
        "END:VTODO\r\n"
        "BEGIN:VJOURNAL\r\n"
        "UID:33333333-4444-4555-8666-777777777777\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;EMAIL=jour-org@example.com:urn:uuid:5\r\n"
        "END:VJOURNAL\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:44444444-5555-4666-8777-888888888888\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;EMAIL=fb-org@example.com:urn:uuid:6\r\n"
        "ATTENDEE;EMAIL=fb-att@example.com:urn:uuid:7\r\n"
        "END:VFREEBUSY\r\n"
        "BEGIN:VAVAILABILITY\r\n"
        "UID:55555555-6666-4777-8888-999999999999\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "ORGANIZER;EMAIL=avail-org@example.com:urn:uuid:9\r\n"
        "END:VAVAILABILITY\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check("I-W-051", ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-051")
@pytest.mark.parametrize(
    "prop_line",
    [
        pytest.param(
            "ATTENDEE;EMAIL=a@example.com;EMAIL=b@example.com:urn:uuid:1",
            id="attendee-duplicate-email",
        ),
        pytest.param(
            "ATTENDEE;EMAIL=a@example.com,b@example.com:urn:uuid:1",
            id="attendee-multi-value-email",
        ),
        pytest.param(
            "ORGANIZER;EMAIL=a@example.com;EMAIL=b@example.com:urn:uuid:1",
            id="organizer-duplicate-email",
        ),
    ],
)
def test_rfc7986_email_invalid_cardinality_rejected(
    prop_line: str,
    wire_check: WireCheckFn,
) -> None:
    """RFC 7986 §6.2: Duplicate or multi-valued EMAIL violates I-W-051 and is rejected."""
    ics = wrap_vevent(
        [prop_line],
        uid="11111111-2222-4333-8444-555555555555",
        dtstamp="20250501T080000Z",
    )
    assert wire_check("I-W-051", ics_after=ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)
