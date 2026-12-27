"""Behavioral & RFC compliance tests for `ical.parse_context`.

Exercises `CompatOptions.merge`, `ParseContext`, `get_parse_context`,
`with_timezones`, `allow_partial_parse`, and `retain_raw_properties` including
nesting/restoration, component isolation, and wire/round-trip invariants.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import datetime
from zoneinfo import ZoneInfo

import pytest

from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.exceptions import CalendarParseError
from ical.parse_context import (
    CompatOptions,
    ParseContext,
    allow_partial_parse,
    get_parse_context,
    retain_raw_properties,
    with_compat_options,
    with_timezones,
)
from ical.timezone import IcsTimezoneInfo, Observance, Timezone
from ical.types import UtcOffset

from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair


def _custom_fixed_ics_tz(tz_id: str, hours: int) -> IcsTimezoneInfo:
    """Build a fixed-offset `IcsTimezoneInfo` for testing `with_timezones`."""
    offset = datetime.timedelta(hours=hours)
    tz = Timezone(
        tzid=tz_id,
        standard=[
            Observance(
                dtstart=datetime.datetime(2020, 1, 1, 0, 0),
                tzoffsetfrom=UtcOffset(offset=offset),
                tzoffsetto=UtcOffset(offset=offset),
                tzname=[f"UTC{hours:+d}"],
            )
        ],
    )
    return IcsTimezoneInfo.from_timezone(tz)


# ---------------------------------------------------------------------------
# CompatOptions.merge & ParseContext scoping
# ---------------------------------------------------------------------------


def test_compat_options_merge_tri_state_semantics() -> None:
    """`CompatOptions.merge` overrides non-None fields while preserving inherited flags."""
    strict = CompatOptions.strict()
    override = CompatOptions(allow_missing_uid=True, allow_invalid_dates=True)
    merged = strict.merge(override)

    assert merged.allow_missing_uid is True
    assert merged.allow_invalid_dates is True
    assert merged.allow_lenient_stream is False
    assert merged.allow_missing_vtimezone is False
    assert merged.dtstart_dtend is False

    # Re-applying an all-None CompatOptions is an identity operation.
    assert merged.merge(CompatOptions()) == merged

    # Explicit False overrides True.
    disabled = merged.merge(CompatOptions(allow_missing_uid=False))
    assert disabled.allow_missing_uid is False
    assert disabled.allow_invalid_dates is True


def test_parse_context_immutability_and_nested_restoration() -> None:
    """`get_parse_context` returns an immutable `ParseContext` restored on exit/error."""
    baseline = get_parse_context()
    assert isinstance(baseline, ParseContext)
    assert baseline.skip_invalid_components is False
    assert baseline.retain_raw_properties is False

    frozen_attr = "skip_invalid_components"
    with pytest.raises(FrozenInstanceError):
        setattr(baseline, frozen_attr, True)

    with with_compat_options(CompatOptions.strict()) as strict_ctx:
        assert get_parse_context() == strict_ctx
        assert strict_ctx.compat.allow_missing_uid is False
        with (
            pytest.raises(RuntimeError, match="boom"),
            with_compat_options(CompatOptions(allow_missing_uid=True)) as inner_ctx,
        ):
            assert get_parse_context() == inner_ctx
            assert inner_ctx.compat.allow_missing_uid is True
            assert inner_ctx.compat.allow_lenient_stream is False
            raise RuntimeError("boom")
        assert get_parse_context() == strict_ctx

    assert get_parse_context() == baseline


# ---------------------------------------------------------------------------
# with_timezones
# ---------------------------------------------------------------------------


def test_with_timezones_resolves_custom_tzid_and_restores_scope() -> None:
    """`with_timezones` exposes custom TZIDs and `default_tzinfo` within its scope."""
    custom_tz = _custom_fixed_ics_tz("X-Spec/PlusThree", 3)
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:tz-scope-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=X-Spec/PlusThree:20260601T120000\r\n"
        "DTEND;TZID=X-Spec/PlusThree:20260601T130000\r\n"
        "SUMMARY:Custom TZ event\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    baseline = get_parse_context()
    default_tz = ZoneInfo("America/New_York")

    with with_timezones(
        {"X-Spec/PlusThree": custom_tz}, default_tzinfo=default_tz
    ) as ctx:
        assert get_parse_context() == ctx
        assert ctx.default_tzinfo == default_tz
        assert "X-Spec/PlusThree" in ctx.tzinfos
        cal = IcsCalendarStream.calendar_from_ics(ics)

    assert get_parse_context() == baseline
    assert len(cal.events) == 1
    assert cal.events[0].start_datetime == datetime.datetime(
        2026, 6, 1, 9, 0, tzinfo=datetime.UTC
    )


# ---------------------------------------------------------------------------
# allow_partial_parse
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-005", "I-W-007", "I-W-008")
def test_allow_partial_parse_isolates_invalid_components_and_preserves_invariants() -> (
    None
):
    """`allow_partial_parse` skips invalid VEVENT/VTODO/VALARM while valid components survive."""
    ics_with_bad_components = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:valid-ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DTEND:20260601T100000Z\r\n"
        "SUMMARY:Valid Event\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:-PT15M\r\n"
        "DESCRIPTION:Good alarm\r\n"
        "END:VALARM\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "TRIGGER:NOT-A-TRIGGER\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:bad-ev-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DTEND:20260601T100000Z\r\n"
        "DURATION:PT1H\r\n"
        "SUMMARY:Conflicting DTEND and DURATION\r\n"
        "END:VEVENT\r\n"
        "BEGIN:VTODO\r\n"
        "UID:valid-todo-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "SUMMARY:Valid Todo\r\n"
        "END:VTODO\r\n"
        "BEGIN:VTODO\r\n"
        "UID:bad-todo-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DUE:20260601T100000Z\r\n"
        "DURATION:PT1H\r\n"
        "SUMMARY:Conflicting DUE and DURATION\r\n"
        "END:VTODO\r\n"
        "END:VCALENDAR\r\n"
    )

    # Strict default rejects the malformed stream.
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics_with_bad_components)

    # Partial parse isolates invalid components while preserving valid ones.
    with allow_partial_parse() as ctx:
        assert get_parse_context() == ctx
        assert ctx.skip_invalid_components is True
        cal = IcsCalendarStream.calendar_from_ics(ics_with_bad_components)

    assert get_parse_context().skip_invalid_components is False
    assert [ev.uid for ev in cal.events] == ["valid-ev-1"]
    assert len(cal.events[0].alarm) == 1
    assert cal.events[0].alarm[0].description == "Good alarm"
    assert [todo.uid for todo in cal.todos] == ["valid-todo-1"]

    # Re-serialized output satisfies wire invariants.
    serialized = IcsCalendarStream.calendar_to_ics(
        cal, options=EncodeOptions(crlf=True)
    )
    pair = WirePair(ics_after=serialized)
    for inv_id in ("I-W-005", "I-W-007", "I-W-008"):
        assert run_wire_check(get_invariant(inv_id), pair) == []


# ---------------------------------------------------------------------------
# retain_raw_properties
# ---------------------------------------------------------------------------


def test_retain_raw_properties_captures_parameters_and_round_trips() -> None:
    """`retain_raw_properties` exposes incoming RFC 5545 properties/params without leaking out of scope."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:raw-prop-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DTEND:20260601T100000Z\r\n"
        "SUMMARY;LANGUAGE=en-US:Quarterly Review\r\n"
        "X-SPEC-TAG;X-LEVEL=high:audit\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )

    # Default context does not retain raw_properties.
    cal_default = IcsCalendarStream.calendar_from_ics(ics)
    assert cal_default.events[0].raw_properties == {}

    with retain_raw_properties() as ctx:
        assert get_parse_context() == ctx
        assert ctx.retain_raw_properties is True
        cal_retained = IcsCalendarStream.calendar_from_ics(ics)

    assert get_parse_context().retain_raw_properties is False
    ev = cal_retained.events[0]
    assert "summary" in ev.raw_properties
    assert ev.raw_properties["summary"][0].value == "Quarterly Review"
    assert ev.raw_properties["summary"][0].params is not None
    assert any(
        p.name.lower() == "language" and p.values == ["en-US"]
        for p in ev.raw_properties["summary"][0].params
    )
    assert "x-spec-tag" in ev.raw_properties
    assert ev.raw_properties["x-spec-tag"][0].value == "audit"

    # Re-serialization preserves typed fields and custom X-* property.
    round_tripped = IcsCalendarStream.calendar_to_ics(cal_retained)
    assert "SUMMARY" in round_tripped
    assert "Quarterly Review" in round_tripped
    assert "X-SPEC-TAG" in round_tripped
    assert "audit" in round_tripped


