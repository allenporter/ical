"""Tests for DURATION data types."""

import copy
import datetime
import pickle
from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.component import ComponentModel
from ical.event import Event
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty
from ical.types.duration import Duration, DurationEncoder, add_duration


class FakeModel(ComponentModel):
    """Model under test."""

    duration: datetime.timedelta


@pytest.mark.parametrize(
    "value,duration,encoded_value",
    [
        (
            "P15DT5H0M20S",
            datetime.timedelta(days=15, hours=5, seconds=20),
            "P15DT5H0M20S",
        ),
        ("-PT1H0M1S", datetime.timedelta(seconds=-3601), "-PT1H0M1S"),
        ("PT20S", datetime.timedelta(seconds=20), "PT20S"),
        ("P7W", datetime.timedelta(days=7 * 7), "P7W"),
        ("-P7W", datetime.timedelta(days=-7 * 7), "-P7W"),
        ("-P1W6DT15H", datetime.timedelta(days=-(7 + 6), hours=-15), "-P13DT15H"),
    ],
)
def test_duration(value: str, duration: datetime.timedelta, encoded_value: str) -> None:
    """Test for duration fields."""

    model = FakeModel.model_validate(
        {"duration": [ParsedProperty(name="duration", value=value)]}
    )
    assert model.duration == duration
    component = model.__encode_component_root__()
    assert component.name == "FakeModel"
    assert component.properties == [
        ParsedProperty(name="duration", value=encoded_value)
    ]


@pytest.mark.parametrize(
    ("duration", "encoded_value"),
    [
        pytest.param(datetime.timedelta(hours=1), "PT1H", id="one-hour"),
        pytest.param(
            datetime.timedelta(hours=1, seconds=20),
            "PT1H0M20S",
            id="hours-and-seconds",
        ),
        pytest.param(
            datetime.timedelta(seconds=-3601),
            "-PT1H0M1S",
            id="negative-hours-and-seconds",
        ),
    ],
)
def test_duration_from_object(duration: datetime.timedelta, encoded_value: str) -> None:
    """Test for a duration field from a native object."""

    model = FakeModel(duration=duration)
    assert model.duration == duration

    component = model.__encode_component_root__()
    assert component.name == "FakeModel"
    assert component.properties == [
        ParsedProperty(name="duration", value=encoded_value)
    ]


def test_duration_zero_encoding() -> None:
    """Test that timedelta(0) serializes as PT0S rather than invalid P."""
    model = FakeModel(duration=datetime.timedelta(0))
    assert model.duration == datetime.timedelta(0)

    component = model.__encode_component_root__()
    assert component.properties == [ParsedProperty(name="duration", value="PT0S")]

    roundtripped = FakeModel.model_validate({"duration": component.properties})
    assert roundtripped.duration == datetime.timedelta(0)


def test_bare_p_duration_parses_as_zero_and_encodes_pt0s() -> None:
    """Test that bare P parses as zero duration and encodes PT0S."""
    model = FakeModel.model_validate(
        {"duration": [ParsedProperty(name="duration", value="P")]}
    )
    assert model.duration == datetime.timedelta(0)

    component = model.__encode_component_root__()
    assert component.properties == [ParsedProperty(name="duration", value="PT0S")]

    roundtripped = FakeModel.model_validate({"duration": component.properties})
    assert roundtripped.duration == datetime.timedelta(0)


@pytest.mark.parametrize(
    "invalid_value",
    [
        "-P",
        "+P",
        "PT",
        "-PT",
        "+PT",
        "P1DT",
        "P1000000000D",
    ],
)
def test_invalid_duration_values(invalid_value: str) -> None:
    """Test that signed bare P, bare PT, trailing T, and overflowing durations fail."""
    with pytest.raises((CalendarParseError, ValueError)):
        FakeModel.model_validate(
            {"duration": [ParsedProperty(name="duration", value=invalid_value)]}
        )


def test_duration_encoder_ignores_non_timedelta_values() -> None:
    """DurationEncoder returns None for values that are not timedeltas."""
    assert DurationEncoder.__encode_property__("PT1H") is None
    assert DurationEncoder.__encode_property__(datetime.datetime(2025, 1, 1)) is None


