"""Tests for shared pytest configuration and Hypothesis profile."""

from collections.abc import Generator

from hypothesis import given, settings, strategies as st
import pytest

from .conftest import register_hypothesis_profile


@pytest.fixture
def restore_hypothesis_profile() -> Generator[None, None, None]:
    """Restore the active Hypothesis profile after tests that modify it."""
    previous_profile = settings.get_current_profile_name()
    previous_settings = settings.get_profile(previous_profile)
    yield
    settings.register_profile(previous_profile, parent=previous_settings)
    settings.load_profile(previous_profile)


def test_ci_profile_active_by_default() -> None:
    """The deterministic CI Hypothesis profile is loaded by default."""
    active = settings()
    assert settings.get_current_profile_name() == "ci"
    assert active.derandomize is True
    assert active.deadline is None


def test_ci_profile_default_max_examples(
    monkeypatch: pytest.MonkeyPatch,
    restore_hypothesis_profile: None,
) -> None:
    """The CI profile defaults to 100 examples when exhaustive mode is unset."""
    monkeypatch.delenv("ICAL_EXHAUSTIVE_SPEC", raising=False)
    register_hypothesis_profile()
    active = settings()
    assert settings.get_current_profile_name() == "ci"
    assert active.derandomize is True
    assert active.deadline is None
    assert active.max_examples == 100


def test_ci_profile_exhaustive_max_examples(
    monkeypatch: pytest.MonkeyPatch,
    restore_hypothesis_profile: None,
) -> None:
    """The CI profile uses 500 examples when ICAL_EXHAUSTIVE_SPEC=1."""
    monkeypatch.setenv("ICAL_EXHAUSTIVE_SPEC", "1")
    register_hypothesis_profile()
    active = settings()
    assert settings.get_current_profile_name() == "ci"
    assert active.derandomize is True
    assert active.deadline is None
    assert active.max_examples == 500


@given(value=st.integers())
def test_hypothesis_smoke(value: int) -> None:
    """Verify Hypothesis executes cleanly under the loaded CI profile."""
    assert value + 0 == value
