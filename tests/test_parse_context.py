"""Tests for scoped ParseContext and CompatOptions."""

import dataclasses
import datetime
import pytest

from ical.parse_context import (
    CompatOptions,
    allow_partial_parse,
    get_parse_context,
    with_compat_options,
    with_timezones,
)


def test_default_parse_context_disables_all_compat_options() -> None:
    """Default ParseContext has all compatibility flags disabled."""
    ctx = get_parse_context()
    assert ctx.compat == CompatOptions()
    assert not ctx.compat.allow_invalid_dates
    assert not ctx.compat.extended_timezones
    assert not ctx.compat.exchange_midnight_recurrence_id


@pytest.mark.parametrize(
    "flag_name",
    [field.name for field in dataclasses.fields(CompatOptions)],
)
def test_compat_options_merge_enables_each_flag(flag_name: str) -> None:
    """merge() preserves each compatibility flag whether set on left or right."""
    enabled = CompatOptions(**{flag_name: True})
    default = CompatOptions()
    assert enabled.merge(default) == enabled
    assert default.merge(enabled) == enabled
    assert enabled.merge(enabled) == enabled


def test_compat_options_merge_combines_disjoint_flags() -> None:
    """merge() unions flags enabled across both operands."""
    field_names = [field.name for field in dataclasses.fields(CompatOptions)]
    first = CompatOptions(**dict.fromkeys(field_names[::2], True))
    second = CompatOptions(**dict.fromkeys(field_names[1::2], True))
    all_enabled = CompatOptions(**dict.fromkeys(field_names, True))
    assert first.merge(second) == all_enabled
    assert second.merge(first) == all_enabled


def test_with_compat_options_composes_and_resets() -> None:
    """Nested with_compat_options blocks merge flags and restore prior state on exit."""
    with with_compat_options(CompatOptions(allow_invalid_dates=True)) as outer:
        assert outer.compat.allow_invalid_dates
        assert not outer.compat.duration
        assert get_parse_context() is outer

        with with_compat_options(CompatOptions(duration=True)) as inner:
            assert inner.compat.allow_invalid_dates
            assert inner.compat.duration
            assert get_parse_context() is inner

        assert get_parse_context().compat.allow_invalid_dates
        assert not get_parse_context().compat.duration

    assert get_parse_context().compat == CompatOptions()


def test_with_compat_options_resets_on_exception() -> None:
    """Exiting with_compat_options via an exception still restores the prior context."""
    with (
        pytest.raises(RuntimeError, match="boom"),
        with_compat_options(CompatOptions(same_day_dtend=True)),
    ):
        assert get_parse_context().compat.same_day_dtend
        raise RuntimeError("boom")

    assert not get_parse_context().compat.same_day_dtend


def test_with_timezones_preserves_compat_and_resets() -> None:
    """with_timezones exposes tzinfos/default_tzinfo without clobbering compat flags."""
    tz = datetime.timezone(datetime.timedelta(hours=-5))
    with with_compat_options(CompatOptions(duration=True)):
        with with_timezones({"Custom/TZ": tz}, default_tzinfo=tz) as ctx:
            assert ctx.compat.duration
            assert ctx.tzinfos["Custom/TZ"] is tz
            assert ctx.default_tzinfo is tz
            assert get_parse_context() is ctx

        after = get_parse_context()
        assert after.compat.duration
        assert after.tzinfos == {}
        assert after.default_tzinfo is None


def test_allow_partial_parse_composes_and_resets() -> None:
    """allow_partial_parse defaults to False, composes with compat, and resets."""
    assert not get_parse_context().skip_invalid_components
    with with_compat_options(CompatOptions(duration=True)):
        with allow_partial_parse() as ctx:
            assert ctx.skip_invalid_components
            assert ctx.compat.duration
            assert get_parse_context() is ctx

        assert not get_parse_context().skip_invalid_components
        assert get_parse_context().compat.duration
