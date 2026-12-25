"""Library for GEO values."""

import pytest
from ical.exceptions import CalendarParseError

from ical.component import ComponentModel
from ical.parsing.property import ParsedProperty
from ical.types.geo import Geo


class GeoModel(ComponentModel):
    """Model under test."""

    geo: Geo


def test_geo() -> None:
    """Test for geo fields."""
    model = GeoModel.model_validate(
        {"geo": [ParsedProperty(name="geo", value="37.386013;-122.082932")]}
    )
    assert model.geo.lat == 37.386013
    assert model.geo.lng == -122.082932

    with pytest.raises(CalendarParseError):
        GeoModel.model_validate({"geo": [ParsedProperty(name="geo", value="10")]})


@pytest.mark.parametrize(
    ("raw", "expected_lat", "expected_lng"),
    [
        pytest.param("90.0;-180.0", 90.0, -180.0, id="north-west-bound"),
        pytest.param("-90.0;180.0", -90.0, 180.0, id="south-east-bound"),
        pytest.param("0;0", 0.0, 0.0, id="origin-integers"),
    ],
)
def test_geo_valid_boundaries(
    raw: str, expected_lat: float, expected_lng: float
) -> None:
    """Valid latitude/longitude boundaries and integer floats parse cleanly."""
    model = GeoModel.model_validate({"geo": [ParsedProperty(name="geo", value=raw)]})
    assert model.geo == Geo(lat=expected_lat, lng=expected_lng)


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("90.1;0", id="lat-above-90"),
        pytest.param("-90.1;0", id="lat-below-minus-90"),
        pytest.param("0;180.1", id="lng-above-180"),
        pytest.param("0;-180.1", id="lng-below-minus-180"),
        pytest.param("nan;0", id="lat-nan"),
        pytest.param("0;inf", id="lng-inf"),
        pytest.param(r"10\;20", id="escaped-semicolon"),
        pytest.param("1e1;2e1", id="scientific-notation"),
        pytest.param("1_0.0;2_0.0", id="underscore-separator"),
    ],
)
def test_geo_rejects_invalid_values(raw: str) -> None:
    """GEO rejects out-of-range coordinates, escaped delimiters, and non-RFC floats."""
    with pytest.raises(CalendarParseError):
        GeoModel.model_validate({"geo": [ParsedProperty(name="geo", value=raw)]})


@pytest.mark.parametrize(
    ("lat", "lng"),
    [
        pytest.param(95.0, 0.0, id="lat-oob"),
        pytest.param(0.0, -185.0, id="lng-oob"),
        pytest.param(float("nan"), 0.0, id="lat-nan"),
        pytest.param(0.0, float("inf"), id="lng-inf"),
    ],
)
def test_geo_constructor_rejects_out_of_bounds(lat: float, lng: float) -> None:
    """Direct Geo construction validates coordinate bounds."""
    with pytest.raises(ValueError):
        Geo(lat=lat, lng=lng)


def test_geo_encodes_tiny_float_without_scientific_notation() -> None:
    """Tiny coordinates encode as plain RFC 5545 FLOAT decimals and round-trip."""
    geo = Geo(lat=0.0, lng=3.165715517217523e-12)
    encoded = Geo.__encode_property__(geo)
    assert "e" not in encoded.value.lower()
    assert Geo.__parse_property_value__(encoded) == geo
