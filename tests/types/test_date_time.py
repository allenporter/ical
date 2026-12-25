"""Tests for DATE-TIME values."""

import datetime
import zoneinfo

import pytest


from ical.exceptions import CalendarParseError
from ical.component import ComponentModel
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types.date_time import DateTimeEncoder
from ical.tzif import timezoneinfo
from ical.compat import timezone_compat


def test_datedatime_parser() -> None:
    """Test for a datetime property value."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: datetime.datetime

    model = TestModel.model_validate(
        {
            "dt": [ParsedProperty(name="dt", value="20220724T120000")],
        }
    )
    assert model.dt == datetime.datetime(2022, 7, 24, 12, 0, 0)

    # Build from an object
    model = TestModel(dt=datetime.datetime(2022, 7, 20, 13, 0, 0))
    assert model.dt.isoformat() == "2022-07-20T13:00:00"


def test_datedatime_value_parser() -> None:
    """Test a datetime with a property parameter value."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: datetime.datetime | datetime.date

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(
                    name="dt",
                    value="20220724T120000",
                    params=[
                        ParsedPropertyParameter(name="VALUE", values=["DATE-TIME"]),
                    ],
                )
            ],
        }
    )
    assert model.dt == datetime.datetime(2022, 7, 24, 12, 0, 0)
    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(
                    name="dt",
                    value="20220724",
                    params=[
                        ParsedPropertyParameter(name="VALUE", values=["DATE"]),
                    ],
                )
            ],
        }
    )
    assert model.dt == datetime.date(2022, 7, 24)

    # Unknown VALUE types fall back to TEXT parsing (RFC 5545 graceful degradation)
    # However, if the resulting TEXT value is invalid for the field type,
    # Pydantic validation should still catch it
    with pytest.raises(CalendarParseError):
        TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(
                        name="dt",
                        value="not-a-valid-datetime-or-date",
                        params=[
                            ParsedPropertyParameter(name="VALUE", values=["INVALID"]),
                        ],
                    )
                ],
            }
        )


def test_datedatime_parameter_encoder() -> None:
    """Test a datetime with a property parameter encoded in the output."""

    class TestModel(ComponentModel):
        """Model under test."""

        dt: datetime.datetime

    model = TestModel.model_validate(
        {
            "dt": [
                ParsedProperty(
                    name="dt",
                    value="20220724T120000",
                    params=[
                        ParsedPropertyParameter(
                            name="TZID", values=["America/New_York"]
                        ),
                    ],
                )
            ],
        }
    )
    assert model.dt == datetime.datetime(
        2022, 7, 24, 12, 0, 0, tzinfo=timezoneinfo.read_tzinfo("America/New_York")
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="TestModel",
        properties=[
            ParsedProperty(
                name="dt",
                value="20220724T120000",
                params=[
                    ParsedPropertyParameter(name="TZID", values=["America/New_York"])
                ],
            )
        ],
    )

    with pytest.raises(CalendarParseError, match="valid timezone"):
        TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(
                        name="dt",
                        value="20220724T120000",
                        params=[
                            ParsedPropertyParameter(
                                name="TZID",
                                values=["Example"],
                            ),
                        ],
                    )
                ],
            }
        )


def test_bogus_timezone_value_error() -> None:
    """Test that a bogus timezone like tzone:// raises a clean CalendarParseError under default strict parsing."""

    class TestModel(ComponentModel):
        dt: datetime.datetime

    with pytest.raises(CalendarParseError, match="valid timezone"):
        TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(
                        name="dt",
                        value="20220724T120000",
                        params=[
                            ParsedPropertyParameter(
                                name="TZID",
                                values=["tzone://Microsoft/Custom"],
                            ),
                        ],
                    )
                ],
            }
        )


def test_bogus_timezone_allow_invalid() -> None:
    """Test that a bogus timezone is parsed successfully when allow_invalid_timezones is enabled."""

    class TestModel(ComponentModel):
        dt: datetime.datetime

    with timezone_compat.enable_allow_invalid_timezones():
        model = TestModel.model_validate(
            {
                "dt": [
                    ParsedProperty(
                        name="dt",
                        value="20220724T120000",
                        params=[
                            ParsedPropertyParameter(
                                name="TZID",
                                values=["tzone://Microsoft/Custom"],
                            ),
                        ],
                    )
                ],
            }
        )
        assert model.dt == datetime.datetime(2022, 7, 24, 12, 0, 0, tzinfo=None)


def test_datetime_encoder_utc_zero_offset_named_timezone() -> None:
    """Test that UTC+0 IANA timezones like Europe/London in winter preserve TZID instead of Z."""
    london_tz = zoneinfo.ZoneInfo("Europe/London")
    london_winter = datetime.datetime(2025, 1, 15, 10, 0, 0, tzinfo=london_tz)
    assert london_winter.utcoffset() == datetime.timedelta(0)
    assert DateTimeEncoder.__encode_property_json__(london_winter) == {
        "VALUE": "20250115T100000",
        "TZID": "Europe/London",
    }

    utc_dt = datetime.datetime(2025, 1, 15, 10, 0, 0, tzinfo=datetime.UTC)
    assert DateTimeEncoder.__encode_property_json__(utc_dt) == "20250115T100000Z"


def test_datetime_encoder_ambiguous_fold1_encodes_as_utc() -> None:
    """Ambiguous fall-back fold=1 datetimes encode as UTC to preserve the instant."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    fold0 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=0)
    fold1 = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=ny, fold=1)
    unambiguous_fold1 = datetime.datetime(2026, 11, 2, 1, 30, tzinfo=ny, fold=1)

    assert DateTimeEncoder.__encode_property_json__(fold0) == {
        "VALUE": "20261101T013000",
        "TZID": "America/New_York",
    }
    assert DateTimeEncoder.__encode_property_json__(fold1) == "20261101T063000Z"
    assert DateTimeEncoder.__encode_property_json__(unambiguous_fold1) == {
        "VALUE": "20261102T013000",
        "TZID": "America/New_York",
    }


def test_datetime_encoder_ignores_non_datetime_values() -> None:
    """DateTimeEncoder dispatches on runtime type rather than string sniffing."""
    assert DateTimeEncoder.__encode_property__(datetime.date(2022, 7, 24)) is None
    assert DateTimeEncoder.__encode_property__("20220724T120000") is None
