"""Library for parsing and encoding rfc5545 components with pydantic.

The data model returned by the contentlines parsing is a bag of ParsedProperty
objects that support all the flexibility of the rfc5545 spec. However in the
common case the spec has a lot more flexibility than is needed for handling
simple property types e.g. a single summary field that is specified only once.

This library helps reduce boilerplate for translating that complex structure
into the simpler pydantic data model, and handles custom field types and
validators.

Just as the pydantic model provides syntax glue for parsing data and
associating necessary validators, this is also doing the same thing
in the opposite direction to encode back to ICS.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
import copy
import datetime
from functools import cache
import logging
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    Self,
    TypeVar,
    get_args,
    get_origin,
    overload,
)

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SerializationInfo,
    ValidationError,
    ValidationInfo,
    field_serializer,
    model_validator,
)
from pydantic.fields import FieldInfo

from .parse_context import get_parse_context
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .parsing.component import ParsedComponent
from .types.data_types import (
    CROSS_PROPERTY_PARAMS,
    DATA_TYPE,
    PropertyModel,
    expand_property_items,
    get_field_type_info,
    get_property_spec,
    serialize_field,
)
from .types.duration import Duration
from .types.extra import (
    ExtraComponent,
    ExtraProperty,
    ExtraPropertyParameter,
    encode_extra_component,
    parse_extra_component,
)
from .types.recur import RecurrenceId
from .types.parsing import (
    ATTR_ORDER,
    sort_properties_by_order,
    validate_standard_params,
)
from .types.period import Period, parse_period_fields
from .types.uri import Uri
from .util import (
    disambiguate_fall_back_end,
    is_ambiguous_fold1,
    parse_date_and_datetime,
    parse_date_and_datetime_list,
)
from .exceptions import CalendarParseError

if TYPE_CHECKING:
    from .event import Event
    from .journal import Journal
    from .recurrence import Recurrences
    from .todo import Todo
    from .types.recur import Recur

    ModelT = TypeVar("ModelT", bound=Event | Journal | Todo | Recurrences)
    ModelV = TypeVar("ModelV", bound=Event | Todo)

_ComponentT = TypeVar("_ComponentT", bound="ComponentModel")

_LOGGER = logging.getLogger(__name__)


ATTR_VALUE = "VALUE"
ATTR_LABEL = "LABEL"
ATTR_DERIVED = "DERIVED"


_EMPTY_RAW_PROPERTIES: Mapping[str, tuple[ParsedProperty, ...]] = MappingProxyType({})


def _extract_preserved_params(
    key: str,
    props: list[ParsedProperty],
    allowed: frozenset[str] | None,
) -> list[list[ParsedPropertyParameter] | None] | None:
    """Extract parameters to preserve for a wire property list.

    When `allowed` is `None`, preserves all non-`VALUE` parameters (for TEXT/URI
    fields). Otherwise preserves `X-*` extension parameters (RFC 5545 §3.2) and
    names in `allowed` (cross-property parameters on non-`PropertyModel` fields).
    """
    if not any(prop.params for prop in props):
        return None

    def _keep(param: ParsedPropertyParameter) -> bool:
        if allowed is None:
            return param.name.upper() != ATTR_VALUE
        return param.name.startswith(("X-", "x-")) or param.name.upper() in allowed

    if not any(_keep(p) for prop in props if prop.params for p in prop.params):
        return None
    return [
        [p for p in prop.params or () if _keep(p)] or None
        for prop in expand_property_items(key, props)
    ]


def _drop_property_model_slots(
    instance: ComponentModel,
    property_params: dict[str, list[list[ParsedPropertyParameter] | None]],
) -> dict[str, list[list[ParsedPropertyParameter] | None]]:
    """Drop captured param slots for union items parsed as `PropertyModel`.

    Union fields (e.g. `rdate: list[date | datetime | Period]`) can contain
    `PropertyModel` items that already own their unmodeled parameters;
    clearing those slots prevents duplicating parameters onto sibling items.
    """
    all_fields = type(instance)._all_fields()
    result: dict[str, list[list[ParsedPropertyParameter] | None]] = {}
    for key, slots in property_params.items():
        field_val = getattr(instance, all_fields[key])
        items = field_val if isinstance(field_val, list) else [field_val]
        filtered = [
            None if idx < len(items) and isinstance(items[idx], PropertyModel) else slot
            for idx, slot in enumerate(slots)
        ]
        if any(filtered):
            result[key] = filtered
    return result


DateOrDateTime = Annotated[
    datetime.date | datetime.datetime,
    BeforeValidator(parse_date_and_datetime),
]


def _parse_rdate_list(values: Sequence[Any], info: ValidationInfo) -> list[Any]:
    """Coerce RDATE values and anchor floating PERIODs to `dtstart.tzinfo`."""
    dtstart = info.data.get("dtstart")
    dtstart_tz = dtstart.tzinfo if isinstance(dtstart, datetime.datetime) else None
    results: list[Any] = []
    for val in values:
        if isinstance(val, str) and "/" in val:
            item: Any = {"value": val}
        elif isinstance(val, dict) and "value" in val:
            item = val
        else:
            results.append(parse_date_and_datetime(val))
            continue
        if dtstart_tz is not None:
            # Anchor floating RDATE periods before Period._validate_period so DST
            # fall-back ends can disambiguate to fold=1 prior to end > start checks.
            parsed = parse_period_fields(item)
            start = parsed.get("start")
            end = parsed.get("end")
            if (
                isinstance(start, datetime.datetime)
                and start.tzinfo is None
                and (
                    end is None
                    or (isinstance(end, datetime.datetime) and end.tzinfo is None)
                )
            ):
                parsed["start"] = start.replace(tzinfo=dtstart_tz)
                if isinstance(end, datetime.datetime):
                    parsed["end"] = end.replace(tzinfo=dtstart_tz)
            item = parsed
        results.append(item)
    return results


RDateList = Annotated[
    list[datetime.date | datetime.datetime | Period],
    BeforeValidator(_parse_rdate_list),
]
ExDateList = Annotated[
    list[datetime.date | datetime.datetime],
    BeforeValidator(parse_date_and_datetime_list),
]


def adjust_recurrence_date(
    date_value: datetime.datetime | datetime.date,
    dtstart: datetime.datetime | datetime.date,
) -> datetime.datetime | datetime.date:
    """Apply fixes to the recurrence rule date."""
    if isinstance(dtstart, datetime.datetime):
        if not isinstance(date_value, datetime.datetime):
            # rfc5545 section 3.3.10 requires UNTIL to share DTSTART's value
            # type, but producers (Google Calendar among them) write a DATE
            # UNTIL under a DATE-TIME DTSTART. Read it as the end of that day
            # in DTSTART's zone, so an occurrence on the UNTIL day is kept, and
            # as UTC when DTSTART is timezone-aware, as the rfc requires.
            until = datetime.datetime.combine(
                date_value, datetime.time(23, 59, 59), tzinfo=dtstart.tzinfo
            )
            if dtstart.tzinfo is not None:
                try:
                    until = until.astimezone(datetime.UTC)
                except OverflowError as err:
                    raise ValueError(
                        f"UNTIL value out of range when converted to UTC: {date_value}"
                    ) from err
            return until
        if dtstart.tzinfo is None:
            if date_value.tzinfo is not None:
                if get_parse_context().compat.floating_dtstart_until:
                    # RFC 5545 §3.3.10 requires a floating UNTIL when DTSTART
                    # is floating, but some calendars (notably Apple iCloud)
                    # emit a UTC UNTIL=...Z on floating events. Strip tzinfo
                    # so recurrence expansion and serialization stay valid.
                    _LOGGER.debug(
                        "DTSTART %s is floating but UNTIL %s is timezone-aware; "
                        "stripping tzinfo per compat mode",
                        dtstart,
                        date_value,
                    )
                    return date_value.replace(tzinfo=None)
                raise ValueError("DTSTART is date local but UNTIL was not")
            return date_value

        if date_value.tzinfo is None:
            # rfc5545 section 3.3.10: a timezone-aware DTSTART requires UNTIL
            # in UTC, but producers write it floating, in the same wall-clock
            # time as DTSTART -- including X-WR-TIMEZONE calendars, where
            # DTSTART only becomes aware after parsing. Read it in DTSTART's
            # zone and convert, which is also exact for a DTSTART in UTC.
            try:
                return date_value.replace(tzinfo=dtstart.tzinfo).astimezone(
                    datetime.UTC
                )
            except OverflowError as err:
                raise ValueError(
                    f"UNTIL value out of range when converted to UTC: {date_value}"
                ) from err

        if date_value.utcoffset():
            raise ValueError("DTSTART had UTC or local and UNTIL must be UTC")

        return date_value

    if isinstance(date_value, datetime.datetime):
        # Fix invalid rules where UNTIL value is DATE-TIME but DTSTART is DATE
        return date_value.date()

    return date_value


def adjust_rule_until(
    rule: Recur,
    dtstart: datetime.datetime | datetime.date,
) -> Recur:
    """Return a rule whose UNTIL matches dtstart, copying only when changed."""
    if not rule.until:
        return rule
    adjusted_until = adjust_recurrence_date(rule.until, dtstart)
    if adjusted_until != rule.until or type(adjusted_until) is not type(rule.until):
        rule = copy.copy(rule)
        rule.until = adjusted_until
    return rule


def validate_until_dtstart(self: ModelT) -> ModelT:
    """Verify the until time and dtstart are the same."""
    if not (dtstart := self.dtstart) or not (rrule := self.rrule):
        return self
    if isinstance(rrule, list):
        adjusted_rules = [adjust_rule_until(rule, dtstart) for rule in rrule]
        if any(a is not b for a, b in zip(adjusted_rules, rrule, strict=True)):
            self._set_field_unvalidated("rrule", adjusted_rules)
        return self
    adjusted_rule = adjust_rule_until(rrule, dtstart)
    if adjusted_rule is not rrule:
        self._set_field_unvalidated("rrule", adjusted_rule)
    return self


def validate_duration_unit(self: ModelV) -> ModelV:
    """Validate the duration is the appropriate units."""
    if (duration := self.duration) is None:
        return self
    dtstart = self.dtstart
    if type(dtstart) is datetime.date:
        if isinstance(duration, Duration):
            if duration.has_time_part:
                raise ValueError("Event with start date expects duration in days only")
        elif duration.seconds != 0:
            raise ValueError("Event with start date expects duration in days only")
    if duration < datetime.timedelta(seconds=0):
        raise ValueError(f"Expected duration to be positive but was {duration}")
    return self


def _as_datetime(
    date_value: datetime.datetime | datetime.date,
    dtstart: datetime.datetime,
) -> datetime.datetime:
    if not isinstance(date_value, datetime.datetime):
        new_dt = datetime.datetime.combine(date_value, dtstart.time())
        return new_dt.replace(tzinfo=dtstart.tzinfo)
    if date_value.tzinfo is None and dtstart.tzinfo is not None:
        # A DATE gets dtstart's tzinfo a few lines up, but a naive DATE-TIME
        # was passed through untouched -- and the recurrence iterator cannot
        # compare it against an aware dtstart, so the whole expansion raises
        # rather than the date being applied. Align it the same way: read the
        # naive value as dtstart's zone, the wall time the producer wrote it
        # as. The mirror case (aware value, floating dtstart) already
        # expanded correctly and is left alone, because dropping the offset
        # here would silently rewrite it on the way back out.
        return date_value.replace(tzinfo=dtstart.tzinfo)
    return date_value


def _as_date(
    date_value: datetime.datetime | datetime.date,
    dtstart: datetime.date,
) -> datetime.date:
    if isinstance(date_value, datetime.datetime):
        return datetime.date.fromordinal(date_value.toordinal())
    return date_value


def _validate_rdate_period(
    period: Period,
    dtstart: datetime.datetime,
) -> Period:
    if period.start.tzinfo is None and dtstart.tzinfo is not None:
        new_start = period.start.replace(tzinfo=dtstart.tzinfo)
        updates: dict[str, Any] = {"start": new_start}
        if period.end is not None:
            new_end = period.end.replace(tzinfo=dtstart.tzinfo)
            updates["end"] = disambiguate_fall_back_end(new_start, new_end)
        return period.model_copy(update=updates)
    return period


@overload
def align_recurrence_dates(
    date_values: Sequence[datetime.datetime | datetime.date],
    dtstart: datetime.datetime | datetime.date,
) -> list[datetime.datetime | datetime.date]: ...


@overload
def align_recurrence_dates(
    date_values: Sequence[datetime.datetime | datetime.date | Period],
    dtstart: datetime.datetime | datetime.date,
) -> list[datetime.datetime | datetime.date | Period]: ...


def align_recurrence_dates(
    date_values: Sequence[datetime.datetime | datetime.date | Period],
    dtstart: datetime.datetime | datetime.date,
) -> list[Any]:
    """Return EXDATE/RDATE values aligned to dtstart's type and timezone."""
    if isinstance(dtstart, datetime.datetime):
        return [
            _validate_rdate_period(date_value, dtstart)
            if isinstance(date_value, Period)
            else _as_datetime(date_value, dtstart)
            for date_value in date_values
        ]
    aligned: list[datetime.datetime | datetime.date | Period] = []
    for date_value in date_values:
        if isinstance(date_value, Period):
            raise ValueError(
                "RDATE PERIOD values are not supported when DTSTART is a DATE"
            )
        aligned.append(_as_date(date_value, dtstart))
    return aligned


