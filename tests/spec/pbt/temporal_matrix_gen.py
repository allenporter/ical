"""Synthetic RFC 5545 calendar generator and Hypothesis strategies for temporal-matrix PBTs."""

from __future__ import annotations

import dataclasses
import datetime
from collections.abc import Sequence
from enum import StrEnum
from zoneinfo import ZoneInfo

from hypothesis import strategies as st

UTC = datetime.UTC
NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
CALLER_TIMEZONES = (UTC, NY, LONDON)

# Custom VTIMEZONE matching US Eastern DST rules (2nd Sunday Mar / 1st Sunday Nov)
CUSTOM_VTIMEZONE_BLOCK = (
    "BEGIN:VTIMEZONE",
    "TZID:X-PBT-Eastern",
    "BEGIN:DAYLIGHT",
    "TZOFFSETFROM:-0500",
    "TZOFFSETTO:-0400",
    "TZNAME:EDT",
    "DTSTART:19700308T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
    "END:DAYLIGHT",
    "BEGIN:STANDARD",
    "TZOFFSETFROM:-0400",
    "TZOFFSETTO:-0500",
    "TZNAME:EST",
    "DTSTART:19701101T020000",
    "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
    "END:STANDARD",
    "END:VTIMEZONE",
)


class ComponentKind(StrEnum):
    """Calendar component kind under test."""

    VEVENT = "VEVENT"
    VTODO = "VTODO"


class TimeKind(StrEnum):
    """RFC 5545 temporal value representation for DTSTART."""

    DATE = "date"
    FLOATING = "floating"
    UTC = "utc"
    TZID_NY = "tzid_ny"
    TZID_LONDON = "tzid_london"
    VTIMEZONE_CUSTOM = "vtimezone_custom"


class AnchorWindow(StrEnum):
    """Calendar anchor dates covering normal and 2026 DST transition windows."""

    NORMAL = "normal"
    US_SPRING = "us_spring"
    US_FALL = "us_fall"
    UK_SPRING = "uk_spring"
    UK_FALL = "uk_fall"


_ANCHOR_DATES: dict[AnchorWindow, datetime.date] = {
    AnchorWindow.NORMAL: datetime.date(2026, 6, 15),
    AnchorWindow.US_SPRING: datetime.date(2026, 3, 8),
    AnchorWindow.US_FALL: datetime.date(2026, 11, 1),
    AnchorWindow.UK_SPRING: datetime.date(2026, 3, 29),
    AnchorWindow.UK_FALL: datetime.date(2026, 10, 25),
}


class EndForm(StrEnum):
    """How the component expresses its end time or duration."""

    OMITTED = "omitted"
    EXPLICIT_END = "explicit_end"
    DURATION_P1D = "P1D"
    DURATION_P1W = "P1W"
    DURATION_PT2H = "PT2H"
    DURATION_PT24H = "PT24H"


class RruleKind(StrEnum):
    """Recurrence rule shapes (all finite for bounded timelines)."""

    NONE = "none"
    DAILY_3 = "daily_3"
    DAILY_INTERVAL_2 = "daily_interval_2"
    WEEKLY_3 = "weekly_3"
    DAILY_UNTIL = "daily_until"
    HOURLY_4 = "hourly_4"


class RdateKind(StrEnum):
    """RDATE value representations."""

    NONE = "none"
    MATCHING = "matching"
    PERIOD_DURATION = "period_duration"
    PERIOD_EXPLICIT = "period_explicit"
    PERIOD_ZERO = "period_zero"
    PERIOD_MULTI = "period_multi"
    CROSS_TZ_UTC = "cross_tz_utc"


class ExdateKind(StrEnum):
    """EXDATE representations."""

    NONE = "none"
    MATCHING = "matching"
    EXCLUDE_ALL = "exclude_all"
    CROSS_TZ_UTC = "cross_tz_utc"
    FLOATING_MIXED = "floating_mixed"


class OverrideKind(StrEnum):
    """RECURRENCE-ID override forms."""

    NONE = "none"
    SINGLE = "single"
    SINGLE_UTC_RID = "single_utc_rid"
    THISANDFUTURE = "thisandfuture"
    THISANDFUTURE_CHAINED = "thisandfuture_chained"
    COMBO_SINGLE_AND_FUTURE = "combo_single_and_future"
    THISANDFUTURE_RECURRING = "thisandfuture_recurring"


