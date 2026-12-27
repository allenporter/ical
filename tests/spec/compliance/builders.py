"""Shared pure ICS and property-projection builders for spec compliance and PBT tests."""

from __future__ import annotations

from collections.abc import Sequence
import datetime
from zoneinfo import ZoneInfo

from ical.parsing.property import ParsedProperty

from ..checks.abnf import AbnfParameter, AbnfProperty


def format_dtstart_line(dtstart: datetime.date | datetime.datetime) -> str:
    """Format a Python date or datetime as an RFC 5545 DTSTART property line."""
    if type(dtstart) is datetime.date:
        return f"DTSTART;VALUE=DATE:{dtstart.strftime('%Y%m%d')}"
    assert isinstance(dtstart, datetime.datetime)
    if dtstart.tzinfo is None:
        return f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%S')}"
    if dtstart.tzinfo == datetime.UTC:
        return f"DTSTART:{dtstart.strftime('%Y%m%dT%H%M%SZ')}"
    assert isinstance(dtstart.tzinfo, ZoneInfo)
    return f"DTSTART;TZID={dtstart.tzinfo.key}:{dtstart.strftime('%Y%m%dT%H%M%S')}"


def wrap_vcalendar(lines: Sequence[str], *, extra: str = "") -> str:
    """Wrap raw VCALENDAR body lines with standard RFC 5545 VERSION/PRODID headers."""
    body = "\r\n".join(lines)
    body_block = f"{body}\r\n" if body else ""
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Spec//EN\r\n"
        f"{body_block}"
        f"{extra}"
        "END:VCALENDAR\r\n"
    )


def wrap_component(
    component: str,
    body_lines: Sequence[str],
    *,
    uid: str = "wire-matrix-1",
    dtstamp: str = "20250501T090000Z",
    extra: str = "",
    cal_lines: Sequence[str] = (),
) -> str:
    """Wrap a single iCalendar component with standard VCALENDAR/UID/DTSTAMP headers."""
    body = "\r\n".join(body_lines)
    body_block = f"{body}\r\n" if body else ""
    comp_block = (
        f"BEGIN:{component}\r\n"
        f"UID:{uid}\r\n"
        f"DTSTAMP:{dtstamp}\r\n"
        f"{body_block}"
        f"{extra}"
        f"END:{component}\r\n"
    )
    return wrap_vcalendar(cal_lines, extra=comp_block)


def wrap_vevent(
    lines: Sequence[str],
    *,
    extra: str = "",
    uid: str = "wire-matrix-1",
    dtstamp: str = "20250501T090000Z",
    cal_lines: Sequence[str] = (),
) -> str:
    """Wrap a UTC-timed VEVENT with standard DTSTART/DTEND and optional extra subcomponents."""
    return wrap_component(
        "VEVENT",
        ["DTSTART:20250501T090000Z", "DTEND:20250501T100000Z", *lines],
        uid=uid,
        dtstamp=dtstamp,
        extra=extra,
        cal_lines=cal_lines,
    )


def wrap_vevent_date(
    lines: Sequence[str],
    *,
    uid: str = "wire-matrix-1",
    dtstamp: str = "20250501T090000Z",
) -> str:
    """Wrap an all-day DATE VEVENT with standard DTSTART/DTEND."""
    return wrap_component(
        "VEVENT",
        ["DTSTART;VALUE=DATE:20250501", "DTEND;VALUE=DATE:20250502", *lines],
        uid=uid,
        dtstamp=dtstamp,
    )


def normalize_ical_property(prop: ParsedProperty) -> AbnfProperty:
    """Project an ical ParsedProperty into the clean-room AbnfProperty shape."""
    params = tuple(
        AbnfParameter(
            name=p.name.upper(),
            values=tuple(str(v) for v in p.values),
        )
        for p in (prop.params or ())
    )
    return AbnfProperty(name=prop.name.lower(), value=prop.value, params=params)


def materialize_event_dates_ics(uid: str, dates: Sequence[datetime.date]) -> str:
    """Serialize expanded timeline dates as materialized VEVENTs for I-W-023/I-W-024."""
    lines = ["CALSCALE:GREGORIAN"]
    for dt in dates:
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                "DTSTAMP:20250101T000000Z",
                f"DTSTART;VALUE=DATE:{dt.strftime('%Y%m%d')}",
                "END:VEVENT",
            ]
        )
    return wrap_vcalendar(lines)