def validate_recurrence_dates(self: ModelT) -> ModelT:
    """Verify the recurrence dates have the correct types."""
    if not (dtstart := self.dtstart):
        return self
    for field in ("exdate", "rdate"):
        if not (date_values := self.__dict__.get(field)):
            continue
        self._set_field_unvalidated(field, align_recurrence_dates(date_values, dtstart))
    return self


def add_rdate_period_value_param(
    component: ParsedComponent,
    rdate: Sequence[datetime.date | datetime.datetime | Period],
) -> ParsedComponent:
    """Add VALUE=PERIOD to RDATE properties encoded from Period values."""
    if not rdate:
        return component
    rdate_props = (prop for prop in component.properties if prop.name == "rdate")
    for item, prop in zip(rdate, rdate_props, strict=True):
        if isinstance(item, Period):
            # RFC 5545 §3.8.5.2: RDATE defaults to DATE-TIME, so PERIOD entries
            # require an explicit VALUE=PERIOD parameter.
            prop.params = [
                *(prop.params or ()),
                ParsedPropertyParameter(name=ATTR_VALUE, values=["PERIOD"]),
            ]
    return component


def validate_uid_present(values: Any) -> Any:
    """Reject missing or None UID before default UUID synthesis when strict UID is active."""
    if (
        not get_parse_context().compat.allow_missing_uid
        and isinstance(values, Mapping)
        and ("uid" not in values or values["uid"] is None)
    ):
        raise ValueError("UID is required")
    return values


