"""Library for parsing and encoding rfc5545 types."""

from __future__ import annotations

import copy
import enum
import logging
from functools import cache, reduce
import operator
from collections.abc import Callable, Collection, Mapping
from types import NoneType, UnionType
import dataclasses
from typing import (
    Annotated,
    Any,
    Self,
    TypeVar,
    Union,
    get_args,
    get_origin,
)

from pydantic import (
    BaseModel,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SerializationInfo,
    model_validator,
)
from pydantic.fields import FieldInfo

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter
from ical.exceptions import ParameterValueError

_LOGGER = logging.getLogger(__name__)

T_TYPE = TypeVar("T_TYPE", bound=type)


@dataclasses.dataclass
class FieldTypeInfo:
    """Information about a field type."""

    annotation: Any
    """The base type of the field (e.g. without Optional or list)."""

    is_repeated: bool = False
    """Whether the field is a list."""

    is_optional: bool = False
    """Whether the field is Optional."""


@dataclasses.dataclass(frozen=True, slots=True)
class PropertySpec:
    """Declarative wire-level parse and encode rules for a component field."""

    explicit_value_type: str | None = None
    """Required single-occurrence `VALUE` parameter type enforced on parse and emitted on serialization (e.g. `DURATION`)."""

    allowed_value_type: str | None = None
    """Optional `VALUE` parameter type that, when present on parse, must match case-insensitively without being required or emitted."""

    distinct_param: str | None = None
    """Parameter name whose values must be distinct across repeated properties."""


def get_property_spec(field: FieldInfo) -> PropertySpec | None:
    """Return the `PropertySpec` attached to a model field, if any."""
    for meta in field.metadata:
        if isinstance(meta, PropertySpec):
            return meta
    return None


def _validate_explicit_value_type(
    name: str, items: list[ParsedProperty], expected_value_type: str
) -> None:
    """Require an explicit single-occurrence VALUE=<type> parameter on each property."""
    expected = expected_value_type.upper()
    for prop in items:
        value_params = [
            param for param in (prop.params or ()) if param.name.upper() == "VALUE"
        ]
        if len(value_params) != 1:
            raise ValueError(
                f"{name.upper()} must specify VALUE={expected} exactly once"
            )
        values = value_params[0].values
        if len(values) != 1 or values[0].upper() != expected:
            raise ValueError(f"{name.upper()} must specify VALUE={expected}")


def _validate_allowed_value_type(
    name: str, items: list[ParsedProperty], expected_value_type: str
) -> None:
    """Reject explicit VALUE parameters that do not match the expected value type."""
    expected = expected_value_type.upper()
    for prop in items:
        if (
            raw_value := prop.get_parameter_value("VALUE")
        ) is not None and raw_value.upper() != expected:
            raise ValueError(
                f"{name.upper()} must have VALUE={expected}, got {raw_value!r}"
            )


def _validate_distinct_param(
    name: str, items: list[ParsedProperty], param_name: str
) -> None:
    """Reject repeated properties that share a case-insensitive parameter value."""
    seen: set[str | None] = set()
    for prop in items:
        val = prop.get_parameter_value(param_name)
        key = val.casefold() if val is not None else None
        if key in seen:
            raise ValueError(
                f"Multiple {name.upper()} properties must have distinct {param_name.upper()} values"
            )
        seen.add(key)


# Repeated values can either be specified as multiple separate values, but
# also some values support repeated values within a single value with a
# comma delimiter, listed here.
EXPAND_REPEATED_VALUES = {
    "categories",
    "exdate",
    "rdate",
    "resources",
    "freebusy",
}


