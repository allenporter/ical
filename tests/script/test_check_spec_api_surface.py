"""Focused unit tests for `script/check-spec-api-surface`."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT_PATH = REPO_ROOT / "script" / "check-spec-api-surface"


def _load_module() -> Any:
    loader = SourceFileLoader("check_spec_api_surface", str(SCRIPT_PATH))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


MOD = _load_module()


def test_discover_module_apis_extracts_public_symbols_and_ignores_boilerplate() -> None:
    """Extract public classes, methods, properties, and functions while skipping private/Pydantic boilerplate."""
    source = """
from pydantic import BaseModel, field_validator, model_validator

def _private_helper():
    pass

def public_func():
    pass

async def async_public_func():
    pass

class _PrivateClass:
    def visible_in_private(self):
        pass

class SampleModel(BaseModel):
    def __init__(self):
        pass

    def _internal(self):
        pass

    @property
    def label(self) -> str:
        return "ok"

    @label.setter
    def label(self, value: str) -> None:
        pass

    def compute(self) -> int:
        return 1

    @field_validator("label")
    @classmethod
    def check_label(cls, v: str) -> str:
        return v

    @model_validator(mode="after")
    def check_model(self):
        return self

    def model_copy(self):
        return self
"""
    apis = MOD.discover_module_apis(source, "sample.py")
    assert [(a.qualname, a.kind) for a in apis] == [
        ("public_func", MOD.ApiKind.FUNCTION),
        ("async_public_func", MOD.ApiKind.FUNCTION),
        ("SampleModel", MOD.ApiKind.CLASS),
        ("SampleModel.label", MOD.ApiKind.PROPERTY),
        ("SampleModel.compute", MOD.ApiKind.METHOD),
    ]


def test_analyze_api_surface_distinguishes_exercised_and_unexercised(
    tmp_path: Path,
) -> None:
    """Detect exercised APIs via attribute and name references in spec tests."""
    ical_dir = tmp_path / "ical"
    spec_dir = tmp_path / "tests" / "spec"
    ical_dir.mkdir(parents=True)
    spec_dir.mkdir(parents=True)

    (ical_dir / "widget.py").write_text(
        """
class Widget:
    @property
    def active(self) -> bool:
        return True

    def render(self) -> str:
        return ""

    def unused_method(self) -> None:
        pass

def helper_used() -> None:
    pass

def helper_unused() -> None:
    pass
""",
        encoding="utf-8",
    )
    (spec_dir / "test_widget_spec.py").write_text(
        """
def test_spec():
    w = Widget()
    _ = w.active
    helper_used()
""",
        encoding="utf-8",
    )

    results = MOD.analyze_api_surface(ical_dir, spec_dir, modules=("widget.py",))
    assert len(results) == 1
    res = results[0]
    assert res.module == "widget.py"
    assert [a.qualname for a in res.exercised] == [
        "Widget",
        "Widget.active",
        "helper_used",
    ]
    assert [a.qualname for a in res.unexercised] == [
        "Widget.render",
        "Widget.unused_method",
        "helper_unused",
    ]
    assert res.total == 6
    assert res.exercised_count == 3
    assert res.coverage_pct == 50.0


def test_format_report_summary_and_details() -> None:
    """Render per-module table with OVERALL row, plus unexercised list with --details."""
    hit = MOD.PublicApi("mod.py", "Foo.hit", "hit", MOD.ApiKind.METHOD)
    miss = MOD.PublicApi("mod.py", "Foo.miss", "miss", MOD.ApiKind.PROPERTY)
    results = [
        MOD.ModuleCoverage(
            module="mod.py",
            apis=(hit, miss),
            exercised=(hit,),
            unexercised=(miss,),
        )
    ]

    summary = MOD.format_report(results, details=False)
    assert "Module" in summary
    assert "Public APIs" in summary
    assert "Exercised" in summary
    assert "Cov %" in summary
    assert "mod.py" in summary
    assert "OVERALL" in summary
    assert "50.0%" in summary
    assert "Unexercised public APIs:" not in summary

    detailed = MOD.format_report(results, details=True)
    assert "Unexercised public APIs:" in detailed
    assert "Foo.miss (property)" in detailed
    assert "Foo.hit" not in detailed


def test_cli_smoke_runs_and_exits_zero() -> None:
    """Verify the executable script runs end-to-end with --details and exits 0."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--details"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "OVERALL" in proc.stdout
    assert "calendar.py" in proc.stdout
    assert "Unexercised public APIs:" in proc.stdout


@pytest.mark.parametrize("threshold", ["40", "50.0"], ids=["below", "equal"])
def test_main_min_coverage_passes_when_at_or_above_threshold(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    threshold: str,
) -> None:
    """Exit 0 without stderr error when overall coverage meets --min-coverage."""
    hit = MOD.PublicApi("mod.py", "Foo.hit", "hit", MOD.ApiKind.METHOD)
    miss = MOD.PublicApi("mod.py", "Foo.miss", "miss", MOD.ApiKind.PROPERTY)
    results = [
        MOD.ModuleCoverage(
            module="mod.py",
            apis=(hit, miss),
            exercised=(hit,),
            unexercised=(miss,),
        )
    ]
    monkeypatch.setattr(MOD, "analyze_api_surface", lambda *_args, **_kwargs: results)

    exit_code = MOD.main(["--min-coverage", threshold])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "OVERALL" in captured.out
    assert captured.err == ""


def test_main_min_coverage_fails_when_below_threshold(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exit non-zero with actual vs minimum coverage when below --min-coverage."""
    hit = MOD.PublicApi("mod.py", "Foo.hit", "hit", MOD.ApiKind.METHOD)
    miss = MOD.PublicApi("mod.py", "Foo.miss", "miss", MOD.ApiKind.PROPERTY)
    results = [
        MOD.ModuleCoverage(
            module="mod.py",
            apis=(hit, miss),
            exercised=(hit,),
            unexercised=(miss,),
        )
    ]
    monkeypatch.setattr(MOD, "analyze_api_surface", lambda *_args, **_kwargs: results)

    exit_code = MOD.main(["--min-coverage", "75"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "OVERALL" in captured.out
    assert "50.0%" in captured.err
    assert "75.0%" in captured.err
