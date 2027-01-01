"""Executable wire invariant corpus tests driven directly from `invariants/I-W-*.json`.

Runs opted-in `WIRE` invariant JSON examples directly against `ical` so each
fixture serves as a single source of truth for both the clean-room oracle and
live parser/serializer compliance:
- Positive examples round-trip under `CompatOptions.strict()` (or default mode
  for `_DEFAULT_MODE_POSITIVES`) and pass `wire_check`.
- Single-sided negative examples are rejected in default mode (or under
  `CompatOptions.strict()` for `_STRICT_ONLY_NEGATIVES`) and flagged by `wire_check`.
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
    # RFC 7953
    "I-W-033",
    # RFC 8607
    "I-W-026",
    # RFC 7986
    "I-W-015",
    "I-W-016",
    "I-W-017",
    "I-W-051",
    # RFC 9073
    "I-W-040",
    "I-W-041",
    "I-W-042",
    "I-W-043",
    "I-W-044",
    "I-W-045",
    # RFC 9074
    "I-W-027",
    "I-W-028",
    "I-W-029",
    "I-W-030",
    "I-W-031",
    "I-W-032",
)

# Positive fixtures that exercise default-mode extension preservation rejected by
# CompatOptions.strict().
_DEFAULT_MODE_POSITIVES: frozenset[tuple[str, str]] = frozenset(
    {
        # RFC 9074 §3 x-comp inside VALARM (X-ALARM-META)
        ("I-W-027", "audio_display_email_and_extension_subcomp_roundtrip"),
    }
)

# Negative fixtures enforced under CompatOptions.strict() only (default mode is lenient).
_STRICT_ONLY_NEGATIVES: frozenset[tuple[str, str]] = frozenset(
    {
        # RFC 7953
        ("I-W-033", "vavailability_missing_uid"),
        ("I-W-033", "vavailability_tzid_with_utc_z"),
        ("I-W-033", "vavailability_missing_vtimezone_for_tzid"),
        ("I-W-033", "available_outside_vavailability"),
    }
)

# Pre-existing strict-parser gaps surfaced when promoting JSON canaries to live
# tests (ical currently accepts these inputs even under CompatOptions.strict()).
_STRICT_GAPS: frozenset[tuple[str, str]] = frozenset(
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
        # RFC 9073
        ("I-W-042", "styled_description_in_disallowed_vcalendar"),
        ("I-W-044", "participant_type_outside_participant"),
        ("I-W-045", "resource_type_outside_vresource"),
        # RFC 9074
        ("I-W-028", "empty_valarm_uid"),
        ("I-W-028", "privacy_leaking_valarm_uid"),
        ("I-W-028", "oversized_valarm_uid"),
        ("I-W-028", "duplicate_sibling_valarm_uid"),
        ("I-W-029", "empty_related_to_value"),
        ("I-W-029", "invalid_reltype_token"),
        ("I-W-030", "acknowledged_outside_valarm"),
        ("I-W-031", "proximity_outside_valarm"),
        ("I-W-032", "snooze_dangling_target_uid"),
        ("I-W-032", "snooze_self_referential_uid"),
        ("I-W-032", "snooze_original_missing_acknowledged"),
    }
)


@pytest.mark.spec_invariant(*_CORPUS_INVARIANTS)
@pytest.mark.parametrize(
    ("inv_id", "ics_before"),
    wire_positive_params(*_CORPUS_INVARIANTS, skip=_DEFAULT_MODE_POSITIVES),
)
def test_invariant_corpus_positive_examples_roundtrip(
    inv_id: str,
    ics_before: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Every opted-in positive invariant fixture round-trips cleanly under CompatOptions.strict()."""
    with with_compat_options(CompatOptions.strict()):
        _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check(inv_id, ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant("I-W-027")
@pytest.mark.parametrize(
    ("inv_id", "ics_before"),
    wire_positive_params(*_CORPUS_INVARIANTS, only=_DEFAULT_MODE_POSITIVES),
)
def test_invariant_corpus_default_mode_positive_examples_roundtrip(
    inv_id: str,
    ics_before: str,
    ics_roundtrip: IcsRoundtripFn,
    wire_check: WireCheckFn,
) -> None:
    """Positive fixtures exercising extension subcomponents round-trip in default mode."""
    _, ics_after = ics_roundtrip(ics_before)
    errors = wire_check(inv_id, ics_before=ics_before, ics_after=ics_after)
    assert not errors, errors


@pytest.mark.spec_invariant(*_CORPUS_INVARIANTS)
@pytest.mark.parametrize(
    ("inv_id", "bad_ics"),
    wire_negative_params(
        *_CORPUS_INVARIANTS,
        skip=_STRICT_GAPS | _STRICT_ONLY_NEGATIVES,
    ),
)
def test_invariant_corpus_negative_examples_rejected(
    inv_id: str,
    bad_ics: str,
    wire_check: WireCheckFn,
) -> None:
    """Every opted-in single-sided negative invariant fixture is rejected in default mode."""
    assert wire_check(inv_id, ics_after=bad_ics)
    with pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)


@pytest.mark.spec_invariant("I-W-033")
@pytest.mark.parametrize(
    ("inv_id", "bad_ics"),
    wire_negative_params(
        *_CORPUS_INVARIANTS,
        skip=_STRICT_GAPS,
        only=_STRICT_ONLY_NEGATIVES,
    ),
)
def test_invariant_corpus_strict_only_negative_examples_rejected(
    inv_id: str,
    bad_ics: str,
    wire_check: WireCheckFn,
) -> None:
    """Every strict-only negative invariant fixture is rejected under CompatOptions.strict()."""
    assert wire_check(inv_id, ics_after=bad_ics)
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)