class Registry:
    """Registry of data types."""

    def __init__(
        self,
    ) -> None:
        """Initialize Registry."""
        self._parse_property_value: dict[type, Callable[[ParsedProperty], Any]] = {}
        self._parse_parameter_by_name: dict[str, Callable[[ParsedProperty], Any]] = {}
        self._encode_property: dict[type, Callable[[Any], ParsedProperty | None]] = {}
        self._encode_property_json: dict[
            type, Callable[[Any], str | dict[str, str]]
        ] = {}
        self._disable_value_param: set[type] = set()
        self._parse_order: dict[type, int] = {}

    def get_ordered_field_types(self, field_type: type[Any] | UnionType) -> list[type]:
        """Return type to attempt for encoding/decoding based on the field type."""
        type_info = get_field_type_info(field_type)
        if get_origin(type_info.annotation) in (Union, UnionType):
            if not (args := get_args(type_info.annotation)):
                raise ValueError(f"Unable to determine args of type: {field_type}")

            # get_args does not have a deterministic order, so use the order supplied
            # in the registry. Ignore None as its not a parseable type.
            sortable_args = [
                (self._parse_order.get(arg, 0), arg)
                for arg in args
                if arg is not type(None)
            ]
            sortable_args.sort(reverse=True)
            return [arg for (order, arg) in sortable_args]
        return [type_info.annotation]

    def parse_property(self, field_type: type, prop: ParsedProperty) -> Any:
        """Parse an individual field value from a ParsedProperty as the specified types."""
        field_types = self.get_ordered_field_types(field_type)
        _LOGGER.debug(
            "Parsing field '%s' with value '%s' as types %s",
            prop.name,
            prop.value,
            field_types,
        )
        errors = []
        for sub_type in field_types:
            try:
                return self._parse_single_property(sub_type, prop)
            except ParameterValueError as err:
                _LOGGER.debug("Invalid property value of type %s: %s", sub_type, err)
                raise err
            except ValueError as err:
                _LOGGER.debug(
                    "Unable to parse property value as type %s: %s", sub_type, err
                )
                errors.append(str(err))
        err_msg = (
            "; ".join(errors) if len(errors) > 1 else (errors[0] if errors else "")
        )
        raise ValueError(
            f"Failed to validate '{prop.value}' as {' or '.join(sub_type.__name__ for sub_type in field_types)}: {err_msg}"
        )

    def _parse_single_property(self, field_type: type, prop: ParsedProperty) -> Any:
        """Parse an individual field as a single type."""
        if (
            value_type := prop.get_parameter_value("VALUE")
        ) and field_type not in self._disable_value_param:
            # Property parameter specified a strong type
            if func := self._parse_parameter_by_name.get(value_type.upper()):
                _LOGGER.debug("Parsing %s as value type '%s'", prop.name, value_type)
                return func(prop)

            # Graceful degradation: fall back to TEXT parsing for unknown VALUE types
            _LOGGER.debug(
                "Property '%s' has unsupported VALUE type '%s', falling back to TEXT",
                prop.name,
                value_type,
            )
            # We assume TextEncoder is already registered in Registry
            if func := self._parse_parameter_by_name.get("TEXT"):
                return func(prop)

        if decoder := self._parse_property_value.get(field_type):
            _LOGGER.debug("Decoding '%s' as type '%s'", prop.name, field_type)
            return decoder(prop)

        _LOGGER.debug("Using '%s' bare property value '%s'", prop.name, prop.value)
        return prop.value

    def encode_property(
        self, key: str, field_type: type[Any] | UnionType, value: Any
    ) -> ParsedProperty:
        """Encode an individual property for the specified field."""
        # A property field may have multiple possible types, like for
        # a Union. Try registered encoders first and only fall back to raw
        # conversion when no encoder handles the value.
        errors: list[str] = []
        prop: ParsedProperty | None = None
        has_fallback_type = False
        for sub_type in self.get_ordered_field_types(field_type):
            if encoder := self._encode_property.get(sub_type):
                try:
                    if prop := encoder(value):
                        break
                except ValueError as err:
                    _LOGGER.debug(
                        "Encoding failed for property type %s: %s", sub_type, err
                    )
                    errors.append(str(err))
                    continue
            elif value is not None and isinstance(value, sub_type):
                has_fallback_type = True

        if prop is None and has_fallback_type and value is not None:
            prop = ParsedProperty(
                name=key,
                value=str(value.value) if isinstance(value, enum.Enum) else str(value),
            )

        if prop is None:
            raise ValueError(f"Unable to encode property: {value}, errors: {errors}")

        if not prop.name:
            prop.name = key

        return prop

    def parse_field(
        self,
        field: FieldInfo,
        name: str,
        items: list[ParsedProperty],
    ) -> Any:
        """Parse a list of ParsedProperty items for a specific model field."""
        type_info = get_field_type_info(field.annotation)
        if not type_info.annotation:
            raise ValueError(f"Unable to determine field type for field: {name}")
        if len(items) > 1 and not type_info.is_repeated:
            raise ValueError(f"Expected one value for field: {name}")

        if (spec := get_property_spec(field)) is not None:
            if spec.explicit_value_type is not None:
                _validate_explicit_value_type(name, items, spec.explicit_value_type)
            if spec.allowed_value_type is not None:
                _validate_allowed_value_type(name, items, spec.allowed_value_type)
            if spec.distinct_param is not None and len(items) > 1:
                _validate_distinct_param(name, items, spec.distinct_param)

        items = expand_property_items(name, items)

        validated = [
            parsed
            for prop in items
            if (parsed := self.parse_property(type_info.annotation, prop))
            is not IGNORED_PROPERTY
        ]
        return (
            validated
            if type_info.is_repeated
            else (validated[0] if validated else None)
        )

    def register(
        self,
        name: str | None = None,
        disable_value_param: bool = False,
        parse_order: int | None = None,
    ) -> Callable[[T_TYPE], T_TYPE]:
        """Return decorator to register a type.

        The name when specified is the Property Data Type value name.
        """

        def decorator(func: T_TYPE) -> T_TYPE:
            """Register decorated function."""
            data_type = func
            if data_type_func := getattr(func, "__property_type__", None):
                data_type = data_type_func()
            if parse_property_value := getattr(func, "__parse_property_value__", None):
                self._parse_property_value[data_type] = parse_property_value
                if name:
                    self._parse_parameter_by_name[name] = parse_property_value
            if encode_property := getattr(func, "__encode_property__", None):
                self._encode_property[data_type] = encode_property
            if encode_property_json := getattr(func, "__encode_property_json__", None):
                self._encode_property_json[data_type] = encode_property_json
            if disable_value_param:
                self._disable_value_param.add(data_type)
            if parse_order:
                self._parse_order[data_type] = parse_order
            return func

        return decorator

    @property
    def encode_property_json(self) -> dict[type, Callable[[Any], str | dict[str, str]]]:
        """Registry of encoders run during pydantic json serialization."""
        return self._encode_property_json