@pytest.mark.parametrize(
    ("raw", "nominal_days", "elapsed_seconds", "has_time_part", "encoded"),
    [
        pytest.param("P1D", 1, 0, False, "P1D", id="nominal-day"),
        pytest.param("PT24H", 0, 86400, True, "PT24H", id="exact-24h"),
        pytest.param("P1DT2H", 1, 7200, True, "P1DT2H", id="mixed-day-hour"),
        pytest.param("P1DT25H", 1, 90000, True, "P1DT25H", id="mixed-over-24h"),
        pytest.param("P0D", 0, 0, False, "P0D", id="zero-nominal-day"),
        pytest.param("PT0S", 0, 0, True, "PT0S", id="zero-exact-time"),
        pytest.param("-P1D", -1, 0, False, "-P1D", id="negative-nominal-day"),
        pytest.param("-PT24H", 0, -86400, True, "-PT24H", id="negative-exact-24h"),
    ],
)
def test_duration_preserves_nominal_vs_exact_roundtrip(
    raw: str,
    nominal_days: int,
    elapsed_seconds: int,
    has_time_part: bool,
    encoded: str,
) -> None:
    """DurationEncoder preserves nominal days vs. exact seconds through round-trip."""
    model = FakeModel.model_validate(
        {"duration": [ParsedProperty(name="duration", value=raw)]}
    )
    assert isinstance(model.duration, Duration)
    assert isinstance(model.duration, datetime.timedelta)
    assert model.duration.nominal_days == nominal_days
    assert model.duration.elapsed_seconds == elapsed_seconds
    assert model.duration.has_time_part is has_time_part
    assert model.duration == datetime.timedelta(
        days=nominal_days, seconds=elapsed_seconds
    )
    component = model.__encode_component_root__()
    assert component.properties == [ParsedProperty(name="duration", value=encoded)]


def test_duration_equality_hash_and_repr() -> None:
    """Duration compares and hashes equal to timedelta and has a readable repr."""
    dur = Duration(1, 3600)
    td = datetime.timedelta(days=1, hours=1)
    assert dur == td
    assert hash(dur) == hash(td)
    assert "nominal_days=1" in repr(dur)


def test_duration_unary_operators() -> None:
    """Unary +, -, and abs preserve Duration metadata."""
    dur = Duration(1, 3600)
    assert +dur is dur
    assert abs(dur) is dur

    neg = -dur
    assert isinstance(neg, Duration)
    assert (neg.nominal_days, neg.elapsed_seconds, neg.has_time_part) == (
        -1,
        -3600,
        True,
    )
    assert abs(neg) == dur
    assert isinstance(abs(neg), Duration)


def test_duration_multiplication() -> None:
    """Integer multiplication preserves Duration; float multiplication returns timedelta."""
    dur = Duration(1, 3600)
    scaled_l = dur * 3
    scaled_r = 3 * dur
    assert isinstance(scaled_l, Duration)
    assert isinstance(scaled_r, Duration)
    assert (scaled_l.nominal_days, scaled_l.elapsed_seconds) == (3, 10800)
    assert (scaled_r.nominal_days, scaled_r.elapsed_seconds) == (3, 10800)
    assert type(dur * 1.5) is datetime.timedelta
    assert type(1.5 * dur) is datetime.timedelta


def test_duration_deepcopy_and_pickle() -> None:
    """copy.deepcopy and pickle preserve Duration metadata."""
    dur = Duration(1, 3600)
    cloned = copy.deepcopy(dur)
    assert isinstance(cloned, Duration)
    assert (cloned.nominal_days, cloned.elapsed_seconds, cloned.has_time_part) == (
        1,
        3600,
        True,
    )
    unpickled = pickle.loads(pickle.dumps(dur))
    assert isinstance(unpickled, Duration)
    assert (
        unpickled.nominal_days,
        unpickled.elapsed_seconds,
        unpickled.has_time_part,
    ) == (1, 3600, True)


@pytest.mark.parametrize(
    ("args", "kwargs", "exc_type", "match"),
    [
        pytest.param((True, 0), {}, TypeError, "int values", id="bool-days"),
        pytest.param((0, 1.5), {}, TypeError, "int values", id="float-seconds"),
        pytest.param(
            (1, -3600), {}, ValueError, "opposite signs", id="pos-days-neg-seconds"
        ),
        pytest.param(
            (-1, 3600), {}, ValueError, "opposite signs", id="neg-days-pos-seconds"
        ),
        pytest.param(
            (0, 3600),
            {"has_time_part": False},
            ValueError,
            "has_time_part cannot be False",
            id="false-has-time-part-with-seconds",
        ),
    ],
)
def test_duration_rejects_invalid_constructor_args(
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    exc_type: type[Exception],
    match: str,
) -> None:
    """Duration rejects non-int/bool args, opposite signs, and inconsistent has_time_part."""
    with pytest.raises(exc_type, match=match):
        Duration(*args, **kwargs)


