"""Hypothesis property-based tests for RFC 7986 calendar and component extensions.

Exercises `I-W-015` (calendar/component metadata, UID, localized NAME/DESCRIPTION,
REFRESH-INTERVAL, COLOR, CATEGORIES, SOURCE, URL, LAST-MODIFIED), `I-W-016`
(IMAGE URI/BINARY, FMTTYPE, ALTREP, and DISPLAY parameter), and `I-W-017`
(CONFERENCE VALUE=URI, FEATURE, LABEL, LANGUAGE, and cross-property LABEL
preservation).
"""

from __future__ import annotations

import base64
import datetime

from hypothesis import given, settings, strategies as st
import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.event import Event
from ical.journal import Journal
from ical.todo import Todo
from ical.types import Conference, Display, Feature, Image

from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_CAL_META_REFRESH = _INV_BY_ID["I-W-015"]
_INV_IMAGE_DISPLAY = _INV_BY_ID["I-W-016"]
_INV_CONFERENCE_LABEL = _INV_BY_ID["I-W-017"]

_CRLF = EncodeOptions(crlf=True)

_CSS_COLORS = (
    "turquoise",
    "crimson",
    "navy",
    "olive",
    "rebeccapurple",
    "cornflowerblue",
    "gold",
)

_LANGUAGES = ("en", "en-US", "fr", "de", "ja", "es-419")

_IMAGE_FMTTYPES = ("image/png", "image/jpeg", "image/webp", "image/svg+xml")

_DISPLAY_TOKENS = (
    "BADGE",
    "THUMBNAIL",
    "FULLSIZE",
    "GRAPHIC",
    "X-BANNER",
    "FUTURE-DISPLAY",
)

_FEATURE_TOKENS = (
    "AUDIO",
    "VIDEO",
    "CHAT",
    "SCREEN",
    "MORE",
    "PHONE",
    "MODERATOR",
    "X-CUSTOM",
)

_OPAQUE_UID_STRATEGY = st.uuids(version=4).map(str)

# Text values with RFC 5545 special chars (comma, semicolon, backslash, newline, Unicode).
_TEXT_ALPHABET = st.sampled_from(
    ["a", "b", "Z", "0", " ", ",", ";", "\\", "\n", "é", "漢", "🎉", "-", ":", "'"]
)
_RICH_TEXT_STRATEGY = st.lists(_TEXT_ALPHABET, min_size=1, max_size=36).map("".join)

# Parameter text values (LABEL) with characters requiring quoting or RFC 6868 escaping.
_LABEL_ALPHABET = st.sampled_from(
    ["a", "B", "1", " ", ";", ":", ",", "'", '"', "^", "-", "é", "🎉"]
)
_LABEL_STRATEGY = st.lists(_LABEL_ALPHABET, min_size=1, max_size=28).map("".join)

_CATEGORY_ALPHABET = st.sampled_from(
    ["A", "b", "1", "-", " ", "é", "🎉", ";", ",", "\\"]
)
_CATEGORY_STRATEGY = (
    st.lists(_CATEGORY_ALPHABET, min_size=1, max_size=18)
    .map("".join)
    .filter(lambda s: bool(s.strip()))
)

_URI_SLUG = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-",
    min_size=1,
    max_size=16,
)
_HTTP_URI_STRATEGY = _URI_SLUG.map(lambda slug: f"https://example.com/{slug}")
_CONF_URI_STRATEGY = st.one_of(
    _HTTP_URI_STRATEGY,
    _URI_SLUG.map(lambda slug: f"xmpp:{slug}@conference.example.com"),
    st.integers(min_value=1000, max_value=9999).map(lambda n: f"tel:+1-555-010-{n}"),
)

_POSITIVE_DURATION_STRATEGIES = st.one_of(
    st.integers(min_value=1, max_value=52).map(
        lambda w: (f"P{w}W", datetime.timedelta(weeks=w))
    ),
    st.integers(min_value=1, max_value=30).map(
        lambda d: (f"P{d}D", datetime.timedelta(days=d))
    ),
    st.integers(min_value=1, max_value=48).map(
        lambda h: (f"PT{h}H", datetime.timedelta(hours=h))
    ),
    st.integers(min_value=5, max_value=180).map(
        lambda m: (f"PT{m}M", datetime.timedelta(minutes=m))
    ),
)

_LAST_MODIFIED_STRATEGY = st.datetimes(
    min_value=datetime.datetime(2020, 1, 1, 0, 0, 0),
    max_value=datetime.datetime(2030, 12, 31, 23, 59, 59),
).map(lambda dt: dt.replace(microsecond=0, tzinfo=datetime.UTC))


