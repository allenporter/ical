"""Shared parsing and encoding helpers for URI or base64 binary properties."""

from __future__ import annotations

import base64
import binascii
from typing import Any

from pydantic import BaseModel

from ical.parsing.property import ParsedProperty

from .data_types import encode_model_property_params
from .parsing import parse_parameter_values
from .uri import Uri

_VALUE_FIELDS = frozenset({"uri", "content"})


def _is_binary_base64(values: dict[str, Any]) -> bool:
    """Return True when property parameters indicate base64-encoded binary data."""
    value_type = values.get("VALUE")
    encoding = values.get("ENCODING")
    return (isinstance(value_type, str) and value_type.upper() == "BINARY") or (
        isinstance(encoding, str) and encoding.upper() == "BASE64"
    )


def _decode_base64(value: str, label: str) -> bytes:
    """Decode base64 content after stripping whitespace and restoring padding."""
    clean_value = "".join(value.split())
    if rem := len(clean_value) % 4:
        clean_value += "=" * (4 - rem)
    try:
        return base64.b64decode(clean_value)
    except binascii.Error as err:
        raise ValueError(f"Failed to decode base64 binary {label}: {err}") from err


def encode_base64(content: bytes) -> str:
    """Encode binary bytes as an ASCII base64 string."""
    return base64.b64encode(content).decode("ascii")


def parse_binary_or_uri(cls: type[BaseModel], values: Any) -> Any:
    """Parse parameters and decode the raw value as binary data or a URI."""
    if not isinstance(values, dict):
        return values

    values = parse_parameter_values(cls, values)
    value = values.pop("value", None)
    if (
        value is not None
        and values.get("uri") is None
        and values.get("content") is None
    ):
        if _is_binary_base64(values):
            values["content"] = _decode_base64(value, cls.__name__.lower())
        else:
            values["uri"] = value
    return values


def encode_binary_or_uri(
    model: BaseModel,
    *,
    content: bytes | None,
    uri: Uri | None,
    emit_value_uri: bool,
) -> ParsedProperty:
    """Encode a URI or base64 binary property model into a ParsedProperty."""
    overrides: dict[str, str] | None = None
    if content is not None:
        encoded_value = encode_base64(content)
        # encode_model_property_params only emits overrides for declared field
        # aliases, so callers must declare VALUE and ENCODING fields.
        overrides = {"VALUE": "BINARY", "ENCODING": "BASE64"}
    elif uri is not None:
        encoded_value = str(uri)
        if emit_value_uri:
            overrides = {"VALUE": "URI"}
    else:
        encoded_value = ""

    return ParsedProperty(
        name="",
        value=encoded_value,
        params=encode_model_property_params(
            model, exclude=_VALUE_FIELDS, overrides=overrides
        ),
    )