def validate_uid_non_empty(value: str) -> str:
    """Reject empty or whitespace-only UID values when strict UID is active."""
    if not get_parse_context().compat.allow_missing_uid and not value.strip():
        raise ValueError("UID must not be empty")
    return value


def extract_raw_property(data: dict[str, Any], prop_name: str) -> str | None:
    """Extract a non-empty string property value from raw component data.

    ParsedComponent.as_dict() wraps all ICS properties in list[ParsedProperty]
    before Pydantic runs, while direct model construction passes a plain str.
    """
    raw = data.get(prop_name)
    if isinstance(raw, str) and raw:
        return raw
    if isinstance(raw, list):
        return next(
            (
                prop.value
                for prop in raw
                if isinstance(prop, ParsedProperty) and prop.value
            ),
            None,
        )
    return None


def validate_component_list(
    model_cls: type[_ComponentT],
    items: list[dict[str, Any]],
    component_type: str,
) -> list[_ComponentT]:
    """Validate each raw component dict independently, logging and skipping failures."""
    valid: list[_ComponentT] = []
    for item in items:
        try:
            valid.append(model_cls(**item))
        except (CalendarParseError, OverflowError) as err:
            # Read UID/TZID directly from this component so nested subcomponent
            # identifiers cannot mask the failing component. Catching
            # OverflowError isolates date/timezone boundary arithmetic that
            # Pydantic v2 does not wrap into ValidationError.
            prop_key = "tzid" if component_type == "VTIMEZONE" else "uid"
            if (ident := extract_raw_property(item, prop_key)) is not None:
                _LOGGER.warning(
                    "Skipping invalid %s component (%s=%s): %s",
                    component_type,
                    prop_key,
                    ident,
                    err,
                )
            else:
                _LOGGER.warning(
                    "Skipping invalid %s component: %s",
                    component_type,
                    err,
                )
    return valid


