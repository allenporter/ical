"""Implementation of the RELATED-TO property."""

from __future__ import annotations

import datetime
import enum
from dataclasses import dataclass
from typing import Any, Self

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter

from .const import CaseInsensitiveEnum, ExtensibleEnum
from .data_types import DATA_TYPE
from .duration import DurationEncoder
from .parsing import validate_standard_params
from .text import TextEncoder
from .uri import Uri, has_valid_uri_scheme


_HIERARCHICAL_RELTYPES = frozenset({"PARENT", "CHILD", "SIBLING"})


class RelatedValueType(CaseInsensitiveEnum):
    """Value data type for a RELATED-TO property (RFC 9253 Section 9.1)."""

    UID = "UID"
    """Persistent, globally unique identifier of another calendar component (default)."""

    URI = "URI"
    """Uniform Resource Identifier referencing an external calendar entity."""

    TEXT = "TEXT"
    """Textual reference value for non-hierarchical relationships."""


def _parse_gap_param(raw_gap: str) -> datetime.timedelta:
    """Parse an RFC 9253 Section 6.2 GAP parameter value as a signed RFC 5545 duration."""
    normalized = raw_gap.upper()
    if normalized == "P":
        raise ValueError(f"Expected GAP value to match DURATION pattern: {raw_gap!r}")
    return DurationEncoder.__parse_property_value__(
        ParsedProperty(name="GAP", value=normalized)
    )


def _validate_uri_value(value: str) -> Uri:
    """Validate that a VALUE=URI RELATED-TO value is a syntactically valid URI."""
    uri = Uri.__parse_property_value__(value)
    if not has_valid_uri_scheme(uri):
        raise ValueError(
            f"RELATED-TO with VALUE=URI requires a valid URI, got {value!r}"
        )
    return uri


@DATA_TYPE.register("RELATIONSHIP-TYPE")
class RelationshipType(ExtensibleEnum):
    """Type of hierarchical relationship associated with the calendar component."""

    PARENT = "PARENT"
    """Parent relationship - Default."""

    CHILD = "CHILD"
    """Child relationship."""

    SIBLING = "SIBLING"
    """Sibling relationship."""

    SIBBLING = "SIBBLING"
    """Backwards-compatible alias for misspelled sibling relationship."""

    FIRST = "FIRST"
    """First component in a split recurrence chain (RFC 9253)."""

    NEXT = "NEXT"
    """Next component in a split recurrence chain (RFC 9253)."""

    SNOOZE = "SNOOZE"
    """Snoozed alarm referencing the original alarm UID (RFC 9074 Section 7.1)."""

    FINISHTOSTART = "FINISHTOSTART"
    """Successor cannot start until predecessor finishes (RFC 9253)."""

    FINISHTOFINISH = "FINISHTOFINISH"
    """Successor cannot finish until predecessor finishes (RFC 9253)."""

    STARTTOFINISH = "STARTTOFINISH"
    """Predecessor start controls successor finish (RFC 9253)."""

    STARTTOSTART = "STARTTOSTART"
    """Predecessor start triggers successor start (RFC 9253)."""

    DEPENDS_ON = "DEPENDS-ON"
    """Current component depends on the referenced component (RFC 9253)."""

    REFID = "REFID"
    """References components with a matching REFID property (RFC 9253)."""

    CONCEPT = "CONCEPT"
    """References components with a matching CONCEPT property (RFC 9253)."""

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow non-standard relationship types while rejecting empty values."""
        # RelatedTo.__encode_property__ drops falsy reltype values, so accepting ""
        # would silently turn it into PARENT on round-trip.
        if value == "":
            return None
        return super()._missing_(value)


# Disable global VALUE dispatch so explicit VALUE=UID/URI/TEXT reaches this
# parser instead of falling back to generic TEXT/URI decoding.
@DATA_TYPE.register("RELATED-TO", disable_value_param=True)
@dataclass
class RelatedTo:
    """Used to represent a relationship or reference between one calendar component and another."""

    uid: str
    """The target identifier of the relationship (a component UID, URI, or text value)."""

    reltype: RelationshipType = RelationshipType.PARENT
    """Indicate the type of relationship associated with the target component or resource."""

    gap: datetime.timedelta | None = None
    """Optional lead (negative) or lag (positive) duration between predecessor and successor (RFC 9253 Section 6.2)."""

    value_type: RelatedValueType | None = None
    """Optional wire VALUE data type: URI or TEXT (defaults to UID when omitted, RFC 9253 Section 9.1)."""

    def __post_init__(self) -> None:
        """Validate RFC 9253 value type and hierarchical relationship constraints."""
        effective_value_type = self.value_type or RelatedValueType.UID
        reltype_name = (
            self.reltype.value
            if isinstance(self.reltype, enum.Enum)
            else str(self.reltype)
        ).upper() or "PARENT"
        if (
            reltype_name in _HIERARCHICAL_RELTYPES
            and effective_value_type != RelatedValueType.UID
        ):
            raise ValueError(
                f"RELATED-TO with RELTYPE={reltype_name} requires VALUE=UID, "
                f"got VALUE={effective_value_type.value!r}"
            )
        if effective_value_type == RelatedValueType.URI:
            self.uid = _validate_uri_value(self.uid)

    @classmethod
    def __parse_property_value__(cls, prop: Any) -> dict[str, Any]:
        """Parse an RFC 5545 / RFC 9253 RELATED-TO property value."""
        if isinstance(prop, ParsedProperty):
            validate_standard_params(prop)
            data: dict[str, Any] = {}
            if (raw_reltype := prop.get_parameter_value("RELTYPE")) is not None:
                data["reltype"] = raw_reltype
            raw_value_type = prop.get_parameter_value("VALUE")
            if raw_value_type is not None:
                try:
                    value_type = RelatedValueType(raw_value_type)
                except ValueError as err:
                    raise ValueError(
                        f"Unsupported VALUE type for RELATED-TO: {raw_value_type!r}"
                    ) from err
            else:
                value_type = RelatedValueType.UID
            if value_type != RelatedValueType.UID:
                data["value_type"] = value_type
            if (raw_gap := prop.get_parameter_value("GAP")) is not None:
                data["gap"] = _parse_gap_param(raw_gap)
            if value_type == RelatedValueType.URI:
                # URI syntax is validated once in __post_init__.
                data["uid"] = prop.value
            else:
                data["uid"] = TextEncoder.__parse_property_value__(prop)
            return data
        return {"uid": prop}

    @classmethod
    def __encode_property__(cls, value: RelatedTo) -> ParsedProperty:
        """Encode the property."""
        effective_value_type = value.value_type or RelatedValueType.UID
        if effective_value_type == RelatedValueType.URI:
            prop = ParsedProperty(name="", value=str(value.uid))
        else:
            prop = TextEncoder.__encode_property__(value.uid)
        params: list[ParsedPropertyParameter] = []
        if effective_value_type != RelatedValueType.UID:
            params.append(
                ParsedPropertyParameter(
                    name="VALUE",
                    values=[effective_value_type.value],
                )
            )
        if reltype := value.reltype:
            params.append(
                ParsedPropertyParameter(
                    name="RELTYPE",
                    values=[
                        reltype.value
                        if isinstance(reltype, enum.Enum)
                        else str(reltype)
                    ],
                )
            )
        if value.gap is not None:
            params.append(
                ParsedPropertyParameter(
                    name="GAP",
                    values=[DurationEncoder.__encode_property_json__(value.gap)],
                )
            )
        if params:
            prop.params = params
        return prop
