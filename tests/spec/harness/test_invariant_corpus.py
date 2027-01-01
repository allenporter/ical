"""Strict-mode parser gap ratchets for the executable invariant corpus.

Lives under `tests/spec/harness/` (without `@pytest.mark.spec_invariant`) so
`xfail(strict=True)` entries alert CI immediately via `XPASS(strict)` when
`ical` fixes a gap, without conflicting with `check-rfc-coverage`'s
`production_grade` invariant checks.
"""

from __future__ import annotations

import pytest

from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options
from ical.exceptions import CalendarParseError

from ..checks.harness import get_invariant
from ..checks.registry import run_wire_check
from ..checks.wire import WirePair
from ..compliance.builders import wire_strict_gap_params
from ..compliance.test_invariant_corpus import CORPUS_INVARIANTS, STRICT_GAPS


@pytest.mark.parametrize(
    ("inv_id", "bad_ics"),
    wire_strict_gap_params(*CORPUS_INVARIANTS, gaps=STRICT_GAPS),
)
def test_invariant_corpus_strict_gaps_ratchet(inv_id: str, bad_ics: str) -> None:
    """Ratchet: every documented strict-parser gap XPASSes as soon as ical fixes it."""
    assert run_wire_check(get_invariant(inv_id), WirePair(ics_after=bad_ics))
    with with_compat_options(CompatOptions.strict()), pytest.raises(CalendarParseError):
        IcsCalendarStream.calendar_from_ics(bad_ics)