@dataclasses.dataclass(frozen=True)
class AlarmSpec:
    """Declarative VALARM specification."""

    trigger: str
    is_absolute: bool
    related: str
    repeat: int | None
    repeat_duration: str | None


@dataclasses.dataclass(frozen=True)
class CalendarSpec:
    """Compositional specification for a generated RFC 5545 calendar."""

    component: ComponentKind
    time_kind: TimeKind
    anchor: AnchorWindow
    day_offset: int
    hour: int
    minute: int
    end_form: EndForm
    end_delta_hours: int
    rrule: RruleKind
    rdate: RdateKind
    exdate: ExdateKind
    override: OverrideKind
    override_shift_hours: int
    override_end_form: EndForm
    alarms: tuple[AlarmSpec, ...]
    with_sibling: bool
    caller_tz_index: int


def _tzid_for(time_kind: TimeKind) -> str | None:
    if time_kind == TimeKind.TZID_NY:
        return "America/New_York"
    if time_kind == TimeKind.TZID_LONDON:
        return "Europe/London"
    if time_kind == TimeKind.VTIMEZONE_CUSTOM:
        return "X-PBT-Eastern"
    return None


def _zone_for(time_kind: TimeKind) -> ZoneInfo | datetime.timezone | None:
    if time_kind == TimeKind.UTC:
        return UTC
    if time_kind in (TimeKind.TZID_NY, TimeKind.VTIMEZONE_CUSTOM):
        return NY
    if time_kind == TimeKind.TZID_LONDON:
        return LONDON
    return None


def _is_tzid_kind(time_kind: TimeKind) -> bool:
    return time_kind in (
        TimeKind.TZID_NY,
        TimeKind.TZID_LONDON,
        TimeKind.VTIMEZONE_CUSTOM,
    )


def _format_prop_value(
    prop_name: str,
    dt: datetime.datetime,
    time_kind: TimeKind,
    extra_params: tuple[str, ...] = (),
) -> str:
    """Format an RFC 5545 date or date-time property line."""
    params = list(extra_params)
    if time_kind == TimeKind.DATE:
        params.append("VALUE=DATE")
        val = dt.strftime("%Y%m%d")
    elif time_kind == TimeKind.FLOATING:
        val = dt.strftime("%Y%m%dT%H%M%S")
    elif time_kind == TimeKind.UTC:
        val = dt.strftime("%Y%m%dT%H%M%SZ")
    else:
        tzid = _tzid_for(time_kind)
        assert tzid is not None
        params.append(f"TZID={tzid}")
        val = dt.strftime("%Y%m%dT%H%M%S")
    param_str = f";{';'.join(params)}" if params else ""
    return f"{prop_name}{param_str}:{val}"


def _format_rrule(
    rrule: RruleKind, start_dt: datetime.datetime, time_kind: TimeKind
) -> str:
    """Format an RRULE line with RFC 5545 compliant UNTIL representation."""
    if rrule == RruleKind.DAILY_3:
        return "RRULE:FREQ=DAILY;COUNT=3"
    if rrule == RruleKind.DAILY_INTERVAL_2:
        return "RRULE:FREQ=DAILY;INTERVAL=2;COUNT=3"
    if rrule == RruleKind.WEEKLY_3:
        return "RRULE:FREQ=WEEKLY;COUNT=3"
    if rrule == RruleKind.HOURLY_4:
        return "RRULE:FREQ=HOURLY;COUNT=4"
    assert rrule == RruleKind.DAILY_UNTIL
    until_local = start_dt + datetime.timedelta(days=3)
    if time_kind == TimeKind.DATE:
        return f"RRULE:FREQ=DAILY;UNTIL={until_local.strftime('%Y%m%d')}"
    if time_kind == TimeKind.FLOATING:
        return f"RRULE:FREQ=DAILY;UNTIL={until_local.strftime('%Y%m%dT%H%M%S')}"
    zone = _zone_for(time_kind)
    assert zone is not None
    until_utc = until_local.replace(tzinfo=zone).astimezone(UTC)
    return f"RRULE:FREQ=DAILY;UNTIL={until_utc.strftime('%Y%m%dT%H%M%SZ')}"


