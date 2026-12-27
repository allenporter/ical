"""Focused unit tests for `script/check-predicate-quality`."""

from __future__ import annotations

import ast
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT_PATH = REPO_ROOT / "script" / "check-predicate-quality"


def _load_module() -> Any:
    loader = SourceFileLoader("check_predicate_quality", str(SCRIPT_PATH))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


MOD = _load_module()


def test_find_violation_sites_matches_errors_violations_and_return_lists() -> None:
    """Detect errors/violations appends and non-empty return lists, ignoring others."""
    source = """
def check_something(x):
    errors = []
    violations = []
    other = []
    other.append("not a violation")
    if x == 1:
        errors.append("bad x")
    if x == 2:
        violations.append("worse x")
    if x == 3:
        return ["immediate error"]
    if x == 4:
        return []
    return errors + violations
"""
    sites = MOD.find_violation_sites(source, "sample.py")
    assert [(s.lineno, s.kind) for s in sites] == [
        (8, MOD.SiteKind.APPEND),
        (10, MOD.SiteKind.APPEND),
        (12, MOD.SiteKind.RETURN_LIST),
    ]


def test_disable_site_transformer_neutralizes_append_and_return_list() -> None:
    """Neutralizing a site replaces append with pass and return [...] with return []."""
    source = """
def check_a(flag):
    errors = []
    if flag:
        errors.append("boom")
    return errors

def check_b(flag):
    if flag:
        return ["boom"]
    return []
"""
    sites = MOD.find_violation_sites(source, "sample.py")
    assert len(sites) == 2

    tree = ast.parse(source, filename="sample.py")
    mut_append = MOD._mutate_site_tree(tree, sites[0])
    assert mut_append is not None
    ns_a: dict[str, Any] = {}
    exec(compile(mut_append, "sample.py", "exec"), ns_a)
    assert ns_a["check_a"](True) == []

    mut_ret = MOD._mutate_site_tree(tree, sites[1])
    assert mut_ret is not None
    ns_b: dict[str, Any] = {}
    exec(compile(mut_ret, "sample.py", "exec"), ns_b)
    assert ns_b["check_b"](True) == []


def test_discover_check_files_and_module_filter() -> None:
    """Discover all auditable check modules and filter or reject unknown names."""
    all_paths = MOD.discover_check_files()
    stems = {p.stem for p in all_paths}
    assert {"calendar", "component", "transition", "wire", "tzif"}.issubset(stems)
    assert "registry" not in stems
    assert "timespan" not in stems

    filtered = MOD.discover_check_files("rfc9253")
    assert [p.name for p in filtered] == ["rfc9253.py"]

    with pytest.raises(SystemExit, match="Unknown check module"):
        MOD.discover_check_files("nonexistent_module")


def test_uncovered_ratchet_enforces_caps_and_defaults_new_modules_to_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fail when uncovered exceeds cap, default new modules to 0, and tip when reduced."""
    dummy_site = MOD.ViolationSite(1, MOD.SiteKind.APPEND, 'errors.append("x")')
    over_cap = MOD.ModuleAuditResult(
        module="brand_new_module.py",
        total_sites=1,
        killed_sites=(),
        uncovered_sites=(dummy_site,),
        masked_sites=(),
    )
    assert MOD._check_uncovered_ratchet([over_cap]) is True
    assert "FAIL (ratchet): brand_new_module.py" in capsys.readouterr().err

    improved = MOD.ModuleAuditResult(
        module="rfc5545_props.py",
        total_sites=42,
        killed_sites=(dummy_site,),
        uncovered_sites=(),
        masked_sites=(),
    )
    assert MOD._check_uncovered_ratchet([improved]) is False
    assert "TIP: rfc5545_props.py uncovered dropped" in capsys.readouterr().out


def test_audit_module_runs_on_real_check_module() -> None:
    """Run mutation audit end-to-end against a real check module."""
    invs = MOD.load_invariants()
    invs_by_check: dict[str, list[Any]] = {}
    for inv in invs:
        invs_by_check.setdefault(inv.check, []).append(inv)

    path = MOD.discover_check_files("rfc9253")[0]
    res = MOD.audit_module(path, invs_by_check)
    assert res.module == "rfc9253.py"
    assert res.total_sites > 0
    assert (
        len(res.killed_sites) + len(res.uncovered_sites) + len(res.masked_sites)
        == res.total_sites
    )
    assert len(res.killed_sites) > 0
