"""Clean-room RFC 7529 (`RSCALE`) wire-format invariant predicates (`I-W-022`..`I-W-024`).

All predicates operate exclusively on raw ICS strings via the standalone ABNF
grammar oracle in `checks/abnf.py` (zero imports from the implementation
package).
"""

from __future__ import annotations

import calendar as py_calendar
from collections.abc import Callable
import datetime
import re

from .abnf import (
    AbnfProperty,
    ComponentNode,
    iter_component_nodes,
    parse_component_tree,
)
from .abnf_values import RFC5545_IANA_TOKEN_RE as _IANA_TOKEN_RE
from .wire import WirePair

_MONTHNUM_RE = re.compile(r"^(\d{1,2})([Ll])?$")
_SIGNED_INT_RE = re.compile(r"^[+-]?\d+$")
_DATE_OR_DATETIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})(Z)?)?$"
)

_VALID_SKIP_VALUES = frozenset({"OMIT", "BACKWARD", "FORWARD"})

# Unicode CLDR calendar system registry names and documented aliases (RFC 7529 §5).
_CLDR_CALENDARS = frozenset(
    {
        "BUDDHIST",
        "CHINESE",
        "COPTIC",
        "DANGI",
        "ETHIOAA",
        "ETHIOPIC",
        "ETHIOPIC-AMETE-ALEM",
        "GREGORIAN",
        "GREGORY",
        "HEBREW",
        "INDIAN",
        "ISLAMIC",
        "ISLAMIC-CIVIL",
        "ISLAMIC-RGSA",
        "ISLAMIC-TBLA",
        "ISLAMIC-UMALQURA",
        "ISLAMICC",
        "ISO8601",
        "JAPANESE",
        "PERSIAN",
        "ROC",
    }
)

_CLDR_CANONICAL_ALIASES: dict[str, str] = {
    "ETHIOPIC-AMETE-ALEM": "ETHIOAA",
    "GREGORY": "GREGORIAN",
    "ISLAMICC": "ISLAMIC-CIVIL",
}

_WEEKDAY_TO_INDEX: dict[str, int] = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

# RFC 7529 §7 allowed REQUEST-STATUS codes for unsupported RSCALE in iTIP REPLY.
_ITIP_UNSUPPORTED_RSCALE_CODES = frozenset({"3.1", "2.8", "2.10", "2.3", "2.5"})

_GREGORIAN_DATE_PROPS = frozenset(
    {"dtstart", "dtend", "due", "recurrence-id", "rdate", "exdate"}
)

# RFC 7529 §4.3.1-§4.3.4 golden Gregorian expansion vectors.
# Key: (canonical_rscale, freq, dtstart_yyyymmdd, bymonth_upper, bymonthday, skip_upper)
_GOLDEN_VECTORS: dict[
    tuple[str, str, str, str | None, str | None, str], tuple[str, ...]
] = {
    # §4.3.1 Chinese New Year
    ("CHINESE", "YEARLY", "20130210", None, None, "OMIT"): (
        "20130210",
        "20140131",
        "20150219",
        "20160208",
        "20170128",
    ),
    # §4.3.2 Ethiopic 13th Month
    ("ETHIOPIC", "MONTHLY", "20130906", "13", None, "OMIT"): (
        "20130906",
        "20140906",
        "20150906",
        "20160906",
        "20170906",
    ),
    # §4.3.3 Hebrew Anniversary Starting in a Leap Month
    ("HEBREW", "YEARLY", "20140208", "5L", "8", "FORWARD"): (
        "20140208",
        "20150227",
        "20160217",
        "20170306",
        "20180223",
    ),
    # §4.3.4 Gregorian Leap Day with SKIP=FORWARD
    ("GREGORIAN", "YEARLY", "20120229", None, None, "FORWARD"): (
        "20120229",
        "20130301",
        "20140301",
        "20150301",
        "20160229",
        "20170301",
    ),
}


