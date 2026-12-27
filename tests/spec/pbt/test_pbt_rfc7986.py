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

from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair
from ..compliance.builders import wrap_vcalendar

_CRLF = EncodeOptions(crlf=True)
_RFC7986_INVARIANT_IDS = ("I-W-015", "I-W-016", "I-W-017")

_CSS_COLORS = ("turquoise", "crimson", "navy", "olive", "rebeccapurple", "gold")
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

_UID_ST = st.uuids(version=4).map(str)
_RICH_TEXT_ST = st.text(alphabet="abZ0 ,;\\\né漢🎉-:'", min_size=1, max_size=32)
_LABEL_ST = st.text(alphabet="aB1 ;:,'\"^-é🎉", min_size=1, max_size=24)
_CATEGORY_ST = st.text(alphabet="Ab1- é🎉;,\\", min_size=1, max_size=16).filter(
    str.strip
)
_SLUG_ST = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=14
)
_HTTP_URI_ST = _SLUG_ST.map(lambda s: f"https://example.com/{s}")
_CONF_URI_ST = st.one_of(
    _HTTP_URI_ST,
    _SLUG_ST.map(lambda s: f"xmpp:{s}@conference.example.com"),
    st.integers(1000, 9999).map(lambda n: f"tel:+1-555-010-{n}"),
)
_DURATION_ST = st.one_of(
    st.integers(1, 52).map(lambda w: (f"P{w}W", datetime.timedelta(weeks=w))),
    st.integers(1, 30).map(lambda d: (f"P{d}D", datetime.timedelta(days=d))),
    st.integers(1, 48).map(lambda h: (f"PT{h}H", datetime.timedelta(hours=h))),
    st.integers(5, 180).map(lambda m: (f"PT{m}M", datetime.timedelta(minutes=m))),
)
_LAST_MODIFIED_ST = st.datetimes(
    datetime.datetime(2020, 1, 1), datetime.datetime(2030, 12, 31, 23, 59, 59)
).map(lambda dt: dt.replace(microsecond=0, tzinfo=datetime.UTC))


