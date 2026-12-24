"""Focused unit tests for `script/check-rfc-coverage`."""

from __future__ import annotations

import gzip
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import sys
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "script" / "check-rfc-coverage"


def _load_module() -> Any:
    loader = SourceFileLoader("check_rfc_coverage", str(SCRIPT_PATH))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


MOD = _load_module()


def _write_fixture(
    tmp_path: Path,
    *,
    rfc_text: str,
    status_doc: dict[str, Any],
    invariants: dict[str, dict[str, Any]],
) -> tuple[Path, Path]:
    """Create a minimal synthetic repo layout under `tmp_path`."""
    rfc_gz = tmp_path / "rfcs" / "rfc9999.txt.gz"
    rfc_gz.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(rfc_gz, "wt", encoding="utf-8") as handle:
        handle.write(rfc_text)

    status_dir = tmp_path / "status"
    status_dir.mkdir(parents=True, exist_ok=True)
    (status_dir / "rfc9999.yaml").write_text(
        yaml.safe_dump(status_doc, sort_keys=False), encoding="utf-8"
    )
    index_path = status_dir / "index.yaml"
    index_path.write_text(
        yaml.safe_dump(
            [
                {
                    "rfc": "RFC 9999",
                    "file": "rfc9999.yaml",
                    "local_txt_gz": "rfcs/rfc9999.txt.gz",
                    "title": "Synthetic Test RFC",
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    inv_dir = tmp_path / "invariants"
    inv_dir.mkdir(parents=True, exist_ok=True)
    for inv_id, payload in invariants.items():
        (inv_dir / f"{inv_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    return index_path, inv_dir


_SAMPLE_RFC = """\
1.  Introduction

   Informative text only.

1.1.  Conventions

   The key words "MUST", "REQUIRED", and "SHALL" are defined in RFC 2119.

2.  Core Rule

   Implementations MUST preserve foo.

2.1.  Sub Rule

   Implementations MUST
   NOT drop bar.

Appendix A.  Extra

   Implementations SHALL validate baz.
"""


def _valid_status_doc() -> dict[str, Any]:
    return {
        "rfc": "RFC 9999",
        "title": "Synthetic Test RFC",
        "non_applicable_sections": [
            {"id": "1.1", "reason": "Boilerplate RFC 2119 definitions."}
        ],
        "sections": [
            {
                "id": "2",
                "covers": ["2.1"],
                "title": "Core Rule",
                "requirements": [
                    {
                        "id": "REQ-9999-2-1",
                        "summary": "Preserve foo and bar.",
                        "status": "implemented",
                        "maturity": "production_grade",
                        "invariants": ["I-T-901"],
                        "cross_rfc_invariants": [
                            {
                                "id": "I-K-902",
                                "rationale": "Shared graph invariant from RFC 8984.",
                            }
                        ],
                    }
                ],
            },
            {
                "id": "A",
                "title": "Extra",
                "requirements": [
                    {
                        "id": "REQ-9999-A-1",
                        "summary": "Validate baz.",
                        "status": "not_implemented",
                        "maturity": "none",
                    }
                ],
            },
        ],
    }


def _valid_invariants() -> dict[str, dict[str, Any]]:
    return {
        "I-T-901": {
            "id": "I-T-901",
            "citations": [{"doc": "rfc9999.txt", "section": "Section 2"}],
        },
        "I-K-902": {
            "id": "I-K-902",
            "citations": [{"doc": "rfc8984.txt", "section": "Section 1.4.10"}],
        },
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("RFC 9253", "rfc9253"),
        ("rfc9253.txt", "rfc9253"),
        ("rfc9253.txt.gz", "rfc9253"),
        ("RFC-5545", "rfc5545"),
    ],
)
def test_normalize_rfc_id(raw: str, expected: str) -> None:
    """RFC names and filenames normalize to the same canonical key."""
    assert MOD.normalize_rfc_id(raw) == expected


def test_extract_normative_sections_handles_line_wrap_and_appendix(
    tmp_path: Path,
) -> None:
    """Extractor finds uppercase RFC 2119 keywords across wrapped lines and appendices."""
    rfc_gz = tmp_path / "rfc.txt.gz"
    with gzip.open(rfc_gz, "wt", encoding="utf-8") as handle:
        handle.write(_SAMPLE_RFC)
    assert MOD.extract_normative_sections(rfc_gz) == {"1.1", "2", "2.1", "A"}


def test_check_rfc_coverage_passes_valid_fixture(tmp_path: Path) -> None:
    """Valid RFC status with covers, non_applicable, and cross-RFC refs passes."""
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=_valid_status_doc(),
        invariants=_valid_invariants(),
    )
    errors, summaries = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []
    assert len(summaries) == 1
    row = summaries[0]
    assert row.total_reqs == 2
    assert row.prod_pct == pytest.approx(50.0)
    assert row.cov_pct == pytest.approx(50.0)
    assert row.spec_pct == pytest.approx(100.0)


def test_check_rfc_coverage_fails_on_unaccounted_normative_section(
    tmp_path: Path,
) -> None:
    """Missing a normative section fails validation."""
    doc = _valid_status_doc()
    doc["sections"][0]["covers"] = []
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("unaccounted normative sections: 2.1" in err for err in errors)


def test_check_rfc_coverage_fails_on_section_overlap(tmp_path: Path) -> None:
    """Overlap between sections/covers and non_applicable_sections fails."""
    doc = _valid_status_doc()
    doc["sections"][0]["covers"].append("1.1")
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("overlaps with non_applicable_sections" in err for err in errors)


def test_check_rfc_coverage_fails_on_unknown_invariant(tmp_path: Path) -> None:
    """Referencing a non-existent invariant ID fails."""
    doc = _valid_status_doc()
    doc["sections"][0]["requirements"][0]["invariants"].append("I-T-999")
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("unknown invariant 'I-T-999'" in err for err in errors)


def test_check_rfc_coverage_requires_cross_rfc_rationale(tmp_path: Path) -> None:
    """Cross-RFC invariant without rationale fails."""
    doc = _valid_status_doc()
    doc["sections"][0]["requirements"][0]["cross_rfc_invariants"] = [
        {"id": "I-K-902", "rationale": "   "}
    ]
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("requires a non-empty rationale" in err for err in errors)


def test_check_rfc_coverage_rejects_cross_rfc_in_direct_invariants(
    tmp_path: Path,
) -> None:
    """An invariant that does not cite this RFC cannot be listed in direct `invariants`."""
    doc = _valid_status_doc()
    doc["sections"][0]["requirements"][0]["invariants"].append("I-K-902")
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("use cross_rfc_invariants" in err for err in errors)


def test_check_rfc_coverage_rejects_same_rfc_in_cross_rfc_invariants(
    tmp_path: Path,
) -> None:
    """An invariant that already cites this RFC cannot be listed in `cross_rfc_invariants`."""
    doc = _valid_status_doc()
    doc["sections"][0]["requirements"][0]["cross_rfc_invariants"].append(
        {
            "id": "I-T-901",
            "rationale": "Redundant cross-RFC link to same RFC.",
        }
    )
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any(
        "already cites RFC 9999" in err and "list it under invariants instead" in err
        for err in errors
    )


def test_check_rfc_coverage_enforces_production_grade_implies_implemented(
    tmp_path: Path,
) -> None:
    """maturity=production_grade with status!=implemented fails."""
    doc = _valid_status_doc()
    doc["sections"][0]["requirements"][0]["status"] = "partial"
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("requires status 'implemented'" in err for err in errors)


def test_check_rfc_coverage_fails_on_unlinked_primary_rfc_invariant(
    tmp_path: Path,
) -> None:
    """Every invariant whose primary RFC is in index.yaml must be linked by >=1 REQ."""
    invs = _valid_invariants()
    invs["I-T-903"] = {
        "id": "I-T-903",
        "citations": [{"doc": "rfc9999.txt", "section": "Section 2"}],
    }
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=_valid_status_doc(),
        invariants=invs,
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any("I-T-903" in err and "not linked" in err for err in errors)


def test_check_rfc_coverage_ignores_unlinked_algebraic_invariant(
    tmp_path: Path,
) -> None:
    """An ALGEBRAIC (I-A-*) invariant with no RFC citations does not need an RFC link."""
    invs = _valid_invariants()
    invs["I-A-001"] = {
        "id": "I-A-001",
        "scope": "ALGEBRAIC",
        "authority": "ALGEBRAIC_API",
        "citations": [],
    }
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=_valid_status_doc(),
        invariants=invs,
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []


def test_format_report_includes_details_when_requested(tmp_path: Path) -> None:
    """format_report prints the summary table and lists unbacked REQs with details=True."""
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=_valid_status_doc(),
        invariants=_valid_invariants(),
    )
    errors, summaries = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []
    compact = MOD.format_report(summaries, details=False)
    detailed = MOD.format_report(summaries, details=True)
    assert "RFC 9999" in compact
    assert "REQ-9999-A-1" not in compact
    assert "REQ-9999-A-1" in detailed


def test_cli_passes_on_repository_registered_rfcs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The real repository docs/rfcs/status/index.yaml passes the CLI gate."""
    exit_code = MOD.main(["--details"])
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    for rfc in (
        "RFC 5545",
        "RFC 5546",
        "RFC 6868",
        "RFC 7529",
        "RFC 7986",
        "RFC 8536",
        "RFC 8984",
        "RFC 9073",
        "RFC 9253",
    ):
        assert rfc in captured.out
    assert "100.0%" in captured.out
