"""Stateless Hypothesis property-based tests for wire parsing and RFC 5545 data types.

Covers:
1. Crash-freedom of `parse_content` and `parse_contentlines` on arbitrary and
   adversarial inputs (only returning parsed objects or raising `CalendarParseError`).
2. 75-octet UTF-8 line folding limits and `unfolded_lines` round-trip fidelity
   across multi-byte Unicode boundaries.
3. RFC 6868 parameter escaping encode -> decode round-trip and idempotency.
4. Differential ABNF parity between `ical.parsing.property.parse_contentlines`
   and the clean-room `tests/spec/checks/abnf.py` parser.
5. Value-type encode -> decode round-trip and idempotency for `TEXT`,
   `DURATION`, `PERIOD`, `UTC-OFFSET`, `GEO`, and `RECUR`.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

from hypothesis import given, strategies as st
import pytest

from ical.exceptions import CalendarParseError
from ical.parsing.component import (
    EncodeOptions,
    ParsedComponent,
    parse_content,
    unfolded_lines,
)
from ical.parsing.property import (
    ParsedProperty,
    ParsedPropertyParameter,
    parse_contentlines,
)
from ical.types.duration import Duration, DurationEncoder
from ical.types.geo import Geo
from ical.types.period import FreeBusyType, Period
from ical.types.recur import Frequency, Recur, Weekday, WeekdayValue
from ical.types.text import TextEncoder
from ical.types.utc_offset import UtcOffset

from ..checks.abnf import (
    RFC5545_MAX_LINE_OCTETS,
    parse_contentline_abnf,
)
from ..checks.abnf_values import (
    is_valid_duration,
    is_valid_geo,
    is_valid_period,
    is_valid_recur,
    is_valid_text,
    is_valid_utc_offset,
)
from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair
from ..compliance.builders import normalize_ical_property

# ---------------------------------------------------------------------------
# Shared strategies
# ---------------------------------------------------------------------------

_CONTROL_CHARS_NO_TAB = "".join(
    chr(c) for c in (*range(0x00, 0x09), *range(0x0A, 0x20), 0x7F)
)
_TEXT_CONTROL_CHARS = "".join(
    chr(c) for c in (*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0D, 0x20), 0x7F)
)
_PARAM_CONTROL_CHARS = "".join(
    chr(c) for c in (*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F)
)

_TOKEN_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
_TOKEN_STRATEGY = st.text(alphabet=_TOKEN_ALPHABET, min_size=1, max_size=16)

_VALID_UNICODE_NO_CRLF = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs",),
        blacklist_characters="\r\n",
    ),
    max_size=180,
)

_MULTIBYTE_BOUNDARY_CHARS = st.sampled_from(
    [
        "a",
        "é",  # 2-byte UTF-8
        "Ж",  # 2-byte UTF-8
        "漢",  # 3-byte UTF-8
        "日",  # 3-byte UTF-8
        "🎉",  # 4-byte UTF-8
        "🚀",  # 4-byte UTF-8
        " ",
        "\t",
    ]
)

_FOLD_VALUE_STRATEGY = st.one_of(
    _VALID_UNICODE_NO_CRLF,
    st.lists(_MULTIBYTE_BOUNDARY_CHARS, min_size=0, max_size=120).map("".join),
    st.tuples(
        st.text(alphabet="x", min_size=60, max_size=76),
        st.lists(_MULTIBYTE_BOUNDARY_CHARS, min_size=1, max_size=30).map("".join),
    ).map("".join),
)

_ADVERSARIAL_ICS_TOKENS = st.sampled_from(
    [
        "BEGIN:VCALENDAR",
        "END:VCALENDAR",
        "BEGIN:VEVENT",
        "END:VEVENT",
        "BEGIN:",
        "END:",
        ":",
        ";",
        "=",
        ",",
        '"',
        "^",
        "^n",
        "^^",
        "^'",
        " ",
        "\t",
        "\r\n",
        "\n",
        "\r",
        "\x00",
        "SUMMARY",
        "X-P",
        "🎉",
    ]
)

_ADVERSARIAL_CONTENT_STRATEGY = st.one_of(
    st.text(max_size=400),
    st.lists(_ADVERSARIAL_ICS_TOKENS, min_size=0, max_size=160).map("".join),
)

_ADVERSARIAL_LINE_STRATEGY = st.one_of(
    st.text(max_size=200),
    st.lists(_ADVERSARIAL_ICS_TOKENS, min_size=0, max_size=60).map("".join),
)

_RFC6868_SPECIAL_CHARS = st.sampled_from(
    ['"', "^", "\n", "\r", ";", ":", ",", "'", "n", " ", "\t", "a", "é", "🎉"]
)

_RFC6868_VALUE_STRATEGY = st.one_of(
    st.text(
        alphabet=st.characters(
            blacklist_categories=("Cs",),
            blacklist_characters=_PARAM_CONTROL_CHARS,
        ),
        max_size=80,
    ),
    st.lists(_RFC6868_SPECIAL_CHARS, min_size=0, max_size=50).map("".join),
)

_QSAFE_TEXT = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs",),
        blacklist_characters=_CONTROL_CHARS_NO_TAB + '"',
    ),
    max_size=40,
)

_PARAMTEXT = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs",),
        blacklist_characters=_CONTROL_CHARS_NO_TAB + '";:,',
    ),
    max_size=40,
)

_VALUE_TEXT = st.text(
    alphabet=st.characters(
        blacklist_categories=("Cs",),
        blacklist_characters=_CONTROL_CHARS_NO_TAB,
    ),
    max_size=80,
)

_CARET_CHUNKS = st.sampled_from(["^n", "^^", "^'", "^x", "a", "é", "🎉", "\t", " "])

_ABNF_PARAM_VALUE = st.one_of(
    _PARAMTEXT,
    _QSAFE_TEXT.map(lambda s: f'"{s}"'),
    st.lists(_CARET_CHUNKS, min_size=0, max_size=12).map("".join),
    st.lists(
        st.sampled_from(["^n", "^^", "^'", "^x", ";", ":", ",", "a", "🎉", "\t"]),
        min_size=0,
        max_size=12,
    ).map(lambda parts: '"' + "".join(parts) + '"'),
)

_ABNF_PARAM = st.tuples(
    _TOKEN_STRATEGY,
    st.lists(_ABNF_PARAM_VALUE, min_size=1, max_size=4),
).map(lambda pair: f"{pair[0]}={','.join(pair[1])}")

_ABNF_CONTENTLINE = st.tuples(
    _TOKEN_STRATEGY,
    st.lists(_ABNF_PARAM, min_size=0, max_size=4),
    _VALUE_TEXT,
).map(
    lambda parts: (
        f"{parts[0]};{';'.join(parts[1])}:{parts[2]}"
        if parts[1]
        else f"{parts[0]}:{parts[2]}"
    )
)

_TRAILING_SEMICOLON_NO_COLON_LINE = st.tuples(
    _TOKEN_STRATEGY,
    st.lists(_ABNF_PARAM, min_size=0, max_size=3),
).map(lambda parts: f"{parts[0]};{';'.join(parts[1])};" if parts[1] else f"{parts[0]};")

_MALFORMED_CONTENTLINE = st.one_of(
    # Missing ':' value delimiter entirely (no trailing ';')
    _TOKEN_STRATEGY,
    # Parameter missing '=' before ':'
    st.tuples(_TOKEN_STRATEGY, _TOKEN_STRATEGY, _VALUE_TEXT).map(
        lambda p: f"{p[0]};{p[1]}:{p[2]}"
    ),
    # Unclosed double quote in parameter value
    st.tuples(_TOKEN_STRATEGY, _TOKEN_STRATEGY, _QSAFE_TEXT, _VALUE_TEXT).map(
        lambda p: f'{p[0]};{p[1]}="{p[2]}:{p[3]}'
    ),
    # Control character in property value
    st.tuples(
        _TOKEN_STRATEGY,
        _VALUE_TEXT,
        st.sampled_from(list(_CONTROL_CHARS_NO_TAB)),
        _VALUE_TEXT,
    ).map(lambda p: f"{p[0]}:{p[1]}{p[2]}{p[3]}"),
    # Invalid character (underscore) in property name
    st.tuples(_TOKEN_STRATEGY, _TOKEN_STRATEGY, _VALUE_TEXT).map(
        lambda p: f"{p[0]}_{p[1]}:{p[2]}"
    ),
)

_TEXT_SPECIAL_CHARS = st.sampled_from(
    ["\\", ";", ",", "\n", "n", "N", " ", "\t", "a", "é", "🎉"]
)

_TEXT_VALUE_STRATEGY = st.one_of(
    st.text(
        alphabet=st.characters(
            blacklist_categories=("Cs",),
            blacklist_characters=_TEXT_CONTROL_CHARS,
        ),
        max_size=120,
    ),
    st.lists(_TEXT_SPECIAL_CHARS, min_size=0, max_size=60).map("".join),
)

_WHOLE_SECOND_TIMEDELTA = st.one_of(
    st.just(datetime.timedelta(0)),
    st.integers(min_value=-5000, max_value=5000).map(
        lambda w: datetime.timedelta(weeks=w)
    ),
    st.builds(
        lambda sign, days, seconds: (
            datetime.timedelta(days=days, seconds=seconds) * sign
        ),
        sign=st.sampled_from([-1, 1]),
        days=st.integers(min_value=0, max_value=999_999),
        seconds=st.integers(min_value=0, max_value=86_399),
    ),
)

_POSITIVE_WHOLE_SECOND_TIMEDELTA = st.builds(
    lambda days, seconds: datetime.timedelta(days=days, seconds=seconds),
    days=st.integers(min_value=0, max_value=3650),
    seconds=st.integers(min_value=0, max_value=86_399),
).filter(lambda td: td > datetime.timedelta(0))

_SAMPLE_TZINFOS: list[datetime.tzinfo | None] = [
    None,
    datetime.UTC,
    ZoneInfo("America/New_York"),
    ZoneInfo("Europe/Berlin"),
    ZoneInfo("Asia/Tokyo"),
]

_SAFE_DT = st.datetimes(
    min_value=datetime.datetime(1970, 1, 1, 0, 0, 0),
    max_value=datetime.datetime(2099, 12, 31, 23, 59, 59),
).map(lambda dt: dt.replace(microsecond=0))

_SAFE_DATE = st.dates(
    min_value=datetime.date(1970, 1, 1),
    max_value=datetime.date(2099, 12, 31),
)


def _attach_tz(dt: datetime.datetime, tz: datetime.tzinfo | None) -> datetime.datetime:
    """Attach tzinfo cleanly, resolving through UTC for ZoneInfo to avoid DST gaps."""
    if tz is None:
        return dt
    if tz is datetime.UTC:
        return dt.replace(tzinfo=datetime.UTC)
    return dt.replace(tzinfo=datetime.UTC).astimezone(tz)


@st.composite
def _period_explicit_strategy(draw: st.DrawFn) -> Period:
    """Generate valid explicit `start/end` Period values."""
    tz = draw(st.sampled_from(_SAMPLE_TZINFOS))
    start = _attach_tz(draw(_SAFE_DT), tz)
    delta = draw(_POSITIVE_WHOLE_SECOND_TIMEDELTA)
    if tz is None:
        end = start + delta
    else:
        end = (start.astimezone(datetime.UTC) + delta).astimezone(tz)
    fbtype = draw(st.one_of(st.none(), st.sampled_from(list(FreeBusyType))))
    return Period(start=start, end=end, free_busy_type=fbtype)


@st.composite
def _period_duration_strategy(draw: st.DrawFn) -> Period:
    """Generate valid `start/duration` Period values."""
    tz = draw(st.sampled_from(_SAMPLE_TZINFOS))
    start = _attach_tz(draw(_SAFE_DT), tz)
    duration = draw(_POSITIVE_WHOLE_SECOND_TIMEDELTA)
    fbtype = draw(st.one_of(st.none(), st.sampled_from(list(FreeBusyType))))
    return Period(start=start, duration=duration, free_busy_type=fbtype)


def _nonzero_int_list(
    low: int, high: int, max_size: int = 4
) -> st.SearchStrategy[list[int]]:
    """Generate a short list of integers in `[low, high]` excluding 0."""
    return st.lists(
        st.integers(min_value=low, max_value=high).filter(lambda x: x != 0),
        max_size=max_size,
    )


@st.composite
def _recur_strategy(draw: st.DrawFn) -> Recur:
    """Generate valid RFC 5545 Recur objects covering all rule parts."""
    freq = draw(st.sampled_from(list(Frequency)))
    interval = draw(st.integers(min_value=1, max_value=100))

    bound_kind = draw(
        st.sampled_from(
            ["none", "count", "until_date", "until_dt_naive", "until_dt_utc"]
        )
    )
    count: int | None = None
    until: datetime.date | datetime.datetime | None = None
    if bound_kind == "count":
        count = draw(st.integers(min_value=1, max_value=500))
    elif bound_kind == "until_date":
        until = draw(_SAFE_DATE)
    elif bound_kind == "until_dt_naive":
        until = draw(_SAFE_DT)
    elif bound_kind == "until_dt_utc":
        until = draw(_SAFE_DT).replace(tzinfo=datetime.UTC)

    by_month = draw(st.lists(st.integers(min_value=1, max_value=12), max_size=4))

    max_occ = (
        5
        if (freq == Frequency.MONTHLY or (freq == Frequency.YEARLY and by_month))
        else 53
    )
    occ_strategy = st.one_of(
        st.none(),
        st.integers(min_value=-max_occ, max_value=max_occ).filter(lambda x: x != 0),
    )
    by_weekday = draw(
        st.lists(
            st.builds(
                WeekdayValue,
                weekday=st.sampled_from(list(Weekday)),
                occurrence=occ_strategy,
            ),
            max_size=4,
        )
    )

    by_month_day = draw(_nonzero_int_list(-31, 31))
    by_setpos = draw(_nonzero_int_list(-366, 366))
    by_hour = draw(st.lists(st.integers(min_value=0, max_value=23), max_size=3))
    by_minute = draw(st.lists(st.integers(min_value=0, max_value=59), max_size=3))
    by_second = draw(st.lists(st.integers(min_value=0, max_value=59), max_size=3))
    by_year_day = draw(_nonzero_int_list(-366, 366))
    by_week_no = draw(_nonzero_int_list(-53, 53))
    wkst = draw(st.one_of(st.none(), st.sampled_from(list(Weekday))))

    return Recur(
        freq=freq,
        interval=interval,
        count=count,
        until=until,
        byday=by_weekday,
        bymonthday=by_month_day,
        bymonth=by_month,
        bysetpos=by_setpos,
        byhour=by_hour,
        byminute=by_minute,
        bysecond=by_second,
        byyearday=by_year_day,
        byweekno=by_week_no,
        wkst=wkst,
    )


# ---------------------------------------------------------------------------
# 1. Crash-freedom
# ---------------------------------------------------------------------------


@given(content=_ADVERSARIAL_CONTENT_STRATEGY)
def test_parse_content_crash_free(content: str) -> None:
    """parse_content only returns ParsedComponent objects or raises CalendarParseError."""
    try:
        components = parse_content(content)
    except CalendarParseError:
        return
    assert isinstance(components, list)
    assert all(isinstance(comp, ParsedComponent) for comp in components)


@given(lines=st.lists(_ADVERSARIAL_LINE_STRATEGY, max_size=25))
def test_parse_contentlines_crash_free(lines: list[str]) -> None:
    """parse_contentlines only yields ParsedProperty objects or raises CalendarParseError."""
    try:
        props = list(parse_contentlines(lines))
    except CalendarParseError:
        return
    assert all(isinstance(prop, ParsedProperty) for prop in props)


# ---------------------------------------------------------------------------
# 2. 75-octet UTF-8 folding round-trip
# ---------------------------------------------------------------------------


@given(value=_FOLD_VALUE_STRATEGY, crlf=st.booleans())
def test_utf8_folding_respects_75_octet_limit(value: str, crlf: bool) -> None:
    """Every physical line emitted by ParsedComponent.ics is <= 75 UTF-8 octets."""
    comp = ParsedComponent(
        name="vtest",
        properties=[ParsedProperty(name="x-fold", value=value)],
    )
    opts = EncodeOptions(crlf=crlf)
    ics = comp.ics(options=opts)
    physical_lines = ics.split(opts.sep)
    assert all(
        len(line.encode("utf-8")) <= RFC5545_MAX_LINE_OCTETS for line in physical_lines
    )


@given(value=_FOLD_VALUE_STRATEGY, crlf=st.booleans())
def test_utf8_folding_unfolded_lines_roundtrip(value: str, crlf: bool) -> None:
    """unfolded_lines recovers the exact logical line after 75-octet UTF-8 folding."""
    comp = ParsedComponent(
        name="vtest",
        properties=[ParsedProperty(name="x-fold", value=value)],
    )
    opts = EncodeOptions(crlf=crlf)
    ics = comp.ics(options=opts)
    assert list(unfolded_lines(ics)) == [
        "BEGIN:VTEST",
        f"X-FOLD:{value}",
        "END:VTEST",
    ]


# ---------------------------------------------------------------------------
# 3. RFC 6868 parameter escaping round-trip
# ---------------------------------------------------------------------------


@pytest.mark.spec_invariant("I-W-011")
@given(values=st.lists(_RFC6868_VALUE_STRATEGY, min_size=1, max_size=4))
def test_rfc6868_parameter_escaping_roundtrip(values: list[str]) -> None:
    """I-W-011: RFC 6868 parameter encode -> decode preserves arbitrary special characters."""
    prop = ParsedProperty(
        name="x-test",
        value="body",
        params=[ParsedPropertyParameter(name="X-PARAM", values=values)],
    )
    encoded = prop.ics()
    decoded = ParsedProperty.from_ics(encoded)
    expected = [v.replace("\r\n", "\n").replace("\r", "\n") for v in values]
    assert decoded.params == [ParsedPropertyParameter(name="X-PARAM", values=expected)]
    assert decoded.ics() == encoded
    ics_doc = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Spec//EN\r\n"
        f"{encoded}\r\nEND:VCALENDAR\r\n"
    )
    assert not run_wire_check(
        get_invariant("I-W-011"), WirePair(ics_before=ics_doc, ics_after=ics_doc)
    )


@pytest.mark.spec_invariant("I-W-011")
@given(values=st.lists(_RFC6868_VALUE_STRATEGY, min_size=1, max_size=4))
def test_rfc6868_encoded_parameter_matches_abnf(values: list[str]) -> None:
    """I-W-011: RFC 6868 encoded property lines parse identically under clean-room ABNF."""
    prop = ParsedProperty(
        name="x-test",
        value="body",
        params=[ParsedPropertyParameter(name="X-PARAM", values=values)],
    )
    encoded = prop.ics()
    abnf = parse_contentline_abnf(encoded, decode_caret_escapes=True)
    decoded = ParsedProperty.from_ics(encoded)
    assert normalize_ical_property(decoded) == abnf


# ---------------------------------------------------------------------------
# 4. Differential ABNF parity
# ---------------------------------------------------------------------------


@given(line=_ABNF_CONTENTLINE)
def test_differential_abnf_parity_valid_contentlines(line: str) -> None:
    """Valid RFC 5545 contentlines parse identically under ical and clean-room ABNF."""
    abnf_prop = parse_contentline_abnf(line, decode_caret_escapes=True)
    ical_props = list(parse_contentlines([line]))
    assert len(ical_props) == 1
    assert normalize_ical_property(ical_props[0]) == abnf_prop


@given(line=_MALFORMED_CONTENTLINE)
def test_differential_abnf_rejects_malformed_contentlines(line: str) -> None:
    """Malformed contentlines are rejected by both clean-room ABNF and ical."""
    with pytest.raises(ValueError, match="ABNF"):
        parse_contentline_abnf(line, decode_caret_escapes=True)
    with pytest.raises(CalendarParseError):
        list(parse_contentlines([line]))


@given(line=_TRAILING_SEMICOLON_NO_COLON_LINE)
def test_differential_abnf_rejects_trailing_semicolon_without_colon(line: str) -> None:
    """Lines ending in ';' without a ':' value delimiter must be rejected by both parsers."""
    with pytest.raises(ValueError, match="ABNF"):
        parse_contentline_abnf(line, decode_caret_escapes=True)
    with pytest.raises(CalendarParseError):
        list(parse_contentlines([line]))


# ---------------------------------------------------------------------------
# 5. Value-type round-trips
# ---------------------------------------------------------------------------


@given(text=_TEXT_VALUE_STRATEGY)
def test_text_value_roundtrip(text: str) -> None:
    """TEXT encode -> decode round-trips, is idempotent, and matches RFC 5545 §3.3.11."""
    encoded = TextEncoder.__encode_property__(text)
    assert is_valid_text(encoded.value), encoded.value
    decoded = TextEncoder.__parse_property_value__(encoded)
    assert decoded == text
    assert TextEncoder.__encode_property__(decoded).value == encoded.value


@given(delta=_WHOLE_SECOND_TIMEDELTA)
def test_duration_value_roundtrip(delta: datetime.timedelta) -> None:
    """DURATION encode -> decode round-trips, is idempotent, and matches RFC 5545 §3.3.6."""
    encoded = DurationEncoder.__encode_property__(delta)
    assert encoded is not None
    assert is_valid_duration(encoded.value), encoded.value
    decoded = DurationEncoder.__parse_property_value__(encoded)
    assert decoded == delta
    assert DurationEncoder.__encode_property_json__(decoded) == encoded.value


@st.composite
def _rfc5545_duration_str_strategy(draw: st.DrawFn) -> tuple[str, int, int]:
    """Generate valid RFC 5545 dur-value strings with expected (nominal_days, elapsed_seconds)."""
    sign = draw(st.sampled_from(["", "-", "+"]))
    mult = -1 if sign == "-" else 1
    kind = draw(st.sampled_from(["week", "day", "time", "datetime"]))
    if kind == "week":
        weeks = draw(st.integers(min_value=1, max_value=52))
        return f"{sign}P{weeks}W", mult * weeks * 7, 0
    if kind == "day":
        days = draw(st.integers(min_value=1, max_value=365))
        return f"{sign}P{days}D", mult * days, 0
    hours = draw(st.integers(min_value=0, max_value=72))
    minutes = draw(st.integers(min_value=0, max_value=120))
    seconds = draw(st.integers(min_value=0, max_value=120))
    if hours == 0 and minutes == 0 and seconds == 0:
        hours = 24
    include_minutes = minutes != 0 or (hours != 0 and seconds != 0)
    time_parts = (
        (f"{hours}H" if hours else "")
        + (f"{minutes}M" if include_minutes else "")
        + (f"{seconds}S" if seconds else "")
    )
    elapsed = mult * (hours * 3600 + minutes * 60 + seconds)
    if kind == "time":
        return f"{sign}PT{time_parts}", 0, elapsed
    days = draw(st.integers(min_value=1, max_value=30))
    return f"{sign}P{days}DT{time_parts}", mult * days, elapsed


@given(spec=_rfc5545_duration_str_strategy())
def test_duration_rfc5545_nominal_vs_exact_roundtrip(
    spec: tuple[str, int, int],
) -> None:
    """Parsing and re-encoding RFC 5545 dur-value strings preserves nominal days vs. exact seconds."""
    raw, expected_days, expected_seconds = spec
    assert is_valid_duration(raw), raw
    decoded = DurationEncoder.__parse_property_value__(
        ParsedProperty(name="duration", value=raw)
    )
    assert isinstance(decoded, Duration)
    assert decoded.nominal_days == expected_days
    assert decoded.elapsed_seconds == expected_seconds
    reencoded = DurationEncoder.__encode_property_json__(decoded)
    assert is_valid_duration(reencoded), reencoded
    reparsed = DurationEncoder.__parse_property_value__(
        ParsedProperty(name="duration", value=reencoded)
    )
    assert isinstance(reparsed, Duration)
    assert reparsed.nominal_days == expected_days
    assert reparsed.elapsed_seconds == expected_seconds


@given(period=_period_explicit_strategy())
def test_period_explicit_start_end_roundtrip(period: Period) -> None:
    """Explicit start/end PERIOD encode -> decode round-trips and matches RFC 5545 §3.3.9."""
    encoded = Period.__encode_property__(period)
    assert encoded is not None
    assert is_valid_period(encoded.value), encoded.value
    decoded = Period.model_validate(Period.__parse_property_value__(encoded))
    assert decoded == period
    assert Period.__encode_property__(decoded) == encoded


@given(period=_period_duration_strategy())
def test_period_start_duration_roundtrip(period: Period) -> None:
    """start/duration PERIOD encode -> decode round-trips and matches RFC 5545 §3.3.9."""
    encoded = Period.__encode_property__(period)
    assert encoded is not None
    assert is_valid_period(encoded.value), encoded.value
    decoded = Period.model_validate(Period.__parse_property_value__(encoded))
    assert decoded == period
    assert Period.__encode_property__(decoded) == encoded


@given(seconds=st.integers(min_value=-86_399, max_value=86_399))
def test_utc_offset_value_roundtrip(seconds: int) -> None:
    """UTC-OFFSET encode -> decode round-trips and matches RFC 5545 §3.3.14."""
    offset = UtcOffset(datetime.timedelta(seconds=seconds))
    encoded = UtcOffset.__encode_property__(offset)
    assert is_valid_utc_offset(encoded.value), encoded.value
    decoded = UtcOffset.__parse_property_value__(encoded)
    assert decoded == offset
    assert UtcOffset.__encode_property_json__(decoded) == encoded.value


@given(
    lat=st.floats(
        min_value=-90.0, max_value=90.0, allow_nan=False, allow_infinity=False
    ),
    lng=st.floats(
        min_value=-180.0, max_value=180.0, allow_nan=False, allow_infinity=False
    ),
)
def test_geo_value_roundtrip(lat: float, lng: float) -> None:
    """GEO encode -> decode round-trips and matches RFC 5545 §3.8.1.6."""
    geo = Geo(lat=lat, lng=lng)
    encoded = Geo.__encode_property__(geo)
    assert is_valid_geo(encoded.value), encoded.value
    decoded = Geo.__parse_property_value__(encoded)
    assert decoded == geo
    assert Geo.__encode_property_json__(decoded) == encoded.value


@given(recur=_recur_strategy())
def test_recur_value_roundtrip(recur: Recur) -> None:
    """RECUR encode -> decode round-trips and matches RFC 5545 §3.3.10."""
    encoded = Recur.__encode_property__(recur)
    assert is_valid_recur(encoded.value), encoded.value
    decoded = Recur.from_rrule(encoded.value)
    assert decoded == recur
    assert decoded.as_rrule_str() == encoded.value
