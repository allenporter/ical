"""Executable wire invariant corpus tests driven directly from `invariants/I-W-*.json`.

Runs opted-in `WIRE` invariant JSON examples directly against `ical` so each
fixture serves as a single source of truth for both the clean-room oracle and
live parser/serializer compliance:
- Positive examples round-trip under `CompatOptions.strict()` (unless listed in
  `_DEFAULT_MODE_POSITIVES`) and pass `wire_check`.
- Single-sided negative examples are rejected in default (non-strict) mode
  (unless listed in `_STRICT_ONLY_NEGATIVES`) and flagged by `wire_check`.
- Known strict-parser gaps in `_STRICT_GAPS` run as `xfail(strict=True)`
  ratchets so fixing any gap immediately alerts CI.
"""

from __future__ import annotations

from contextlib import nullcontext

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.exceptions import CalendarParseError

from .builders import (
    wire_negative_params,
    wire_positive_params,
)
from .conftest import IcsRoundtripFn, WireCheckFn

CORPUS_INVARIANTS: tuple[str, ...] = (
    # RFC 9253
    "I-W-021",
    "I-W-036",
    "I-W-037",
    "I-W-038",
    "I-W-039",
    # RFC 7953
    "I-W-033",
    # RFC 8607
    "I-W-026",
    # RFC 7986
    "I-W-015",
    "I-W-016",
    "I-W-017",
    "I-W-051",
)

_DEFAULT_MODE_POSITIVES: frozenset[tuple[str, str]] = frozenset()

_STRICT_ONLY_NEGATIVES: frozenset[tuple[str, str]] = frozenset(
    {
        # RFC 7953: enforced under CompatOptions.strict() only.
        ("I-W-033", "vavailability_missing_uid"),
        ("I-W-033", "vavailability_tzid_with_utc_z"),
        ("I-W-033", "vavailability_missing_vtimezone_for_tzid"),
        ("I-W-033", "available_outside_vavailability"),
    }
)

STRICT_GAPS: frozenset[tuple[str, str]] = frozenset(
    {
        # RFC 9253
        ("I-W-021", "empty_related_to_value"),
        ("I-W-021", "invalid_reltype_token"),
        # RFC 7953
        ("I-W-033", "busytype_outside_vavailability"),
        # RFC 7986
        ("I-W-015", "uid_leaks_user_and_domain"),
        ("I-W-015", "empty_uid_value"),
        ("I-W-015", "uid_exceeds_254_octets"),
        ("I-W-015", "refresh_interval_on_vevent"),
        ("I-W-016", "image_on_disallowed_valarm"),
        ("I-W-017", "conference_on_disallowed_vjournal"),
    }
)


@pytest.mark.spec_invariant(*CORPUS_INVARIANTS)
@pytest.mark.parametrize(
    ("inv_id", "ics_before", "use_strict"),
    wire_positive_params(*CORPUS_INVARIANTS, default_mode=_DEFAULT_MODE_POSITIVES),
)
def test_invariant_corpus_positive_examples_roundtrip(
    inv_id: str,
    ics_before: str,
    use_strict: bool,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Every opted-in positive invariant fixture round-trips cleanly through ical."""
    ctx = with_compat_options(CompatOptions.strict()) if use_strict else nullcontext()
    with ctx:
        _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check(inv_id, ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant(*CORPUS_INVARIANTS)
@pytest.mark.parametrize(
    ("inv_id", "bad_ics", "use_strict"),
    wire_negative_params(
        *CORPUS_INVARIANTS,
        skip=STRICT_GAPS,
        strict_only=_STRICT_ONLY_NEGATIVES,
    ),
)
def test_invariant_corpus_negative_examples_rejected(
    inv_id: str,
    bad_ics: str,
    use_strict: bool,
    wire_check: WireCheckFn,
) -> None:
    """Every opted-in single-sided negative invariant fixture is rejected by ical."""
    assert wire_check(inv_id, ics_after=bad_ics)
    ctx = with_compat_options(CompatOptions.strict()) if use_strict else nullcontext()
    with ctx, pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)
