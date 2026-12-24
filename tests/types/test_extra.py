"""Tests for ExtraProperty and ExtraComponent encoding and validation."""

from __future__ import annotations

import pytest
from pydantic import Field

from ical.component import ComponentModel
from ical.types import ExtraComponent, ExtraProperty, ExtraPropertyParameter


class FakeModel(ComponentModel):
    """Model under test."""

    extras: list[ExtraProperty] = Field(default_factory=list)
    extra_components: list[ExtraComponent] = Field(default_factory=list)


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


def test_extra_component_encodes_nested_and_sanitizes_properties() -> None:
    """Encoding ExtraComponent preserves nesting and sanitizes property values."""
    model = FakeModel(
        extra_components=[
            ExtraComponent(
                name="vavailability",
                properties=[
                    ExtraProperty(name="X-NOTE", value="line1\r\nline2\nline3\x00")
                ],
                components=[
                    ExtraComponent(
                        name="available",
                        properties=[ExtraProperty(name="uid", value="avail-1")],
                    )
                ],
            )
        ]
    )
    encoded = model.__encode_component_root__()
    assert len(encoded.components) == 1
    comp = encoded.components[0]
    assert comp.name == "vavailability"
    assert comp.properties[0].value == r"line1\nline2\nline3"
    assert len(comp.components) == 1
    assert comp.components[0].name == "available"
    assert comp.components[0].properties[0].value == "avail-1"


@pytest.mark.parametrize(
    "component",
    [
        pytest.param(ExtraComponent(name="V_BAD"), id="invalid-component-name"),
        pytest.param(
            ExtraComponent(name="VPOLL", components=[ExtraComponent(name="SUB_BAD")]),
            id="invalid-nested-component-name",
        ),
    ],
)
def test_extra_component_rejects_invalid_abnf_names(component: ExtraComponent) -> None:
    """Encoding rejects ExtraComponent names violating RFC 5545 ABNF."""
    model = FakeModel(extra_components=[component])
    with pytest.raises(ValueError, match="Invalid RFC 5545"):
        model.__encode_component_root__()