# ---------------------------------------------------------------------------
# CompatOptions.duration parsing matrix
# ---------------------------------------------------------------------------


def _alarm_with_trigger_ics(raw_duration: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:dur-compat-1\r\n"
        "DTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20260601T090000Z\r\n"
        "DTEND:20260601T100000Z\r\n"
        "BEGIN:VALARM\r\n"
        "ACTION:DISPLAY\r\n"
        "DESCRIPTION:Reminder\r\n"
        f"TRIGGER:{raw_duration}\r\n"
        "END:VALARM\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


@pytest.mark.parametrize(
    ("compat_duration", "raw_duration", "expected"),
    [
        pytest.param(False, "P", datetime.timedelta(0), id="strict-bare-P"),
        pytest.param(True, "P", datetime.timedelta(0), id="compat-bare-P"),
        pytest.param(True, "P1DT", datetime.timedelta(days=1), id="compat-trailing-T"),
        pytest.param(
            True,
            "-P0DT-8H-30M",
            -datetime.timedelta(hours=8, minutes=30),
            id="compat-repeated-minus-negative",
        ),
    ],
)
def test_compat_duration_accepted_values(
    compat_duration: bool,
    raw_duration: str,
    expected: datetime.timedelta,
) -> None:
    """`CompatOptions.duration` accepts legacy bare `P` always and compat forms when enabled."""
    ics = _alarm_with_trigger_ics(raw_duration)
    with with_compat_options(CompatOptions(duration=compat_duration)):
        cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.events[0].alarm[0].trigger == expected


@pytest.mark.parametrize(
    ("compat_duration", "raw_duration"),
    [
        pytest.param(False, "P1DT", id="strict-rejects-trailing-T"),
        pytest.param(False, "-P0DT-8H-30M", id="strict-rejects-repeated-minus"),
        pytest.param(False, "P1DT-2H", id="strict-rejects-positive-inner-minus"),
        pytest.param(True, "P1DT-2H", id="compat-rejects-positive-inner-minus"),
    ],
)
def test_compat_duration_rejected_values(
    compat_duration: bool,
    raw_duration: str,
) -> None:
    """Malformed DURATION values are rejected under strict mode and inner-minus always."""
    ics = _alarm_with_trigger_ics(raw_duration)
    with (
        with_compat_options(CompatOptions(duration=compat_duration)),
        pytest.raises(CalendarParseError),
    ):
        IcsCalendarStream.calendar_from_ics(ics)