def _canonical_rscale(raw: str) -> str:
    upper = raw.upper()
    return _CLDR_CANONICAL_ALIASES.get(upper, upper)


def _is_supported_cldr(raw: str) -> bool:
    return raw.upper() in _CLDR_CALENDARS


def _parse_rrule_parts(raw: str, prop_path: str) -> tuple[dict[str, str], list[str]]:
    """Parse an RRULE value into `{UPPER_KEY: raw_value}` pairs."""
    parts: dict[str, str] = {}
    errors: list[str] = []
    if not raw.strip():
        return parts, [f"{prop_path}: empty RRULE value"]
    for segment in raw.split(";"):
        if "=" not in segment:
            errors.append(f"{prop_path}: malformed RRULE part {segment!r}")
            continue
        key_raw, val = segment.split("=", 1)
        key = key_raw.upper()
        if not key or not val:
            errors.append(f"{prop_path}: empty key or value in RRULE part {segment!r}")
            continue
        if key in parts:
            errors.append(f"{prop_path}: duplicate RRULE part {key}")
            continue
        parts[key] = val
    return parts, errors


def _prop_first_value(node: ComponentNode, name: str) -> str | None:
    for prop in node.props:
        if prop.name == name:
            return prop.value
    return None


def _props_named(node: ComponentNode, name: str) -> list[AbnfProperty]:
    return [prop for prop in node.props if prop.name == name]


def _validate_gregorian_date_token(raw: str, label: str) -> list[str]:
    """Validate that a single DATE or DATE-TIME token is a legal Gregorian calendar date."""
    match = _DATE_OR_DATETIME_RE.match(raw)
    if not match:
        return [
            f"{label}: expected Gregorian DATE or DATE-TIME (YYYYMMDD[THHMMSS[Z]]), "
            f"got {raw!r}"
        ]
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        datetime.date(year, month, day)
    except ValueError:
        return [f"{label}: non-Gregorian or invalid Gregorian date {raw!r}"]
    if match.group(4) is not None:
        hour, minute, second = (
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6)),
        )
        if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 60):
            return [f"{label}: invalid time component in {raw!r}"]
    return []


def _extract_rrule_summary(
    ics: str,
) -> tuple[dict[tuple[str, int], dict[str, str]], list[str]]:
    """Map `(comp_path, rrule_index)` to parsed RRULE parts across all components."""
    tree = parse_component_tree(ics)
    errors = list(tree.errors)
    summary: dict[tuple[str, int], dict[str, str]] = {}
    for node, _ in iter_component_nodes(tree.roots):
        for idx, prop in enumerate(_props_named(node, "rrule")):
            parts, part_errs = _parse_rrule_parts(prop.value, f"{node.path}/rrule")
            errors.extend(part_errs)
            summary[(node.path, idx)] = parts
    return summary, errors


