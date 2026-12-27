"""Golden, example, and compat `.ics` corpus wire & timeline invariant sweeps.

Applies `I-W-001` through `I-W-012` across `tests/testdata/`,
`tests/examples/testdata/`, and `tests/compat/testdata/` (under
`enable_compat_mode()`), plus `CheckedTimeline` and strict round-trip
occurrence/DST preservation across event fixtures.
"""

from __future__ import annotations

import datetime
import functools
import pathlib
from typing import Any
import zoneinfo

import pytest

from ical.calendar import Calendar
from ical.calendar_stream import EncodeOptions, IcsCalendarStream
from ical.compat import enable_compat_mode
from ical.event import Event

from ..checked_timeline import CheckedTimeline
from ..checks.harness import ALL_INVARIANTS
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair
from ..ical_bridge import format_ical_rid

_INV_BY_ID = {inv.id: inv for inv in ALL_INVARIANTS}
_INV_WIRE_ABNF = _INV_BY_ID["I-W-001"]
_INV_PARAMS_PRESERVED = _INV_BY_ID["I-W-002"]
_INV_ROUNDTRIP_IDEMPOTENT = _INV_BY_ID["I-W-003"]
_INV_TEXT_ESCAPING = _INV_BY_ID["I-W-004"]
_INV_CALENDAR_NESTING = _INV_BY_ID["I-W-005"]
_INV_NO_DST_GAP = _INV_BY_ID["I-W-006"]
_INV_VTIMEZONE_VALID = _INV_BY_ID["I-W-007"]
_INV_VALARM_VALID = _INV_BY_ID["I-W-008"]
_INV_VFREEBUSY_VALID = _INV_BY_ID["I-W-009"]
_INV_VJOURNAL_VALID = _INV_BY_ID["I-W-010"]
_INV_RFC6868_CARET = _INV_BY_ID["I-W-011"]
_INV_VLOCATION_VALID = _INV_BY_ID["I-W-012"]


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
    pytest.param(path, id=str(path))
    for path in _GOLDEN_FIXTURES
    if str(path) not in _MALFORMED_PARAM_FIXTURES
]

# Strict xfail burndown table for real RFC 5545 VALARM violations re-emitted by ical.
_KNOWN_FIXTURE_VALARM_VIOLATIONS: dict[str, str] = {
    "tests/testdata/duration_negative.ics": (
        "ical deliberately preserves negative VALARM DURATION (-P13DT15H) for #477 compat"
    ),
}

_FIXTURE_VALARM_CASES = _xfail_params(
    [
        (str(path), path)
        for path in _GOLDEN_FIXTURES
        if "BEGIN:VALARM" in path.read_text("utf-8").upper()
    ],
    _KNOWN_FIXTURE_VALARM_VIOLATIONS,
)


@functools.cache
def _load_golden_fixture(
    fixture_path: pathlib.Path,
) -> tuple[str, Calendar, str]:
    """Parse and serialize a golden fixture once for reuse across wire invariant checks."""
    ics_in = fixture_path.read_text("utf-8")
    cal = IcsCalendarStream.calendar_from_ics(ics_in)
    ics_out = IcsCalendarStream.calendar_to_ics(cal)
    return ics_in, cal, ics_out


def _common_wire_checks(
    ics_in: str, ics1: str, ics_crlf: str, ics2: str
) -> list[tuple[Any, WirePair]]:
    """Build the shared wire-invariant check list for golden and compat fixtures."""
    return [
        (_INV_WIRE_ABNF, WirePair(ics_after=ics_crlf)),
        (_INV_ROUNDTRIP_IDEMPOTENT, WirePair(ics_before=ics1, ics_after=ics2)),
        (_INV_TEXT_ESCAPING, WirePair(ics_before=ics_in, ics_after=ics1)),
        (_INV_CALENDAR_NESTING, WirePair(ics_after=ics1)),
        (_INV_NO_DST_GAP, WirePair(ics_after=ics1)),
        (_INV_VTIMEZONE_VALID, WirePair(ics_after=ics1)),
        (_INV_VFREEBUSY_VALID, WirePair(ics_after=ics1)),
        (_INV_VJOURNAL_VALID, WirePair(ics_after=ics1)),
        (_INV_RFC6868_CARET, WirePair(ics_after=ics1)),
        (_INV_VLOCATION_VALID, WirePair(ics_after=ics1)),
    ]


