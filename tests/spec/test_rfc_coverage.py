"""Live pytest-marker collection and xfail traceability gate for registered RFCs.

Enforces that every spec invariant linked by an RFC registered in
`docs/rfcs/status/index.yaml` is exercised by at least one live compliance test
carrying `@pytest.mark.spec_invariant(...)`, and that no `production_grade`
requirement depends on an `xfail`-marked invariant test.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import pytest
import yaml

from .checks.harness import ALL_INVARIANTS

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
RFC_STATUS_INDEX = REPO_ROOT / "docs" / "rfcs" / "status" / "index.yaml"
ALL_STATE_TRANSITION_SHORTHAND = "ALL_STATE_TRANSITION"
STATE_TRANSITION_PREFIXES = ("I-C-", "I-K-", "I-T-")
ALL_INVARIANT_IDS: frozenset[str] = frozenset(inv.id for inv in ALL_INVARIANTS)
STATE_TRANSITION_IDS: frozenset[str] = frozenset(
    inv.id for inv in ALL_INVARIANTS if inv.id.startswith(STATE_TRANSITION_PREFIXES)
)


class _MarkedItem(Protocol):
    """Minimal subset of `pytest.Item` inspected by the coverage gate."""

    @property
    def nodeid(self) -> str: ...

    def iter_markers(self, name: str | None = None) -> Iterable[Any]: ...

    def get_closest_marker(self, name: str) -> Any | None: ...


@dataclass(frozen=True)
class RegisteredRfcScope:
    """In-scope invariants and production-grade links loaded from `index.yaml`."""

    in_scope_invariants: frozenset[str]
    production_grade_links: tuple[tuple[str, str], ...]


def load_registered_rfc_scope(index_path: Path) -> RegisteredRfcScope:
    """Load in-scope invariants and `production_grade` REQ links from `index.yaml`."""
    entries = yaml.safe_load(index_path.read_text(encoding="utf-8")) or []
    in_scope: set[str] = set()
    prod_links: list[tuple[str, str]] = []

    for entry in entries:
        status_path = index_path.parent / str(entry["file"])
        doc = yaml.safe_load(status_path.read_text(encoding="utf-8")) or {}
        for section in doc.get("sections") or []:
            for req in section.get("requirements") or []:
                req_id = str(req["id"])
                is_prod = req.get("maturity") == "production_grade"
                linked_ids = [str(inv_id) for inv_id in req.get("invariants") or []]
                linked_ids.extend(
                    str(ref["id"]) for ref in req.get("cross_rfc_invariants") or []
                )
                for inv_id in linked_ids:
                    in_scope.add(inv_id)
                    if is_prod:
                        prod_links.append((req_id, inv_id))

    return RegisteredRfcScope(
        in_scope_invariants=frozenset(in_scope),
        production_grade_links=tuple(prod_links),
    )


def collect_invariant_coverage(
    items: Iterable[_MarkedItem],
    state_transition_ids: frozenset[str],
) -> dict[str, list[tuple[str, bool]]]:
    """Map each marked invariant ID to `(nodeid, is_xfail)` pairs from collected items."""
    coverage: dict[str, list[tuple[str, bool]]] = {}
    for item in items:
        is_xfail = item.get_closest_marker("xfail") is not None
        for marker in item.iter_markers(name="spec_invariant"):
            for arg in marker.args:
                if arg == ALL_STATE_TRANSITION_SHORTHAND:
                    expanded = state_transition_ids
                else:
                    expanded = frozenset({str(arg)})
                for inv_id in expanded:
                    coverage.setdefault(inv_id, []).append((item.nodeid, is_xfail))
    return coverage


def find_coverage_violations(
    scope: RegisteredRfcScope,
    coverage: dict[str, list[tuple[str, bool]]],
    *,
    known_invariant_ids: frozenset[str] = ALL_INVARIANT_IDS,
) -> list[str]:
    """Return unknown-marker, missing-test, and production-grade-xfail violations."""
    violations = [
        f"Unknown invariant ID {inv_id!r} in @pytest.mark.spec_invariant on: "
        f"{', '.join(nodeid for nodeid, _ in coverage[inv_id])}"
        for inv_id in sorted(set(coverage) - known_invariant_ids)
    ]
    violations.extend(
        f"In-scope invariant {inv_id} has 0 live tests marked with @pytest.mark.spec_invariant"
        for inv_id in sorted(scope.in_scope_invariants)
        if not coverage.get(inv_id)
    )
    for req_id, inv_id in scope.production_grade_links:
        xfailed_nodes = [
            nodeid for nodeid, is_xfail in coverage.get(inv_id, []) if is_xfail
        ]
        if xfailed_nodes:
            violations.append(
                f"production_grade requirement {req_id} links to {inv_id} with xfail live test(s): "
                f"{', '.join(xfailed_nodes)}"
            )
    return violations


def test_registered_rfc_invariants_have_live_tests(
    request: pytest.FixtureRequest,
) -> None:
    """Every in-scope RFC invariant has live tests and no production_grade xfails."""
    scope = load_registered_rfc_scope(RFC_STATUS_INDEX)
    assert scope.in_scope_invariants, "Expected at least one in-scope RFC invariant"

    collected_files = {item.path.name for item in request.session.items}
    required_files: list[str] = []
    if any(
        inv_id.startswith(STATE_TRANSITION_PREFIXES)
        for inv_id in scope.in_scope_invariants
    ):
        required_files.append("test_ical_compliance.py")
    if any(inv_id.startswith("I-W-") for inv_id in scope.in_scope_invariants):
        required_files.append("test_invariant_wire.py")
    missing_files = [name for name in required_files if name not in collected_files]
    if missing_files:
        pytest.skip(
            f"Partial test run missing {', '.join(missing_files)}: "
            "run tests/spec/ or ./script/test to verify live invariant collection."
        )

    coverage = collect_invariant_coverage(request.session.items, STATE_TRANSITION_IDS)
    violations = find_coverage_violations(scope, coverage)
    assert not violations, "\n".join(violations)


@dataclass(frozen=True)
class _FakeMarker:
    """Lightweight stand-in for `pytest.Mark` in unit tests."""

    name: str
    args: tuple[Any, ...] = ()


@dataclass(frozen=True)
class _FakeItem:
    """Lightweight stand-in for `pytest.Item` in unit tests."""

    nodeid: str
    markers: tuple[_FakeMarker, ...]

    def iter_markers(self, name: str | None = None) -> Iterable[_FakeMarker]:
        return [m for m in self.markers if name is None or m.name == name]

    def get_closest_marker(self, name: str) -> _FakeMarker | None:
        return next((m for m in self.markers if m.name == name), None)


def test_all_state_transition_shorthand_expands_only_c_k_t() -> None:
    """ALL_STATE_TRANSITION expands to all I-C-*, I-K-*, and I-T-* invariants."""
    assert STATE_TRANSITION_IDS
    assert all(
        inv_id.startswith(STATE_TRANSITION_PREFIXES) for inv_id in STATE_TRANSITION_IDS
    )
    assert not any(
        inv_id.startswith(("I-W-", "I-A-")) for inv_id in STATE_TRANSITION_IDS
    )
    assert "I-A-001" in ALL_INVARIANT_IDS

    item = _FakeItem(
        nodeid="tests/spec/test_ical_compliance.py::test_demo",
        markers=(_FakeMarker("spec_invariant", (ALL_STATE_TRANSITION_SHORTHAND,)),),
    )
    coverage = collect_invariant_coverage([item], STATE_TRANSITION_IDS)
    assert set(coverage) == STATE_TRANSITION_IDS


def test_find_coverage_violations_detects_missing_live_test() -> None:
    """An in-scope invariant with 0 collected tests fails the gate."""
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset({"I-T-010"}),
        production_grade_links=(("REQ-9253-5-1", "I-T-010"),),
    )
    violations = find_coverage_violations(scope, {})
    assert len(violations) == 1
    assert "I-T-010" in violations[0]
    assert "0 live tests" in violations[0]


def test_find_coverage_violations_detects_xfail_on_production_grade() -> None:
    """A production_grade requirement linked to an xfailed live test fails the gate."""
    item = _FakeItem(
        nodeid="tests/spec/test_demo.py::test_xfailed",
        markers=(
            _FakeMarker("spec_invariant", ("I-T-010",)),
            _FakeMarker("xfail"),
        ),
    )
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset({"I-T-010"}),
        production_grade_links=(("REQ-9253-5-1", "I-T-010"),),
    )
    coverage = collect_invariant_coverage([item], STATE_TRANSITION_IDS)
    violations = find_coverage_violations(scope, coverage)
    assert len(violations) == 1
    assert "REQ-9253-5-1" in violations[0]
    assert "xfail" in violations[0]


def test_find_coverage_violations_allows_xfail_on_non_production_grade() -> None:
    """An xfailed live test does not fail when no production_grade REQ links to it."""
    item = _FakeItem(
        nodeid="tests/spec/test_demo.py::test_xfailed",
        markers=(
            _FakeMarker("spec_invariant", ("I-W-002",)),
            _FakeMarker("xfail"),
        ),
    )
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset({"I-W-002"}),
        production_grade_links=(),
    )
    coverage = collect_invariant_coverage([item], STATE_TRANSITION_IDS)
    assert find_coverage_violations(scope, coverage) == []


def test_find_coverage_violations_detects_unknown_invariant_id() -> None:
    """A typo or unknown invariant ID in @pytest.mark.spec_invariant fails the gate."""
    item = _FakeItem(
        nodeid="tests/spec/test_demo.py::test_typo",
        markers=(_FakeMarker("spec_invariant", ("I-W-999",)),),
    )
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset(),
        production_grade_links=(),
    )
    coverage = collect_invariant_coverage([item], STATE_TRANSITION_IDS)
    violations = find_coverage_violations(scope, coverage)
    assert len(violations) == 1
    assert "I-W-999" in violations[0]
    assert "Unknown invariant ID" in violations[0]


def test_find_coverage_violations_allows_algebraic_invariants_without_rfc_link() -> (
    None
):
    """ALGEBRAIC (I-A-*) markers are recognized and do not require RFC YAML links."""
    item = _FakeItem(
        nodeid="tests/spec/test_invariant_timespan.py::test_timespan_exhaustive_lattice_pairs",
        markers=(_FakeMarker("spec_invariant", ("I-A-001", "I-A-004")),),
    )
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset(),
        production_grade_links=(),
    )
    coverage = collect_invariant_coverage([item], STATE_TRANSITION_IDS)
    assert find_coverage_violations(scope, coverage) == []