def wire_rfc7529_rscale_skip_and_leap_month(pair: WirePair) -> list[str]:
    """I-W-022: RFC 7529 §4 & §4.2 RSCALE, SKIP, leap-month 'L', and extended ranges."""
    tree = parse_component_tree(pair.ics_after)
    errors = list(tree.errors)

    for node, _ in iter_component_nodes(tree.roots):
        for prop in _props_named(node, "rrule"):
            prop_path = f"{node.path}/rrule"
            parts, part_errs = _parse_rrule_parts(prop.value, prop_path)
            errors.extend(part_errs)

            has_rscale = "RSCALE" in parts
            if has_rscale:
                rscale_val = parts["RSCALE"]
                if not _IANA_TOKEN_RE.match(rscale_val):
                    errors.append(
                        f"{prop_path}: RSCALE value {rscale_val!r} must match "
                        "iana-token or x-name syntax"
                    )

            if "SKIP" in parts:
                skip_val = parts["SKIP"]
                if not has_rscale:
                    errors.append(
                        f"{prop_path}: SKIP={skip_val!r} MUST NOT be present "
                        "unless RSCALE is present"
                    )
                if skip_val.upper() not in _VALID_SKIP_VALUES:
                    errors.append(
                        f"{prop_path}: invalid SKIP value {skip_val!r}; "
                        "must be OMIT, BACKWARD, or FORWARD"
                    )

            if "BYMONTH" in parts:
                for token in parts["BYMONTH"].split(","):
                    match = _MONTHNUM_RE.match(token)
                    if not match:
                        errors.append(
                            f"{prop_path}: invalid BYMONTH monthnum {token!r}"
                        )
                        continue
                    month_num = int(match.group(1))
                    has_leap_suffix = match.group(2) is not None
                    if month_num < 1:
                        errors.append(
                            f"{prop_path}: BYMONTH monthnum {token!r} must be >= 1"
                        )
                    if has_leap_suffix and not has_rscale:
                        errors.append(
                            f"{prop_path}: BYMONTH leap-month suffix {token!r} "
                            "is only valid when RSCALE is present"
                        )
                    if month_num > 12 and not has_rscale:
                        errors.append(
                            f"{prop_path}: extended BYMONTH value {token!r} (>12) "
                            "is only valid when RSCALE is present"
                        )

            if "BYYEARDAY" in parts:
                for token in parts["BYYEARDAY"].split(","):
                    if not _SIGNED_INT_RE.match(token) or int(token) == 0:
                        errors.append(f"{prop_path}: invalid BYYEARDAY value {token!r}")
                        continue
                    if abs(int(token)) > 366 and not has_rscale:
                        errors.append(
                            f"{prop_path}: extended BYYEARDAY value {token!r} "
                            "(|d|>366) is only valid when RSCALE is present"
                        )

    if pair.ics_before is not None:
        before_rules, before_errs = _extract_rrule_summary(pair.ics_before)
        after_rules, _ = _extract_rrule_summary(pair.ics_after)
        errors.extend(before_errs)
        for key, before_parts in before_rules.items():
            if key not in after_rules:
                continue
            after_parts = after_rules[key]
            comp_path = key[0]
            if "RSCALE" in before_parts:
                if "RSCALE" not in after_parts:
                    errors.append(
                        f"{comp_path}/rrule: lost RSCALE={before_parts['RSCALE']!r} "
                        "on round-trip"
                    )
                elif _canonical_rscale(before_parts["RSCALE"]) != _canonical_rscale(
                    after_parts["RSCALE"]
                ):
                    errors.append(
                        f"{comp_path}/rrule: RSCALE changed from "
                        f"{before_parts['RSCALE']!r} to {after_parts['RSCALE']!r}"
                    )
            before_skip = before_parts.get("SKIP", "OMIT").upper()
            after_skip = after_parts.get("SKIP", "OMIT").upper()
            if before_skip != "OMIT" and after_skip != before_skip:
                errors.append(
                    f"{comp_path}/rrule: SKIP changed from {before_skip!r} "
                    f"to {after_skip!r} on round-trip"
                )
            if "BYMONTH" in before_parts:
                before_leaps = {
                    tok.upper()
                    for tok in before_parts["BYMONTH"].split(",")
                    if tok.upper().endswith("L")
                }
                after_tokens = {
                    tok.upper()
                    for tok in after_parts.get("BYMONTH", "").split(",")
                    if tok
                }
                missing_leaps = sorted(before_leaps - after_tokens)
                if missing_leaps:
                    errors.append(
                        f"{comp_path}/rrule: lost leap-month BYMONTH values "
                        f"{missing_leaps!r} on round-trip"
                    )

    return errors


def _apply_gregorian_month_skip(
    year: int, month: int, skip: str
) -> tuple[int, int] | None:
    """Apply RFC 7529 §4.1 SKIP for an invalid Gregorian month (1..12)."""
    if 1 <= month <= 12:
        return (year, month)
    if skip == "OMIT":
        return None
    if skip == "BACKWARD":
        return (year, 12) if month > 12 else (year - 1, 12)
    # skip == "FORWARD"
    return (year + 1, 1) if month > 12 else (year, 1)