def _esc_text(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _esc_param(val: str) -> str:
    esc = val.replace("^", "^^").replace("\n", "^n").replace('"', "^'")
    return f'"{esc}"' if any(c in esc for c in ";:, ") else esc


def _draw_image_line(draw: st.DrawFn) -> str:
    fmttype = draw(st.one_of(st.none(), st.sampled_from(_IMAGE_FMTTYPES)))
    if draw(st.booleans()):
        params = ["VALUE=URI"]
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
            params.append(f'ALTREP="{draw(_HTTP_URI_ST)}"')
        return f"IMAGE;{';'.join(params)}:{draw(_HTTP_URI_ST)}.png"
    params = ["ENCODING=BASE64", "VALUE=BINARY"]
    if fmttype is not None:
        params.append(f"FMTTYPE={fmttype}")
    b64 = base64.b64encode(draw(st.binary(min_size=4, max_size=24))).decode("ascii")
    return f"IMAGE;{';'.join(params)}:{b64}"


def _draw_conference_line(draw: st.DrawFn) -> str:
    params = ["VALUE=URI"]
    if draw(st.booleans()):
        feats = draw(
            st.lists(
                st.sampled_from(_FEATURE_TOKENS), min_size=1, max_size=3, unique=True
            )
        )
        params.append(f"FEATURE={','.join(feats)}")
    if draw(st.booleans()):
        params.append(f"LABEL={_esc_param(draw(_LABEL_ST))}")
    if draw(st.booleans()):
        params.append(f"LANGUAGE={draw(st.sampled_from(_LANGUAGES))}")
    return f"CONFERENCE;{';'.join(params)}:{draw(_CONF_URI_ST)}"


def _draw_localized_lines(draw: st.DrawFn, prop_name: str) -> list[str]:
    langs = draw(
        st.lists(
            st.sampled_from([None, *_LANGUAGES]), min_size=0, max_size=3, unique=True
        )
    )
    out: list[str] = []
    for lang in langs:
        params = [f"LANGUAGE={lang}"] if lang is not None else []
        if draw(st.booleans()):
            params.append(f'ALTREP="{draw(_HTTP_URI_ST)}"')
        p_str = f";{';'.join(params)}" if params else ""
        out.append(f"{prop_name}{p_str}:{_esc_text(draw(_RICH_TEXT_ST))}")
    return out


def _draw_url_line(draw: st.DrawFn) -> str:
    url = draw(_HTTP_URI_ST)
    return (
        f"URL;LABEL={_esc_param(draw(_LABEL_ST))}:{url}"
        if draw(st.booleans())
        else f"URL:{url}"
    )


@st.composite
def _rfc7986_ics_strategy(draw: st.DrawFn) -> str:
    """Generate a valid VCALENDAR with random subsets of RFC 7986 properties."""
    lines: list[str] = []
    if draw(st.booleans()):
        lines.append(f"UID:{draw(_UID_ST)}")
    if draw(st.booleans()):
        lines.append(
            f"LAST-MODIFIED:{draw(_LAST_MODIFIED_ST).strftime('%Y%m%dT%H%M%SZ')}"
        )
    if draw(st.booleans()):
        lines.append(_draw_url_line(draw))
    if draw(st.booleans()):
        lines.append(f"SOURCE;VALUE=URI:{draw(_HTTP_URI_ST)}.ics")
    if draw(st.booleans()):
        lines.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
    if draw(st.booleans()):
        lines.append(f"REFRESH-INTERVAL;VALUE=DURATION:{draw(_DURATION_ST)[0]}")
    if draw(st.booleans()):
        cats = draw(st.lists(_CATEGORY_ST, min_size=1, max_size=3))
        lines.append(f"CATEGORIES:{','.join(_esc_text(c) for c in cats)}")
    lines.extend(_draw_localized_lines(draw, "NAME"))
    lines.extend(_draw_localized_lines(draw, "DESCRIPTION"))
    lines.extend(_draw_image_line(draw) for _ in range(draw(st.integers(0, 2))))

    for _ in range(draw(st.integers(0, 2))):
        ev = [
            "BEGIN:VEVENT",
            f"UID:{draw(_UID_ST)}",
            "DTSTAMP:20250501T080000Z",
            "DTSTART:20250501T090000Z",
            "DTEND:20250501T100000Z",
        ]
        if draw(st.booleans()):
            ev.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
        if draw(st.booleans()):
            cats = draw(st.lists(_CATEGORY_ST, min_size=1, max_size=3))
            ev.append(f"CATEGORIES:{','.join(_esc_text(c) for c in cats)}")
        if draw(st.booleans()):
            ev.append(_draw_url_line(draw))
        if draw(st.booleans()):
            ev.append(
                f"X-LINK;LABEL={_esc_param(draw(_LABEL_ST))}:{draw(_HTTP_URI_ST)}"
            )
        ev.extend(_draw_image_line(draw) for _ in range(draw(st.integers(0, 2))))
        ev.extend(_draw_conference_line(draw) for _ in range(draw(st.integers(0, 2))))
        ev.append("END:VEVENT")
        lines.extend(ev)

    for comp, allow_conf in (("VTODO", True), ("VJOURNAL", False)):
        if draw(st.booleans()):
            block = [
                f"BEGIN:{comp}",
                f"UID:{draw(_UID_ST)}",
                "DTSTAMP:20250501T080000Z",
            ]
            if draw(st.booleans()):
                block.append(f"COLOR:{draw(st.sampled_from(_CSS_COLORS))}")
            if draw(st.booleans()):
                block.append(_draw_image_line(draw))
            if allow_conf and draw(st.booleans()):
                block.append(_draw_conference_line(draw))
            block.append(f"END:{comp}")
            lines.extend(block)

    return wrap_vcalendar(lines)


@st.composite
def _rfc7986_calendar_strategy(draw: st.DrawFn) -> Calendar:
    """Build a Python Calendar populated with randomized RFC 7986 models."""
    color = draw(st.sampled_from(_CSS_COLORS))
    img_uri = draw(_HTTP_URI_ST)
    conf_uri = draw(_CONF_URI_ST)
    conf_label = draw(_LABEL_ST)
    return Calendar(
        uid=draw(_UID_ST),
        color=color,
        refresh_interval=draw(_DURATION_ST)[1],
        source=draw(_HTTP_URI_ST),
        url=draw(_HTTP_URI_ST),
        last_modified=draw(_LAST_MODIFIED_ST),
        image=[
            Image(
                uri=f"{img_uri}.png",
                format_type="image/png",
                display=draw(
                    st.sampled_from(
                        [Display.BADGE, Display.THUMBNAIL, Display.FULLSIZE]
                    )
                ),
            ),
            Image(
                content=draw(st.binary(min_size=4, max_size=24)),
                format_type="image/jpeg",
            ),
        ],
        events=[
            Event(
                uid=draw(_UID_ST),
                summary="Sync",
                start=datetime.datetime(2025, 5, 1, 9, 0, tzinfo=datetime.UTC),
                end=datetime.datetime(2025, 5, 1, 10, 0, tzinfo=datetime.UTC),
                color=color,
                conference=[
                    Conference(
                        uri=conf_uri,
                        feature=draw(
                            st.lists(
                                st.sampled_from(
                                    [
                                        Feature.AUDIO,
                                        Feature.VIDEO,
                                        Feature.CHAT,
                                        Feature.SCREEN,
                                    ]
                                ),
                                min_size=1,
                                max_size=3,
                                unique=True,
                            )
                        ),
                        label=conf_label,
                        language=draw(st.sampled_from(_LANGUAGES)),
                    )
                ],
            )
        ],
        todos=[
            Todo(
                uid=draw(_UID_ST),
                summary="Ship",
                color=color,
                conference=[Conference(uri=conf_uri, label=conf_label)],
            )
        ],
        journal=[
            Journal(
                uid=draw(_UID_ST),
                summary="Notes",
                color=color,
                image=[Image(uri=f"{img_uri}.webp", format_type="image/webp")],
            )
        ],
    )


@pytest.mark.spec_invariant("I-W-015", "I-W-016", "I-W-017")
@settings(max_examples=60, deadline=None)
@given(ics_before=_rfc7986_ics_strategy())
def test_pbt_rfc7986_ics_roundtrip_and_wire_invariants(ics_before: str) -> None:
    """RFC 7986 calendars/components round-trip without losing properties or params."""
    cal1 = IcsCalendarStream.calendar_from_ics(ics_before)
    ics_after = IcsCalendarStream.calendar_to_ics(cal1, options=_CRLF)

    pair = WirePair(ics_before=ics_before, ics_after=ics_after)
    for inv_id in _RFC7986_INVARIANT_IDS:
        assert not run_wire_check(get_invariant(inv_id), pair)

    cal2 = IcsCalendarStream.calendar_from_ics(ics_after)
    assert IcsCalendarStream.calendar_to_ics(cal2, options=_CRLF) == ics_after
    assert cal2.model_dump() == cal1.model_dump()


@pytest.mark.spec_invariant("I-W-015", "I-W-016", "I-W-017")
@settings(max_examples=40, deadline=None)
@given(cal=_rfc7986_calendar_strategy())
def test_pbt_rfc7986_python_model_serialization_wire_invariants(cal: Calendar) -> None:
    """Python-constructed RFC 7986 models emit compliant ICS passing I-W-015..017."""
    ics_after = IcsCalendarStream.calendar_to_ics(cal, options=_CRLF)
    pair = WirePair(ics_after=ics_after)
    for inv_id in _RFC7986_INVARIANT_IDS:
        assert not run_wire_check(get_invariant(inv_id), pair)

    reparsed = IcsCalendarStream.calendar_from_ics(ics_after)
    assert reparsed.uid == cal.uid
    assert reparsed.color == cal.color
    assert reparsed.refresh_interval == cal.refresh_interval
    assert reparsed.events[0].conference == cal.events[0].conference
    assert reparsed.image[1].content == cal.image[1].content