def _format_period_rdate(
    start_dt: datetime.datetime,
    time_kind: TimeKind,
    rdate_kind: RdateKind,
) -> str:
    """Format an RFC 5545 RDATE;VALUE=PERIOD line."""
    if time_kind == TimeKind.UTC:
        fmt = "%Y%m%dT%H%M%SZ"
        prefix = "RDATE;VALUE=PERIOD"
    elif _is_tzid_kind(time_kind):
        tzid = _tzid_for(time_kind)
        assert tzid is not None
        fmt = "%Y%m%dT%H%M%S"
        prefix = f"RDATE;TZID={tzid};VALUE=PERIOD"
    else:
        fmt = "%Y%m%dT%H%M%S"
        prefix = "RDATE;VALUE=PERIOD"

    if rdate_kind == RdateKind.PERIOD_DURATION:
        return f"{prefix}:{start_dt.strftime(fmt)}/PT1H"
    if rdate_kind == RdateKind.PERIOD_ZERO:
        return f"{prefix}:{start_dt.strftime(fmt)}/PT0S"
    if rdate_kind == RdateKind.PERIOD_EXPLICIT:
        end_dt = start_dt + datetime.timedelta(hours=1, minutes=30)
        return f"{prefix}:{start_dt.strftime(fmt)}/{end_dt.strftime(fmt)}"
    # PERIOD_MULTI: two period entries
    p1_start = start_dt
    p2_start = start_dt + datetime.timedelta(days=1)
    p2_end = p2_start + datetime.timedelta(hours=2)
    return (
        f"{prefix}:{p1_start.strftime(fmt)}/PT1H,"
        f"{p2_start.strftime(fmt)}/{p2_end.strftime(fmt)}"
    )


def _render_alarm(alarm: AlarmSpec) -> list[str]:
    """Render a VALARM block."""
    if alarm.is_absolute:
        trigger_prop = f"TRIGGER;VALUE=DATE-TIME:{alarm.trigger}"
    elif alarm.related != "START":
        trigger_prop = f"TRIGGER;RELATED={alarm.related}:{alarm.trigger}"
    else:
        trigger_prop = f"TRIGGER:{alarm.trigger}"
    lines = [
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "DESCRIPTION:Reminder",
        trigger_prop,
    ]
    if alarm.repeat is not None and alarm.repeat_duration is not None:
        lines.append(f"REPEAT:{alarm.repeat}")
        lines.append(f"DURATION:{alarm.repeat_duration}")
    lines.append("END:VALARM")
    return lines


def _render_end_prop(
    end_prop: str,
    start_dt: datetime.datetime,
    end_form: EndForm,
    end_delta_hours: int,
    time_kind: TimeKind,
) -> str | None:
    """Render DTEND/DUE or DURATION line for a component."""
    if end_form == EndForm.OMITTED:
        return None
    if end_form == EndForm.EXPLICIT_END:
        if time_kind == TimeKind.DATE:
            end_dt = start_dt + datetime.timedelta(days=max(1, end_delta_hours))
        else:
            end_dt = start_dt + datetime.timedelta(hours=end_delta_hours)
        return _format_prop_value(end_prop, end_dt, time_kind)
    return f"DURATION:{end_form.value}"


def _render_override(
    comp: str,
    end_prop: str,
    target_dt: datetime.datetime,
    spec: CalendarSpec,
    *,
    is_future: bool,
    utc_rid: bool,
    with_rrule: bool,
    shift_hours: int,
    summary: str,
) -> list[str]:
    """Render a RECURRENCE-ID override component."""
    extra_params = ("RANGE=THISANDFUTURE",) if is_future else ()
    if utc_rid and _is_tzid_kind(spec.time_kind):
        zone = _zone_for(spec.time_kind)
        assert zone is not None
        rid_utc = target_dt.replace(tzinfo=zone).astimezone(UTC)
        rid_line = _format_prop_value(
            "RECURRENCE-ID", rid_utc.replace(tzinfo=None), TimeKind.UTC, extra_params
        )
    else:
        rid_line = _format_prop_value(
            "RECURRENCE-ID", target_dt, spec.time_kind, extra_params
        )

    shifted_start = (
        target_dt + datetime.timedelta(days=1)
        if spec.time_kind == TimeKind.DATE
        else target_dt + datetime.timedelta(hours=shift_hours)
    )
    lines = [
        f"BEGIN:{comp}",
        "UID:pbt-temporal-1@example.com",
        "DTSTAMP:20260101T000000Z",
        f"SUMMARY:{summary}",
        rid_line,
        _format_prop_value("DTSTART", shifted_start, spec.time_kind),
    ]
    end_line = _render_end_prop(
        end_prop, shifted_start, spec.override_end_form, 2, spec.time_kind
    )
    if end_line is not None:
        lines.append(end_line)
    if with_rrule:
        lines.append("RRULE:FREQ=DAILY;COUNT=2")
    for alarm in spec.alarms[:1]:
        lines.extend(_render_alarm(alarm))
    lines.append(f"END:{comp}")
    return lines


