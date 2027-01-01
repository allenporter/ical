"""Differential strict-parser Hypothesis PBTs against `checks/abnf_values.py`.

Exercises `ical`'s RFC 5545 §3.3 value-type parsers under `CompatOptions.strict()`
against the clean-room `abnf_values.py` grammar oracle in both directions:
- Valid ABNF strings must be accepted and re-encode to valid ABNF.
- Near-miss invalid strings must be rejected.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime

from hypothesis import given, strategies as st
from pydantic import ValidationError
import pytest

from ical.exceptions import CalendarParseError
from ical.parse_context import CompatOptions, with_compat_options
from ical.parsing.property import ParsedProperty
from ical.types.date import DateEncoder
from ical.types.date_time import DateTimeEncoder
from ical.types.duration import DurationEncoder
from ical.types.geo import Geo
from ical.types.period import Period
from ical.types.recur import Recur
from ical.types.utc_offset import UtcOffset

from ..checks.abnf_values import (
    is_valid_date,
    is_valid_datetime,
    is_valid_duration,
    is_valid_geo,
    is_valid_period,
    is_valid_recur,
    is_valid_utc_offset,
)

_PARSE_ERRORS = (ValueError, ValidationError, CalendarParseError)
_MUTATION_CHARS = "-+;,/: TZ=e.09X"


@st.composite
def _mutate_invalid_st(
    draw: st.DrawFn,
    valid_st: st.SearchStrategy[str],
    oracle: Callable[[str], bool],
) -> str:
    """Mutate a valid RFC 5545 value string into a near-miss invalid one."""
    base = draw(valid_st)
    op = draw(st.sampled_from(["delete", "insert", "replace", "swap", "dup_part"]))
    if op == "delete" and base:
        idx = draw(st.integers(0, len(base) - 1))
        mutated = base[:idx] + base[idx + 1 :]
    elif op == "insert":
        idx = draw(st.integers(0, len(base)))
        ch = draw(st.sampled_from(_MUTATION_CHARS))
        mutated = base[:idx] + ch + base[idx:]
    elif op == "replace" and base:
        idx = draw(st.integers(0, len(base) - 1))
        ch = draw(st.sampled_from(_MUTATION_CHARS))
        mutated = base[:idx] + ch + base[idx + 1 :]
    elif op == "swap" and len(base) >= 2:
        idx = draw(st.integers(0, len(base) - 2))
        mutated = base[:idx] + base[idx + 1] + base[idx] + base[idx + 2 :]
    else:
        sep = ";" if ";" in base else ("/" if "/" in base else "")
        if sep:
            parts = base.split(sep)
            dup = draw(st.sampled_from(parts))
            mutated = f"{base}{sep}{dup}"
        else:
            mutated = f"{base}{draw(st.sampled_from(_MUTATION_CHARS))}"
    if oracle(mutated):
        # Force an unmistakably invalid near-miss if the random edit stayed valid.
        return f" {base}"
    return mutated


# ---------------------------------------------------------------------------
# Valid & near-miss invalid RFC 5545 §3.3 strategies
# ---------------------------------------------------------------------------

_VALID_DATE_ST = st.dates(
    min_value=datetime.date(1900, 1, 1), max_value=datetime.date(2100, 12, 31)
).map(lambda d: d.strftime("%Y%m%d"))

_INVALID_DATE_ST = st.one_of(
    st.sampled_from(
        [
            "20250229",
            "20251301",
            "20250001",
            "20250100",
            "2025-01-01",
            "20250101Z",
            "20250101T000000",
            " 20250101",
            "20250101 ",
        ]
    ),
    _mutate_invalid_st(_VALID_DATE_ST, is_valid_date),
    st.from_regex(r"[0-9A-Za-z+-]{0,12}", fullmatch=True),
).filter(lambda raw: not is_valid_date(raw))


@st.composite
def _valid_datetime_st(draw: st.DrawFn) -> str:
    d = draw(
        st.dates(
            min_value=datetime.date(1900, 1, 1), max_value=datetime.date(2100, 12, 31)
        )
    )
    h = draw(st.integers(0, 23))
    m = draw(st.integers(0, 59))
    s = draw(st.integers(0, 59))
    z = draw(st.sampled_from(["", "Z"]))
    return f"{d:%Y%m%d}T{h:02d}{m:02d}{s:02d}{z}"


_INVALID_DATETIME_ST = st.one_of(
    st.sampled_from(
        [
            "20250229T120000Z",
            "20250101T240000Z",
            "20250101T126000Z",
            "20250101T120061Z",
            "20250101t120000z",
            "2025-01-01T12:00:00Z",
            "20250101T120000+0200",
            "20250101 120000Z",
            "20250101T120000Z ",
        ]
    ),
    _mutate_invalid_st(_valid_datetime_st(), is_valid_datetime),
    st.from_regex(r"2025[0-9]{4}T[0-9]{6}[A-Za-z+-]{0,5}", fullmatch=True),
).filter(lambda raw: not is_valid_datetime(raw))


@st.composite
def _valid_utc_offset_st(draw: st.DrawFn) -> str:
    sign = draw(st.sampled_from(["+", "-"]))
    h = draw(st.integers(0, 23))
    m = draw(st.integers(0, 59))
    s = draw(st.one_of(st.none(), st.integers(0, 59)))
    if sign == "-" and h == 0 and m == 0 and (s is None or s == 0):
        sign = "+"
    return f"{sign}{h:02d}{m:02d}" + (f"{s:02d}" if s is not None else "")


_INVALID_UTC_OFFSET_ST = st.one_of(
    st.sampled_from(
        [
            "-0000",
            "-000000",
            "0500",
            "+05:00",
            "+2400",
            "+0060",
            "+000060",
            "+0500 ",
            " +0500",
        ]
    ),
    _mutate_invalid_st(_valid_utc_offset_st(), is_valid_utc_offset),
    st.from_regex(r"[+-]?[0-9: ]{0,9}", fullmatch=True),
).filter(lambda raw: not is_valid_utc_offset(raw))


@st.composite
def _valid_geo_st(draw: st.DrawFn) -> str:
    lat_sign = draw(st.sampled_from(["", "+", "-"]))
    lng_sign = draw(st.sampled_from(["", "+", "-"]))
    lat_i = draw(st.integers(0, 89))
    lng_i = draw(st.integers(0, 179))
    lat_f = draw(st.one_of(st.none(), st.integers(0, 999_999)))
    lng_f = draw(st.one_of(st.none(), st.integers(0, 999_999)))
    lat = f"{lat_sign}{lat_i}" + (f".{lat_f}" if lat_f is not None else "")
    lng = f"{lng_sign}{lng_i}" + (f".{lng_f}" if lng_f is not None else "")
    return f"{lat};{lng}"


_INVALID_GEO_ST = st.one_of(
    st.sampled_from(
        [
            "1e-5;0",
            "37.386013;-122.082932;0",
            "37.386013",
            "37.;-122.0",
            ".5;0",
            " 10.0;20.0",
            "10.0; 20.0",
            "10.0,20.0",
            "NaN;0",
            "inf;0",
            "37.0\\;10.0",
        ]
    ),
    _mutate_invalid_st(_valid_geo_st(), is_valid_geo),
    st.from_regex(r"[+-0-9.eE,; ]{0,15}", fullmatch=True),
).filter(lambda raw: not is_valid_geo(raw))


@st.composite
def _valid_duration_st(draw: st.DrawFn) -> str:
    sign = draw(st.sampled_from(["", "+", "-"]))
    kind = draw(st.sampled_from(["week", "day", "time", "datetime"]))
    if kind == "week":
        return f"{sign}P{draw(st.integers(0, 52))}W"
    if kind == "day":
        return f"{sign}P{draw(st.integers(0, 365))}D"
    h = draw(st.one_of(st.none(), st.integers(0, 48)))
    m = draw(st.one_of(st.none(), st.integers(0, 90)))
    s = draw(st.one_of(st.none(), st.integers(0, 90)))
    if h is None and m is None and s is None:
        s = 0
    if h is not None and s is not None and m is None:
        m = 0
    time_part = (
        (f"{h}H" if h is not None else "")
        + (f"{m}M" if m is not None else "")
        + (f"{s}S" if s is not None else "")
    )
    if kind == "time":
        return f"{sign}PT{time_part}"
    return f"{sign}P{draw(st.integers(0, 30))}DT{time_part}"


_INVALID_DURATION_ST = st.one_of(
    st.sampled_from(
        [
            "P",
            "+P",
            "-P",
            "PT",
            "P1DT",
            "PT1H20S",
            "-PT1H1S",
            "P15DT5H20S",
            "P1W2D",
            "P1WT2H",
            "P1M",
            "P1Y",
            "PT1.5H",
            "1H",
            "PT1H ",
            " PT1H",
            "p1d",
            "-P0DT-8H-30M",
        ]
    ),
    _mutate_invalid_st(_valid_duration_st(), is_valid_duration),
    st.from_regex(r"[+-]?P[0-9WDTHMS+-]{0,12}", fullmatch=True),
).filter(lambda raw: not is_valid_duration(raw))


@st.composite
def _valid_period_st(draw: st.DrawFn) -> str:
    start = draw(
        st.dates(
            min_value=datetime.date(2000, 1, 1), max_value=datetime.date(2030, 1, 1)
        )
    )
    z = "Z" if draw(st.booleans()) else ""
    start_s = f"{start:%Y%m%d}T100000{z}"
    if draw(st.booleans()):
        end = start + datetime.timedelta(days=draw(st.integers(1, 10)))
        return f"{start_s}/{end:%Y%m%d}T120000{z}"
    dur = draw(st.sampled_from(["PT1H", "PT1H0M20S", "P1D", "P2W", "+PT30M"]))
    return f"{start_s}/{dur}"


_INVALID_PERIOD_ST = st.one_of(
    st.sampled_from(
        [
            "20250101T100000Z/-PT1H",
            "20250101T100000Z/PT0S",
            "20250101T100000Z/P",
            "20250101T120000Z/20250101T100000Z",
            "20250101T100000Z/20250101T100000Z",
            "20250101/20250102",
            "20250101T100000Z/20250101T110000",
            "20250101T100000/20250101T110000Z",
            "20250101T100000Z",
            "20250101T100000Z/PT1H/extra",
            "20250229T100000Z/PT1H",
        ]
    ),
    _mutate_invalid_st(_valid_period_st(), is_valid_period),
).filter(lambda raw: not is_valid_period(raw))


@st.composite
def _valid_recur_st(draw: st.DrawFn) -> str:
    freq = draw(st.sampled_from(["DAILY", "WEEKLY", "MONTHLY", "YEARLY", "HOURLY"]))
    parts = [f"FREQ={freq}"]
    if draw(st.booleans()):
        parts.append(f"INTERVAL={draw(st.integers(1, 10))}")
    end_kind = draw(st.sampled_from(["none", "count", "until_date", "until_dt"]))
    if end_kind == "count":
        parts.append(f"COUNT={draw(st.integers(1, 50))}")
    elif end_kind == "until_date":
        parts.append("UNTIL=20261231")
    elif end_kind == "until_dt":
        parts.append("UNTIL=20261231T235959Z")
    if draw(st.booleans()):
        wd = draw(st.sampled_from(["MO", "TU", "WE", "TH", "FR", "SA", "SU"]))
        if freq in {"MONTHLY", "YEARLY"} and draw(st.booleans()):
            prefix = draw(st.sampled_from(["+1", "1", "-1", "2", "-2"]))
            parts.append(f"BYDAY={prefix}{wd}")
        else:
            parts.append(f"BYDAY={wd}")
    if draw(st.booleans()):
        parts.append(f"WKST={draw(st.sampled_from(['MO', 'SU']))}")
    if draw(st.booleans()):
        parts = [p if p.startswith("UNTIL=") else p.lower() for p in parts]
    return ";".join(parts)


_INVALID_RECUR_ST = st.one_of(
    st.sampled_from(
        [
            "INTERVAL=2;COUNT=5",
            "FREQ=DAILY;COUNT=5;UNTIL=20261231",
            "FREQ=DAILY;FREQ=WEEKLY",
            "FREQ=DAILY;INTERVAL=0",
            "FREQ=DAILY;INTERVAL=+2",
            "FREQ=DAILY;COUNT=0",
            "FREQ=DAILY;COUNT=-1",
            "FREQ=DAILY;BYDAY=0MO",
            "FREQ=DAILY;BYDAY=54MO",
            "FREQ=DAILY;BYMONTH=0",
            "FREQ=DAILY;BYMONTH=13",
            "FREQ=DAILY;BYMONTHDAY=0",
            "FREQ=DAILY;BYMONTHDAY=32",
            "FREQ=DAILY;BYHOUR=24",
            "FREQ=DAILY;BYMINUTE=60",
            "FREQ=DAILY;BYSECOND=61",
            "FREQ=DAILY;BYYEARDAY=0",
            "FREQ=DAILY;BYYEARDAY=367",
            "FREQ=DAILY;BYWEEKNO=0",
            "FREQ=DAILY;BYWEEKNO=54",
            "FREQ=DAILY;BYSETPOS=0",
            "FREQ=DAILY;WKST=XX",
            "FREQ=DAILY;",
            ";FREQ=DAILY",
            "FREQ=DAILY;UNKNOWN=1",
            "FREQ=DAILY;UNTIL=20250229",
        ]
    ),
    _mutate_invalid_st(_valid_recur_st(), is_valid_recur),
).filter(lambda raw: not is_valid_recur(raw))


# ---------------------------------------------------------------------------
# Differential strict-parser tests
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-C-012")
@given(raw=_VALID_DATE_ST)
def test_pbt_date_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 DATE strings parse under strict mode and re-encode validly."""
    assert is_valid_date(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = DateEncoder.__parse_property_value__(
            ParsedProperty(name="dtstart", value=raw)
        )
    assert is_valid_date(DateEncoder.__encode_property_json__(parsed))


@pytest.mark.spec_invariant("I-C-012")
@given(raw=_INVALID_DATE_ST)
def test_pbt_date_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 DATE strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        DateEncoder.__parse_property_value__(ParsedProperty(name="dtstart", value=raw))


@pytest.mark.spec_invariant("I-C-012")
@given(raw=_valid_datetime_st())
def test_pbt_datetime_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 DATE-TIME strings (0..59s) parse under strict mode and re-encode validly."""
    assert is_valid_datetime(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = DateTimeEncoder.__parse_property_value__(
            ParsedProperty(name="dtstart", value=raw)
        )
    encoded = DateTimeEncoder.__encode_property_json__(parsed)
    assert isinstance(encoded, str) and is_valid_datetime(encoded)


@pytest.mark.spec_invariant("I-C-012")
@given(raw=_INVALID_DATETIME_ST)
def test_pbt_datetime_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 DATE-TIME strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        DateTimeEncoder.__parse_property_value__(
            ParsedProperty(name="dtstart", value=raw)
        )


@pytest.mark.spec_invariant("I-W-047")
@given(raw=_valid_utc_offset_st())
def test_pbt_utc_offset_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 UTC-OFFSET strings parse under strict mode and re-encode validly."""
    assert is_valid_utc_offset(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = UtcOffset.__parse_property_value__(
            ParsedProperty(name="tzoffsetfrom", value=raw)
        )
    assert is_valid_utc_offset(UtcOffset.__encode_property_json__(parsed))


@pytest.mark.spec_invariant("I-W-047")
@given(raw=_INVALID_UTC_OFFSET_ST)
def test_pbt_utc_offset_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 UTC-OFFSET strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        UtcOffset.__parse_property_value__(
            ParsedProperty(name="tzoffsetfrom", value=raw)
        )


@pytest.mark.spec_invariant("I-W-046")
@given(raw=_valid_geo_st())
def test_pbt_geo_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 GEO strings parse under strict mode and re-encode validly."""
    assert is_valid_geo(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = Geo.__parse_property_value__(ParsedProperty(name="geo", value=raw))
    assert is_valid_geo(Geo.__encode_property_json__(parsed))


@pytest.mark.spec_invariant("I-W-046")
@given(raw=_INVALID_GEO_ST)
def test_pbt_geo_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 GEO strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        Geo.__parse_property_value__(ParsedProperty(name="geo", value=raw))


@pytest.mark.spec_invariant("I-W-018")
@given(raw=_valid_period_st())
def test_pbt_period_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 PERIOD strings parse under strict mode and re-encode validly."""
    assert is_valid_period(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = Period.model_validate(
            Period.__parse_property_value__(ParsedProperty(name="rdate", value=raw))
        )
    encoded = Period.__encode_property__(parsed)
    assert encoded is not None and is_valid_period(encoded.value)


@pytest.mark.spec_invariant("I-W-018")
@given(raw=_INVALID_PERIOD_ST)
def test_pbt_period_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 PERIOD strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        Period.model_validate(
            Period.__parse_property_value__(ParsedProperty(name="rdate", value=raw))
        )


@pytest.mark.spec_invariant("I-W-018")
@given(raw=_valid_duration_st())
def test_pbt_duration_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 DURATION strings parse under strict mode and re-encode validly."""
    assert is_valid_duration(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = DurationEncoder.__parse_property_value__(
            ParsedProperty(name="duration", value=raw)
        )
    assert is_valid_duration(DurationEncoder.__encode_property_json__(parsed))


@pytest.mark.xfail(
    strict=True,
    reason="DurationEncoder still accepts P1W2D, P1WT2H, PT1H20S, and bare P under CompatOptions.strict()",
)
@given(raw=_INVALID_DURATION_ST)
def test_pbt_duration_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 DURATION strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        DurationEncoder.__parse_property_value__(
            ParsedProperty(name="duration", value=raw)
        )


@pytest.mark.spec_invariant("I-C-007")
@given(raw=_valid_recur_st())
def test_pbt_recur_strict_parser_accepts_valid(raw: str) -> None:
    """Valid RFC 5545 RECUR strings parse under strict mode and re-encode validly."""
    assert is_valid_recur(raw)
    with with_compat_options(CompatOptions.strict()):
        parsed = Recur.from_rrule(raw)
    assert is_valid_recur(parsed.as_rrule_str())


@pytest.mark.xfail(
    strict=True,
    reason="Recur.from_rrule still accepts COUNT+UNTIL, duplicate parts, INTERVAL=+2, and unknown parts",
)
@given(raw=_INVALID_RECUR_ST)
def test_pbt_recur_strict_parser_rejects_invalid(raw: str) -> None:
    """Invalid RFC 5545 RECUR strings are rejected under strict mode."""
    with with_compat_options(CompatOptions.strict()), pytest.raises(_PARSE_ERRORS):
        Recur.from_rrule(raw)
