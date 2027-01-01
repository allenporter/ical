"""Golden, example, and compat `.ics` corpus wire & timeline invariant sweeps.

Applies `I-W-001` through `I-W-012` across `tests/testdata/`,
`tests/examples/testdata/`, and `tests/compat/testdata/` (under
`enable_compat_mode()`), plus `CheckedTimeline` and strict round-trip
occurrence/DST preservation across event fixtures.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import pathlib
from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.event import Event

from .conftest import CRLF_OPTIONS, WireCheckFn
from ..checked_timeline import CheckedTimeline
from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair
from ..ical_bridge import format_ical_rid


def _xfail_params(
    cases: list[tuple[str, Any]], known_xfails: dict[str, str]
) -> list[Any]:
    """Wrap `(case_id, value)` pairs as pytest params with strict xfails."""
    return [
        pytest.param(
            value,
            id=case_id,
            marks=(
                pytest.mark.xfail(strict=True, reason=known_xfails[case_id])
                if case_id in known_xfails
                else ()
            ),
        )
        for case_id, value in cases
    ]


_EXAMPLE_FIXTURES = sorted(pathlib.Path("tests/examples/testdata").glob("*.ics"))
_COMPAT_FIXTURES = sorted(pathlib.Path("tests/compat/testdata").glob("*.ics"))
_GOLDEN_FIXTURES = sorted(
    [
        *pathlib.Path("tests/testdata").glob("*.ics"),
        *_EXAMPLE_FIXTURES,
    ]
)

# Exact I-W-002 diffs expected where enable_compat_mode() intentionally rewrites
# or drops non-IANA TZIDs so any non-TZID parameter loss still fails loudly.
_COMPAT_REWRITTEN_TZID_ERRORS = {
    "tests/compat/testdata/office_365_extended_timezone.ics": frozenset(
        {
            "VCALENDAR[0]/VEVENT[0]/dtstart: missing [('TZID', ('W. Europe Standard Time',))] (actual=[('TZID', ('Europe/Berlin',))])",
            "VCALENDAR[0]/VEVENT[0]/dtend: missing [('TZID', ('W. Europe Standard Time',))] (actual=[('TZID', ('Europe/Berlin',))])",
        }
    ),
    "tests/compat/testdata/office_365_invalid_timezone.ics": frozenset(
        {
            "VCALENDAR[0]/VEVENT[0]/dtstart: missing [('TZID', ('Customized Time Zone',))] (actual=[])",
            "VCALENDAR[0]/VEVENT[0]/dtend: missing [('TZID', ('Customized Time Zone',))] (actual=[])",
        }
    ),
}

_CORPUS_EVENT_CASES = [
    pytest.param(
        path,
        use_compat,
        id=f"{'compat' if use_compat else 'examples'}/{path.stem}",
    )
    for path, use_compat in [
        *[(p, True) for p in _COMPAT_FIXTURES],
        *[(p, False) for p in _EXAMPLE_FIXTURES],
    ]
    if "BEGIN:VEVENT" in path.read_text("utf-8").upper()
]

# Fixtures that intentionally contain malformed VALUE/TZID parameters that
# parsing normalizes or discards by design; excluded from I-W-002 parameter conservation.
_MALFORMED_PARAM_FIXTURES = {
    "tests/testdata/todo-invalid-dtstart-tzid.ics",
    "tests/testdata/unknown_value_custom.ics",
    "tests/testdata/unknown_value_proton_mail.ics",
    # Malformed EXDATE;VALUE=DATE on a DATE-TIME DTSTART series (RFC 5545 §3.8.5.1 /
    # I-C-011); ical intentionally coerces EXDATE to DATE-TIME matching DTSTART's TZID.
    "tests/examples/testdata/google_calendar_invalid_offset.ics",
}

_FIXTURE_PARAM_CASES = [
    pytest.param(path, id=path.as_posix())
    for path in _GOLDEN_FIXTURES
    if path.as_posix() not in _MALFORMED_PARAM_FIXTURES
]

# Strict xfail burndown table for real RFC 5545 VALARM violations re-emitted by ical.
_KNOWN_FIXTURE_VALARM_VIOLATIONS: dict[str, str] = {
    "tests/testdata/duration_negative.ics": (
        "ical deliberately preserves negative VALARM DURATION (-P13DT15H) for #477 compat"
    ),
}

_FIXTURE_VALARM_CASES = _xfail_params(
    [
        (path.as_posix(), path)
        for path in _GOLDEN_FIXTURES
        if "BEGIN:VALARM" in path.read_text("utf-8").upper()
    ],
    _KNOWN_FIXTURE_VALARM_VIOLATIONS,
)


def _common_wire_checks(
    ics_in: str, ics1: str, ics_crlf: str, ics2: str
) -> list[tuple[str, WirePair]]:
    """Build the shared wire-invariant check list for golden and compat fixtures."""
    return [
        ("I-W-001", WirePair(ics_after=ics_crlf)),
        ("I-W-003", WirePair(ics_before=ics1, ics_after=ics2)),
        ("I-W-004", WirePair(ics_before=ics_in, ics_after=ics1)),
        ("I-W-005", WirePair(ics_after=ics1)),
        ("I-W-006", WirePair(ics_after=ics1)),
        ("I-W-007", WirePair(ics_after=ics1)),
        ("I-W-009", WirePair(ics_after=ics1)),
        ("I-W-010", WirePair(ics_after=ics1)),
        ("I-W-011", WirePair(ics_after=ics1)),
        ("I-W-012", WirePair(ics_after=ics1)),
        ("I-W-050", WirePair(ics_after=ics1)),
    ]


def _parse_corpus_fixture(
    fixture_path: pathlib.Path,
    *,
    use_compat: bool,
    compat_parse: Callable[[str], Calendar],
) -> tuple[str, Calendar]:
    """Read and parse a corpus fixture strictly or under `enable_compat_mode()`."""
    ics_in = fixture_path.read_text("utf-8")
    if use_compat:
        return ics_in, compat_parse(ics_in)
    return ics_in, IcsCalendarStream.calendar_from_ics(ics_in)


def _fixture_horizon_end(
    cal: Calendar, tz: datetime.tzinfo, first_start: datetime.datetime
) -> datetime.datetime:
    """Span all finite event ends, overrides, and UNTIL values (capped at 4 years)."""
    bounds = [first_start, *(ev.timespan_of(tz).end_utc for ev in cal.events)]
    for ev in cal.events:
        if ev.rrule is not None and ev.rrule.until is not None:
            until = ev.rrule.until
            if isinstance(until, datetime.datetime):
                bounds.append(
                    (until if until.tzinfo else until.replace(tzinfo=tz)).astimezone(
                        datetime.UTC
                    )
                )
            else:
                bounds.append(
                    datetime.datetime(
                        until.year, until.month, until.day, tzinfo=datetime.UTC
                    )
                )
    horizon = max(
        first_start + datetime.timedelta(days=365),
        max(bounds) + datetime.timedelta(days=7),
    )
    return min(horizon, first_start + datetime.timedelta(days=365 * 4))


def _occurrence_signature(ev: Event, tz: datetime.tzinfo) -> tuple[Any, ...]:
    """Build a round-trip comparison tuple preserving UTC instants, TZID, and RECURRENCE-ID metadata."""
    span = ev.timespan_of(tz)
    return (
        ev.uid,
        format_ical_rid(ev.recurrence_id, stored=True),
        ev.recurrence_id.range if ev.recurrence_id is not None else None,
        span.start_utc,
        span.end_utc,
        str(ev.start.tzinfo) if isinstance(ev.start, datetime.datetime) else None,
        ev.summary,
    )


@pytest.mark.spec_invariant("I-W-002")
@pytest.mark.parametrize("fixture_path", _FIXTURE_PARAM_CASES)
def test_wire_invariant_golden_fixtures_preserve_parameters(
    fixture_path: pathlib.Path,
    golden_ics_cache: Callable[[pathlib.Path], tuple[str, Calendar, str]],
    wire_check: WireCheckFn,
) -> None:
    """I-W-002: Golden ICS fixtures preserve all valid property parameters on round-trip."""
    ics_in, _cal, ics_out = golden_ics_cache(fixture_path)
    errors = wire_check("I-W-002", ics_before=ics_in, ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant(
    "I-W-001",
    "I-W-003",
    "I-W-004",
    "I-W-005",
    "I-W-006",
    "I-W-007",
    "I-W-009",
    "I-W-010",
    "I-W-011",
    "I-W-012",
    "I-W-050",
)
@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[p.as_posix() for p in _GOLDEN_FIXTURES],
)
def test_wire_invariants_golden_fixtures(
    fixture_path: pathlib.Path,
    golden_ics_cache: Callable[[pathlib.Path], tuple[str, Calendar, str]],
) -> None:
    """I-W-001, I-W-003..007, I-W-009..012 hold on every golden ICS fixture."""
    ics_in, cal, ics1 = golden_ics_cache(fixture_path)
    ics_crlf = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)

    for inv_id, pair in _common_wire_checks(ics_in, ics1, ics_crlf, ics2):
        errors = run_wire_check(get_invariant(inv_id), pair)
        assert not errors, f"{fixture_path} {inv_id}: {errors}"


@pytest.mark.spec_invariant("I-W-008")
@pytest.mark.parametrize("fixture_path", _FIXTURE_VALARM_CASES)
def test_wire_invariant_golden_fixtures_valarm_valid(
    fixture_path: pathlib.Path,
    golden_ics_cache: Callable[[pathlib.Path], tuple[str, Calendar, str]],
    wire_check: WireCheckFn,
) -> None:
    """I-W-008: Serialized VALARM blocks in golden fixtures satisfy RFC 5545 §3.6.6."""
    _ics_in, _cal, ics_out = golden_ics_cache(fixture_path)
    errors = wire_check("I-W-008", ics_after=ics_out)
    assert not errors, errors


@pytest.mark.spec_invariant(
    "I-W-001",
    "I-W-002",
    "I-W-003",
    "I-W-004",
    "I-W-005",
    "I-W-006",
    "I-W-007",
    "I-W-008",
    "I-W-009",
    "I-W-010",
    "I-W-011",
    "I-W-012",
    "I-W-050",
)
@pytest.mark.parametrize(
    "fixture_path",
    _COMPAT_FIXTURES,
    ids=[p.as_posix() for p in _COMPAT_FIXTURES],
)
def test_wire_invariants_compat_fixtures(
    fixture_path: pathlib.Path,
    compat_parse: Callable[[str], Calendar],
    wire_check: WireCheckFn,
) -> None:
    """I-W-001 through I-W-012 hold after compat parse and strict ICS re-parse.

    Allows only the exact expected `TZID` rewrites/drops on the two Office 365
    timezone fixtures for `I-W-002`.
    """
    ics_in, cal = _parse_corpus_fixture(
        fixture_path, use_compat=True, compat_parse=compat_parse
    )
    ics1 = IcsCalendarStream.calendar_to_ics(cal)
    ics_crlf = IcsCalendarStream.calendar_to_ics(cal, options=CRLF_OPTIONS)
    # Serialized output from compat mode must parse cleanly in strict mode.
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)

    checks = [
        *_common_wire_checks(ics_in, ics1, ics_crlf, ics2),
        ("I-W-008", WirePair(ics_after=ics1)),
    ]
    for inv_id, pair in checks:
        errors = run_wire_check(get_invariant(inv_id), pair)
        assert not errors, f"{fixture_path} {inv_id}: {errors}"

    expected_tzid_diffs = _COMPAT_REWRITTEN_TZID_ERRORS.get(
        fixture_path.as_posix(), frozenset()
    )
    param_errors = [
        err
        for err in wire_check("I-W-002", ics_before=ics_in, ics_after=ics1)
        if err not in expected_tzid_diffs
    ]
    assert not param_errors, f"{fixture_path} I-W-002: {param_errors}"


@pytest.mark.spec_invariant("I-A-003", "I-A-004")
@pytest.mark.parametrize(("fixture_path", "use_compat"), _CORPUS_EVENT_CASES)
def test_corpus_event_timeline_invariants_and_roundtrip(
    fixture_path: pathlib.Path,
    use_compat: bool,
    compat_parse: Callable[[str], Calendar],
) -> None:
    """Compat and example event fixtures satisfy CheckedTimeline laws and preserve occurrences/DST."""
    _ics_in, cal1 = _parse_corpus_fixture(
        fixture_path, use_compat=use_compat, compat_parse=compat_parse
    )
    ics1 = IcsCalendarStream.calendar_to_ics(cal1)
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)

    for tz_name, tz in (
        ("UTC", datetime.UTC),
        ("America/New_York", zoneinfo.ZoneInfo("America/New_York")),
    ):
        first = next(iter(cal1.timeline_tz(tz)), None)
        assert first is not None, f"{fixture_path} [{tz_name}] yielded no events"
        first_start = first.timespan_of(tz).start_utc
        # Pad window start by 1 day so a shifted first occurrence stays in view.
        window_start = first_start - datetime.timedelta(days=1)
        horizon_end = _fixture_horizon_end(cal1, tz, first_start)
        checked = CheckedTimeline(
            cal1.timeline_tz(tz),
            tz,
            horizon_end=horizon_end,
            max_items=500,
            strict=True,
        )
        violations = checked.sweep_boundary_queries(max_points=4)
        assert not violations, f"{fixture_path} [{tz_name}]: {violations}"

        # Directly probe every override start/window so late overrides are not clipped by max_points.
        override_spans = [
            ev.timespan_of(tz)
            for ev in cal1.events
            if ev.recurrence_id is not None
            and ev.timespan_of(tz).end_utc + datetime.timedelta(hours=1) <= horizon_end
        ]
        for ov_span in override_spans:
            checked.at_instant(ov_span.start_utc)
            checked.overlapping(
                ov_span.start_utc - datetime.timedelta(hours=1),
                ov_span.end_utc + datetime.timedelta(hours=1),
            )

        occs_before = [
            _occurrence_signature(ev, tz)
            for ev in cal1.timeline_tz(tz).overlapping(window_start, horizon_end)
        ]
        occs_after = [
            _occurrence_signature(ev, tz)
            for ev in cal2.timeline_tz(tz).overlapping(window_start, horizon_end)
        ]
        assert occs_after == occs_before, f"{fixture_path} [{tz_name}] round-trip"
