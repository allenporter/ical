"""Tests for the import boundary of the RSCALE calendar-system package."""

from __future__ import annotations

import ast
import pathlib

import pytest

import ical.rscale

_PACKAGE = pathlib.Path(ical.rscale.__file__).parent
# The package may use the recurrence value types and exceptions, but nothing
# that depends on calendars, stores or timelines.
_ALLOWED = ("ical.exceptions", "ical.types.recur", "ical.rscale")


def _ical_imports(path: pathlib.Path) -> list[str]:
    """Return the absolute ical modules a file imports."""
    modules: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
        elif isinstance(node, ast.ImportFrom) and node.level > 1:
            modules.append("." * node.level + (node.module or ""))
        elif isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
    return [name for name in modules if name.split(".")[0] in ("ical", "")]


@pytest.mark.parametrize(
    "path", sorted(_PACKAGE.glob("*.py")), ids=lambda path: path.name
)
def test_imports_stay_within_boundary(path: pathlib.Path) -> None:
    """The package imports only the recurrence types and exceptions from ical."""
    assert [name for name in _ical_imports(path) if name not in _ALLOWED] == []
