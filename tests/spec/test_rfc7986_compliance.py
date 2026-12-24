"""Live RFC 7986 compliance tests for `I-W-015`, `I-W-016`, and `I-W-017`.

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
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.journal import Journal
from ical.todo import Todo
from ical.types import Conference, Display, Feature, Image
from ical.util import uid_factory

from .checks.harness import ALL_INVARIANTS
from .checks.registry import run_wire_check
from .checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_CAL_META_REFRESH = _INV_BY_ID["I-W-015"]
_INV_IMAGE_DISPLAY = _INV_BY_ID["I-W-016"]
_INV_CONFERENCE_LABEL = _INV_BY_ID["I-W-017"]

_CRLF = EncodeOptions(crlf=True)


def _roundtrip(ics: str) -> tuple[Calendar, str]:
    cal = IcsCalendarStream.calendar_from_ics(ics)
    return cal, IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)


# ---------------------------------------------------------------------------
# I-W-015: RFC 7986 §4, §5.1-§5.3, §5.7 (Calendar Metadata, UID, NAME,
# DESCRIPTION, REFRESH-INTERVAL)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-015")
def test_rfc7986_calendar_and_component_metadata_roundtrip() -> None:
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
    cal, ics_after = _roundtrip(ics_before)
    assert cal.uid == "5FC53010-1267-4F8E-BC28-1D7AE55A7C99"
    assert cal.color == "turquoise"
    assert cal.name == ["Company Vacation Days", "Jours de Vacances"]
    assert cal.description == ["Observed company holidays", "Jours feries"]
    assert cal.events[0].color == "crimson"
    assert cal.todos[0].color == "navy"
    assert cal.journal[0].color == "olive"

    errors = run_wire_check(
        _INV_CAL_META_REFRESH,
        WirePair(ics_before=ics_before, ics_after=ics_after),
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
def test_rfc7986_uid_factory_generates_opaque_uuid4() -> None:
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
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_CAL_META_REFRESH, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
def test_rfc7986_refresh_interval_parses_duration_control() -> None:
    """Passing control: REFRESH-INTERVAL;VALUE=DURATION:P1W parses into timedelta(weeks=1)."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "REFRESH-INTERVAL;VALUE=DURATION:P1W\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.refresh_interval == datetime.timedelta(weeks=1)


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-5.7-1: Calendar.refresh_interval serialization omits required VALUE=DURATION parameter",
)
def test_rfc7986_refresh_interval_serializes_value_duration() -> None:
    """RFC 7986 §5.7: Serialized REFRESH-INTERVAL MUST include VALUE=DURATION."""
    cal = Calendar(refresh_interval=datetime.timedelta(weeks=1))
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_CAL_META_REFRESH, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-5.1-1: Calendar.name does not reject duplicate LANGUAGE across multiple NAME properties",
)
def test_rfc7986_multiple_name_requires_distinct_language() -> None:
    """RFC 7986 §5.1: Multiple NAME properties with the same LANGUAGE MUST be rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "NAME;LANGUAGE=en:Holidays\r\n"
        "NAME;LANGUAGE=en:Vacances\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_CAL_META_REFRESH, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-015")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-5.2-1: Calendar.description does not reject duplicate LANGUAGE across multiple DESCRIPTION properties",
)
def test_rfc7986_multiple_description_requires_distinct_language() -> None:
    """RFC 7986 §5.2: Multiple DESCRIPTION properties with the same LANGUAGE MUST be rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "DESCRIPTION;LANGUAGE=en:Company holidays\r\n"
        "DESCRIPTION;LANGUAGE=en:Jours feries\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_CAL_META_REFRESH, WirePair(ics_after=ics))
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
def test_rfc7986_image_uri_and_display_tokens_roundtrip(display_val: str) -> None:
    """RFC 7986 §5.10/§6.1: URI IMAGE with standard and unrecognized DISPLAY tokens round-trips."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        f'IMAGE;VALUE=URI;DISPLAY={display_val};FMTTYPE=image/png;ALTREP="https://example.com/info":'
        "https://example.com/logo.png\r\n"
        "END:VCALENDAR\r\n"
    )
    cal, ics_after = _roundtrip(ics_before)
    assert len(cal.image) == 1
    assert str(cal.image[0].display) == display_val
    errors = run_wire_check(
        _INV_IMAGE_DISPLAY, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_image_binary_and_components_roundtrip() -> None:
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
    cal, ics_after = _roundtrip(ics_before)
    assert cal.image[0].content == b"\x89PNG\r\n\x1a\n"
    assert len(cal.events[0].image) == 1
    assert len(cal.todos[0].image) == 1
    assert len(cal.journal[0].image) == 1

    errors = run_wire_check(
        _INV_IMAGE_DISPLAY, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
def test_rfc7986_python_binary_image_emits_encoding_and_value() -> None:
    """Passing control: Python-constructed binary Image emits ENCODING=BASE64 and VALUE=BINARY."""
    cal = Calendar(image=[Image(content=b"\x89PNG\r\n\x1a\n", format_type="image/png")])
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_IMAGE_DISPLAY, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-5.10-1: Image(uri=...) omits VALUE=URI when value_attr is unset",
)
def test_rfc7986_python_uri_image_emits_value_uri() -> None:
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
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_IMAGE_DISPLAY, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-5.10-1: Image does not reject non-image/* FMTTYPE media types",
)
def test_rfc7986_image_rejects_non_image_fmttype() -> None:
    """RFC 7986 §5.10: IMAGE with a non-image/* FMTTYPE MUST be rejected."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "IMAGE;VALUE=URI;FMTTYPE=text/plain:https://example.com/doc.txt\r\n"
        "END:VCALENDAR\r\n"
    )
    assert run_wire_check(_INV_IMAGE_DISPLAY, WirePair(ics_after=ics))
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-6.1-1: Image.display defaults to None instead of Display.BADGE when omitted",
)
def test_rfc7986_image_display_defaults_to_badge() -> None:
    """RFC 7986 §6.1: Omitted DISPLAY parameter MUST default to BADGE."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "IMAGE;VALUE=URI;FMTTYPE=image/png:https://example.com/logo.png\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.image[0].display == Display.BADGE


@pytest.mark.spec_invariant("I-W-016")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-6.1-1: Image.display rejects comma-separated multi-value DISPLAY=BADGE,THUMBNAIL",
)
def test_rfc7986_image_multi_value_display_roundtrip() -> None:
    """RFC 7986 §6.1: DISPLAY accepts comma-separated displayval lists (e.g. BADGE,THUMBNAIL)."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "IMAGE;VALUE=URI;DISPLAY=BADGE,THUMBNAIL;FMTTYPE=image/png:"
        "https://example.com/weather.png\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_IMAGE_DISPLAY, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


# ---------------------------------------------------------------------------
# I-W-017: RFC 7986 §5.11 & §6.4 (CONFERENCE & LABEL Parameter)
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_conference_vevent_and_vtodo_roundtrip() -> None:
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
    cal, ics_after = _roundtrip(ics_before)
    assert len(cal.events[0].conference) == 2
    assert cal.events[0].conference[0].label == "Web video chat"
    assert cal.events[0].conference[0].language == "en"
    assert len(cal.todos[0].conference) == 1

    errors = run_wire_check(
        _INV_CONFERENCE_LABEL, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_python_conference_emits_value_uri() -> None:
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
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    errors = run_wire_check(_INV_CONFERENCE_LABEL, WirePair(ics_after=ics_after))
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
def test_rfc7986_label_preserved_on_extra_property_control() -> None:
    """Passing control: LABEL on non-standard ExtraProperty survives round-trip."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "X-LINK;LABEL=Meeting Notes:https://example.com/notes\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_CONFERENCE_LABEL, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-017")
@pytest.mark.xfail(
    strict=True,
    reason="REQ-7986-6.4-1: LABEL parameter is dropped on non-CONFERENCE typed properties like URL",
)
def test_rfc7986_label_preserved_on_non_conference_typed_property() -> None:
    """RFC 7986 §6.4: Clients MUST expect and preserve LABEL on properties beyond CONFERENCE."""
    ics_before = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:11111111-2222-4333-8444-555555555555\r\n"
        "DTSTAMP:20250501T080000Z\r\n"
        "DTSTART:20250501T090000Z\r\n"
        "DTEND:20250501T100000Z\r\n"
        "URL;LABEL=Agenda:https://example.com/agenda\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    _, ics_after = _roundtrip(ics_before)
    errors = run_wire_check(
        _INV_CONFERENCE_LABEL, WirePair(ics_before=ics_before, ics_after=ics_after)
    )
    assert not errors, errors
