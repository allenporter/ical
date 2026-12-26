"""Clean-room RFC 5545 §3.3.6 nominal vs. exact DURATION & floating DST predicate (`I-W-025`).

Operates exclusively on raw ICS strings via the standalone ABNF grammar oracle
in `checks/abnf.py` (zero imports from the implementation package). Preserves
RFC-distinct representations: nominal `(weeks, days)` vs. exact
`(hours, minutes, seconds)` durations (never collapsed into `datetime.timedelta`),
`DATE` vs. `DATE-TIME`, floating vs. aware datetimes, and `fold=0/1`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import datetime
import re
from zoneinfo import ZoneInfo

from .abnf import (
    AbnfProperty,
    ComponentNode,
    ComponentTree,
    iter_component_nodes,
    parse_component_tree,
)
from .wire import WirePair

_DURATION_RE = re.compile(
    r"^([+-])?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)$"
)
_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DATETIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?$")


@dataclass(frozen=True)
class ParsedDuration:
    """RFC 5545 §3.3.6 duration preserving nominal `(weeks, days)` vs. exact `(hours, minutes, seconds)`."""

    sign: int
    weeks: int = 0
    days: int = 0
    hours: int = 0
    minutes: int = 0
    seconds: int = 0


def parse_rfc5545_duration(raw: str) -> ParsedDuration:
    """Parse an RFC 5545 §3.3.6 `dur-value` without collapsing nominal and exact fields."""
    match = _DURATION_RE.fullmatch(raw)
    if match is None:
        raise ValueError(f"invalid RFC 5545 DURATION: {raw!r}")
    sign_str, weeks_s, days_s, hours_s, mins_s, secs_s = match.groups()
    if not any((weeks_s, days_s, hours_s, mins_s, secs_s)):
        raise ValueError(f"empty RFC 5545 DURATION: {raw!r}")
    return ParsedDuration(
        sign=-1 if sign_str == "-" else 1,
        weeks=int(weeks_s) if weeks_s else 0,
        days=int(days_s) if days_s else 0,
        hours=int(hours_s) if hours_s else 0,
        minutes=int(mins_s) if mins_s else 0,
        seconds=int(secs_s) if secs_s else 0,
    )


def _resolve_local_datetime(
    naive_dt: datetime.datetime, tz: datetime.tzinfo
) -> datetime.datetime:
    """Bind a naive local datetime to `tz` per RFC 5545 §3.3.5.

    Ambiguous fall-back times resolve to the first occurrence (`fold=0`), and
    non-existent spring-forward gaps are interpreted using the pre-gap offset.
    """
    return naive_dt.replace(tzinfo=tz, fold=0).astimezone(datetime.UTC).astimezone(tz)


def add_rfc5545_duration(
    start: datetime.datetime | datetime.date,
    dur: ParsedDuration,
    tz: datetime.tzinfo,
) -> datetime.datetime | datetime.date:
    """Add `dur` to `start` per RFC 5545 §3.3.6 (nominal days/weeks first, exact time second)."""
    if isinstance(start, datetime.date) and not isinstance(start, datetime.datetime):
        if dur.hours == 0 and dur.minutes == 0 and dur.seconds == 0:
            return start + datetime.timedelta(
                days=dur.sign * (dur.weeks * 7 + dur.days)
            )
        start_dt = _resolve_local_datetime(
            datetime.datetime(start.year, start.month, start.day), tz
        )
    elif start.tzinfo is None:
        start_dt = _resolve_local_datetime(start, tz)
    else:
        start_dt = start

    eff_tz = start_dt.tzinfo or tz
    cur = start_dt

    # Step 1 (RFC 5545 §3.3.6): nominal weeks/days added first on local calendar date.
    if dur.weeks or dur.days:
        target_date = cur.date() + datetime.timedelta(
            days=dur.sign * (dur.weeks * 7 + dur.days)
        )
        cur = _resolve_local_datetime(
            datetime.datetime.combine(target_date, cur.time()), eff_tz
        )

    # Step 2 (RFC 5545 §3.3.6): exact hours/minutes/seconds added in elapsed UTC seconds.
    if dur.hours or dur.minutes or dur.seconds:
        exact_seconds = dur.sign * (dur.hours * 3600 + dur.minutes * 60 + dur.seconds)
        cur = (
            cur.astimezone(datetime.UTC) + datetime.timedelta(seconds=exact_seconds)
        ).astimezone(eff_tz)

    return cur


def _param_first(prop: AbnfProperty, name: str) -> str | None:
    target = name.lower()
    for param in prop.params:
        if param.name.lower() == target and param.values:
            return param.values[0]
    return None


def _parse_temporal_value(
    raw: str,
    tzid: str | None,
    value_type: str | None,
    eval_tz: datetime.tzinfo,
) -> tuple[datetime.datetime | datetime.date, datetime.tzinfo]:
    """Parse an RFC 5545 DATE or DATE-TIME token preserving DATE vs DATE-TIME and TZ semantics."""
    if value_type and value_type.upper() == "DATE":
        date_match = _DATE_RE.fullmatch(raw)
        if date_match is None:
            raise ValueError(f"invalid DATE value: {raw!r}")
        y, m, d = (int(g) for g in date_match.groups())
        return datetime.date(y, m, d), eval_tz

    dt_match = _DATETIME_RE.fullmatch(raw)
    if dt_match is None:
        date_match = _DATE_RE.fullmatch(raw)
        if date_match is not None:
            y, m, d = (int(g) for g in date_match.groups())
            return datetime.date(y, m, d), eval_tz
        raise ValueError(f"invalid DATE-TIME value: {raw!r}")

    y, m, d, hh, mm, ss = (int(g) for g in dt_match.groups()[:6])
    is_utc = dt_match.group(7) == "Z"
    naive = datetime.datetime(y, m, d, hh, mm, ss)
    if is_utc:
        return naive.replace(tzinfo=datetime.UTC), datetime.UTC
    if tzid:
        tz = ZoneInfo(tzid)
        return _resolve_local_datetime(naive, tz), tz
    return _resolve_local_datetime(naive, eval_tz), eval_tz


def _format_canonical(val: datetime.datetime | datetime.date) -> str:
    """Format a DATE as `YYYYMMDD` or an aware DATE-TIME in UTC `YYYYMMDDTHHMMSSZ`."""
    if isinstance(val, datetime.datetime):
        return val.astimezone(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    return val.strftime("%Y%m%d")


def _prop_first(node: ComponentNode, name: str) -> AbnfProperty | None:
    for prop in node.props:
        if prop.name == name:
            return prop
    return None


def _parse_daily_count(rrule_raw: str) -> int | None:
    """Extract COUNT for `FREQ=DAILY;COUNT=N` rules used in temporal evaluation vectors."""
    parts: dict[str, str] = {}
    for seg in rrule_raw.split(";"):
        if "=" in seg:
            k, v = seg.split("=", 1)
            parts[k.upper()] = v.upper()
    if parts.get("FREQ") == "DAILY" and "COUNT" in parts:
        return int(parts["COUNT"])
    return None


def _expected_spans_for_component(
    node: ComponentNode, eval_tz: datetime.tzinfo
) -> list[tuple[str, str]]:
    """Compute RFC 5545 §3.3.5 / §3.3.6 expected `(start, end)` spans for one component."""
    dtstart_prop = _prop_first(node, "dtstart")
    if dtstart_prop is None:
        return []
    start_0, start_tz = _parse_temporal_value(
        dtstart_prop.value,
        _param_first(dtstart_prop, "tzid"),
        _param_first(dtstart_prop, "value"),
        eval_tz,
    )

    dur_prop = _prop_first(node, "duration")
    end_prop = _prop_first(node, "dtend") or _prop_first(node, "due")
    parsed_dur = (
        parse_rfc5545_duration(dur_prop.value) if dur_prop is not None else None
    )

    if parsed_dur is not None:
        end_0 = add_rfc5545_duration(start_0, parsed_dur, start_tz)
    elif end_prop is not None:
        end_0, _ = _parse_temporal_value(
            end_prop.value,
            _param_first(end_prop, "tzid"),
            _param_first(end_prop, "value"),
            eval_tz,
        )
    else:
        return []

    spans: list[tuple[str, str]] = [
        (_format_canonical(start_0), _format_canonical(end_0))
    ]

    rrule_prop = _prop_first(node, "rrule")
    if rrule_prop is not None:
        count = _parse_daily_count(rrule_prop.value)
        if count is not None and count > 1:
            for offset in range(1, count):
                start_k = add_rfc5545_duration(
                    start_0, ParsedDuration(sign=1, days=offset), start_tz
                )
                if parsed_dur is not None:
                    end_k = add_rfc5545_duration(start_k, parsed_dur, start_tz)
                elif isinstance(start_0, datetime.datetime) and isinstance(
                    end_0, datetime.datetime
                ):
                    elapsed = end_0.astimezone(datetime.UTC) - start_0.astimezone(
                        datetime.UTC
                    )
                    assert isinstance(start_k, datetime.datetime)
                    end_k = (start_k.astimezone(datetime.UTC) + elapsed).astimezone(
                        start_tz
                    )
                else:
                    assert isinstance(start_0, datetime.date) and isinstance(
                        end_0, datetime.date
                    )
                    assert isinstance(start_k, datetime.date)
                    end_k = start_k + (end_0 - start_0)
                spans.append((_format_canonical(start_k), _format_canonical(end_k)))

    for prop in node.props:
        if prop.name != "rdate":
            continue
        if (_param_first(prop, "value") or "").upper() != "PERIOD":
            continue
        tzid = _param_first(prop, "tzid")
        for token in prop.value.split(","):
            start_raw, rhs_raw = token.split("/", 1)
            p_start, p_tz = _parse_temporal_value(start_raw, tzid, None, eval_tz)
            if rhs_raw.startswith(("P", "+P", "-P")):
                p_end = add_rfc5545_duration(
                    p_start, parse_rfc5545_duration(rhs_raw), p_tz
                )
            else:
                p_end, _ = _parse_temporal_value(rhs_raw, tzid, None, eval_tz)
            spans.append((_format_canonical(p_start), _format_canonical(p_end)))

    return spans


def _collect_actual_spans(
    tree: ComponentTree, eval_tz: datetime.tzinfo
) -> dict[str, list[tuple[str, str]]]:
    """Collect materialized `(start, end)` spans keyed by UID from `ics_after`."""
    by_uid: dict[str, list[tuple[str, str]]] = {}
    for node, _ in iter_component_nodes(tree.roots):
        if node.kind not in ("VEVENT", "VTODO"):
            continue
        uid_prop = _prop_first(node, "uid")
        dtstart_prop = _prop_first(node, "dtstart")
        end_prop = _prop_first(node, "dtend") or _prop_first(node, "due")
        if uid_prop is None or dtstart_prop is None or end_prop is None:
            continue
        start_val, _ = _parse_temporal_value(
            dtstart_prop.value,
            _param_first(dtstart_prop, "tzid"),
            _param_first(dtstart_prop, "value"),
            eval_tz,
        )
        end_val, _ = _parse_temporal_value(
            end_prop.value,
            _param_first(end_prop, "tzid"),
            _param_first(end_prop, "value"),
            eval_tz,
        )
        by_uid.setdefault(uid_prop.value, []).append(
            (_format_canonical(start_val), _format_canonical(end_val))
        )
    return by_uid


def wire_rfc5545_duration_dst_evaluation(pair: WirePair) -> list[str]:
    """I-W-025: Nominal vs. exact DURATION & floating DST evaluation matches RFC 5545 §3.3.6."""
    if pair.ics_before is None:
        return ["wire_rfc5545_duration_dst_evaluation requires ics_before"]
    before_tree = parse_component_tree(pair.ics_before)
    after_tree = parse_component_tree(pair.ics_after)
    if before_tree.errors or after_tree.errors:
        return [*before_tree.errors, *after_tree.errors]

    tz_prop = (
        _prop_first(after_tree.roots[0], "x-eval-tzid") if after_tree.roots else None
    )
    eval_tz: datetime.tzinfo = (
        ZoneInfo(tz_prop.value) if tz_prop is not None else datetime.UTC
    )

    expected_by_uid: dict[str, list[tuple[str, str]]] = {}
    for node, _ in iter_component_nodes(before_tree.roots):
        if node.kind not in ("VEVENT", "VTODO"):
            continue
        uid_prop = _prop_first(node, "uid")
        if uid_prop is None:
            continue
        try:
            spans = _expected_spans_for_component(node, eval_tz)
        except ValueError as err:
            return [f"{node.path} (UID={uid_prop.value}): {err}"]
        if spans:
            expected_by_uid[uid_prop.value] = spans

    actual_by_uid = _collect_actual_spans(after_tree, eval_tz)
    errors: list[str] = []
    for uid, expected_spans in expected_by_uid.items():
        actual_spans = actual_by_uid.get(uid)
        if actual_spans is None:
            errors.append(f"UID={uid}: missing materialized occurrences in ics_after")
            continue
        if len(actual_spans) != len(expected_spans):
            errors.append(
                f"UID={uid}: occurrence count mismatch: expected {len(expected_spans)}, got {len(actual_spans)}"
            )
            continue
        for idx, (exp_span, act_span) in enumerate(
            zip(expected_spans, actual_spans, strict=True)
        ):
            if act_span != exp_span:
                errors.append(
                    f"UID={uid}[{idx}]: expected span {exp_span}, got {act_span}"
                )
    return errors


DURATION_DST_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc5545_duration_dst_evaluation": wire_rfc5545_duration_dst_evaluation,
}
