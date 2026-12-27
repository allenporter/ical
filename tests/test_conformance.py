"""Repository conformance tests for code and docstring conventions."""

import ast
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOUBLE_BACKTICK_RE = re.compile(r"(?<!`)``(?!`)")
DOCSTRING_NODE_TYPES = (
    ast.Module,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
)


def _iter_python_files(*directories: str) -> list[Path]:
    files: list[Path] = []
    for directory in directories:
        root = REPO_ROOT / directory
        if root.is_dir():
            files.extend(sorted(root.rglob("*.py")))
    return files


def _imports_pytest_mark(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "pytest"
        and any(alias.name == "mark" and alias.asname is None for alias in node.names)
        for node in ast.walk(tree)
    )


def _is_pytest_asyncio_attr(node: ast.Attribute, *, has_mark_import: bool) -> bool:
    if node.attr != "asyncio":
        return False
    mark = node.value
    if isinstance(mark, ast.Attribute) and mark.attr == "mark":
        return isinstance(mark.value, ast.Name) and mark.value.id == "pytest"
    return has_mark_import and isinstance(mark, ast.Name) and mark.id == "mark"


class _PytestAsyncioMarkVisitor(ast.NodeVisitor):
    """Collect redundant pytest.mark.asyncio usages while allowing parameterized overrides."""

    def __init__(self, *, path: str, has_mark_import: bool) -> None:
        self._path = path
        self._has_mark_import = has_mark_import
        self.violations: list[str] = []

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute) and _is_pytest_asyncio_attr(
            node.func, has_mark_import=self._has_mark_import
        ):
            if not node.args and not node.keywords:
                self.violations.append(
                    f"{self._path}:{node.lineno}: redundant pytest.mark.asyncio (asyncio_mode = 'auto' is enabled)"
                )
            return
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if _is_pytest_asyncio_attr(node, has_mark_import=self._has_mark_import):
            self.violations.append(
                f"{self._path}:{node.lineno}: redundant pytest.mark.asyncio (asyncio_mode = 'auto' is enabled)"
            )
            return
        self.generic_visit(node)


def _find_pytest_asyncio_marks(source: str, path: str) -> list[str]:
    if "asyncio" not in source:
        return []
    tree = ast.parse(source, filename=path)
    visitor = _PytestAsyncioMarkVisitor(
        path=path, has_mark_import=_imports_pytest_mark(tree)
    )
    visitor.visit(tree)
    return visitor.violations


def _extract_docstring_node(node: ast.AST) -> tuple[int, str] | None:
    if not isinstance(node, DOCSTRING_NODE_TYPES) or not node.body:
        return None
    first = node.body[0]
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return first.lineno, first.value.value
    return None


def _find_double_backtick_docstrings(source: str, path: str) -> list[str]:
    if "``" not in source:
        return []
    tree = ast.parse(source, filename=path)
    violations: list[str] = []
    for node in ast.walk(tree):
        doc = _extract_docstring_node(node)
        if doc is None:
            continue
        lineno, text = doc
        if DOUBLE_BACKTICK_RE.search(text):
            violations.append(
                f"{path}:{lineno}: docstring uses reST double backticks; use single backticks for Markdown/pdoc"
            )
    return violations


def test_no_pytest_mark_asyncio() -> None:
    """Verify tests do not use redundant pytest.mark.asyncio markers."""
    violations: list[str] = []
    for py_file in _iter_python_files("tests"):
        rel_path = str(py_file.relative_to(REPO_ROOT))
        violations.extend(
            _find_pytest_asyncio_marks(py_file.read_text(encoding="utf-8"), rel_path)
        )
    assert violations == [], "\n".join(violations)


def test_no_double_backticks_in_docstrings() -> None:
    """Verify Python docstrings use Markdown single backticks instead of reST double backticks."""
    violations: list[str] = []
    for py_file in _iter_python_files("ical", "tests"):
        rel_path = str(py_file.relative_to(REPO_ROOT))
        violations.extend(
            _find_double_backtick_docstrings(
                py_file.read_text(encoding="utf-8"), rel_path
            )
        )
    assert violations == [], "\n".join(violations)


@pytest.mark.parametrize(
    ("source", "expected_count"),
    [
        ("@pytest.mark.asyncio\nasync def test_a(): pass\n", 1),
        ("@pytest.mark.asyncio()\nasync def test_a(): pass\n", 1),
        ("pytestmark = pytest.mark.asyncio\n", 1),
        ("from pytest import mark\n@mark.asyncio\nasync def test_a(): pass\n", 1),
        ('@pytest.mark.asyncio(loop_scope="module")\nasync def test_a(): pass\n', 0),
        ("mark.asyncio\n", 0),
        ("async def test_a(): pass\n", 0),
        ('TEXT = "@pytest.mark.asyncio"\n', 0),
    ],
)
def test_pytest_asyncio_mark_detector(source: str, expected_count: int) -> None:
    """Verify the AST checker detects redundant pytest.mark.asyncio usages."""
    assert len(_find_pytest_asyncio_marks(source, "sample.py")) == expected_count


@pytest.mark.parametrize(
    ("source", "expected_count"),
    [
        ('"""Module with ``rst`` code."""\n', 1),
        ('def f():\n    """Use ``arg`` here."""\n', 1),
        ('class C:\n    """Class ``C``."""\n', 1),
        ('async def f():\n    """Async ``f``."""\n', 1),
        ('"""Markdown `code` is fine."""\n', 0),
        ('"""Fenced block:\n\n```python\nx = 1\n```\n"""\n', 0),
        ('VALUE = "``not a docstring``"\n', 0),
    ],
)
def test_double_backtick_docstring_detector(source: str, expected_count: int) -> None:
    """Verify the AST checker flags reST double backticks in docstrings but allows Markdown fences."""
    assert len(_find_double_backtick_docstrings(source, "sample.py")) == expected_count
