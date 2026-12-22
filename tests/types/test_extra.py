"""Tests for ExtraProperty encoding and validation."""

from __future__ import annotations

import pytest

from ical.component import ComponentModel
from ical.types import ExtraProperty, ExtraPropertyParameter


class FakeModel(ComponentModel):
    """Model under test."""

    extras: list[ExtraProperty]


def test_extra_property_escapes_newlines_and_strips_control_chars() -> None:
    """Encoding escapes raw newlines and strips RFC 5545 CONTROL characters."""
    model = FakeModel(
        extras=[ExtraProperty(name="X-NOTE", value="line1\r\nline2\nline3\x00")]
    )
    encoded = model.__encode_component_root__()
    assert encoded.properties[0].value == r"line1\nline2\nline3"


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(ExtraProperty(name="X_BAD", value="ok"), id="invalid-prop-name"),
        pytest.param(
            ExtraProperty(
                name="X-OK",
                value="ok",
                params=[ExtraPropertyParameter(name="X_BAD", values=["1"])],
            ),
            id="invalid-param-name",
        ),
    ],
)
def test_extra_property_rejects_invalid_abnf_names(extra: ExtraProperty) -> None:
    """Encoding rejects property or parameter names violating RFC 5545 ABNF."""
    model = FakeModel(extras=[extra])
    with pytest.raises(ValueError, match="Invalid RFC 5545"):
        model.__encode_component_root__()