class ComponentModel(BaseModel):
    """Abstract class for rfc5545 component model."""

    _eq_ignored_private_attrs: ClassVar[frozenset[str]] = frozenset({"_raw_properties"})
    _single_instance_order_allowed: ClassVar[frozenset[str]] = frozenset()
    _property_params: dict[str, list[list[ParsedPropertyParameter] | None]] = (
        PrivateAttr(default_factory=dict)
    )
    _raw_properties: dict[str, tuple[ParsedProperty, ...]] | None = PrivateAttr(
        default=None
    )

    @property
    def raw_properties(self) -> Mapping[str, tuple[ParsedProperty, ...]]:
        """Return incoming RFC 5545 properties captured at parse time.

        Keys are lowercased property names mapped to tuples of `ParsedProperty`
        entries in wire order, unexpanded and with all parameters (including
        `VALUE`, `TZID`, `LANGUAGE`, `ALTREP`, and `X-*`) intact. Parameter names
        on each `ParsedPropertyParameter` are uppercased; `get_parameter()`
        matches case-insensitively and returns only the first occurrence, while
        `get_parameter_value()` raises `ValueError` for multi-valued parameters.

        Empty unless parsed inside `ical.parse_context.retain_raw_properties()`.
        The mapping and tuple containers are read-only, while the contained
        `ParsedProperty` instances remain mutable dataclasses. Reflects
        parse-time input rather than later field assignments; expanded
        recurring timeline occurrences share the master component's snapshot.
        """
        if self._raw_properties is None:
            return _EMPTY_RAW_PROPERTIES
        return MappingProxyType(self._raw_properties)

    def __eq__(self, other: Any) -> bool:
        """Compare components ignoring retained metadata and internal caches."""
        if not isinstance(other, ComponentModel):
            return super().__eq__(other)
        # Exclude non-semantic private attrs (opt-in raw metadata, caches) so
        # they stay transparent to domain equality.
        if (
            self.__class__ is not other.__class__
            or (self.__pydantic_extra__ or {}) != (other.__pydantic_extra__ or {})
            or self.__dict__ != other.__dict__
        ):
            return False
        ignored = self._eq_ignored_private_attrs
        self_private = self.__pydantic_private__ or {}
        other_private = other.__pydantic_private__ or {}
        return {k: v for k, v in self_private.items() if k not in ignored} == {
            k: v for k, v in other_private.items() if k not in ignored
        }

    def __init__(self, **data: Any) -> None:
        try:
            super().__init__(**data)
        except ValidationError as err:
            _LOGGER.debug("Failed to parse component %s", err)
            uid = extract_raw_property(data, "uid")
            message = [
                f"The calendar is not valid: Failed to parse {self.__class__.__name__.upper()} component"
            ]
            message.extend(msg for error in err.errors() if (msg := error.get("msg")))
            error_str = ": ".join(message)
            raise CalendarParseError(
                error_str, detailed_error=str(err), uid=uid
            ) from err

    def _set_field_unvalidated(self, name: str, value: Any) -> None:
        """Assign a field directly without triggering `validate_assignment`.

        Use this inside `@model_validator(mode="after")` hooks: normal
        `self.<field> = value` assignment re-runs all model validators
        recursively mid-construction under `validate_assignment=True`.
        """
        object.__setattr__(self, name, value)

    def copy_and_validate(self, update: dict[str, Any]) -> Self:
        """Create a new object with updated values and validate it."""
        # Make a deep copy since deletion may update this objects recurrence rules
        new_item_copy = self.model_copy(update=update, deep=True)
        # Create a new object using the constructor to ensure we're performing
        # validation on the new object while preserving nested private attrs.
        copied = self.__class__(
            **{name: getattr(new_item_copy, name) for name in type(self).model_fields}
        )
        # Carry forward preserved parameters for untouched fields, dropping any
        # whose value was replaced in `update` (keyed by ICS alias).
        if self._property_params or self._raw_properties:
            model_fields = type(self).model_fields
            if self._property_params:
                updated_keys = {
                    (field.alias or k) if (field := model_fields.get(k)) else k
                    for k in update
                }
                copied._property_params = {
                    key: copy.deepcopy(params)
                    for key, params in self._property_params.items()
                    if key not in updated_keys
                }
            if self._raw_properties:
                drop_keys = {
                    (field.alias or k).lower()
                    for k in update
                    if (field := model_fields.get(k)) is not None
                }
                if "extras" in drop_keys:
                    known_keys = {k.lower() for k in type(self)._all_fields()}
                    drop_keys.update(
                        k for k in self._raw_properties if k not in known_keys
                    )
                retained = {
                    key: copy.deepcopy(props)
                    for key, props in self._raw_properties.items()
                    if key not in drop_keys
                }
                copied._raw_properties = retained or None
        return copied

    @classmethod
    def _parse_property(
        cls, field_type: FieldInfo, name: str, props: list[ParsedProperty]
    ) -> Any:
        """Parse an individual field value from a ParsedProperty as the specified types."""
        return DATA_TYPE.parse_field(field_type, name, props)

    @classmethod
    @cache
    def _all_fields(cls) -> dict[str, str]:
        """Return a mapping of all field names and aliases to their field names."""
        return {field.alias or name: name for name, field in cls.model_fields.items()}

    @classmethod
    @cache
    def _component_fields(cls) -> dict[str, type[ComponentModel]]:
        """Return a mapping of ICS component keys to child ComponentModel classes."""
        result: dict[str, type[ComponentModel]] = {}
        for name, field in cls.model_fields.items():
            annotation = get_field_type_info(field.annotation).annotation
            if isinstance(annotation, type) and issubclass(annotation, ComponentModel):
                result[field.alias or name] = annotation
        return result

    @classmethod
    @cache
    def _component_field_names(cls) -> tuple[str, ...]:
        """Return Python field names on `cls` whose values are child ComponentModel lists."""
        return tuple(
            name
            for name, field in cls.model_fields.items()
            if (type_info := get_field_type_info(field.annotation)).is_repeated
            and isinstance(type_info.annotation, type)
            and issubclass(type_info.annotation, ComponentModel)
        )

    @classmethod
    def _sort_parsed_components(cls, items: list[Any]) -> None:
        """Hook for subclasses that order sibling components on parse (e.g. PARTICIPANT)."""

    @classmethod
    def _component_to_dict(cls, component: ParsedComponent) -> dict[str, Any]:
        """Convert a ParsedComponent tree into a Pydantic input dict for this model."""
        strict = not get_parse_context().compat.allow_lenient_stream
        child_models = cls._component_fields()
        result: dict[str, Any] = {}
        for prop in component.properties:
            if strict and prop.name in child_models:
                raise CalendarParseError(
                    f"The calendar is not valid: {prop.name.upper()} must be a component block"
                )
            result.setdefault(prop.name, []).append(prop)
        for prop_list in result.values():
            sort_properties_by_order(prop_list)

        has_extra_components = "extra_components" in cls.model_fields
        extra_components: list[ExtraComponent] = []
        for subcomponent in component.components:
            if child_cls := child_models.get(subcomponent.name):
                result.setdefault(subcomponent.name, []).append(
                    child_cls._component_to_dict(subcomponent)
                )
            elif strict:
                raise CalendarParseError(
                    f"Unsupported component {subcomponent.name.upper()} inside {component.name.upper()}"
                )
            elif has_extra_components:
                extra_components.append(parse_extra_component(subcomponent))
        for child_name, child_cls in child_models.items():
            if (children := result.get(child_name)) and len(children) > 1:
                child_cls._sort_parsed_components(children)
        if extra_components:
            result["extra_components"] = extra_components
        return result

    @classmethod
    @cache
    def _text_field_keys(cls) -> frozenset[str]:
        """Return property keys whose field type is TEXT or URI (str / Uri)."""
        return frozenset(
            field.alias or name
            for name, field in cls.model_fields.items()
            if get_field_type_info(field.annotation).annotation in (str, Uri)
        )

    @classmethod
    @cache
    def _cross_param_capturable(cls) -> dict[str, frozenset[str]]:
        """Map non-TEXT, non-PropertyModel keys to cross-property params to preserve."""
        excluded = (
            cls._text_field_keys()
            | cls._component_fields().keys()
            | {"extras", "extra_components"}
        )
        result: dict[str, frozenset[str]] = {}
        for name, field in cls.model_fields.items():
            key = field.alias or name
            if key in excluded:
                continue
            ann = get_field_type_info(field.annotation).annotation
            if isinstance(ann, type) and issubclass(ann, PropertyModel):
                continue
            result[key] = CROSS_PROPERTY_PARAMS
        return result

    @model_validator(mode="wrap")
    @classmethod
    def _capture_property_params(
        cls, values: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        """Preserve TEXT/URI params, cross-property LABEL/ORDER/DERIVED, and X-* params."""
        if not isinstance(values, dict):
            return handler(values)

        text_keys = cls._text_field_keys()
        cross_capturable = cls._cross_param_capturable()
        retain_raw = get_parse_context().retain_raw_properties
        property_params: dict[str, list[list[ParsedPropertyParameter] | None]] = {}
        raw_properties: dict[str, tuple[ParsedProperty, ...]] = {}

        for key, value in values.items():
            if not (
                isinstance(value, list)
                and value
                and isinstance(value[0], ParsedProperty)
            ):
                continue
            if retain_raw:
                raw_properties[key.lower()] = tuple(value)
            if key in text_keys:
                slots = _extract_preserved_params(key, value, None)
            elif (allowed := cross_capturable.get(key)) is not None:
                slots = _extract_preserved_params(key, value, allowed)
            else:
                continue
            if slots:
                property_params[key] = slots

        instance = handler(values)
        if property_params:
            property_params = _drop_property_model_slots(instance, property_params)
            if property_params:
                instance._property_params = property_params
        if raw_properties:
            instance._raw_properties = raw_properties
        return instance

    @model_validator(mode="before")
    @classmethod
    def _parse_component(cls, values: dict[str, Any]) -> dict[str, Any]:
        """Parse individual ParsedProperty items for both model fields and extras."""
        new_values: dict[str, Any] = {}
        for key, value in values.items():
            field_name = cls._all_fields().get(key, "extras")
            if (
                (field := cls.model_fields.get(field_name))
                and isinstance(value, list)
                and value
                and isinstance(value[0], ParsedProperty)
            ):
                is_repeated = (
                    field_name == "extras"
                    or get_field_type_info(field.annotation).is_repeated
                )
                for prop in value:
                    if not prop.params:
                        continue
                    validate_standard_params(prop)
                    if (
                        not is_repeated
                        and key not in cls._single_instance_order_allowed
                        and prop.get_parameter_value(ATTR_ORDER) is not None
                    ):
                        raise ValueError(
                            f"Parameter 'ORDER' must not be applied to single-instance property '{key.upper()}'"
                        )
                parsed_properties = cls._parse_property(field, key, value)
                if field_name == "extras":
                    key = "extras"
                    parsed_properties = new_values.get("extras", []) + parsed_properties
                new_values[key] = parsed_properties
            else:
                new_values[key] = value

        return new_values

    @classmethod
    @cache
    def _single_instance_order_fields(cls) -> tuple[str, ...]:
        """Return single-instance field names whose BaseModel type declares `order`."""
        return tuple(
            name
            for name, field in cls.model_fields.items()
            if not (type_info := get_field_type_info(field.annotation)).is_repeated
            and isinstance(type_info.annotation, type)
            and issubclass(type_info.annotation, BaseModel)
            and "order" in type_info.annotation.model_fields
        )

    @model_validator(mode="after")
    def _validate_no_order_on_single_instance_models(self) -> Self:
        """Reject `order` on single-instance BaseModel fields (e.g. `organizer`) per RFC 9073 §5.1."""
        for name in type(self)._single_instance_order_fields():
            val = getattr(self, name)
            if val is not None and val.order is not None:
                key = (type(self).model_fields[name].alias or name).upper()
                raise ValueError(
                    f"Parameter 'ORDER' must not be applied to single-instance property '{key}'"
                )
        return self

    def __encode_component_root__(self) -> ParsedComponent:
        """Encode the calendar stream as an rfc5545 iCalendar content."""
        # The component name is ignored as we're really only encoding children components.
        return self.__encode_component__(self.__class__.__name__)

    def __encode_component__(self, name: str) -> ParsedComponent:
        """Encode this component directly from live Python field values."""
        parent = ParsedComponent(name=name)
        property_params = self._property_params
        for field_name, field in type(self).model_fields.items():
            value = getattr(self, field_name)
            if value is None:
                continue
            key = field.alias or field_name
            values = value if isinstance(value, list) else [value]
            annotation = get_field_type_info(field.annotation).annotation
            spec = get_property_spec(field)
            key_params = property_params.get(key)
            for idx, item in enumerate(values):
                if isinstance(item, ComponentModel):
                    parent.components.append(item.__encode_component__(key))
                elif isinstance(item, ExtraComponent):
                    parent.components.append(encode_extra_component(item))
                elif prop := DATA_TYPE.encode_property(key, annotation, item):
                    if spec is not None and spec.explicit_value_type is not None:
                        has_value = bool(
                            prop.params
                            and any(p.name.upper() == ATTR_VALUE for p in prop.params)
                        )
                        if not has_value:
                            prop.params = [
                                ParsedPropertyParameter(
                                    name=ATTR_VALUE, values=[spec.explicit_value_type]
                                ),
                                *(prop.params or ()),
                            ]
                    if (
                        key_params
                        and idx < len(key_params)
                        and (item_params := key_params[idx])
                    ):
                        existing = (
                            {p.name.upper() for p in prop.params} if prop.params else ()
                        )
                        extra = [
                            ParsedPropertyParameter(name=p.name, values=list(p.values))
                            for p in item_params
                            if p.name.upper() not in existing
                        ]
                        prop.params = [*prop.params, *extra] if prop.params else extra
                    parent.properties.append(prop)
        return parent

    @field_serializer("*")
    def _serialize_fields(self, value: Any, info: SerializationInfo) -> Any:
        """Serialize fields using registered ICS property encoders."""
        return serialize_field(self, value, info)

    _tzid_excluded_fields: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    @cache
    def _tzid_fields(cls) -> tuple[str, ...]:
        """Return field names whose type annotations can carry a TZID or child component."""
        return tuple(
            name
            for name, field in cls.model_fields.items()
            if name not in cls._tzid_excluded_fields
            and _annotation_may_contain_tzid(field.annotation)
        )

    def _iter_tzids(self) -> Generator[str, None, None]:
        """Lazily yield TZID strings referenced by this component and its children."""
        cls = type(self)
        if property_params := self._property_params:
            all_fields = cls._all_fields()
            for key, key_params in property_params.items():
                value = getattr(self, all_fields[key])
                if value is None:
                    continue
                count = len(value) if isinstance(value, list) else 1
                for idx in range(min(count, len(key_params))):
                    if item_params := key_params[idx]:
                        yield from _iter_tzids_from_params(item_params)

        for field_name in cls._tzid_fields():
            value = getattr(self, field_name)
            if not value:
                continue
            if isinstance(value, datetime.datetime):
                if tzid := _tzid_from_datetime(value):
                    yield tzid
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, datetime.datetime):
                        if tzid := _tzid_from_datetime(item):
                            yield tzid
                    elif isinstance(item, ComponentModel):
                        yield from item._iter_tzids()
                    else:
                        yield from _iter_tzids_from_value(item)
            else:
                yield from _iter_tzids_from_value(value)

    model_config = ConfigDict(
        validate_assignment=True,
        populate_by_name=True,
        arbitrary_types_allowed=True,
    )