def _parse_corpus_fixture(
    fixture_path: pathlib.Path, *, use_compat: bool
) -> tuple[str, Calendar]:
    """Read and parse a corpus fixture strictly or under `enable_compat_mode()`."""
    ics_in = fixture_path.read_text("utf-8")
    if use_compat:
        with enable_compat_mode(ics_in) as compat_ics:
            return ics_in, IcsCalendarStream.calendar_from_ics(compat_ics)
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
) -> None:
    """I-W-002: Golden ICS fixtures preserve all valid property parameters on round-trip."""
    ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(
        _INV_PARAMS_PRESERVED,
        WirePair(ics_before=ics_in, ics_after=ics_out),
    )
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
)
@pytest.mark.parametrize(
    "fixture_path",
    _GOLDEN_FIXTURES,
    ids=[str(p) for p in _GOLDEN_FIXTURES],
)
def test_wire_invariants_golden_fixtures(fixture_path: pathlib.Path) -> None:
    """I-W-001, I-W-003..007, I-W-009..012 hold on every golden ICS fixture."""
    ics_in, cal, ics1 = _load_golden_fixture(fixture_path)
    ics_crlf = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)

    for inv, pair in _common_wire_checks(ics_in, ics1, ics_crlf, ics2):
        errors = run_wire_check(inv, pair)
        assert not errors, f"{fixture_path} {inv.id}: {errors}"


@pytest.mark.spec_invariant("I-W-008")
@pytest.mark.parametrize("fixture_path", _FIXTURE_VALARM_CASES)
def test_wire_invariant_golden_fixtures_valarm_valid(
    fixture_path: pathlib.Path,
) -> None:
    """I-W-008: Serialized VALARM blocks in golden fixtures satisfy RFC 5545 §3.6.6."""
    _ics_in, _cal, ics_out = _load_golden_fixture(fixture_path)
    errors = run_wire_check(_INV_VALARM_VALID, WirePair(ics_after=ics_out))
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
)
@pytest.mark.parametrize(
    "fixture_path",
    _COMPAT_FIXTURES,
    ids=[str(p) for p in _COMPAT_FIXTURES],
)
def test_wire_invariants_compat_fixtures(fixture_path: pathlib.Path) -> None:
    """I-W-001 through I-W-012 hold after compat parse and strict ICS re-parse.

    Allows only the exact expected `TZID` rewrites/drops on the two Office 365
    timezone fixtures for `I-W-002`.
    """
    ics_in, cal = _parse_corpus_fixture(fixture_path, use_compat=True)
    ics1 = IcsCalendarStream.calendar_to_ics(cal)
    ics_crlf = IcsCalendarStream.calendar_to_ics(cal, options=EncodeOptions(crlf=True))
    # Serialized output from compat mode must parse cleanly in strict mode.
    cal2 = IcsCalendarStream.calendar_from_ics(ics1)
    ics2 = IcsCalendarStream.calendar_to_ics(cal2)

    checks = [
        *_common_wire_checks(ics_in, ics1, ics_crlf, ics2),
        (_INV_VALARM_VALID, WirePair(ics_after=ics1)),
    ]
    for inv, pair in checks:
        errors = run_wire_check(inv, pair)
        assert not errors, f"{fixture_path} {inv.id}: {errors}"

    expected_tzid_diffs = _COMPAT_REWRITTEN_TZID_ERRORS.get(
        str(fixture_path), frozenset()
    )
    param_errors = [
        err
        for err in run_wire_check(
            _INV_PARAMS_PRESERVED, WirePair(ics_before=ics_in, ics_after=ics1)
        )
        if err not in expected_tzid_diffs
    ]
    assert not param_errors, f"{fixture_path} I-W-002: {param_errors}"


@pytest.mark.parametrize(("fixture_path", "use_compat"), _CORPUS_EVENT_CASES)
def test_corpus_event_timeline_invariants_and_roundtrip(
    fixture_path: pathlib.Path,
    use_compat: bool,
) -> None:
    """Compat and example event fixtures satisfy CheckedTimeline laws and preserve occurrences/DST."""
    _ics_in, cal1 = _parse_corpus_fixture(fixture_path, use_compat=use_compat)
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
