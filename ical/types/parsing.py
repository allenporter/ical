"""Library for parsing rfc5545 types."""

from __future__ import annotations

import logging
from types import UnionType
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel
from pydantic.fields import FieldInfo

from ical.types.data_types import get_field_type_info

_LOGGER = logging.getLogger(__name__)


def _all_fields(cls: type[BaseModel]) -> dict[str, FieldInfo]:
    all_fields: dict[str, FieldInfo] = {}
    for name, model_field in cls.model_fields.items():
        all_fields[name] = model_field
        if model_field.alias is not None:
            all_fields[model_field.alias] = model_field
    return all_fields


def parse_parameter_values(
    cls: type[BaseModel], values: dict[str, Any]
) -> dict[str, Any]:
    """Convert property parameters to pydantic fields."""
    _LOGGER.debug("parse_parameter_values=%s", values)
    if not isinstance(values, dict):
        return values
    if params := values.get("params"):
        all_fields = _all_fields(cls)
        seen_params: set[str] = set()
        for param in params:
            if not (field := all_fields.get(param["name"])):
                continue
            param_name = param["name"].upper()
            if param_name in seen_params:
                raise ValueError(
                    f"Parameter {param_name} must not occur more than once"
                )
            seen_params.add(param_name)
            type_info = get_field_type_info(field.annotation)
            if type_info.is_repeated:
                values[param["name"]] = param["values"]
            elif len(param["values"]) > 1:
                if get_origin(type_info.annotation) in (Union, UnionType) and any(
                    get_origin(arg) is list for arg in get_args(type_info.annotation)
                ):
                    values[param["name"]] = param["values"]
                else:
                    raise ValueError("Unexpected repeated property parameter")
            else:
                values[param["name"]] = param["values"][0]
    return values