def _escape_ics_text(val: str) -> str:
    """Escape RFC 5545 TEXT property values."""
    return (
        val.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _escape_ics_param(val: str) -> str:
    """Encode an RFC 6868 parameter value, quoting when needed."""
    escaped = val.replace("^", "^^").replace("\n", "^n").replace('"', "^'")
    if any(ch in escaped for ch in (";", ":", ",", " ")):
        return f'"{escaped}"'
    return escaped


def _draw_image_line(draw: st.DrawFn) -> str:
    """Generate a valid RFC 7986 IMAGE property line (URI or BINARY)."""
    fmttype = draw(st.one_of(st.none(), st.sampled_from(_IMAGE_FMTTYPES)))
    params: list[str] = []
    if draw(st.booleans()):
        # VALUE=URI
        params.append("VALUE=URI")
        if draw(st.booleans()):
            displays = draw(
                st.lists(
                    st.sampled_from(_DISPLAY_TOKENS),
                    min_size=1,
                    max_size=2,
                    unique=True,
                )
            )
            params.append(f"DISPLAY={','.join(displays)}")
        if fmttype is not None:
            params.append(f"FMTTYPE={fmttype}")
        if draw(st.booleans()):
            altrep = draw(_HTTP_URI_STRATEGY)
            params.append(f'ALTREP="{altrep}"')
        uri = draw(_HTTP_URI_STRATEGY) + ".png"
        return f"IMAGE;{';'.join(params)}:{uri}"

    # VALUE=BINARY
    params.extend(["ENCODING=BASE64", "VALUE=BINARY"])
    if fmttype is not None:
        params.append(f"FMTTYPE={fmttype}")
    raw_bytes = draw(st.binary(min_size=4, max_size=24))
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return f"IMAGE;{';'.join(params)}:{b64}"


def _draw_conference_line(draw: st.DrawFn) -> str:
    """Generate a valid RFC 7986 CONFERENCE property line."""
    params: list[str] = ["VALUE=URI"]
    if draw(st.booleans()):
        features = draw(
            st.lists(
                st.sampled_from(_FEATURE_TOKENS),
                min_size=1,
                max_size=3,
                unique=True,
            )
        )
        params.append(f"FEATURE={','.join(features)}")
    if draw(st.booleans()):
        label = draw(_LABEL_STRATEGY)
        params.append(f"LABEL={_escape_ics_param(label)}")
    if draw(st.booleans()):
        lang = draw(st.sampled_from(_LANGUAGES))
        params.append(f"LANGUAGE={lang}")
    uri = draw(_CONF_URI_STRATEGY)
    return f"CONFERENCE;{';'.join(params)}:{uri}"


@st.composite
def _rfc7986_ics_strategy(draw: st.DrawFn) -> str:
    """Generate a complete VCALENDAR with random subsets of RFC 7986 properties."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SpecPBT//EN",
    ]

    if draw(st.booleans()):
        lines.append(f"UID:{draw(_OPAQUE_UID_STRATEGY)}")
    if draw(st.booleans()):
        lm = draw(_LAST_MODIFIED_STRATEGY)
        lines.append(f"LAST-MODIFIED:{lm.strftime('%Y%m%dT%H%M%SZ')}")
    if draw(st.booleans()):
        url = draw(_HTTP_URI_STRATEGY)
        if draw(st.booleans()):
            label = draw(_LABEL_STRATEGY)
            lines.append(f"URL;LABEL={_escape_ics_param(label)}:{url}")
        else:
            lines.append(f"URL:{url}")
    if draw(st.booleans()):
        lines.append(f"SOURCE;VALUE=URI:{draw(_HTTP_URI_STRATEGY)}.ics")
    if draw(st.booleans()):
        lines.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
    if draw(st.booleans()):
        dur_str, _ = draw(_POSITIVE_DURATION_STRATEGIES)
        lines.append(f"REFRESH-INTERVAL;VALUE=DURATION:{dur_str}")
    if draw(st.booleans()):
        cats = draw(st.lists(_CATEGORY_STRATEGY, min_size=1, max_size=3))
        lines.append(f"CATEGORIES:{','.join(_escape_ics_text(c) for c in cats)}")

    # Localized NAME (0..3 with distinct LANGUAGE, including optional omitted LANGUAGE)
    n_names = draw(st.integers(min_value=0, max_value=3))
    if n_names:
        name_langs: list[str | None] = draw(
            st.lists(
                st.sampled_from([None, *_LANGUAGES]),
                min_size=n_names,
                max_size=n_names,
                unique=True,
            )
        )
        for lang in name_langs:
            params: list[str] = []
            if lang is not None:
                params.append(f"LANGUAGE={lang}")
            if draw(st.booleans()):
                params.append(f'ALTREP="{draw(_HTTP_URI_STRATEGY)}"')
            text = _escape_ics_text(draw(_RICH_TEXT_STRATEGY))
            param_str = f";{';'.join(params)}" if params else ""
            lines.append(f"NAME{param_str}:{text}")

    # Localized DESCRIPTION (0..3 with distinct LANGUAGE, including optional omitted LANGUAGE)
    n_descs = draw(st.integers(min_value=0, max_value=3))
    if n_descs:
        desc_langs: list[str | None] = draw(
            st.lists(
                st.sampled_from([None, *_LANGUAGES]),
                min_size=n_descs,
                max_size=n_descs,
                unique=True,
            )
        )
        for lang in desc_langs:
            params = []
            if lang is not None:
                params.append(f"LANGUAGE={lang}")
            if draw(st.booleans()):
                params.append(f'ALTREP="{draw(_HTTP_URI_STRATEGY)}"')
            text = _escape_ics_text(draw(_RICH_TEXT_STRATEGY))
            param_str = f";{';'.join(params)}" if params else ""
            lines.append(f"DESCRIPTION{param_str}:{text}")

    # Calendar IMAGE (0..2)
    lines.extend(
        _draw_image_line(draw)
        for _ in range(draw(st.integers(min_value=0, max_value=2)))
    )

    # VEVENT (0..2)
    for _ in range(draw(st.integers(min_value=0, max_value=2))):
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{draw(_OPAQUE_UID_STRATEGY)}",
                "DTSTAMP:20250501T080000Z",
                "DTSTART:20250501T090000Z",
                "DTEND:20250501T100000Z",
            ]
        )
        if draw(st.booleans()):
            lines.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
        if draw(st.booleans()):
            cats = draw(st.lists(_CATEGORY_STRATEGY, min_size=1, max_size=3))
            lines.append(f"CATEGORIES:{','.join(_escape_ics_text(c) for c in cats)}")
        if draw(st.booleans()):
            url = draw(_HTTP_URI_STRATEGY)
            if draw(st.booleans()):
                label = draw(_LABEL_STRATEGY)
                lines.append(f"URL;LABEL={_escape_ics_param(label)}:{url}")
            else:
                lines.append(f"URL:{url}")
        if draw(st.booleans()):
            label = draw(_LABEL_STRATEGY)
            lines.append(
                f"X-LINK;LABEL={_escape_ics_param(label)}:{draw(_HTTP_URI_STRATEGY)}"
            )
        lines.extend(
            _draw_image_line(draw)
            for _ in range(draw(st.integers(min_value=0, max_value=2)))
        )
        lines.extend(
            _draw_conference_line(draw)
            for _ in range(draw(st.integers(min_value=0, max_value=2)))
        )
        lines.append("END:VEVENT")

    # VTODO (0..1)
    if draw(st.booleans()):
        lines.extend(
            [
                "BEGIN:VTODO",
                f"UID:{draw(_OPAQUE_UID_STRATEGY)}",
                "DTSTAMP:20250501T080000Z",
            ]
        )
        if draw(st.booleans()):
            lines.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
        if draw(st.booleans()):
            lines.append(_draw_image_line(draw))
        if draw(st.booleans()):
            lines.append(_draw_conference_line(draw))
        lines.append("END:VTODO")

    # VJOURNAL (0..1)
    if draw(st.booleans()):
        lines.extend(
            [
                "BEGIN:VJOURNAL",
                f"UID:{draw(_OPAQUE_UID_STRATEGY)}",
                "DTSTAMP:20250501T080000Z",
            ]
        )
        if draw(st.booleans()):
            lines.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
        if draw(st.booleans()):
            lines.append(_draw_image_line(draw))
        lines.append("END:VJOURNAL")

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


@pytest.mark.spec_invariant("I-W-015", "I-W-016", "I-W-017")
@settings(max_examples=60, deadline=None)
@given(ics_before=_rfc7986_ics_strategy())
def test_pbt_rfc7986_ics_roundtrip_and_wire_invariants(ics_before: str) -> None:
    """RFC 7986 calendars/components round-trip without losing properties or params."""
    cal1 = IcsCalendarStream.calendar_from_ics(ics_before)
    ics_after = IcsCalendarStream.calendar_to_ics(cal1, options=_CRLF)

    pair = WirePair(ics_before=ics_before, ics_after=ics_after)
    assert not run_wire_check(_INV_CAL_META_REFRESH, pair)
    assert not run_wire_check(_INV_IMAGE_DISPLAY, pair)
    assert not run_wire_check(_INV_CONFERENCE_LABEL, pair)

    # Re-parsing the serialized output preserves all RFC 7986 properties.
    cal2 = IcsCalendarStream.calendar_from_ics(ics_after)
    assert cal2.uid == cal1.uid
    assert cal2.color == cal1.color
    assert cal2.name == cal1.name
    assert cal2.description == cal1.description
    assert cal2.categories == cal1.categories
    assert cal2.refresh_interval == cal1.refresh_interval
    assert cal2.source == cal1.source
    assert cal2.url == cal1.url
    assert cal2.last_modified == cal1.last_modified
    assert cal2.image == cal1.image
    assert len(cal2.events) == len(cal1.events)
    for ev1, ev2 in zip(cal1.events, cal2.events, strict=True):
        assert ev2.color == ev1.color
        assert ev2.categories == ev1.categories
        assert ev2.url == ev1.url
        assert ev2.image == ev1.image
        assert ev2.conference == ev1.conference
    assert len(cal2.todos) == len(cal1.todos)
    for td1, td2 in zip(cal1.todos, cal2.todos, strict=True):
        assert td2.color == td1.color
        assert td2.image == td1.image
        assert td2.conference == td1.conference
    assert len(cal2.journal) == len(cal1.journal)
    for jr1, jr2 in zip(cal1.journal, cal2.journal, strict=True):
        assert jr2.color == jr1.color
        assert jr2.image == jr1.image


@pytest.mark.spec_invariant("I-W-015", "I-W-016", "I-W-017")
@settings(max_examples=40, deadline=None)
@given(
    cal_uid=_OPAQUE_UID_STRATEGY,
    ev_uid=_OPAQUE_UID_STRATEGY,
    td_uid=_OPAQUE_UID_STRATEGY,
    jr_uid=_OPAQUE_UID_STRATEGY,
    color=st.sampled_from(_CSS_COLORS),
    dur_spec=_POSITIVE_DURATION_STRATEGIES,
    source=_HTTP_URI_STRATEGY,
    url=_HTTP_URI_STRATEGY,
    last_modified=_LAST_MODIFIED_STRATEGY,
    img_uri=_HTTP_URI_STRATEGY,
    img_bytes=st.binary(min_size=4, max_size=24),
    img_display=st.sampled_from([Display.BADGE, Display.THUMBNAIL, Display.FULLSIZE]),
    conf_uri=_CONF_URI_STRATEGY,
    conf_features=st.lists(
        st.sampled_from([Feature.AUDIO, Feature.VIDEO, Feature.CHAT, Feature.SCREEN]),
        min_size=1,
        max_size=3,
        unique=True,
    ),
    conf_label=_LABEL_STRATEGY,
    conf_lang=st.sampled_from(_LANGUAGES),
)
def test_pbt_rfc7986_python_model_serialization_wire_invariants(
    cal_uid: str,
    ev_uid: str,
    td_uid: str,
    jr_uid: str,
    color: str,
    dur_spec: tuple[str, datetime.timedelta],
    source: str,
    url: str,
    last_modified: datetime.datetime,
    img_uri: str,
    img_bytes: bytes,
    img_display: Display,
    conf_uri: str,
    conf_features: list[Feature],
    conf_label: str,
    conf_lang: str,
) -> None:
    """Python-constructed RFC 7986 models emit compliant ICS passing I-W-015..017."""
    _, refresh_delta = dur_spec
    cal = Calendar(
        uid=cal_uid,
        color=color,
        refresh_interval=refresh_delta,
        source=source,
        url=url,
        last_modified=last_modified,
        image=[
            Image(uri=f"{img_uri}.png", format_type="image/png", display=img_display),
            Image(content=img_bytes, format_type="image/jpeg"),
        ],
        events=[
            Event(
                uid=ev_uid,
                summary="Sync",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                color=color,
                conference=[
                    Conference(
                        uri=conf_uri,
                        feature=conf_features,
                        label=conf_label,
                        language=conf_lang,
                    )
                ],
            )
        ],
        todos=[
            Todo(
                uid=td_uid,
                summary="Ship",
                color=color,
                conference=[Conference(uri=conf_uri, label=conf_label)],
            )
        ],
        journal=[
            Journal(
                uid=jr_uid,
                summary="Notes",
                color=color,
                image=[Image(uri=f"{img_uri}.webp", format_type="image/webp")],
            )
        ],
    )

    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    pair = WirePair(ics_after=ics_after)
    assert not run_wire_check(_INV_CAL_META_REFRESH, pair)
    assert not run_wire_check(_INV_IMAGE_DISPLAY, pair)
    assert not run_wire_check(_INV_CONFERENCE_LABEL, pair)

    reparsed = IcsCalendarStream.calendar_from_ics(ics_after)
    assert reparsed.uid == cal_uid
    assert reparsed.color == color
    assert reparsed.refresh_interval == refresh_delta
    assert reparsed.events[0].conference[0].label == conf_label
    assert reparsed.events[0].conference[0].language == conf_lang
    assert reparsed.image[1].content == img_bytes
