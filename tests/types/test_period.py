"""Tests for DURATION data types."""

import datetime
import zoneinfo

from pydantic import ValidationError
import pytest
from ical.exceptions import CalendarParseError

from ical.calendar_stream import IcsCalendarStream
from ical.component import ComponentModel
from ical.parsing.component import ParsedComponent
from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.types import Period
from ical.types.period import FreeBusyType


class FakeModel(ComponentModel):
    """Model under test."""

    example: Period


def test_period() -> None:
    """Test for period fields."""

    # Time period with end date
    model = FakeModel.model_validate(
        {
            "example": [
                ParsedProperty(
                    name="example", value="19970101T180000Z/19970102T070000Z"
                )
            ]
        },
    )
    assert model.example.start == datetime.datetime(
        1997, 1, 1, 18, 0, 0, tzinfo=datetime.UTC
    )
    assert model.example.end
    assert not model.example.duration
    assert model.example.end_value == datetime.datetime(
        1997, 1, 2, 7, 0, 0, tzinfo=datetime.UTC
    )

    # Time period with duration
    model = FakeModel.model_validate(
        {"example": [ParsedProperty(name="example", value="19970101T180000Z/PT5H30M")]},
    )
    assert model.example.start == datetime.datetime(
        1997, 1, 1, 18, 0, 0, tzinfo=datetime.UTC
    )

    assert not model.example.end
    assert model.example.duration
    assert model.example.end_value == datetime.datetime(
        1997, 1, 1, 23, 30, 0, tzinfo=datetime.UTC
    )

    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {"example": [ParsedProperty(name="example", value="a")]}
        )

    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {"example": [ParsedProperty(name="example", value="19970101T180000Z/a")]}
        )

    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {"example": [ParsedProperty(name="example", value="a/19970102T070000Z")]}
        )

    with pytest.raises(CalendarParseError):
        FakeModel.model_validate(
            {"example": [ParsedProperty(name="example", value="a/PT5H30M")]}
        )


def test_encode_period() -> None:
    """Test encoded period."""

    model = FakeModel(
        example=Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0),
            end=datetime.datetime(2022, 8, 7, 6, 30, 0),
        )
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(name="example", value="20220807T060000/20220807T063000")
        ],
    )

    model = FakeModel(
        example=Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0),
            duration=datetime.timedelta(hours=5, minutes=30),
        )
    )
    assert model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[ParsedProperty(name="example", value="20220807T060000/PT5H30M")],
    )


def test_free_busy_type_parse() -> None:
    """Test FreeBusyType parsing for standard, extensible, and malformed tokens."""
    assert (
        FreeBusyType.__parse_property_value__(
            ParsedProperty(name="FBTYPE", value="BUSY-UNAVAILABLE")
        )
        == FreeBusyType.BUSY_UNAVAILABLE
    )
    assert (
        FreeBusyType.__parse_property_value__(
            ParsedProperty(name="FBTYPE", value="Busy-Tentative")
        )
        == FreeBusyType.BUSY_TENTATIVE
    )
    ext = FreeBusyType.__parse_property_value__(
        ParsedProperty(name="FBTYPE", value="X-CUSTOM")
    )
    assert isinstance(ext, FreeBusyType)
    assert ext == "X-CUSTOM"
    with pytest.raises(ValueError):
        FreeBusyType.__parse_property_value__(
            ParsedProperty(name="FBTYPE", value="BUSY.OTHER")
        )
    with pytest.raises(ValueError):
        FreeBusyType.__parse_property_value__(ParsedProperty(name="FBTYPE", value=""))


