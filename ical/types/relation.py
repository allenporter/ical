"""Implementation of the RELATED-TO property."""

import enum
from dataclasses import dataclass
from typing import Any, Self

from ical.parsing.property import ParsedProperty, ParsedPropertyParameter

from .const import ExtensibleEnum
from .data_types import DATA_TYPE
from .text import TextEncoder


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

    @classmethod
    def _missing_(cls, value: object) -> Self | None:
        """Allow non-standard relationship types while rejecting empty values."""
        # RelatedTo.__encode_property__ drops falsy reltype values, so accepting ""
        # would silently turn it into PARENT on round-trip.
        if value == "":
            return None
        return super()._missing_(value)


# Disable global VALUE dispatch so explicit VALUE=UID reaches this parser
# instead of falling back to TEXT decoding (a bare str), while still rejecting
# other VALUE types.
@DATA_TYPE.register("RELATED-TO", disable_value_param=True)
@dataclass
class RelatedTo:
    """Used to represent a relationship or reference between one calendar component and another."""

    uid: str
    """The value of the related-to property is the persistent, globally unique identifier of another calendar component."""

    reltype: RelationshipType = RelationshipType.PARENT
    """Indicate the type of hierarchical relationship associated with the calendar component specified by the uid."""

    @classmethod
    def __parse_property_value__(cls, prop: Any) -> dict[str, Any]:
        """Parse a rfc5545 RELATED-TO value."""
        if isinstance(prop, ParsedProperty):
            data: dict[str, Any] = {"uid": TextEncoder.__parse_property_value__(prop)}
            has_value_param = False
            for param in prop.params or ():
                if len(param.values) > 1:
                    raise ValueError("Expected only one value for RELATED-TO parameter")
                param_name = param.name.lower()
                if param_name == "value":
                    if has_value_param:
                        raise ValueError(
                            "Expected only one VALUE parameter for RELATED-TO"
                        )
                    has_value_param = True
                    if param.values[0].upper() != "UID":
                        raise ValueError(
                            f"Unsupported VALUE type for RELATED-TO: {param.values[0]!r}"
                        )
                    continue
                data[param_name] = param.values[0]
            return data
        return {"uid": prop}

    @classmethod
    def __encode_property__(cls, value: "RelatedTo") -> ParsedProperty:
        """Encode the property."""
        prop = TextEncoder.__encode_property__(value.uid)
        if reltype := value.reltype:
            prop.params = [
                ParsedPropertyParameter(
                    name="RELTYPE",
                    values=[
                        reltype.value
                        if isinstance(reltype, enum.Enum)
                        else str(reltype)
                    ],
                )
            ]
        return prop