DATA_TYPE: Registry = Registry()
# Sentinel returned by a type's __parse_property_value__ to ignore an
# unrecognized future VALUE type (e.g. RFC 9073 Section 6.5 STYLED-DESCRIPTION).
IGNORED_PROPERTY: Any = object()

CROSS_PROPERTY_PARAMS = frozenset({"LABEL", "ORDER", "DERIVED"})


class PropertyModel(BaseModel):
    """Base class for structured iCalendar property models.

    Preserves unmodeled cross-property parameters (`LABEL`, `ORDER`, `DERIVED`)
    and `X-*` extension parameters on each property instance across round-trips
    and list mutations.
    """

    _extra_params: list[ParsedPropertyParameter] = PrivateAttr(default_factory=list)

    def __eq__(self, other: Any) -> bool:
        """Compare modeled fields, ignoring round-trip-only `_extra_params`."""
        if not isinstance(other, PropertyModel):
            return super().__eq__(other)
        return (
            self.__class__ is other.__class__
            and (self.__pydantic_extra__ or {}) == (other.__pydantic_extra__ or {})
            and self.__dict__ == other.__dict__
        )

    @classmethod
    @cache
    def _modeled_param_names(cls) -> frozenset[str]:
        """Return uppercase RFC parameter names modeled directly on `cls`."""
        return frozenset(
            (field.alias or name).upper() for name, field in cls.model_fields.items()
        )

    @model_validator(mode="wrap")
    @classmethod
    def _capture_extra_params(
        cls, values: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        """Capture unmodeled X-* and cross-property parameters on this instance."""
        extra: list[ParsedPropertyParameter] = []
        if isinstance(values, dict) and (raw_params := values.get("params")):
            modeled = cls._modeled_param_names()
            for param in raw_params:
                name = param["name"]
                upper = name.upper()
                if upper in modeled:
                    continue
                if name.startswith(("X-", "x-")) or upper in CROSS_PROPERTY_PARAMS:
                    extra.append(
                        ParsedPropertyParameter(name=name, values=list(param["values"]))
                    )
        instance = handler(values)
        if extra:
            instance._extra_params = extra
        return instance


def encode_model_property_params(
    model: BaseModel,
    *,
    exclude: Collection[str] = ("value",),
    overrides: Mapping[str, str] | None = None,
) -> list[ParsedPropertyParameter] | None:
    """Encode a pydantic model's parameter fields as property params."""
    params: list[ParsedPropertyParameter] = []
    for name, field in type(model).model_fields.items():
        key = field.alias or name
        if key in exclude:
            continue
        if overrides and key in overrides:
            value: Any = overrides[key]
        else:
            value = getattr(model, name)
        if value is None:
            continue
        type_info = get_field_type_info(field.annotation)
        raw_values = value if isinstance(value, list) else [value]
        if type_info.annotation is bool:
            encoded_values = [
                DATA_TYPE.encode_property("", bool, item).value for item in raw_values
            ]
        else:
            encoded_values = [
                str(item.value) if isinstance(item, enum.Enum) else str(item)
                for item in raw_values
            ]
        params.append(ParsedPropertyParameter(name=key, values=encoded_values))
    if isinstance(model, PropertyModel) and model._extra_params:
        existing = {p.name.upper() for p in params}
        params.extend(
            ParsedPropertyParameter(name=p.name, values=list(p.values))
            for p in model._extra_params
            if p.name.upper() not in existing
        )
    return params or None


def _serialize_value(value: Any) -> Any:
    """Serialize a single value using the first matching MRO JSON encoder."""
    for base in value.__class__.__mro__[:-1]:
        if (func := DATA_TYPE.encode_property_json.get(base)) is not None:
            return func(value)
    return value


def serialize_field(self: BaseModel, value: Any, info: SerializationInfo) -> Any:
    if not info.context or not info.context.get("ics"):
        return value
    if isinstance(value, list):
        return [_serialize_value(val) for val in value]
    return _serialize_value(value)


def _split_unescaped(value: str, delimiter: str) -> list[str]:
    """Split a string on unescaped occurrences of delimiter."""
    parts: list[str] = []
    current: list[str] = []
    escaped = False
    for ch in value:
        if escaped:
            current.append(ch)
            escaped = False
        elif ch == "\\":
            current.append(ch)
            escaped = True
        elif ch == delimiter:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def expand_property_items(
    name: str, items: list[ParsedProperty]
) -> list[ParsedProperty]:
    """Expand comma-delimited repeated property values when applicable."""
    if name in EXPAND_REPEATED_VALUES:
        return _expand_repeated_property(items)
    return items


def _expand_repeated_property(value: list[ParsedProperty]) -> list[ParsedProperty]:
    """Expand properties with repeated values into separate properties."""
    result: list[ParsedProperty] = []
    for prop in value:
        if "," in prop.value:
            sub_values = _split_unescaped(prop.value, ",")
            if len(sub_values) > 1:
                for sub_value in sub_values:
                    sub_prop = copy.deepcopy(prop)
                    sub_prop.value = sub_value
                    result.append(sub_prop)
            else:
                result.append(prop)
        else:
            result.append(prop)
    return result


def _unwrap_optional(annotation: Any) -> tuple[Any, bool]:
    """Strip `Annotated` and `None` from a type annotation."""
    is_optional = False
    while True:
        while get_origin(annotation) is Annotated:
            annotation = get_args(annotation)[0]
        if get_origin(annotation) in (Union, UnionType):
            union_args = get_args(annotation)
            valid_args = [arg for arg in union_args if arg is not NoneType]
            if len(valid_args) < len(union_args):
                is_optional = True
            if len(valid_args) == 1:
                annotation = valid_args[0]
                continue
            if is_optional and valid_args:
                annotation = reduce(operator.or_, valid_args)
        break
    return annotation, is_optional


@cache
def get_field_type_info(annotation: Any) -> FieldTypeInfo:
    """Get information about the field type."""
    annotation, is_optional = _unwrap_optional(annotation)

    is_repeated = get_origin(annotation) is list
    if is_repeated:
        if not (list_args := get_args(annotation)):
            raise ValueError(f"Unable to determine args of type: {annotation}")
        annotation, item_optional = _unwrap_optional(list_args[0])
        is_optional = is_optional or item_optional

    return FieldTypeInfo(
        annotation=annotation,
        is_repeated=is_repeated,
        is_optional=is_optional,
    )