def _apply_gregorian_day_skip(
    year: int, month: int, day: int, skip: str
) -> datetime.date | None:
    """Apply RFC 7529 §4.1 SKIP for an invalid Gregorian day-of-month."""
    last_day = py_calendar.monthrange(year, month)[1]
    if 1 <= day <= last_day:
        return datetime.date(year, month, day)
    if skip == "OMIT":
        return None
    if skip == "BACKWARD":
        return datetime.date(year, month, last_day)
    # skip == "FORWARD": next valid day-of-month is day 1 of the following month.
    return (
        datetime.date(year + 1, 1, 1)
        if month == 12
        else datetime.date(year, month + 1, 1)
    )


def _expand_gregorian_rscale(
    dtstart: datetime.date,
    parts: dict[str, str],
    limit: int,
) -> list[str] | None:
    """Clean-room RFC 7529 §4.1 evaluator for RSCALE=GREGORIAN YEARLY/MONTHLY rules.

    Follows exact §4.1 processing order:
    BYMONTH -> SKIP(month) -> BYMONTHDAY -> SKIP(day) -> BYDAY -> COUNT/UNTIL.
    """
    freq = parts.get("FREQ", "").upper()
    if freq not in ("YEARLY", "MONTHLY"):
        return None
    interval = int(parts.get("INTERVAL", "1"))
    skip = parts.get("SKIP", "OMIT").upper()
    count = int(parts["COUNT"]) if "COUNT" in parts else None
    until_date: datetime.date | None = None
    if "UNTIL" in parts:
        u = parts["UNTIL"][:8]
        until_date = datetime.date(int(u[:4]), int(u[4:6]), int(u[6:8]))

    bymonths: list[int] | None = None
    if "BYMONTH" in parts:
        bymonths = [int(tok.rstrip("Ll")) for tok in parts["BYMONTH"].split(",")]

    bymonthdays: list[int] | None = None
    if "BYMONTHDAY" in parts:
        bymonthdays = [int(tok) for tok in parts["BYMONTHDAY"].split(",")]

    bydays: set[int] | None = None
    if "BYDAY" in parts:
        bydays = set()
        for tok in parts["BYDAY"].split(","):
            code = tok.upper()
            if code not in _WEEKDAY_TO_INDEX:
                return None
            bydays.add(_WEEKDAY_TO_INDEX[code])

    target = count if count is not None else limit
    results: list[str] = []
    seen: set[datetime.date] = set()

    for step in range(max(target * 6, 40)):
        if freq == "YEARLY":
            base_year = dtstart.year + step * interval
            raw_months = bymonths if bymonths is not None else [dtstart.month]
            ym_pairs = [(base_year, m) for m in raw_months]
        else:
            total_months = (dtstart.year * 12 + (dtstart.month - 1)) + step * interval
            cur_year, cur_month = total_months // 12, (total_months % 12) + 1
            if bymonths is not None and cur_month not in bymonths:
                continue
            ym_pairs = [(cur_year, cur_month)]

        candidates: list[datetime.date] = []
        for yr, raw_m in ym_pairs:
            # 1. BYMONTH -> SKIP (invalid month only)
            resolved_ym = _apply_gregorian_month_skip(yr, raw_m, skip)
            if resolved_ym is None:
                continue
            eff_yr, eff_m = resolved_ym
            # 2. BYMONTHDAY -> SKIP (invalid day, reapplied after month skip)
            raw_days = bymonthdays if bymonthdays is not None else [dtstart.day]
            last_day = py_calendar.monthrange(eff_yr, eff_m)[1]
            for raw_d in raw_days:
                eff_d = last_day + 1 + raw_d if raw_d < 0 else raw_d
                resolved_date = _apply_gregorian_day_skip(eff_yr, eff_m, eff_d, skip)
                if resolved_date is None:
                    continue
                # 3. BYDAY filters on the post-SKIP date
                if bydays is not None and resolved_date.weekday() not in bydays:
                    continue
                candidates.append(resolved_date)

        for cand in sorted(candidates):
            if cand < dtstart or cand in seen:
                continue
            if until_date is not None and cand > until_date:
                return results
            seen.add(cand)
            results.append(cand.strftime("%Y%m%d"))
            if len(results) >= target:
                return results

    return results


