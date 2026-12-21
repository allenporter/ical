"""Tests for scoped ParseContext and CompatOptions."""

from dataclasses import replace

import pytest

from ical.parse_context import CompatOptions, get_parse_context, with_compat_options


def test_default_parse_context_disables_all_compat_options() -> None:
    """Default ParseContext has all compatibility flags disabled."""
    ctx = get_parse_context()
    assert ctx.compat == CompatOptions()
    assert not ctx.compat.allow_invalid_dates
    assert not ctx.compat.extended_timezones


def test_with_compat_options_composes_and_resets() -> None:
    """Nested with_compat_options blocks apply CompatOptions and restore prior state on exit."""
    with with_compat_options(CompatOptions(allow_invalid_dates=True)) as outer:
        assert outer.compat.allow_invalid_dates
        assert not outer.compat.duration
        assert get_parse_context() is outer

        with with_compat_options(replace(outer.compat, duration=True)) as inner:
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