_TZID_VALUE_TYPES = (
    datetime.datetime,
    Period,
    RecurrenceId,
    ExtraProperty,
    ExtraComponent,
    ComponentModel,
)


def _annotation_may_contain_tzid(annotation: Any) -> bool:
    """Return True if a type annotation can hold a TZID-bearing value or subcomponent."""
    if isinstance(annotation, type):
        return issubclass(annotation, _TZID_VALUE_TYPES)
    if get_origin(annotation) is Annotated:
        return _annotation_may_contain_tzid(get_args(annotation)[0])
    return any(_annotation_may_contain_tzid(arg) for arg in get_args(annotation))


def _tzid_from_datetime(value: datetime.datetime) -> str | None:
    """Return the wire TZID emitted for a datetime, or None if UTC/floating/fold=1."""
    if (
        value.tzinfo is None
        or isinstance(value.tzinfo, datetime.timezone)
        or is_ambiguous_fold1(value)
    ):
        return None
    return str(value.tzinfo) or None


def _iter_tzids_from_params(
    params: Sequence[ParsedPropertyParameter | ExtraPropertyParameter],
) -> Generator[str, None, None]:
    for param in params:
        if param.name.upper() == "TZID":
            for val in param.values:
                if val:
                    yield val


def _iter_tzids_from_extra_props(
    properties: Sequence[ExtraProperty],
) -> Generator[str, None, None]:
    for prop in properties:
        if prop.params:
            yield from _iter_tzids_from_params(prop.params)


def _iter_tzids_from_extra_component(
    comp: ExtraComponent,
) -> Generator[str, None, None]:
    yield from _iter_tzids_from_extra_props(comp.properties)
    for child in comp.components:
        yield from _iter_tzids_from_extra_component(child)


def _iter_tzids_from_value(value: Any) -> Generator[str, None, None]:
    if isinstance(value, Period):
        if (value.end is None or not is_ambiguous_fold1(value.end)) and (
            tzid := _tzid_from_datetime(value.start)
        ):
            yield tzid
    elif isinstance(value, RecurrenceId):
        if (
            value.tzinfo is not None
            and "T" in value
            and not value.endswith("Z")
            and not isinstance(value.tzinfo, datetime.timezone)
            and (tzid := str(value.tzinfo))
        ):
            yield tzid
    elif isinstance(value, ExtraProperty):
        if value.params:
            yield from _iter_tzids_from_params(value.params)
    elif isinstance(value, ExtraComponent):
        yield from _iter_tzids_from_extra_component(value)