@pytest.mark.parametrize("fbtype", ["X-CUSTOM", "OTHER-1"])
def test_free_busy_type_extensible_ics_roundtrip(fbtype: str) -> None:
    """Unknown RFC 5545 iana-token and x-name FBTYPE values round-trip unchanged."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-ext-1\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        f"FREEBUSY;FBTYPE={fbtype}:20250501T090000Z/20250501T100000Z\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    cal = IcsCalendarStream.calendar_from_ics(ics)
    assert cal.freebusy[0].freebusy[0].free_busy_type == fbtype
    assert isinstance(cal.freebusy[0].freebusy[0].free_busy_type, FreeBusyType)
    assert f"FREEBUSY;FBTYPE={fbtype}:" in IcsCalendarStream.calendar_to_ics(cal)


@pytest.mark.parametrize("param", ["FBTYPE=BUSY.OTHER", "FBTYPE="])
def test_free_busy_type_malformed_ics_rejected(param: str) -> None:
    """Malformed or empty FBTYPE parameter tokens are rejected at ICS parse time."""
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Test//EN\r\n"
        "BEGIN:VFREEBUSY\r\n"
        "UID:fb-bad-1\r\n"
        "DTSTAMP:20250501T000000Z\r\n"
        f"FREEBUSY;{param}:20250501T090000Z/20250501T100000Z\r\n"
        "END:VFREEBUSY\r\n"
        "END:VCALENDAR\r\n"
    )
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(ics)


def test_period_missing_end_and_duration() -> None:
    """Test period end_value raises ValueError when end and duration are missing."""
    p = Period.model_construct(start=datetime.datetime.now())
    with pytest.raises(
        ValueError, match="Invalid period missing both end and duration"
    ):
        _ = p.end_value


def test_period_invalid_part_count() -> None:
    """Test period validation fails with invalid part count."""
    with pytest.raises(CalendarParseError, match="Period did not have two time values"):
        FakeModel.model_validate(
            {"example": [ParsedProperty(name="example", value="a/b/c")]}
        )


def test_encode_period_errors() -> None:
    """Test period encoding error cases."""
    # 1. Non-Period input
    assert Period.__encode_property__("not a period") is None

    # 2. Missing start
    with pytest.raises(ValueError, match="Invalid period object missing start"):
        Period.__encode_property__(
            Period.model_construct(
                start=None, end=datetime.datetime(2022, 8, 8, 12, 0, 0)
            )
        )

    # 3. Missing both end and duration
    with pytest.raises(
        ValueError, match="Invalid period missing both end and duration"
    ):
        Period.__encode_property__(
            Period.model_construct(start=datetime.datetime(2022, 8, 8, 10, 0, 0))
        )


def test_period_validation_non_dict() -> None:
    """Test validating Period with a non-dict input (like a datetime or string) raises ValidationError, not AttributeError."""
    with pytest.raises(CalendarParseError):
        FakeModel.model_validate({"example": datetime.datetime(2022, 8, 3, 6, 0, 0)})


def test_encode_period_with_tzid() -> None:
    """Test encoding and round-tripping a Period with a non-UTC TZID."""
    tz = zoneinfo.ZoneInfo("America/New_York")
    model = FakeModel(
        example=Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0, tzinfo=tz),
            end=datetime.datetime(2022, 8, 7, 6, 30, 0, tzinfo=tz),
        )
    )
    encoded = model.__encode_component_root__()
    assert encoded == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="20220807T060000/20220807T063000",
                params=[
                    ParsedPropertyParameter(name="TZID", values=["America/New_York"])
                ],
            )
        ],
    )
    reparsed = FakeModel.model_validate({"example": encoded.properties})
    assert reparsed.example == model.example

    dur_model = FakeModel(
        example=Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0, tzinfo=tz),
            duration=datetime.timedelta(hours=1),
        )
    )
    assert dur_model.__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="20220807T060000/PT1H",
                params=[
                    ParsedPropertyParameter(name="TZID", values=["America/New_York"])
                ],
            )
        ],
    )


@pytest.mark.parametrize(
    ("start", "end", "duration", "match"),
    [
        pytest.param(
            datetime.datetime(2022, 8, 7, 7, 0, 0),
            datetime.datetime(2022, 8, 7, 6, 0, 0),
            None,
            "Period end must be later than start",
            id="end-before-start",
        ),
        pytest.param(
            datetime.datetime(2022, 8, 7, 6, 0, 0),
            datetime.datetime(2022, 8, 7, 6, 0, 0),
            None,
            "Period end must be later than start",
            id="end-equal-start",
        ),
        pytest.param(
            datetime.datetime(2022, 8, 7, 6, 0, 0),
            None,
            datetime.timedelta(0),
            "Period duration must be positive",
            id="zero-duration",
        ),
        pytest.param(
            datetime.datetime(2022, 8, 7, 6, 0, 0),
            None,
            datetime.timedelta(minutes=-30),
            "Period duration must be positive",
            id="negative-duration",
        ),
    ],
)
def test_period_rejects_non_positive_bounds(
    start: datetime.datetime,
    end: datetime.datetime | None,
    duration: datetime.timedelta | None,
    match: str,
) -> None:
    """Period rejects end <= start and non-positive durations per RFC 5545 §3.3.9."""
    with pytest.raises(ValidationError, match=match):
        Period(start=start, end=end, duration=duration)


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        pytest.param(
            "20250501T120000Z/20250501T100000Z",
            "Period end must be later than start",
            id="ics-end-before-start",
        ),
        pytest.param(
            "20250501T100000Z/20250501T100000Z",
            "Period end must be later than start",
            id="ics-end-equal-start",
        ),
        pytest.param(
            "20250501T100000Z/PT0S",
            "Period duration must be positive",
            id="ics-zero-duration",
        ),
        pytest.param(
            "20250501T100000Z/P",
            "Period duration must be positive",
            id="ics-bare-p-duration",
        ),
        pytest.param(
            "20250501T100000Z/-PT30M",
            "Period duration must be positive",
            id="ics-negative-duration",
        ),
    ],
)
def test_period_parse_rejects_non_positive_bounds(raw: str, match: str) -> None:
    """Parsing PERIOD values rejects end <= start and non-positive durations."""
    with pytest.raises(CalendarParseError, match=match):
        FakeModel.model_validate(
            {"example": [ParsedProperty(name="example", value=raw)]}
        )


def test_period_validation_errors() -> None:
    """Test Period validation for missing/conflicting fields and mismatched timezones."""
    tz_ny = zoneinfo.ZoneInfo("America/New_York")
    tz_la = zoneinfo.ZoneInfo("America/Los_Angeles")

    with pytest.raises(
        ValidationError, match="Invalid period missing both end and duration"
    ):
        Period(start=datetime.datetime(2022, 8, 7, 6, 0, 0))

    with pytest.raises(
        ValidationError, match="Invalid period cannot specify both end and duration"
    ):
        Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0),
            end=datetime.datetime(2022, 8, 7, 7, 0, 0),
            duration=datetime.timedelta(hours=1),
        )

    with pytest.raises(
        ValidationError,
        match="Period start and end must both be timezone-aware or both be naive",
    ):
        Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0, tzinfo=tz_ny),
            end=datetime.datetime(2022, 8, 7, 7, 0, 0),
        )

    with pytest.raises(
        ValidationError, match="Period start and end must have the same timezone"
    ):
        Period(
            start=datetime.datetime(2022, 8, 7, 6, 0, 0, tzinfo=tz_ny),
            end=datetime.datetime(2022, 8, 7, 7, 0, 0, tzinfo=tz_la),
        )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param(
            datetime.datetime(
                2022, 8, 7, 6, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/New_York")
            ),
            datetime.datetime(
                2022, 8, 7, 4, 0, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")
            ),
            id="different-iana-zones",
        ),
        pytest.param(
            datetime.datetime(2022, 8, 7, 10, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2022, 8, 7, 6, 0, 0),
            id="utc-vs-naive",
        ),
        pytest.param(
            datetime.datetime(2022, 8, 7, 10, 0, 0, tzinfo=datetime.UTC),
            datetime.datetime(2022, 8, 7, 10, 30, 0, tzinfo=zoneinfo.ZoneInfo("UTC")),
            id="datetime-utc-vs-zoneinfo-utc",
        ),
        pytest.param(
            datetime.datetime(
                2023,
                11,
                5,
                1,
                30,
                0,
                tzinfo=zoneinfo.ZoneInfo("America/New_York"),
                fold=0,
            ),
            datetime.datetime(
                2023,
                11,
                5,
                1,
                30,
                0,
                tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles"),
                fold=1,
            ),
            id="mismatched-zones-with-ambiguous-fold1",
        ),
    ],
)
def test_encode_period_mismatched_timezones(
    start: datetime.datetime, end: datetime.datetime
) -> None:
    """Period encoding rejects mismatched timezones before fold=1 UTC coercion."""
    with pytest.raises(
        ValueError, match="Period start and end have mismatched timezones"
    ):
        Period.__encode_property__(Period.model_construct(start=start, end=end))


def test_period_dst_fallback_disambiguation_end_value_and_encode() -> None:
    """Period disambiguates fall-back end to fold=1, computes elapsed end_value, and encodes."""
    la = zoneinfo.ZoneInfo("America/Los_Angeles")
    period = Period(
        start=datetime.datetime(2023, 11, 5, 1, 45, tzinfo=la, fold=0),
        end=datetime.datetime(2023, 11, 5, 1, 15, tzinfo=la, fold=0),
    )
    assert period.end is not None
    assert period.end.fold == 1
    assert period.end.astimezone(datetime.UTC) - period.start.astimezone(
        datetime.UTC
    ) == datetime.timedelta(minutes=30)

    # Encoding a fall-back fold=0 -> fold=1 period emits matching UTC endpoints
    model = FakeModel(example=period)
    encoded = model.__encode_component_root__()
    assert encoded == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="20231105T084500Z/20231105T091500Z",
            )
        ],
    )

    # Non-ICS model_dump preserves original tzinfo (does not coerce to UTC)
    dumped = period.model_dump()
    assert dumped["start"].tzinfo == la
    assert dumped["end"].tzinfo == la
    assert dumped["end"].fold == 1

    # Encoding a period whose start is ambiguous fold=1 also emits matching UTC endpoints
    start_fold1 = Period(
        start=datetime.datetime(2023, 11, 5, 1, 45, tzinfo=la, fold=1),
        end=datetime.datetime(2023, 11, 5, 2, 15, tzinfo=la, fold=0),
    )
    assert FakeModel(
        example=start_fold1
    ).__encode_component_root__() == ParsedComponent(
        name="FakeModel",
        properties=[
            ParsedProperty(
                name="example",
                value="20231105T094500Z/20231105T101500Z",
            )
        ],
    )

    # Duration-based Period.end_value uses elapsed UTC arithmetic across fall-back
    dur_period = Period(
        start=datetime.datetime(2023, 11, 5, 1, 45, tzinfo=la, fold=0),
        duration=datetime.timedelta(minutes=30),
    )
    assert dur_period.end_value == datetime.datetime(
        2023, 11, 5, 1, 15, tzinfo=la, fold=1
    )
    assert dur_period.end_value.fold == 1


def test_period_model_dump_ics_context_coerces_ambiguous_fold1_to_utc() -> None:
    """ICS-context JSON dump coerces both endpoints to UTC when one is ambiguous fold=1."""
    la = zoneinfo.ZoneInfo("America/Los_Angeles")
    period = Period(
        start=datetime.datetime(2023, 11, 5, 1, 45, tzinfo=la, fold=0),
        end=datetime.datetime(2023, 11, 5, 1, 15, tzinfo=la, fold=0),
    )
    dumped_ics = period.model_dump(mode="json", context={"ics": True})
    assert dumped_ics["start"] == "20231105T084500Z"
    assert dumped_ics["end"] == "20231105T091500Z"


def test_period_nominal_p1d_across_spring_forward() -> None:
    """Period.end_value honors nominal P1D across spring-forward."""
    p_nominal = Period.model_validate(
        Period.__parse_property_value__(
            ParsedProperty(
                name="rdate",
                value="20260308T000000/P1D",
                params=[
                    ParsedPropertyParameter(name="TZID", values=["America/New_York"])
                ],
            )
        )
    )
    assert p_nominal.end_value.isoformat() == "2026-03-09T00:00:00-04:00"


def test_period_floating_pt2h_across_fall_back() -> None:
    """Period.end_value_in resolves floating PT2H across fall-back into fold=1."""
    ny = zoneinfo.ZoneInfo("America/New_York")
    p_floating = Period.model_validate(
        Period.__parse_property_value__(
            ParsedProperty(name="rdate", value="20261101T003000/PT2H")
        )
    )
    resolved = p_floating.end_value_in(ny)
    assert resolved.isoformat() == "2026-11-01T01:30:00-05:00"
    assert resolved.fold == 1