def _check_gregorian_boundary(node: ComponentNode) -> list[str]:
    """Verify CALSCALE and all date/date-time/UNTIL values remain Gregorian."""
    errors: list[str] = []
    if node.kind == "VCALENDAR":
        errors.extend(
            f"{node.path}/calscale: CALSCALE must remain GREGORIAN "
            f"under RFC 7529, got {prop.value!r}"
            for prop in _props_named(node, "calscale")
            if prop.value.upper() != "GREGORIAN"
        )

    for prop in node.props:
        if prop.name in _GREGORIAN_DATE_PROPS:
            tokens = (
                prop.value.split(",")
                if prop.name in ("rdate", "exdate")
                else [prop.value]
            )
            for token in tokens:
                if "/" in token:
                    start_tok, end_tok = token.split("/", 1)
                    errors.extend(
                        _validate_gregorian_date_token(
                            start_tok, f"{node.path}/{prop.name}"
                        )
                    )
                    if not end_tok.upper().startswith(("P", "+P", "-P")):
                        errors.extend(
                            _validate_gregorian_date_token(
                                end_tok, f"{node.path}/{prop.name}"
                            )
                        )
                else:
                    errors.extend(
                        _validate_gregorian_date_token(
                            token, f"{node.path}/{prop.name}"
                        )
                    )
        elif prop.name == "rrule":
            parts, _ = _parse_rrule_parts(prop.value, f"{node.path}/rrule")
            if "UNTIL" in parts:
                errors.extend(
                    _validate_gregorian_date_token(
                        parts["UNTIL"], f"{node.path}/rrule[UNTIL]"
                    )
                )
    return errors


def wire_rfc7529_gregorian_boundary_and_skip_expansion(pair: WirePair) -> list[str]:
    """I-W-023: RFC 7529 §4, §4.1 & §4.3 Gregorian boundary, SKIP ordering, and golden vectors."""
    after_tree = parse_component_tree(pair.ics_after)
    errors = list(after_tree.errors)

    for node, _ in iter_component_nodes(after_tree.roots):
        errors.extend(_check_gregorian_boundary(node))

    if pair.ics_before is None:
        return errors

    before_tree = parse_component_tree(pair.ics_before)
    errors.extend(before_tree.errors)

    # Locate a recurring master with RSCALE in ics_before.
    masters: list[tuple[ComponentNode, dict[str, str], str]] = []
    for node, _ in iter_component_nodes(before_tree.roots):
        if node.kind not in ("VEVENT", "VTODO", "VJOURNAL"):
            continue
        rrule_val = _prop_first_value(node, "rrule")
        dtstart_val = _prop_first_value(node, "dtstart")
        if rrule_val is None or dtstart_val is None:
            continue
        parts, _ = _parse_rrule_parts(rrule_val, f"{node.path}/rrule")
        if "RSCALE" in parts:
            masters.append((node, parts, dtstart_val[:8]))

    if len(masters) != 1:
        return errors

    master_node, parts, dtstart_ymd = masters[0]
    master_uid = _prop_first_value(master_node, "uid")

    # Collect materialized (non-RRULE) instance components in ics_after.
    instance_nodes = [
        node
        for node, _ in iter_component_nodes(after_tree.roots)
        if node.kind == master_node.kind
        and _prop_first_value(node, "rrule") is None
        and (master_uid is None or _prop_first_value(node, "uid") == master_uid)
    ]
    if not instance_nodes:
        return errors

    actual_dates = [
        dt[:8]
        for node in instance_nodes
        if (dt := _prop_first_value(node, "dtstart")) is not None
    ]

    rscale_canon = _canonical_rscale(parts["RSCALE"])
    freq = parts.get("FREQ", "").upper()
    bymonth = parts["BYMONTH"].upper() if "BYMONTH" in parts else None
    bymonthday = parts.get("BYMONTHDAY")
    skip = parts.get("SKIP", "OMIT").upper()

    golden_key = (rscale_canon, freq, dtstart_ymd, bymonth, bymonthday, skip)
    expected_dates: list[str] | None = None
    if golden_key in _GOLDEN_VECTORS:
        golden = _GOLDEN_VECTORS[golden_key]
        count = int(parts["COUNT"]) if "COUNT" in parts else len(golden)
        expected_dates = list(golden[:count])
    elif rscale_canon == "GREGORIAN" and not _validate_gregorian_date_token(
        dtstart_ymd, "dtstart"
    ):
        dt_start = datetime.date(
            int(dtstart_ymd[:4]), int(dtstart_ymd[4:6]), int(dtstart_ymd[6:8])
        )
        expected_dates = _expand_gregorian_rscale(
            dt_start, parts, limit=max(len(actual_dates), 1)
        )

    if expected_dates is not None and actual_dates != expected_dates:
        errors.append(
            f"RSCALE={rscale_canon} expansion mismatch: "
            f"expected {expected_dates!r}, got {actual_dates!r}"
        )

    return errors