@pytest.mark.parametrize(
    ("start", "duration", "tzinfo", "expected_iso", "expected_fold"),
    [
        pytest.param(
            datetime.datetime(
                2026, 3, 8, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            Duration(1, 0),
            None,
            "2026-03-09T00:00:00-04:00",
            0,
            id="tzid-spring-forward-P1D",
        ),
        pytest.param(
            datetime.datetime(
                2026, 3, 8, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            Duration(0, 86400),
            None,
            "2026-03-09T01:00:00-04:00",
            0,
            id="tzid-spring-forward-PT24H",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            Duration(1, 0),
            None,
            "2026-11-02T00:00:00-05:00",
            0,
            id="tzid-fall-back-P1D",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            Duration(0, 86400),
            None,
            "2026-11-01T23:00:00-05:00",
            0,
            id="tzid-fall-back-PT24H",
        ),
        pytest.param(
            datetime.datetime(
                2026, 3, 7, 2, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            Duration(1, 3600),
            None,
            "2026-03-08T04:30:00-04:00",
            0,
            id="tzid-gap-landing-P1DT1H",
        ),
        pytest.param(
            datetime.datetime(
                2026, 11, 1, 1, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"), fold=1
            ),
            Duration(0, 3600),
            None,
            "2026-11-01T02:30:00-05:00",
            0,
            id="tzid-fold1-preserves-fold-for-PT1H",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 0, 0),
            Duration(0, 86400),
            zoneinfo.ZoneInfo("America/New_York"),
            "2026-11-01T23:00:00-05:00",
            0,
            id="floating-fall-back-PT24H-with-tzinfo",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 0, 30),
            Duration(0, 7200),
            zoneinfo.ZoneInfo("America/New_York"),
            "2026-11-01T01:30:00-05:00",
            1,
            id="floating-fall-back-PT2H-into-fold1",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 0, 0),
            Duration(1, 0),
            zoneinfo.ZoneInfo("America/New_York"),
            "2026-11-02T00:00:00-05:00",
            0,
            id="floating-fall-back-P1D-with-tzinfo",
        ),
        pytest.param(
            datetime.datetime(2026, 11, 1, 0, 0),
            Duration(0, 86400),
            None,
            "2026-11-02T00:00:00",
            0,
            id="floating-without-tzinfo-stays-naive",
        ),
        pytest.param(
            datetime.datetime(
                2026, 3, 8, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            datetime.timedelta(days=1),
            None,
            "2026-03-09T01:00:00-04:00",
            0,
            id="plain-timedelta-stays-exact-elapsed",
        ),
    ],
)
def test_add_duration_dst_semantics(
    start: datetime.datetime,
    duration: datetime.timedelta,
    tzinfo: datetime.tzinfo | None,
    expected_iso: str,
    expected_fold: int,
) -> None:
    """add_duration applies nominal days in wall-clock time before exact UTC seconds."""
    result = add_duration(start, duration, tzinfo)
    assert result.isoformat() == expected_iso
    assert result.fold == expected_fold


def test_add_duration_on_date() -> None:
    """add_duration adds whole days to datetime.date inputs."""
    assert add_duration(datetime.date(2026, 3, 8), Duration(1, 0)) == datetime.date(
        2026, 3, 9
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(Duration(-1, 0), Duration(1, 0), id="negative-days"),
        pytest.param(Duration(0, -60), Duration(0, 60), id="negative-seconds"),
    ],
)
def test_duration_abs_negates_single_component_durations(
    value: Duration,
    expected: Duration,
) -> None:
    """abs(Duration) returns a positive Duration for day-only and time-only negatives."""
    result = abs(value)
    assert isinstance(result, Duration)
    assert result == expected
    assert result.nominal_days == expected.nominal_days
    assert result.elapsed_seconds == expected.elapsed_seconds


def test_duration_int_multiplication_preserves_duration_type() -> None:
    """Multiplying a Duration by an int preserves Duration type and nominal_days."""
    scaled = Duration(1, 0) * 2
    assert isinstance(scaled, Duration)
    assert scaled.nominal_days == 2
    assert scaled.elapsed_seconds == 0


def test_pure_time_duration_encodes_without_zero_day_prefix() -> None:
    """Pure-time Duration(0, 3600) serializes canonically as DURATION:PT1H without P0D."""
    event = Event(
        uid="pure-time-dur",
        summary="One hour",
        dtstart=datetime.datetime(2026, 6, 1, 9, 0, tzinfo=datetime.UTC),
        duration=Duration(0, 3600),
    )
    ics = IcsCalendarStream.calendar_to_ics(Calendar(events=[event]))
    assert "DURATION:PT1H" in ics.splitlines()
    assert "DURATION:P0DT" not in ics


def test_event_timedelta_duration_preserves_zero_minutes() -> None:
    """Plain timedelta durations with hours and seconds include 0M in serialized ICS."""
    event = Event(
        uid="hours-and-seconds-dur",
        summary="One hour twenty seconds",
        dtstart=datetime.datetime(2026, 12, 31, 9, 0, tzinfo=datetime.UTC),
        duration=datetime.timedelta(hours=1, seconds=20),
    )
    ics = IcsCalendarStream.calendar_to_ics(Calendar(events=[event]))
    assert "DURATION:PT1H0M20S" in ics.splitlines()
