"""Tests for the import boundary of `ical.rrule`."""

from __future__ import annotations

import ast
import pathlib

import pytest

import ical.rrule

_PACKAGE = pathlib.Path(ical.rrule.__file__).parent
# `ical.rrule` is a standalone lower layer (below `ical.types.recur`), so it
# must not import `ical.types`, `pydantic`, `dateutil`, or higher-level modules.
_ALLOWED_ICAL = ("ical.exceptions", "ical.util", "ical.rrule")
_FORBIDDEN_ROOTS = frozenset({"pydantic", "dateutil"})


def _imports(path: pathlib.Path) -> tuple[list[str], list[str]]:
    """Return `(ical_modules, forbidden_third_party)` imported by `path`."""
    ical_mods: list[str] = []
    forbidden: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                root = node.module.split(".")[0]
                if root == "ical":
                    ical_mods.append(node.module)
                elif root in _FORBIDDEN_ROOTS:
                    forbidden.append(node.module)
            elif node.level > 1 and node.module:
                # Relative parent import like `from ..exceptions import ...`
                ical_mods.append(f"ical.{node.module}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root == "ical":
                    ical_mods.append(alias.name)
                elif root in _FORBIDDEN_ROOTS:
                    forbidden.append(alias.name)
    return ical_mods, forbidden


@pytest.mark.parametrize(
    "path", sorted(_PACKAGE.glob("*.py")), ids=lambda path: path.name
)
def test_imports_stay_within_boundary(path: pathlib.Path) -> None:
    """`ical.rrule` has no dependency on `ical.types`, `pydantic`, or `dateutil`."""
    ical_mods, forbidden = _imports(path)
    assert [m for m in ical_mods if not m.startswith(_ALLOWED_ICAL)] == []
    assert forbidden == []