def wire_rfc7529_cldr_compat_and_itip(pair: WirePair) -> list[str]:
    """I-W-024: RFC 7529 §5 CLDR naming, §6 unsupported RSCALE safety, and §7 iTIP REPLY codes."""
    after_tree = parse_component_tree(pair.ics_after)
    errors = list(after_tree.errors)

    after_method: str | None = None
    for node, _ in iter_component_nodes(after_tree.roots):
        if node.kind == "VCALENDAR":
            method_val = _prop_first_value(node, "method")
            if method_val is not None:
                after_method = method_val.upper()
        for prop in _props_named(node, "rrule"):
            prop_path = f"{node.path}/rrule"
            parts, part_errs = _parse_rrule_parts(prop.value, prop_path)
            errors.extend(part_errs)
            if "RSCALE" in parts:
                rscale_val = parts["RSCALE"]
                if "_" in rscale_val:
                    errors.append(
                        f"{prop_path}: CLDR RSCALE value {rscale_val!r} must not "
                        "contain underscore '_'"
                    )
                elif not rscale_val.upper().startswith("X-") and not _is_supported_cldr(
                    rscale_val
                ):
                    errors.append(
                        f"{prop_path}: unrecognized non-X RSCALE calendar system "
                        f"{rscale_val!r} (not in CLDR registry)"
                    )

    if pair.ics_before is None:
        return errors

    before_tree = parse_component_tree(pair.ics_before)
    errors.extend(before_tree.errors)

    supported_rscale_by_uid: dict[str, str] = {}
    unsupported_uids: set[str] = set()
    for node, _ in iter_component_nodes(before_tree.roots):
        if node.kind not in ("VEVENT", "VTODO", "VJOURNAL"):
            continue
        uid = _prop_first_value(node, "uid")
        rrule_val = _prop_first_value(node, "rrule")
        if uid is None or rrule_val is None:
            continue
        parts, _ = _parse_rrule_parts(rrule_val, f"{node.path}/rrule")
        if "RSCALE" not in parts:
            continue
        raw_rscale = parts["RSCALE"]
        if _is_supported_cldr(raw_rscale):
            supported_rscale_by_uid[uid] = _canonical_rscale(raw_rscale)
        else:
            unsupported_uids.add(uid)

    # Verify alias equivalence for supported CLDR calendars preserved in ics_after.
    for node, _ in iter_component_nodes(after_tree.roots):
        uid = _prop_first_value(node, "uid")
        if uid not in supported_rscale_by_uid:
            continue
        rrule_val = _prop_first_value(node, "rrule")
        if rrule_val is None:
            continue
        parts, _ = _parse_rrule_parts(rrule_val, f"{node.path}/rrule")
        if "RSCALE" not in parts:
            errors.append(
                f"{node.path}/rrule: lost RSCALE for UID {uid!r} "
                f"(expected {supported_rscale_by_uid[uid]!r})"
            )
        elif _canonical_rscale(parts["RSCALE"]) != supported_rscale_by_uid[uid]:
            errors.append(
                f"{node.path}/rrule: RSCALE {parts['RSCALE']!r} is not equivalent "
                f"to {supported_rscale_by_uid[uid]!r}"
            )

    # Group after components by UID for §6 compatibility and §7 iTIP checks.
    after_by_uid: dict[str, list[ComponentNode]] = {}
    for node, _ in iter_component_nodes(after_tree.roots):
        if node.kind not in ("VEVENT", "VTODO", "VJOURNAL"):
            continue
        uid = _prop_first_value(node, "uid")
        if uid is not None:
            after_by_uid.setdefault(uid, []).append(node)

    for uid in sorted(unsupported_uids):
        nodes = after_by_uid.get(uid, [])
        if after_method == "REPLY":
            if not nodes:
                errors.append(
                    f"iTIP REPLY for unsupported RSCALE UID {uid!r} is missing "
                    "a response component with REQUEST-STATUS"
                )
                continue
            for node in nodes:
                req_statuses = _props_named(node, "request-status")
                if not req_statuses:
                    errors.append(
                        f"{node.path}: iTIP REPLY for unsupported RSCALE UID {uid!r} "
                        "must include REQUEST-STATUS (3.1, 2.8, or 2.10)"
                    )
                    continue
                codes = [p.value.split(";", 1)[0].strip() for p in req_statuses]
                if not any(code in _ITIP_UNSUPPORTED_RSCALE_CODES for code in codes):
                    errors.append(
                        f"{node.path}: iTIP REPLY for unsupported RSCALE UID {uid!r} "
                        f"has invalid REQUEST-STATUS code(s) {codes!r}; "
                        "expected 3.1 (reject) or 2.8/2.10 (non-recurring fallback)"
                    )
            continue

        masters = [n for n in nodes if _prop_first_value(n, "recurrence-id") is None]
        overrides = [
            n for n in nodes if _prop_first_value(n, "recurrence-id") is not None
        ]

        if not masters and overrides:
            errors.append(
                f"UID {uid!r}: master with unsupported RSCALE was rejected, "
                "so overridden component(s) with the same UID MUST also be rejected"
            )
            continue

        if masters:
            for master in masters:
                rrule_val = _prop_first_value(master, "rrule")
                if rrule_val is not None:
                    parts, _ = _parse_rrule_parts(rrule_val, f"{master.path}/rrule")
                    if (
                        "RSCALE" not in parts
                        or _canonical_rscale(parts["RSCALE"]) == "GREGORIAN"
                    ):
                        errors.append(
                            f"{master.path}: unsupported RSCALE for UID {uid!r} "
                            "must not silently downgrade to Gregorian RRULE"
                        )
            if len(masters) > 1 and all(
                _prop_first_value(m, "rrule") is None for m in masters
            ):
                errors.append(
                    f"UID {uid!r}: unsupported RSCALE must not silently expand "
                    f"into {len(masters)} Gregorian instances"
                )
            if (
                len(masters) == 1
                and _prop_first_value(masters[0], "rrule") is None
                and overrides
            ):
                errors.append(
                    f"UID {uid!r}: non-recurring fallback for unsupported RSCALE "
                    "left orphaned overridden component(s) with the same UID"
                )

    return errors


RFC7529_CHECKS: dict[str, Callable[[WirePair], list[str]]] = {
    "wire_rfc7529_rscale_skip_and_leap_month": wire_rfc7529_rscale_skip_and_leap_month,
    "wire_rfc7529_gregorian_boundary_and_skip_expansion": (
        wire_rfc7529_gregorian_boundary_and_skip_expansion
    ),
    "wire_rfc7529_cldr_compat_and_itip": wire_rfc7529_cldr_compat_and_itip,
}
