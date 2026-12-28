"""Tests for scoped ParseContext and CompatOptions."""

import dataclasses
import datetime
import pytest

from ical.parse_context import (
    CompatOptions,
    allow_partial_parse,
    get_parse_context,
    retain_raw_properties,
    with_compat_options,
    with_timezones,
)


def test_default_parse_context_compat_defaults() -> None:
    """Default ParseContext resolves all compatibility flags to their defaults."""
    ctx = get_parse_context()
    assert ctx.compat == CompatOptions.defaults()
    assert ctx.compat.allow_missing_uid is True
    assert ctx.compat.allow_lenient_stream is True
    assert ctx.compat.allow_missing_vtimezone is True
    assert ctx.compat.allow_invalid_text_escapes is True
    assert all(
        getattr(ctx.compat, f.name) is False
        for f in dataclasses.fields(CompatOptions)
        if f.name
        not in (
            "allow_missing_uid",
            "allow_lenient_stream",
            "allow_missing_vtimezone",
            "allow_invalid_text_escapes",
        )
    )


def test_parse_context_is_frozen() -> None:
    """ParseContext is immutable."""
    ctx = get_parse_context()
    frozen_attr = "skip_invalid_components"
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(ctx, frozen_attr, True)


def test_compat_options_strict_disables_every_flag() -> None:
    """CompatOptions.strict() sets every flag to False and overrides outer compat scopes."""
    strict = CompatOptions.strict()
    assert all(
        getattr(strict, f.name) is False for f in dataclasses.fields(CompatOptions)
    )
    with with_compat_options(CompatOptions(duration=True, allow_invalid_dates=True)):
        with with_compat_options(CompatOptions.strict()) as ctx:
            assert ctx.compat == strict
        assert get_parse_context().compat.duration is True
        assert get_parse_context().compat.allow_lenient_stream is True
    assert get_parse_context().compat == CompatOptions.defaults()


@pytest.mark.parametrize(
    "flag_name",
    [field.name for field in dataclasses.fields(CompatOptions)],
)
def test_compat_options_merge_overrides_and_inherits(flag_name: str) -> None:
    """merge() applies non-None overrides from other and inherits None fields."""
    enabled = CompatOptions(**{flag_name: True})
    disabled = CompatOptions(**{flag_name: False})
    unset = CompatOptions()
    assert enabled.merge(unset) == enabled
    assert unset.merge(enabled) == enabled
    assert disabled.merge(unset) == disabled
    assert unset.merge(disabled) == disabled
    assert enabled.merge(disabled) == disabled
    assert disabled.merge(enabled) == enabled


def test_compat_options_merge_combines_disjoint_flags() -> None:
    """merge() combines disjoint non-None flags across both operands."""
    field_names = [field.name for field in dataclasses.fields(CompatOptions)]
    first = CompatOptions(**dict.fromkeys(field_names[::2], True))
    second = CompatOptions(**dict.fromkeys(field_names[1::2], True))
    all_enabled = CompatOptions(**dict.fromkeys(field_names, True))
    assert first.merge(second) == all_enabled
    assert second.merge(first) == all_enabled


def test_with_compat_options_composes_and_resets() -> None:
    """Nested with_compat_options blocks override specified flags and restore on exit."""
    with with_compat_options(CompatOptions(allow_invalid_dates=True)) as outer:
        assert outer.compat.allow_invalid_dates is True
        assert outer.compat.duration is False
        assert get_parse_context() is outer

        with with_compat_options(CompatOptions(duration=True)) as inner:
            assert inner.compat.allow_invalid_dates is True
            assert inner.compat.duration is True
            assert get_parse_context() is inner

        assert get_parse_context().compat.allow_invalid_dates is True
        assert get_parse_context().compat.duration is False

    assert get_parse_context().compat == CompatOptions.defaults()


def test_with_compat_options_explicit_false_overrides_outer_true() -> None:
    """An inner scope can explicitly disable a flag enabled in an outer scope."""
    with with_compat_options(CompatOptions(duration=True, same_day_dtend=True)):
        with with_compat_options(CompatOptions(duration=False)) as inner:
            assert inner.compat.duration is False
            assert inner.compat.same_day_dtend is True

            # Unspecified (None) fields in deeper scopes inherit the explicit False.
            with with_compat_options(CompatOptions(allow_invalid_dates=True)) as deeper:
                assert deeper.compat.duration is False
                assert deeper.compat.same_day_dtend is True
                assert deeper.compat.allow_invalid_dates is True

        assert get_parse_context().compat.duration is True
        assert get_parse_context().compat.same_day_dtend is True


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


def test_retain_raw_properties_composes_and_resets() -> None:
    """retain_raw_properties defaults to False, composes with other options, and resets."""
    assert not get_parse_context().retain_raw_properties
    with with_compat_options(CompatOptions(duration=True)), allow_partial_parse():
        with retain_raw_properties() as ctx:
            assert ctx.retain_raw_properties
            assert ctx.skip_invalid_components
            assert ctx.compat.duration
            assert get_parse_context() is ctx

        assert not get_parse_context().retain_raw_properties
        assert get_parse_context().skip_invalid_components
        assert get_parse_context().compat.duration


def test_retain_raw_properties_resets_on_exception() -> None:
    """Exiting retain_raw_properties via an exception still restores the prior context."""
    with pytest.raises(RuntimeError, match="boom"), retain_raw_properties():
        assert get_parse_context().retain_raw_properties
        raise RuntimeError("boom")

    assert not get_parse_context().retain_raw_properties


def test_allow_missing_uid_false_composes_and_resets() -> None:
    """allow_missing_uid=False composes with other scopes and restores True on exit."""
    tz = datetime.timezone(datetime.timedelta(hours=-5))
    assert get_parse_context().compat.allow_missing_uid is True
    with with_compat_options(CompatOptions(duration=True)), allow_partial_parse():
        with with_compat_options(CompatOptions(allow_missing_uid=False)) as ctx:
            assert ctx.compat.allow_missing_uid is False
            assert ctx.compat.duration is True
            assert ctx.skip_invalid_components
            assert get_parse_context() is ctx
            with with_compat_options(CompatOptions(same_day_dtend=True)) as inner:
                assert inner.compat.allow_missing_uid is False
                assert inner.compat.same_day_dtend is True
            with with_compat_options(
                CompatOptions(allow_missing_uid=True)
            ) as re_enabled:
                assert re_enabled.compat.allow_missing_uid is True
            with with_timezones({"Custom/TZ": tz}, default_tzinfo=tz) as tz_ctx:
                assert tz_ctx.compat.allow_missing_uid is False
                assert tz_ctx.tzinfos["Custom/TZ"] is tz

        after = get_parse_context()
        assert after.compat.allow_missing_uid is True
        assert after.compat.duration is True
        assert after.skip_invalid_components


def test_allow_missing_uid_false_resets_on_exception() -> None:
    """Exiting allow_missing_uid=False via an exception still restores True."""
    with (
        pytest.raises(RuntimeError, match="boom"),
        with_compat_options(CompatOptions(allow_missing_uid=False)),
    ):
        assert get_parse_context().compat.allow_missing_uid is False
        raise RuntimeError("boom")

    assert get_parse_context().compat.allow_missing_uid is True
