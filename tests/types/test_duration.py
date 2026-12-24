"""Tests for DURATION data types."""

import datetime

import pytest

from ical.component import ComponentModel
from ical.exceptions import CalendarParseError
from ical.parsing.property import ParsedProperty
from ical.types.duration import DurationEncoder


class FakeModel(ComponentModel):
    """Model under test."""

    duration: datetime.timedelta


@pytest.mark.parametrize(
    "value,duration,encoded_value",
    [
        (
            "P15DT5H0M20S",
            datetime.timedelta(days=15, hours=5, seconds=20),
            "P15DT5H20S",
        ),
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


def test_duration_from_object() -> None:
    """Test for a duration field from a native object."""

    model = FakeModel(duration=datetime.timedelta(hours=1))
    assert model.duration == datetime.timedelta(hours=1)

    component = model.__encode_component_root__()
    assert component.name == "FakeModel"
    assert component.properties == [ParsedProperty(name="duration", value="PT1H")]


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
