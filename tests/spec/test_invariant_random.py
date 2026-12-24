"""Seeded, deterministic random operation sequences checked against every invariant.

Runs random add / edit / delete / split sequences through `CheckedStore` (a
`ReferenceStore` that asserts every `I-*` invariant around each operation, including
atomicity of rejected operations and order-independence) under `ICAL_POLICY`.
Covers floating, UTC (`Z`), DST spring-forward/fall-back TZIDs
(`America/New_York`, `Europe/London`), all-day `DATE`, `DURATION`-based components,
`RDATE`s, `VTODO`s (including due-only/dateless), cross-class transitions, clock-skewed
timestamps, and invalid patches exercising `I-T-008`.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from .checks.harness import CheckedStore
from .ical_bridge import ICAL_ERROR_TYPES, ICAL_POLICY, make_checked_ical_store
from .oracle.policy import StoreError
from .state_explorer import apply_action, sample_random_action

RANDOM_SEEDS = 2
STEPS = 12
NY = "America/New_York"
LON = "Europe/London"

INITIAL: list[dict[str, Any]] = [
    {
        "uid": "float-1",
        "summary": "Floating daily",
        "dtstart": "2025-05-01T09:00:00",
        "dtend": "2025-05-01T10:00:00",
        "rrule": "FREQ=DAILY;COUNT=5",
        "rdate": ["2025-05-08T09:00:00"],
        "exdate": ["2025-05-03T09:00:00"],
        "sequence": 0,
    },
    {
        "uid": "utc-dur-1",
        "summary": "UTC duration series",
        "dtstart": "2025-05-01T13:00:00Z",
        "duration": "PT45M",
        "rrule": "FREQ=DAILY;UNTIL=20250505T130000Z",
        "sequence": 0,
    },
    {
        "uid": "ny-dst-gap",
        "summary": "NY spring-forward",
        "dtstart": f"2025-03-08T02:30:00-05:00[{NY}]",
        "duration": "PT30M",
        "rrule": "FREQ=DAILY;COUNT=4",
        "sequence": 0,
    },
    {
        "uid": "ny-dst-fold",
        "summary": "NY fall-back hourly",
        "dtstart": f"2025-11-02T00:30:00-04:00[{NY}]",
        "dtend": f"2025-11-02T01:00:00-04:00[{NY}]",
        "rrule": "FREQ=HOURLY;COUNT=4",
        "sequence": 0,
    },
    {
        "uid": "day-1",
        "summary": "All-day",
        "dtstart": "2025-05-01",
        "dtend": "2025-05-02",
        "rrule": "FREQ=DAILY;UNTIL=20250505",
        "sequence": 0,
    },
    {
        "type": "VTODO",
        "uid": "todo-1",
        "summary": "Chore",
        "dtstart": f"2025-03-29T09:00:00+00:00[{LON}]",
        "due": f"2025-03-29T11:00:00+00:00[{LON}]",
        "rrule": "FREQ=DAILY;COUNT=4",
        "status": "NEEDS-ACTION",
        "sequence": 0,
    },
    {
        "uid": "child-1",
        "summary": "Child",
        "dtstart": "2025-05-02T15:00:00",
        "dtend": "2025-05-02T16:00:00",
        "related_to": [{"uid": "float-1", "reltype": "PARENT"}],
        "sequence": 0,
    },
]


def _run_sequence(
    store: CheckedStore,
    seed: int,
    error_types: tuple[type[Exception], ...],
    *,
    for_ical: bool,
) -> int:
    rng = random.Random(seed)
    applied = 0
    for step in range(STEPS):
        action = sample_random_action(rng, store, step, for_ical=for_ical)
        ok, _ = apply_action(store, action, error_types=error_types)
        if ok:
            applied += 1
    return applied


@pytest.mark.parametrize("seed", range(RANDOM_SEEDS))
def test_random_operation_sequences_preserve_invariants(seed: int) -> None:
    """Every invariant holds after every step of random sequences under ICAL_POLICY."""
    applied = _run_sequence(
        CheckedStore(INITIAL, policy=ICAL_POLICY),
        seed,
        (StoreError,),
        for_ical=False,
    )
    assert applied > STEPS // 2


@pytest.mark.parametrize("seed", range(RANDOM_SEEDS))
def test_random_operation_sequences_preserve_invariants_on_ical(seed: int) -> None:
    """Every invariant holds after every step of random sequences against real ical."""
    applied = _run_sequence(
        make_checked_ical_store(INITIAL), seed, ICAL_ERROR_TYPES, for_ical=True
    )
    assert applied > STEPS // 2
