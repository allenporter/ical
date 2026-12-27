"""Live pytest-marker collection, xfail traceability, and granularity ratchet.

Enforces that every spec invariant linked by an RFC registered in
`docs/rfcs/status/index.yaml` is exercised by at least one live compliance test
carrying `@pytest.mark.spec_invariant(...)`, that markers only reference known
invariant IDs with positional string arguments, that skipped tests do not count
as live coverage, that no `production_grade` requirement depends on an
`xfail`-marked invariant test, and that RFC YAML `covers:` lists and invariant
maturity links stay within granularity bounds.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import pytest
import yaml

from ..checks.harness import ALL_INVARIANTS

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
SPEC_DIR = Path(__file__).resolve().parent.parent
RFC_STATUS_INDEX = REPO_ROOT / "docs" / "rfcs" / "status" / "index.yaml"
XFAIL_ISSUE_RE = re.compile(r"#\d+")
MAX_SPEC_XFAIL_SITES = 5
MAX_SPEC_XFAIL_ITEMS = 5
ALL_STATE_TRANSITION_SHORTHAND = "ALL_STATE_TRANSITION"
STATE_TRANSITION_PREFIXES = ("I-C-", "I-K-", "I-T-")
ALL_INVARIANT_IDS: frozenset[str] = frozenset(inv.id for inv in ALL_INVARIANTS)
STATE_TRANSITION_IDS: frozenset[str] = frozenset(
    inv.id for inv in ALL_INVARIANTS if inv.id.startswith(STATE_TRANSITION_PREFIXES)
)

# Granularity ratchet thresholds and legacy allowlists.
# Tighten entries downward whenever umbrella sections or shared invariants are split.
MAX_SECTION_COVERS = 3

LEGACY_OVERSIZED_COVERS: Mapping[str, int] = {
    "RFC 5546 §3.2.1": 9,
    "RFC 5546 §3.4.1": 9,
    "RFC 8984 §1.4.1": 5,
    "RFC 8984 §2.1": 5,
    "RFC 8984 §4.2.3": 5,
    "RFC 8984 §4.3": 6,
    "RFC 8984 §4.4.2": 5,
    "RFC 8984 §5.1.3": 4,
}

LEGACY_MIXED_MATURITY_INVARIANTS: frozenset[str] = frozenset(
    {
        "I-C-001",
        "I-C-003",
        "I-C-012",
        "I-K-001",
        "I-T-005",
        "I-T-010",
        "I-W-002",
        "I-W-005",
        "I-W-009",
        "I-W-015",
        "I-W-021",
    }
)


class _MarkLike(Protocol):
    """Minimal subset of `pytest.Mark` inspected by the coverage gate."""

    @property
    def name(self) -> str: ...

    @property
    def args(self) -> tuple[Any, ...]: ...

    @property
    def kwargs(self) -> Mapping[str, Any]: ...


class _MarkedItem(Protocol):
    """Minimal subset of `pytest.Item` inspected by the coverage gate."""

    @property
    def nodeid(self) -> str: ...

    def iter_markers(self, name: str | None = None) -> Iterable[_MarkLike]: ...

    def get_closest_marker(self, name: str) -> _MarkLike | None: ...


@dataclass(frozen=True)
class RegisteredRfcScope:
    """In-scope invariants and production-grade links loaded from `index.yaml`."""

    in_scope_invariants: frozenset[str]
    production_grade_links: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class CollectedCoverage:
    """Collected marker coverage and any malformed `spec_invariant` marker errors."""

    by_id: dict[str, list[tuple[str, bool]]]
    marker_errors: tuple[str, ...]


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


def _record_item_markers(
    item: _MarkedItem,
    state_transition_ids: frozenset[str],
    by_id: dict[str, list[tuple[str, bool]]],
    marker_errors: list[str],
) -> None:
    is_skipped = item.get_closest_marker("skip") is not None
    is_xfail = item.get_closest_marker("xfail") is not None
    for marker in item.iter_markers(name="spec_invariant"):
        if not marker.args or marker.kwargs:
            marker_errors.append(
                f"Invalid @pytest.mark.spec_invariant on {item.nodeid}: "
                "pass one or more positional invariant ID strings (no keyword args)"
            )
            continue
        if is_skipped:
            continue
        for arg in marker.args:
            expanded = (
                state_transition_ids
                if arg == ALL_STATE_TRANSITION_SHORTHAND
                else frozenset({str(arg)})
            )
            for inv_id in expanded:
                by_id.setdefault(inv_id, []).append((item.nodeid, is_xfail))


def collect_invariant_coverage(
    items: Iterable[_MarkedItem],
    state_transition_ids: frozenset[str],
) -> CollectedCoverage:
    """Map each marked invariant ID to `(nodeid, is_xfail)` pairs and marker errors."""
    by_id: dict[str, list[tuple[str, bool]]] = {}
    marker_errors: list[str] = []
    for item in items:
        _record_item_markers(item, state_transition_ids, by_id, marker_errors)
    return CollectedCoverage(by_id=by_id, marker_errors=tuple(marker_errors))


def find_coverage_violations(
    scope: RegisteredRfcScope,
    coverage: CollectedCoverage,
    *,
    known_invariant_ids: frozenset[str] = ALL_INVARIANT_IDS,
) -> list[str]:
    """Return malformed-marker, unknown-ID, missing-test, and prod-xfail violations."""
    violations = list(coverage.marker_errors)
    violations.extend(
        f"Unknown invariant ID {inv_id!r} in @pytest.mark.spec_invariant on: "
        f"{', '.join(nodeid for nodeid, _ in coverage.by_id[inv_id])}"
        for inv_id in sorted(set(coverage.by_id) - known_invariant_ids)
    )
    violations.extend(
        f"In-scope invariant {inv_id} has 0 live tests marked with @pytest.mark.spec_invariant"
        for inv_id in sorted(scope.in_scope_invariants)
        if not coverage.by_id.get(inv_id)
    )
    for req_id, inv_id in scope.production_grade_links:
        xfailed_nodes = [
            nodeid for nodeid, is_xfail in coverage.by_id.get(inv_id, []) if is_xfail
        ]
        if xfailed_nodes:
            violations.append(
                f"production_grade requirement {req_id} links to {inv_id} with xfail live test(s): "
                f"{', '.join(xfailed_nodes)}"
            )
    return violations


def _check_capped_ratchet(
    observed: Mapping[str, int],
    legacy_caps: Mapping[str, int],
    *,
    max_allowed: int,
    allowlist_name: str,
    new_msg: str,
    growth_msg: str,
) -> list[str]:
    """Compare observed counts against a legacy cap map and flag new, grown, or stale items."""
    violations: list[str] = []
    for key, count in sorted(observed.items()):
        cap = legacy_caps.get(key)
        if cap is None:
            violations.append(
                new_msg.format(key=key, count=count, max_allowed=max_allowed)
            )
        elif count > cap:
            violations.append(growth_msg.format(key=key, cap=cap, count=count))
        elif count < cap:
            violations.append(
                f"Loose {allowlist_name} cap on {key!r} ({cap} > observed {count}): "
                f"lower the cap to {count} to tighten the ratchet."
            )
    violations.extend(
        f"Stale {allowlist_name} allowlist entry {key!r}: "
        "remove it to tighten the ratchet."
        for key in sorted(set(legacy_caps) - set(observed))
    )
    return violations


def _collect_yaml_granularity(index_path: Path) -> tuple[dict[str, int], set[str]]:
    """Collect oversized `covers:` counts and mixed-maturity invariant IDs from RFC YAMLs."""
    entries = yaml.safe_load(index_path.read_text(encoding="utf-8")) or []
    oversized_covers: dict[str, int] = {}
    inv_maturities: dict[str, set[str]] = {}

    for entry in entries:
        status_path = index_path.parent / str(entry["file"])
        doc = yaml.safe_load(status_path.read_text(encoding="utf-8")) or {}
        rfc_label = str(doc.get("rfc", ""))
        for section in doc.get("sections") or []:
            covers = section.get("covers") or []
            if len(covers) > MAX_SECTION_COVERS:
                oversized_covers[f"{rfc_label} §{section['id']}"] = len(covers)
            for req in section.get("requirements") or []:
                maturity = str(req.get("maturity", ""))
                for inv_id in req.get("invariants") or []:
                    inv_maturities.setdefault(str(inv_id), set()).add(maturity)

    mixed_invs = {
        inv_id
        for inv_id, maturities in inv_maturities.items()
        if "production_grade" in maturities and len(maturities) > 1
    }
    return oversized_covers, mixed_invs


def find_granularity_violations(
    index_path: Path,
    *,
    legacy_oversized_covers: Mapping[str, int] = LEGACY_OVERSIZED_COVERS,
    legacy_mixed_maturity: frozenset[str] = LEGACY_MIXED_MATURITY_INVARIANTS,
) -> list[str]:
    """Return granularity ratchet violations across RFC YAML covers and maturity links."""
    observed_covers, observed_mixed = _collect_yaml_granularity(index_path)
    violations = _check_capped_ratchet(
        observed_covers,
        legacy_oversized_covers,
        max_allowed=MAX_SECTION_COVERS,
        allowlist_name="LEGACY_OVERSIZED_COVERS",
        new_msg=(
            "Oversized covers list on {key} ({count} > {max_allowed}): "
            "split into narrower per-feature sections."
        ),
        growth_msg=(
            "Legacy covers list on {key} grew from {cap} to {count}: "
            "do not expand umbrella buckets."
        ),
    )
    for inv_id in sorted(observed_mixed - legacy_mixed_maturity):
        violations.append(
            f"Invariant {inv_id} is shared across mixed production_grade and "
            "non-production_grade REQs: split into separate invariants."
        )
    for inv_id in sorted(legacy_mixed_maturity - observed_mixed):
        violations.append(
            f"Stale LEGACY_MIXED_MATURITY_INVARIANTS allowlist entry {inv_id!r}: "
            "remove it to tighten the ratchet."
        )
    return violations


def _is_pytest_mark_xfail(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "xfail"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "pytest"
    )


def _is_pytest_xfail(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "xfail"
        and isinstance(node.value, ast.Name)
        and node.value.id == "pytest"
    )


def _collect_module_string_constants(tree: ast.Module) -> dict[str, str]:
    constants: dict[str, str] = {}
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            constants[stmt.targets[0].id] = stmt.value.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        ):
            constants[stmt.target.id] = stmt.value.value
    return constants


def _check_xfail_call(
    call: ast.Call, location: str, constants: Mapping[str, str]
) -> list[str]:
    violations: list[str] = []
    kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}

    strict_node = kwargs.get("strict")
    if not (isinstance(strict_node, ast.Constant) and strict_node.value is True):
        violations.append(f"{location}: pytest.mark.xfail must set strict=True")

    reason_node = kwargs.get("reason")
    if reason_node is None:
        violations.append(
            f"{location}: pytest.mark.xfail must set reason citing a GitHub issue (#<number>)"
        )
        return violations

    resolved: str | None = None
    if isinstance(reason_node, ast.Constant) and isinstance(reason_node.value, str):
        resolved = reason_node.value
    elif isinstance(reason_node, ast.Name) and reason_node.id in constants:
        resolved = constants[reason_node.id]

    if resolved is not None and not XFAIL_ISSUE_RE.search(resolved):
        violations.append(
            f"{location}: pytest.mark.xfail reason {resolved!r} must cite a GitHub issue (#<number>)"
        )
    return violations


def find_xfail_ast_violations(
    spec_dir: Path,
    *,
    max_xfail_sites: int = MAX_SPEC_XFAIL_SITES,
) -> list[str]:
    """Return AST hygiene and count-ratchet violations for `xfail` across `spec_dir`."""
    violations: list[str] = []
    site_count = 0

    for path in sorted(spec_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        constants = _collect_module_string_constants(tree)
        rel = path.relative_to(spec_dir).as_posix()
        called_funcs = {
            id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
        }

        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_pytest_mark_xfail(node.func):
                site_count += 1
                violations.extend(
                    _check_xfail_call(node, f"{rel}:{node.lineno}", constants)
                )
            elif isinstance(node, ast.Call) and _is_pytest_xfail(node.func):
                violations.append(
                    f"{rel}:{node.lineno}: use @pytest.mark.xfail(strict=True, "
                    "reason='... (#N)') instead of imperative pytest.xfail()"
                )
            elif (
                isinstance(node, ast.Attribute)
                and _is_pytest_mark_xfail(node)
                and id(node) not in called_funcs
            ):
                site_count += 1
                violations.append(
                    f"{rel}:{node.lineno}: bare pytest.mark.xfail must be called "
                    "with strict=True and reason citing a GitHub issue (#<number>)"
                )

    if site_count > max_xfail_sites:
        violations.append(
            f"Spec xfail site count grew from {max_xfail_sites} to {site_count}: "
            "burn down existing xfails before adding new ones or update MAX_SPEC_XFAIL_SITES."
        )
    elif site_count < max_xfail_sites:
        violations.append(
            f"Loose MAX_SPEC_XFAIL_SITES cap ({max_xfail_sites} > observed {site_count}): "
            f"lower MAX_SPEC_XFAIL_SITES to {site_count} to tighten the ratchet."
        )
    return violations


def find_live_xfail_violations(
    items: Iterable[_MarkedItem],
    *,
    max_xfail_items: int = MAX_SPEC_XFAIL_ITEMS,
) -> list[str]:
    """Return runtime hygiene and count-ratchet violations for collected spec xfails."""
    violations: list[str] = []
    xfail_item_count = 0

    for item in items:
        if not item.nodeid.startswith("tests/spec/"):
            continue
        xfail_markers = list(item.iter_markers(name="xfail"))
        if not xfail_markers:
            continue
        xfail_item_count += 1
        for marker in xfail_markers:
            if marker.kwargs.get("strict") is not True:
                violations.append(f"{item.nodeid}: xfail marker must set strict=True")
            reason = marker.kwargs.get("reason")
            if not isinstance(reason, str) or not XFAIL_ISSUE_RE.search(reason):
                violations.append(
                    f"{item.nodeid}: xfail marker reason {reason!r} must cite "
                    "a GitHub issue (#<number>)"
                )

    if xfail_item_count > max_xfail_items:
        violations.append(
            f"Live spec xfail count grew from {max_xfail_items} to {xfail_item_count}: "
            "burn down existing xfails or update MAX_SPEC_XFAIL_ITEMS."
        )
    elif xfail_item_count < max_xfail_items:
        violations.append(
            f"Loose MAX_SPEC_XFAIL_ITEMS cap ({max_xfail_items} > observed {xfail_item_count}): "
            f"lower MAX_SPEC_XFAIL_ITEMS to {xfail_item_count} to tighten the ratchet."
        )
    return violations


def test_spec_xfail_ast_hygiene_and_ratchet() -> None:
    """Every pytest.mark.xfail in tests/spec/ is strict, cites an issue, and stays within cap."""
    violations = find_xfail_ast_violations(SPEC_DIR)
    assert not violations, "\n".join(violations)


def test_spec_live_xfail_hygiene_and_ratchet(
    request: pytest.FixtureRequest,
) -> None:
    """Every collected xfail in tests/spec/ is strict, cites an issue, and stays within cap."""
    collected_files = {item.path.name for item in request.session.items}
    required_files = [
        "test_abnf_grammar.py",
        "test_corpus_wire.py",
        "test_rfc7529_compliance.py",
    ]
    missing_files = [name for name in required_files if name not in collected_files]
    if missing_files:
        pytest.skip(
            f"Partial test run missing {', '.join(missing_files)}: "
            "run tests/spec/ or ./script/test to verify live xfail collection."
        )

    violations = find_live_xfail_violations(request.session.items)
    assert not violations, "\n".join(violations)


def test_rfc_rule_and_invariant_granularity_ratchet() -> None:
    """No new coarse `covers:` buckets or mixed-maturity shared invariants."""
    violations = find_granularity_violations(RFC_STATUS_INDEX)
    assert not violations, "\n".join(violations)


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
    kwargs: Mapping[str, Any] = field(default_factory=dict)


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
    assert set(coverage.by_id) == STATE_TRANSITION_IDS


def test_find_coverage_violations_detects_missing_live_test() -> None:
    """An in-scope invariant with 0 collected tests fails the gate."""
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset({"I-T-010"}),
        production_grade_links=(("REQ-9253-5-1", "I-T-010"),),
    )
    violations = find_coverage_violations(
        scope, CollectedCoverage(by_id={}, marker_errors=())
    )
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


def test_collect_invariant_coverage_excludes_skipped_tests() -> None:
    """Tests marked with @pytest.mark.skip do not count toward live coverage."""
    item = _FakeItem(
        nodeid="tests/spec/test_demo.py::test_skipped",
        markers=(
            _FakeMarker("spec_invariant", ("I-T-010",)),
            _FakeMarker("skip"),
        ),
    )
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset({"I-T-010"}),
        production_grade_links=(),
    )
    coverage = collect_invariant_coverage([item], STATE_TRANSITION_IDS)
    assert coverage.by_id == {}
    violations = find_coverage_violations(scope, coverage)
    assert len(violations) == 1
    assert "0 live tests" in violations[0]


def test_collect_invariant_coverage_flags_malformed_markers() -> None:
    """Empty or keyword-argument @pytest.mark.spec_invariant markers fail the gate."""
    items = [
        _FakeItem(
            nodeid="tests/spec/test_demo.py::test_empty",
            markers=(_FakeMarker("spec_invariant", ()),),
        ),
        _FakeItem(
            nodeid="tests/spec/test_demo.py::test_kwargs",
            markers=(_FakeMarker("spec_invariant", ("I-T-010",), {"id": "I-T-010"}),),
        ),
    ]
    coverage = collect_invariant_coverage(items, STATE_TRANSITION_IDS)
    assert len(coverage.marker_errors) == 2
    scope = RegisteredRfcScope(
        in_scope_invariants=frozenset(),
        production_grade_links=(),
    )
    violations = find_coverage_violations(scope, coverage)
    assert len(violations) == 2
    assert all("Invalid @pytest.mark.spec_invariant" in v for v in violations)


def _write_synthetic_status(tmp_path: Path, rfc_doc: dict[str, Any]) -> Path:
    """Write a synthetic index.yaml and single RFC YAML under `tmp_path`."""
    rfc_file = tmp_path / "rfc_test.yaml"
    rfc_file.write_text(yaml.safe_dump(rfc_doc), encoding="utf-8")
    index_file = tmp_path / "index.yaml"
    index_file.write_text(
        yaml.safe_dump([{"rfc": "RFC 9999", "file": "rfc_test.yaml"}]),
        encoding="utf-8",
    )
    return index_file


def test_find_granularity_violations_flags_new_oversized_covers(
    tmp_path: Path,
) -> None:
    """A new section with more than MAX_SECTION_COVERS entries fails the ratchet."""
    index_file = _write_synthetic_status(
        tmp_path,
        {
            "rfc": "RFC 9999",
            "sections": [
                {
                    "id": "3.1",
                    "covers": ["3.1.1", "3.1.2", "3.1.3", "3.1.4"],
                    "requirements": [],
                }
            ],
        },
    )
    violations = find_granularity_violations(
        index_file,
        legacy_oversized_covers={},
        legacy_mixed_maturity=frozenset(),
    )
    assert len(violations) == 1
    assert "Oversized covers list on RFC 9999 §3.1 (4 > 3)" in violations[0]


def test_find_granularity_violations_flags_grown_loose_and_stale_covers(
    tmp_path: Path,
) -> None:
    """Growth beyond a legacy cap, a loose cap, or a stale allowlist entry all fail."""
    index_file = _write_synthetic_status(
        tmp_path,
        {
            "rfc": "RFC 9999",
            "sections": [
                {
                    "id": "3.1",
                    "covers": ["3.1.1", "3.1.2", "3.1.3", "3.1.4", "3.1.5"],
                    "requirements": [],
                },
                {
                    "id": "3.2",
                    "covers": ["3.2.1", "3.2.2", "3.2.3", "3.2.4"],
                    "requirements": [],
                },
            ],
        },
    )
    violations = find_granularity_violations(
        index_file,
        legacy_oversized_covers={
            "RFC 9999 §3.1": 4,
            "RFC 9999 §3.2": 6,
            "RFC 9999 §3.9": 5,
        },
        legacy_mixed_maturity=frozenset(),
    )
    assert len(violations) == 3
    assert any("grew from 4 to 5" in v for v in violations)
    assert any("Loose LEGACY_OVERSIZED_COVERS cap" in v for v in violations)
    assert any("Stale LEGACY_OVERSIZED_COVERS allowlist entry" in v for v in violations)


def test_find_granularity_violations_flags_new_and_stale_mixed_maturity(
    tmp_path: Path,
) -> None:
    """A new mixed-maturity invariant or stale allowlist entry fails the ratchet."""
    index_file = _write_synthetic_status(
        tmp_path,
        {
            "rfc": "RFC 9999",
            "sections": [
                {
                    "id": "3.1",
                    "requirements": [
                        {
                            "id": "REQ-9999-3-1",
                            "maturity": "production_grade",
                            "invariants": ["I-W-001"],
                        },
                        {
                            "id": "REQ-9999-3-2",
                            "maturity": "basic",
                            "invariants": ["I-W-001"],
                        },
                    ],
                }
            ],
        },
    )
    violations = find_granularity_violations(
        index_file,
        legacy_oversized_covers={},
        legacy_mixed_maturity=frozenset({"I-W-002"}),
    )
    assert len(violations) == 2
    assert any("Invariant I-W-001 is shared across mixed" in v for v in violations)
    assert any("Stale LEGACY_MIXED_MATURITY_INVARIANTS" in v for v in violations)


def test_find_xfail_ast_violations_accepts_valid_strict_issue_markers(
    tmp_path: Path,
) -> None:
    """Strict xfail markers citing `#<number>` (literal or constant) pass at exact cap."""
    (tmp_path / "test_ok.py").write_text(
        "\n".join(
            [
                "import pytest",
                '_REASON = "Known gap (#1076)"',
                '_TYPED_REASON: str = "Typed gap (#921)"',
                "@pytest.mark.xfail(strict=True, reason='Inline gap (#477)')",
                "def test_inline(): pass",
                "@pytest.mark.xfail(strict=True, reason=_REASON)",
                "def test_const(): pass",
                "@pytest.mark.xfail(strict=True, reason=_TYPED_REASON)",
                "def test_typed(): pass",
                "def _wrap(reasons):",
                "    return pytest.mark.xfail(strict=True, reason=reasons['k'])",
            ]
        ),
        encoding="utf-8",
    )
    assert find_xfail_ast_violations(tmp_path, max_xfail_sites=4) == []


def test_find_xfail_ast_violations_flags_hygiene_errors(tmp_path: Path) -> None:
    """Non-strict, missing-reason, unlinked-reason, bare, and imperative xfails fail."""
    (tmp_path / "test_bad.py").write_text(
        "\n".join(
            [
                "import pytest",
                "@pytest.mark.xfail(reason='Missing strict (#123)')",
                "def test_no_strict(): pass",
                "@pytest.mark.xfail(strict=True)",
                "def test_no_reason(): pass",
                "@pytest.mark.xfail(strict=True, reason='No issue link here')",
                "def test_no_issue(): pass",
                "@pytest.mark.xfail",
                "def test_bare(): pass",
                "def test_imperative():",
                "    pytest.xfail('nope')",
            ]
        ),
        encoding="utf-8",
    )
    violations = find_xfail_ast_violations(tmp_path, max_xfail_sites=4)
    assert len(violations) == 5
    assert any("must set strict=True" in v for v in violations)
    assert any("must set reason citing a GitHub issue" in v for v in violations)
    assert any("must cite a GitHub issue" in v for v in violations)
    assert any("bare pytest.mark.xfail" in v for v in violations)
    assert any("imperative pytest.xfail()" in v for v in violations)


def test_find_xfail_ast_violations_enforces_count_ratchet(tmp_path: Path) -> None:
    """AST xfail count ratchet flags both growth above cap and loose caps."""
    (tmp_path / "test_one.py").write_text(
        "\n".join(
            [
                "import pytest",
                "@pytest.mark.xfail(strict=True, reason='Tracked (#1076)')",
                "def test_one(): pass",
            ]
        ),
        encoding="utf-8",
    )
    growth = find_xfail_ast_violations(tmp_path, max_xfail_sites=0)
    assert len(growth) == 1
    assert "grew from 0 to 1" in growth[0]

    loose = find_xfail_ast_violations(tmp_path, max_xfail_sites=2)
    assert len(loose) == 1
    assert "Loose MAX_SPEC_XFAIL_SITES cap" in loose[0]


def test_find_live_xfail_violations_ignores_non_spec_and_accepts_valid() -> None:
    """Valid spec xfail passes at exact cap and non-spec items are ignored."""
    items = [
        _FakeItem(
            nodeid="tests/spec/compliance/test_demo.py::test_valid",
            markers=(
                _FakeMarker("xfail", (), {"strict": True, "reason": "Tracked (#1076)"}),
            ),
        ),
        _FakeItem(
            nodeid="tests/test_other.py::test_non_spec",
            markers=(_FakeMarker("xfail"),),
        ),
    ]
    assert find_live_xfail_violations(items, max_xfail_items=1) == []


def test_find_live_xfail_violations_flags_bad_markers_and_ratchet() -> None:
    """Live xfail gate flags missing strict/issue and enforces exact count ratchet."""
    bad_item = _FakeItem(
        nodeid="tests/spec/compliance/test_demo.py::test_bad",
        markers=(_FakeMarker("xfail", (), {"strict": False, "reason": "No link"}),),
    )
    violations = find_live_xfail_violations([bad_item], max_xfail_items=0)
    assert len(violations) == 3
    assert any("must set strict=True" in v for v in violations)
    assert any("must cite a GitHub issue" in v for v in violations)
    assert any("grew from 0 to 1" in v for v in violations)

    loose = find_live_xfail_violations([], max_xfail_items=1)
    assert len(loose) == 1
    assert "Loose MAX_SPEC_XFAIL_ITEMS cap" in loose[0]