def render_ics(spec: CalendarSpec) -> str:
    """Render a compositional CalendarSpec into a valid RFC 5545 ICS string."""
    base_date = _ANCHOR_DATES[spec.anchor] + datetime.timedelta(days=spec.day_offset)
    start_dt = datetime.datetime(
        base_date.year,
        base_date.month,
        base_date.day,
        spec.hour,
        spec.minute,
        0,
    )
    comp = spec.component.value
    end_prop = "DTEND" if spec.component == ComponentKind.VEVENT else "DUE"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//example//pbt-temporal-matrix//EN",
    ]
    if spec.time_kind == TimeKind.VTIMEZONE_CUSTOM:
        lines.extend(CUSTOM_VTIMEZONE_BLOCK)

    lines.extend(
        [
            f"BEGIN:{comp}",
            "UID:pbt-temporal-1@example.com",
            "DTSTAMP:20260101T000000Z",
            "SUMMARY:Master",
            _format_prop_value("DTSTART", start_dt, spec.time_kind),
        ]
    )

    end_line = _render_end_prop(
        end_prop, start_dt, spec.end_form, spec.end_delta_hours, spec.time_kind
    )
    if end_line is not None:
        lines.append(end_line)

    if spec.rrule != RruleKind.NONE:
        lines.append(_format_rrule(spec.rrule, start_dt, spec.time_kind))

    # RDATE (offset by +2 days + 1 hour so it lands inside/near the DST window)
    rdate_dt = start_dt + datetime.timedelta(days=2, hours=1)
    if spec.rdate == RdateKind.MATCHING:
        lines.append(_format_prop_value("RDATE", rdate_dt, spec.time_kind))
    elif spec.rdate == RdateKind.CROSS_TZ_UTC:
        zone = _zone_for(spec.time_kind)
        assert zone is not None
        rdate_utc = rdate_dt.replace(tzinfo=zone).astimezone(UTC)
        lines.append(
            _format_prop_value("RDATE", rdate_utc.replace(tzinfo=None), TimeKind.UTC)
        )
    elif spec.rdate in (
        RdateKind.PERIOD_DURATION,
        RdateKind.PERIOD_EXPLICIT,
        RdateKind.PERIOD_ZERO,
        RdateKind.PERIOD_MULTI,
    ):
        lines.append(_format_period_rdate(rdate_dt, spec.time_kind, spec.rdate))

    # EXDATE (targets the second daily occurrence at +1 day, or excludes all)
    exdate_dt = start_dt + datetime.timedelta(days=1)
    if spec.exdate == ExdateKind.MATCHING:
        lines.append(_format_prop_value("EXDATE", exdate_dt, spec.time_kind))
    elif spec.exdate == ExdateKind.EXCLUDE_ALL:
        lines.extend(
            _format_prop_value(
                "EXDATE",
                start_dt + datetime.timedelta(days=offset_days),
                spec.time_kind,
            )
            for offset_days in (0, 1, 2, 3)
        )
    elif spec.exdate == ExdateKind.CROSS_TZ_UTC:
        zone = _zone_for(spec.time_kind)
        assert zone is not None
        ex_utc = exdate_dt.replace(tzinfo=zone).astimezone(UTC)
        lines.append(
            _format_prop_value("EXDATE", ex_utc.replace(tzinfo=None), TimeKind.UTC)
        )
    elif spec.exdate == ExdateKind.FLOATING_MIXED:
        lines.append(f"EXDATE:{exdate_dt.strftime('%Y%m%dT%H%M%S')}")

    for alarm in spec.alarms:
        lines.extend(_render_alarm(alarm))

    lines.append(f"END:{comp}")

    # Optional RECURRENCE-ID override(s)
    if spec.override != OverrideKind.NONE:
        if spec.rrule == RruleKind.WEEKLY_3:
            target1 = start_dt + datetime.timedelta(days=7)
            target2 = start_dt + datetime.timedelta(days=14)
        elif spec.rrule == RruleKind.DAILY_INTERVAL_2:
            target1 = start_dt + datetime.timedelta(days=2)
            target2 = start_dt + datetime.timedelta(days=4)
        elif spec.rrule == RruleKind.HOURLY_4:
            target1 = start_dt + datetime.timedelta(hours=1)
            target2 = start_dt + datetime.timedelta(hours=2)
        elif spec.rrule in (RruleKind.DAILY_3, RruleKind.DAILY_UNTIL):
            target1 = start_dt + datetime.timedelta(days=1)
            target2 = start_dt + datetime.timedelta(days=2)
        else:
            target1 = rdate_dt
            target2 = rdate_dt + datetime.timedelta(days=1)

        if spec.override == OverrideKind.SINGLE:
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target1,
                    spec,
                    is_future=False,
                    utc_rid=False,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours,
                    summary="Override",
                )
            )
        elif spec.override == OverrideKind.SINGLE_UTC_RID:
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target1,
                    spec,
                    is_future=False,
                    utc_rid=True,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours,
                    summary="OverrideUTC",
                )
            )
        elif spec.override == OverrideKind.THISANDFUTURE:
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target1,
                    spec,
                    is_future=True,
                    utc_rid=False,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours,
                    summary="FutureOverride",
                )
            )
        elif spec.override == OverrideKind.THISANDFUTURE_CHAINED:
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target1,
                    spec,
                    is_future=True,
                    utc_rid=False,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours,
                    summary="FutureChain1",
                )
            )
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target2,
                    spec,
                    is_future=True,
                    utc_rid=False,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours + 1,
                    summary="FutureChain2",
                )
            )
        elif spec.override == OverrideKind.THISANDFUTURE_RECURRING:
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target1,
                    spec,
                    is_future=True,
                    utc_rid=False,
                    with_rrule=True,
                    shift_hours=spec.override_shift_hours,
                    summary="FutureRecurring",
                )
            )
        elif spec.override == OverrideKind.COMBO_SINGLE_AND_FUTURE:
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target1,
                    spec,
                    is_future=False,
                    utc_rid=False,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours,
                    summary="SingleOverride",
                )
            )
            lines.extend(
                _render_override(
                    comp,
                    end_prop,
                    target2,
                    spec,
                    is_future=True,
                    utc_rid=False,
                    with_rrule=False,
                    shift_hours=spec.override_shift_hours + 1,
                    summary="FutureOverride",
                )
            )

    if spec.with_sibling:
        sib_start = start_dt + datetime.timedelta(hours=1)
        lines.extend(
            [
                f"BEGIN:{comp}",
                "UID:pbt-temporal-sibling@example.com",
                "DTSTAMP:20260101T000000Z",
                "SUMMARY:Sibling",
                _format_prop_value("DTSTART", sib_start, TimeKind.UTC),
                "DURATION:PT30M",
                f"END:{comp}",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------


@st.composite
def _alarm_strategy(draw: st.DrawFn) -> AlarmSpec:
    is_absolute = draw(st.booleans())
    if is_absolute:
        trigger = "20260308T060000Z"
        related = "START"
    else:
        trigger = draw(st.sampled_from(["-PT15M", "-P1D", "PT0S", "+PT30M"]))
        related = draw(st.sampled_from(["START", "END"]))
    with_repeat = draw(st.booleans())
    if with_repeat:
        repeat = draw(st.sampled_from([1, 2]))
        repeat_duration = "PT10M"
    else:
        repeat = None
        repeat_duration = None
    return AlarmSpec(
        trigger=trigger,
        is_absolute=is_absolute,
        related=related,
        repeat=repeat,
        repeat_duration=repeat_duration,
    )


def _end_form_for_time_kind(draw: st.DrawFn, time_kind: TimeKind) -> EndForm:
    # RFC 5545 §3.6.1 / §3.8.2.5 forbids time-unit DURATION (PT*) on VALUE=DATE.
    if time_kind == TimeKind.DATE:
        return draw(
            st.sampled_from(
                [
                    EndForm.OMITTED,
                    EndForm.EXPLICIT_END,
                    EndForm.DURATION_P1D,
                    EndForm.DURATION_P1W,
                ]
            )
        )
    return draw(st.sampled_from(list(EndForm)))


@st.composite
def calendar_spec_strategy(
    draw: st.DrawFn,
    *,
    components: Sequence[ComponentKind] = tuple(ComponentKind),
    time_kinds: Sequence[TimeKind] = tuple(TimeKind),
    anchors: Sequence[AnchorWindow] = tuple(AnchorWindow),
    hours: Sequence[int] = (0, 1, 2, 3, 9, 23),
    rdates: Sequence[RdateKind] | None = None,
    overrides: Sequence[OverrideKind] | None = None,
    min_alarms: int = 0,
) -> CalendarSpec:
    component = draw(st.sampled_from(list(components)))
    time_kind = draw(st.sampled_from(list(time_kinds)))
    anchor = draw(st.sampled_from(list(anchors)))
    day_offset = draw(st.sampled_from([-1, 0, 1]))
    hour = draw(st.sampled_from(list(hours)))
    minute = draw(st.sampled_from([0, 30]))

    end_form = _end_form_for_time_kind(draw, time_kind)
    override_end_form = _end_form_for_time_kind(draw, time_kind)
    end_delta_hours = (
        draw(st.sampled_from([1, 2]))
        if time_kind == TimeKind.DATE
        else draw(st.sampled_from([0, 2, 3, 24]))
    )

    if time_kind == TimeKind.DATE:
        rrule = draw(st.sampled_from([r for r in RruleKind if r != RruleKind.HOURLY_4]))
    else:
        rrule = draw(st.sampled_from(list(RruleKind)))

    allowed_rdates = list(rdates) if rdates is not None else list(RdateKind)
    if time_kind == TimeKind.DATE:
        allowed_rdates = [
            r for r in allowed_rdates if r in (RdateKind.NONE, RdateKind.MATCHING)
        ] or [RdateKind.NONE]
    elif not _is_tzid_kind(time_kind):
        allowed_rdates = [r for r in allowed_rdates if r != RdateKind.CROSS_TZ_UTC]
    rdate = draw(st.sampled_from(allowed_rdates))

    if _is_tzid_kind(time_kind):
        exdate = draw(st.sampled_from(list(ExdateKind)))
    elif time_kind == TimeKind.UTC:
        exdate = draw(
            st.sampled_from(
                [
                    ExdateKind.NONE,
                    ExdateKind.MATCHING,
                    ExdateKind.EXCLUDE_ALL,
                    ExdateKind.FLOATING_MIXED,
                ]
            )
        )
    else:
        exdate = draw(
            st.sampled_from(
                [ExdateKind.NONE, ExdateKind.MATCHING, ExdateKind.EXCLUDE_ALL]
            )
        )

    is_recurring = rrule != RruleKind.NONE or rdate != RdateKind.NONE
    if is_recurring:
        allowed_overrides = (
            list(overrides) if overrides is not None else list(OverrideKind)
        )
        if not _is_tzid_kind(time_kind):
            allowed_overrides = [
                o for o in allowed_overrides if o != OverrideKind.SINGLE_UTC_RID
            ]
        override = draw(st.sampled_from(allowed_overrides))
    else:
        override = OverrideKind.NONE
    override_shift_hours = draw(st.sampled_from([-3, -1, 0, 2, 5]))

    alarms = tuple(draw(st.lists(_alarm_strategy(), min_size=min_alarms, max_size=2)))
    with_sibling = draw(st.booleans())
    caller_tz_index = draw(
        st.integers(min_value=0, max_value=len(CALLER_TIMEZONES) - 1)
    )

    return CalendarSpec(
        component=component,
        time_kind=time_kind,
        anchor=anchor,
        day_offset=day_offset,
        hour=hour,
        minute=minute,
        end_form=end_form,
        end_delta_hours=end_delta_hours,
        rrule=rrule,
        rdate=rdate,
        exdate=exdate,
        override=override,
        override_shift_hours=override_shift_hours,
        override_end_form=override_end_form,
        alarms=alarms,
        with_sibling=with_sibling,
        caller_tz_index=caller_tz_index,
    )
