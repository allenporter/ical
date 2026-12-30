"""Library for parsing rfc5545 types."""

from __future__ import annotations

import logging
import re
from types import UnionType
from typing import Annotated, Any, Union, get_args, get_origin

from pydantic import BaseModel, BeforeValidator
from pydantic.fields import FieldInfo

from ical.parsing.property import ParsedProperty
from ical.types.data_types import get_field_type_info

_LOGGER = logging.getLogger(__name__)

# RFC 9073 §5.1 ORDER: positive RFC 5545 §3.3.8 32-bit signed integer (>= 1).
ATTR_ORDER = "ORDER"
_ORDER_INT_RE = re.compile(r"^\+?[0-9]+$")
MAX_RFC5545_INT = 2147483647


def parse_order_param(raw: str) -> int | None:
    """Parse an RFC 9073 §5.1 ORDER integer (`1..2147483647`), or return None if invalid."""
    if _ORDER_INT_RE.fullmatch(raw) and 1 <= (value := int(raw)) <= MAX_RFC5545_INT:
        return value
    return None


def _validate_order_param(value: Any) -> int:
    """Validate an RFC 9073 §5.1 ORDER value (`1..2147483647`), rejecting bool/float."""
    if not isinstance(value, bool):
        if isinstance(value, int) and 1 <= value <= MAX_RFC5545_INT:
            return value
        if isinstance(value, str) and (parsed := parse_order_param(value)) is not None:
            return parsed
    raise ValueError(f"ORDER must be an integer in 1..{MAX_RFC5545_INT}, got {value!r}")


OrderParam = Annotated[int, BeforeValidator(_validate_order_param)]


def order_sort_key(prop: ParsedProperty) -> tuple[int, int]:
    """Return a sort key for RFC 9073 §5.1 ORDER (1 first, absent last)."""
    if (
        (param := prop.get_parameter(ATTR_ORDER)) is not None
        and len(param.values) == 1
        and (order := parse_order_param(param.values[0])) is not None
    ):
        return (0, order)
    return (1, 0)


def sort_properties_by_order(props: list[ParsedProperty]) -> None:
    """Stable-sort a repeated property list in place by RFC 9073 §5.1 ORDER."""
    if len(props) > 1 and any(
        prop.params and prop.get_parameter(ATTR_ORDER) is not None for prop in props
    ):
        props.sort(key=order_sort_key)


# Standard RFC parameters that MUST occur at most once with a single value
# (RFC 5545 §3.2, RFC 6638 §7, RFC 7986 §6, RFC 8607 §4, RFC 9073 §5, RFC 9253 §6).
SINGLE_VALUE_STANDARD_PARAMS = frozenset(
    {
        "ALTREP",
        "CN",
        "CUTYPE",
        "DERIVED",
        "DIR",
        "EMAIL",
        "ENCODING",
        "FBTYPE",
        "FILENAME",
        "FMTTYPE",
        "GAP",
        "LABEL",
        "LANGUAGE",
        "LINKREL",
        "MANAGED-ID",
        "ORDER",
        "PARTSTAT",
        "RANGE",
        "RELATED",
        "RELTYPE",
        "ROLE",
        "RSVP",
        "SCHEDULE-AGENT",
        "SCHEDULE-FORCE-SEND",
        "SCHEDULE-STATUS",
        "SCHEMA",
        "SENT-BY",
        "SIZE",
        "TZID",
        "VALUE",
    }
)

# Standard RFC parameters that MUST occur at most once, but accept comma-separated
# multi-value lists within that single occurrence.
MULTI_VALUE_STANDARD_PARAMS = frozenset(
    {
        "DELEGATED-FROM",
        "DELEGATED-TO",
        "DISPLAY",
        "FEATURE",
        "MEMBER",
    }
)


def validate_standard_params(prop: ParsedProperty) -> None:
    """Validate occurrence, value cardinality, and value syntax for standard RFC parameters.

    Leaves `X-*` and unrecognized `iana-param` parameters unconstrained so
    extension parameters may repeat per RFC 5545 §3.2.
    """
    if not prop.params:
        return
    seen: set[str] = set()
    for param in prop.params:
        param_name = param.name.upper()
        is_single = param_name in SINGLE_VALUE_STANDARD_PARAMS
        if not is_single and param_name not in MULTI_VALUE_STANDARD_PARAMS:
            continue
        if param_name in seen:
            raise ValueError(f"Parameter '{param_name}' must not occur more than once")
        if is_single and len(param.values) != 1:
            raise ValueError(f"Parameter '{param_name}' must have a single value")
        if param_name == "ORDER":
            raw_order = param.values[0]
            if parse_order_param(raw_order) is None:
                raise ValueError(
                    f"Parameter 'ORDER' must be a 32-bit integer in 1..{MAX_RFC5545_INT}, "
                    f"got {raw_order!r}"
                )
        elif param_name == "DERIVED":
            raw_derived = param.values[0]
            if raw_derived.upper() not in ("TRUE", "FALSE"):
                raise ValueError(
                    f"Parameter 'DERIVED' must be TRUE or FALSE, got {raw_derived!r}"
                )
        seen.add(param_name)


def _param_fields(cls: type[BaseModel]) -> dict[str, tuple[str, FieldInfo]]:
    """Map uppercase RFC parameter aliases to `(alias, FieldInfo)`.

    Only parameter aliases are indexed (excluding Python field names and
    `alias="value"`, which models use for the property content itself) so
    case-insensitive parameter lookups (e.g. lowercase `value=URI`) populate
    the canonical alias without overwriting the property's content value.
    """
    return {
        model_field.alias.upper(): (model_field.alias, model_field)
        for model_field in cls.model_fields.values()
        if model_field.alias is not None and model_field.alias != "value"
    }


def parse_parameter_values(
    cls: type[BaseModel], values: dict[str, Any]
) -> dict[str, Any]:
    """Convert property parameters to pydantic fields."""
    _LOGGER.debug("parse_parameter_values=%s", values)
    if not isinstance(values, dict):
        return values
    if params := values.get("params"):
        param_fields = _param_fields(cls)
        seen_params: set[str] = set()
        for param in params:
            param_name = param["name"].upper()
            if not (entry := param_fields.get(param_name)):
                continue
            alias, field = entry
            if param_name in seen_params:
                raise ValueError(
                    f"Parameter {param_name} must not occur more than once"
                )
            seen_params.add(param_name)
            type_info = get_field_type_info(field.annotation)
            if type_info.is_repeated:
                values[alias] = param["values"]
            elif len(param["values"]) > 1:
                if get_origin(type_info.annotation) in (Union, UnionType) and any(
                    get_origin(arg) is list for arg in get_args(type_info.annotation)
                ):
                    values[alias] = param["values"]
                else:
                    raise ValueError("Unexpected repeated property parameter")
            else:
                values[alias] = param["values"][0]
    return values
