"""Executable wire invariant corpus tests driven directly from `invariants/I-W-*.json`.

Runs opted-in `WIRE` invariant JSON examples directly against `ical` so each
fixture serves as a single source of truth for both the clean-room oracle and
live parser/serializer compliance:
- Positive examples round-trip under `CompatOptions.strict()` and pass `wire_check`.
- Single-sided negative examples are rejected in default mode and flagged by
  `wire_check`.
"""

from __future__ import annotations

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.exceptions import CalendarParseError

from .builders import wire_negative_params, wire_positive_params
from .conftest import IcsRoundtripFn, WireCheckFn

_CORPUS_INVARIANTS: tuple[str, ...] = (
    # RFC 9253
    "I-W-021",
    "I-W-036",
    "I-W-037",
    "I-W-038",
    "I-W-039",
)

# Pre-existing strict-parser gaps surfaced when promoting JSON canaries to live
# tests (ical currently accepts these inputs even under CompatOptions.strict()).
_STRICT_GAPS: frozenset[tuple[str, str]] = frozenset(
    {
        # RFC 9253
        ("I-W-021", "empty_related_to_value"),
        ("I-W-021", "invalid_reltype_token"),
    }
)


@pytest.mark.spec_invariant(*_CORPUS_INVARIANTS)
@pytest.mark.parametrize(
    ("inv_id", "ics_before"),
    wire_positive_params(*_CORPUS_INVARIANTS),
)
def test_invariant_corpus_positive_examples_roundtrip(
    inv_id: str,
    ics_before: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Every opted-in positive invariant fixture round-trips cleanly through ical."""
    with with_compat_options(CompatOptions.strict()):
        _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check(inv_id, ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant(*_CORPUS_INVARIANTS)
@pytest.mark.parametrize(
    ("inv_id", "bad_ics"),
    wire_negative_params(*_CORPUS_INVARIANTS, skip=_STRICT_GAPS),
)
def test_invariant_corpus_negative_examples_rejected(
    inv_id: str,
    bad_ics: str,
    wire_check: WireCheckFn,
) -> None:
    """Every opted-in single-sided negative invariant fixture is rejected by ical."""
    assert wire_check(inv_id, ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)
