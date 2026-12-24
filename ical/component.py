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

from collections.abc import Sequence
import copy
import datetime
from functools import cache
import logging
from typing import TYPE_CHECKING, Annotated, Any, Self, TypeVar, overload

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_serializer,
    model_serializer,
    model_validator,
)
from pydantic.fields import FieldInfo

from .parse_context import get_parse_context
from .parsing.property import ParsedProperty, ParsedPropertyParameter
from .parsing.component import ParsedComponent
from .types.data_types import (
    DATA_TYPE,
    expand_property_items,
    get_field_type_info,
    serialize_field,
)
from .types.period import Period
from .util import (
    disambiguate_fall_back_end,
    parse_date_and_datetime,
    parse_date_and_datetime_list,
    parse_rdate_list,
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
_PROPERTY_PARAMS_KEY = "__property_params__"

DateOrDateTime = Annotated[
    datetime.date | datetime.datetime,
    BeforeValidator(parse_date_and_datetime),
]
RDateList = Annotated[
    list[datetime.date | datetime.datetime | Period],
    BeforeValidator(parse_rdate_list),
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
    if not (duration := self.duration):
        return self
    dtstart = self.dtstart
    if type(dtstart) is datetime.date and duration.seconds != 0:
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

    _property_params: dict[str, list[list[ParsedPropertyParameter] | None]] = (
        PrivateAttr(default_factory=dict)
    )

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
        """Assign a field directly without triggering ``validate_assignment``.

        Use this inside ``@model_validator(mode="after")`` hooks: normal
        ``self.<field> = value`` assignment re-runs all model validators
        recursively mid-construction under ``validate_assignment=True``.
        """
        object.__setattr__(self, name, value)

    def copy_and_validate(self, update: dict[str, Any]) -> ComponentModel:
        """Create a new object with updated values and validate it."""
        # Make a deep copy since deletion may update this objects recurrence rules
        new_item_copy = self.model_copy(update=update, deep=True)
        # Create a new object using the constructor to ensure we're performing
        # validation on the new object.
        copied = self.__class__(**new_item_copy.model_dump())
        # Carry forward preserved TEXT property parameters for untouched fields,
        # dropping any whose value was replaced in `update` (keyed by ICS alias).
        if self._property_params:
            model_fields = type(self).model_fields
            updated_keys = {
                (field.alias or k) if (field := model_fields.get(k)) else k
                for k in update
            }
            copied._property_params = {
                key: copy.deepcopy(params)
                for key, params in self._property_params.items()
                if key not in updated_keys
            }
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
    def _text_field_keys(cls) -> frozenset[str]:
        """Return property keys whose field type is TEXT (str / list[str])."""
        return frozenset(
            field.alias or name
            for name, field in cls.model_fields.items()
            if get_field_type_info(field.annotation).annotation is str
        )

    @model_validator(mode="wrap")
    @classmethod
    def _capture_text_property_params(
        cls, values: Any, handler: ModelWrapValidatorHandler[Self]
    ) -> Self:
        """Preserve RFC 5545 parameters (e.g. LANGUAGE, ALTREP, X-*) on TEXT fields."""
        property_params: dict[str, list[list[ParsedPropertyParameter] | None]] = {}
        if isinstance(values, dict):
            text_keys = cls._text_field_keys()
            for key, value in values.items():
                if (
                    key in text_keys
                    and isinstance(value, list)
                    and value
                    and isinstance(value[0], ParsedProperty)
                ):
                    params_list = [
                        [p for p in prop.params or () if p.name.upper() != ATTR_VALUE]
                        or None
                        for prop in expand_property_items(key, value)
                    ]
                    if any(params_list):
                        property_params[key] = params_list
        instance = handler(values)
        if property_params:
            instance._property_params = property_params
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
                parsed_properties = cls._parse_property(field, key, value)
                if field_name == "extras":
                    key = "extras"
                    parsed_properties = new_values.get("extras", []) + parsed_properties
                new_values[key] = parsed_properties
            else:
                new_values[key] = value

        return new_values

    def __encode_component_root__(self) -> ParsedComponent:
        """Encode the calendar stream as an rfc5545 iCalendar content."""
        # The overall data model hierarchy is created by pydantic and properties
        # are encoded using the json-mode encoders specific for each type. There
        # are then additional passes to get the data into the right final format
        # for ics encoding.
        model_data = self.model_dump(
            mode="json",
            by_alias=True,
            exclude_none=True,
            context={"ics": True},
        )
        # The component name is ignored as we're really only encoding children components
        return self.__encode_component__(self.__class__.__name__, model_data)

    @classmethod
    def __encode_component__(
        cls, name: str, model_data: dict[str, Any]
    ) -> ParsedComponent:
        """Encode this object as a component to prepare for serialization.

        The data passed in have already been encoded with one pass from the root json
        encoder. This method takes additional passes to add more field specific encoding,
        as well as overall component objects.
        """
        parent = ParsedComponent(name=name)
        property_params: dict[str, list[list[dict[str, Any]] | None]] = (
            model_data.get(_PROPERTY_PARAMS_KEY) or {}
        )
        for name, field in cls.model_fields.items():
            key = field.alias or name
            values = model_data.get(key)
            if values is None:
                continue
            if not isinstance(values, list):
                values = [values]
            annotation = get_field_type_info(field.annotation).annotation
            key_params = property_params.get(key)
            for idx, value in enumerate(values):
                for field_type in DATA_TYPE.get_ordered_field_types(annotation):
                    if component_encoder := getattr(
                        field_type, "__encode_component__", None
                    ):
                        parent.components.append(component_encoder(key, value))
                        break
                else:
                    if prop := DATA_TYPE.encode_property(key, annotation, value):
                        if (
                            key_params
                            and idx < len(key_params)
                            and (item_params := key_params[idx])
                        ):
                            prop.params = [
                                ParsedPropertyParameter(
                                    name=p["name"], values=p["values"]
                                )
                                for p in item_params
                            ]
                        if (
                            key == "rdate"
                            and isinstance(value, dict)
                            and "start" in value
                        ):
                            if not prop.params:
                                prop.params = []
                            if not any(param.name == "VALUE" for param in prop.params):
                                prop.params.append(
                                    ParsedPropertyParameter(
                                        name="VALUE", values=["PERIOD"]
                                    )
                                )
                        parent.properties.append(prop)
        return parent

    @model_serializer(mode="wrap")
    def _serialize_model(
        self,
        handler: SerializerFunctionWrapHandler,
        info: SerializationInfo,
    ) -> dict[str, Any]:
        """Include preserved text property parameters during ICS encoding."""
        data: dict[str, Any] = handler(self)
        if info.context and info.context.get("ics") and self._property_params:
            data[_PROPERTY_PARAMS_KEY] = self._property_params
        return data

    @field_serializer("*")
    def _serialize_fields(self, value: Any, info: SerializationInfo) -> Any:
        """Serialize fields using registered ICS property encoders."""
        return serialize_field(self, value, info)

    model_config = ConfigDict(
        validate_assignment=True,
        populate_by_name=True,
        arbitrary_types_allowed=True,
    )
