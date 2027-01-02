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

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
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


def _write_multi_rfc_fixture(
    tmp_path: Path,
    *,
    rfcs: list[tuple[str, str, str, dict[str, Any]]],
    invariants: dict[str, dict[str, Any]],
) -> tuple[Path, Path]:
    """Create a synthetic repo layout with one or more RFCs under `tmp_path`."""
    status_dir = tmp_path / "status"
    status_dir.mkdir(parents=True, exist_ok=True)
    rfc_dir = tmp_path / "rfcs"
    rfc_dir.mkdir(parents=True, exist_ok=True)

    index_entries: list[dict[str, str]] = []
    for rfc_label, slug, rfc_text, status_doc in rfcs:
        rfc_gz = rfc_dir / f"{slug}.txt.gz"
        with gzip.open(rfc_gz, "wt", encoding="utf-8") as handle:
            handle.write(rfc_text)
        (status_dir / f"{slug}.yaml").write_text(
            yaml.safe_dump(status_doc, sort_keys=False), encoding="utf-8"
        )
        index_entries.append(
            {
                "rfc": rfc_label,
                "file": f"{slug}.yaml",
                "local_txt_gz": f"rfcs/{slug}.txt.gz",
                "title": str(status_doc.get("title", rfc_label)),
            }
        )

    index_path = status_dir / "index.yaml"
    index_path.write_text(
        yaml.safe_dump(index_entries, sort_keys=False),
        encoding="utf-8",
    )

    inv_dir = tmp_path / "invariants"
    inv_dir.mkdir(parents=True, exist_ok=True)
    for inv_id, payload in invariants.items():
        (inv_dir / f"{inv_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    return index_path, inv_dir


def _write_fixture(
    tmp_path: Path,
    *,
    rfc_text: str,
    status_doc: dict[str, Any],
    invariants: dict[str, dict[str, Any]],
) -> tuple[Path, Path]:
    """Create a minimal single-RFC synthetic repo layout under `tmp_path`."""
    return _write_multi_rfc_fixture(
        tmp_path,
        rfcs=[("RFC 9999", "rfc9999", rfc_text, status_doc)],
        invariants=invariants,
    )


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
    assert row.prod_reqs == 1
    assert row.basic_reqs == 0
    assert row.impl_reqs == 1
    assert row.pending_reqs == 1
    assert row.backed_reqs == 1
    assert row.prod_pct == pytest.approx(50.0)
    assert row.impl_pct == pytest.approx(50.0)
    assert row.spec_pct == pytest.approx(50.0)


def test_check_rfc_coverage_zero_applicable_reqs_formats_na(tmp_path: Path) -> None:
    """An RFC with zero applicable REQs reports None percentages and formats N/A."""
    doc = _valid_status_doc()
    doc["sections"][0]["requirements"] = [
        {
            "id": "REQ-9999-2-1",
            "summary": "Out of scope rule.",
            "status": "out_of_scope",
            "maturity": "none",
        }
    ]
    doc["sections"][1]["requirements"] = [
        {
            "id": "REQ-9999-A-1",
            "summary": "Another out of scope rule.",
            "status": "out_of_scope",
            "maturity": "none",
        }
    ]
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants={},
    )
    errors, summaries = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []
    row = summaries[0]
    assert row.total_reqs == 0
    assert row.prod_pct is None
    assert row.impl_pct is None
    assert row.spec_pct is None

    report = MOD.format_report(summaries, details=False)
    assert "0/0" in report
    assert "N/A" in report
    assert "100.0%" not in report


def test_format_report_renders_metrics_and_overall_row(tmp_path: Path) -> None:
    """format_report computes Prod %, Impl %, Spec (N/M), Spec %, and OVERALL row."""
    doc_a = _valid_status_doc()
    doc_a["sections"][1]["requirements"] = [
        {
            "id": "REQ-9999-A-1",
            "summary": "Partial basic feature.",
            "status": "partial",
            "maturity": "basic",
        },
        {
            "id": "REQ-9999-A-2",
            "summary": "Experimental feature.",
            "status": "implemented",
            "maturity": "experimental",
        },
    ]
    doc_b = {
        "rfc": "RFC 9998",
        "title": "Second Synthetic RFC",
        "non_applicable_sections": [
            {"id": "1.1", "reason": "Boilerplate RFC 2119 definitions."}
        ],
        "sections": [
            {
                "id": "2",
                "covers": ["2.1", "A"],
                "title": "Pending Rules",
                "requirements": [
                    {
                        "id": "REQ-9998-2-1",
                        "summary": "Spec-first pending requirement.",
                        "status": "not_implemented",
                        "maturity": "none",
                        "invariants": ["I-T-908"],
                    },
                    {
                        "id": "REQ-9998-2-2",
                        "summary": "Unbacked pending requirement.",
                        "status": "not_implemented",
                        "maturity": "none",
                    },
                ],
            }
        ],
    }
    invs = {
        **_valid_invariants(),
        "I-T-908": {
            "id": "I-T-908",
            "citations": [{"doc": "rfc9998.txt", "section": "Section 2"}],
        },
    }
    index_path, inv_dir = _write_multi_rfc_fixture(
        tmp_path,
        rfcs=[
            ("RFC 9999", "rfc9999", _SAMPLE_RFC, doc_a),
            ("RFC 9998", "rfc9998", _SAMPLE_RFC, doc_b),
        ],
        invariants=invs,
    )
    errors, summaries = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []

    report = MOD.format_report(summaries, details=False)
    # RFC 9999: 3 total, 1 prod, 2 basic, 0 pending -> 33.3% prod, 100.0% impl, 1/3 (33.3%) spec
    assert (
        "RFC 9999 |     3 |    1 |     2 |       0 |  33.3% | 100.0% |  1/3 |  33.3%"
        in report
    )
    # RFC 9998: 2 total, 0 prod, 0 basic, 2 pending -> 0.0% prod, 0.0% impl, 1/2 (50.0%) spec
    assert (
        "RFC 9998 |     2 |    0 |     0 |       2 |   0.0% |   0.0% |  1/2 |  50.0%"
        in report
    )
    # OVERALL: 5 total, 1 prod, 2 basic, 2 pending -> 20.0% prod, 60.0% impl, 2/5 (40.0%) spec
    assert (
        "OVERALL  |     5 |    1 |     2 |       2 |  20.0% |  60.0% |  2/5 |  40.0%"
        in report
    )
    # Section-weighted: 6 tracked sections (RFC 9999: 2 prod/impl/spec + 1 basic/impl;
    # RFC 9998: 3 pending with 1.5 spec) -> 33.3% prod, 50.0% impl, 58.3% spec
    assert (
        "Section-weighted (6 tracked sections): 33.3% Prod | 50.0% Impl | 58.3% Spec"
        in report
    )
    assert "Normative sections accounted: 8/8" in report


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


@pytest.mark.parametrize(
    ("status", "maturity", "expected_error"),
    [
        ("not_implemented", "basic", "requires maturity 'none'"),
        ("not_implemented", "experimental", "requires maturity 'none'"),
        ("out_of_scope", "basic", "requires maturity 'none'"),
        ("implemented", "none", "cannot have maturity 'none'"),
        ("partial", "none", "cannot have maturity 'none'"),
    ],
    ids=[
        "not_implemented-basic",
        "not_implemented-experimental",
        "out_of_scope-basic",
        "implemented-none",
        "partial-none",
    ],
)
def test_check_rfc_coverage_enforces_status_maturity_combinations(
    tmp_path: Path,
    status: str,
    maturity: str,
    expected_error: str,
) -> None:
    """Cross-field status and maturity invariants are enforced."""
    doc = _valid_status_doc()
    doc["sections"][1]["requirements"][0]["status"] = status
    doc["sections"][1]["requirements"][0]["maturity"] = maturity
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any(expected_error in err for err in errors)


def test_check_rfc_coverage_fails_on_duplicate_req_id_across_rfcs(
    tmp_path: Path,
) -> None:
    """Requirement IDs must be globally unique across all registered RFCs."""
    doc_a = _valid_status_doc()
    doc_b = {
        "rfc": "RFC 9998",
        "title": "Second Synthetic RFC",
        "non_applicable_sections": [
            {"id": "1.1", "reason": "Boilerplate RFC 2119 definitions."}
        ],
        "sections": [
            {
                "id": "2",
                "covers": ["2.1", "A"],
                "title": "Duplicate ID Section",
                "requirements": [
                    {
                        "id": "REQ-9999-A-1",
                        "summary": "Collides with RFC 9999 REQ ID.",
                        "status": "not_implemented",
                        "maturity": "none",
                    }
                ],
            }
        ],
    }
    index_path, inv_dir = _write_multi_rfc_fixture(
        tmp_path,
        rfcs=[
            ("RFC 9999", "rfc9999", _SAMPLE_RFC, doc_a),
            ("RFC 9998", "rfc9998", _SAMPLE_RFC, doc_b),
        ],
        invariants=_valid_invariants(),
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any(
        "RFC 9998: duplicate requirement id REQ-9999-A-1" in err for err in errors
    )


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
    """format_report groups unbacked implemented/partial REQs before not_implemented."""
    doc = _valid_status_doc()
    doc["sections"][1]["requirements"].append(
        {
            "id": "REQ-9999-A-2",
            "summary": "Partially implemented baz extension.",
            "status": "partial",
            "maturity": "basic",
        }
    )
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=doc,
        invariants=_valid_invariants(),
    )
    errors, summaries = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []
    compact = MOD.format_report(summaries, details=False)
    detailed = MOD.format_report(summaries, details=True)
    assert "RFC 9999" in compact
    assert "REQ-9999-A-1" not in compact
    assert "REQ-9999-A-2" not in compact
    assert "REQ-9999-A-2 (partial/basic):" in detailed
    assert "REQ-9999-A-1 (not_implemented/none):" in detailed
    assert detailed.index("REQ-9999-A-2") < detailed.index("REQ-9999-A-1")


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
        "RFC 7953",
        "RFC 7986",
        "RFC 8536",
        "RFC 8607",
        "RFC 8984",
        "RFC 9073",
        "RFC 9074",
        "RFC 9253",
    ):
        assert rfc in captured.out
    assert "OVERALL" in captured.out
    assert "Diff/PBT" in captured.out
    assert "Section-weighted (" in captured.out
    assert "Normative sections accounted:" in captured.out


def test_scan_compliance_tests_tracks_live_xfail_skip_and_diff_pbt(
    tmp_path: Path,
) -> None:
    """AST scanner extracts live markers, xfails, Diff/PBT files, and skips skipped tests."""
    (tmp_path / "test_demo_compliance.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("I-W-001")
def test_ok():
    pass

@pytest.mark.spec_invariant("I-W-002")
@pytest.mark.xfail(strict=True)
def test_xfailed():
    pass

@pytest.mark.spec_invariant("I-W-003")
@pytest.mark.skip(reason="not ready")
def test_skipped():
    pass
""",
        encoding="utf-8",
    )
    pbt_dir = tmp_path / "pbt"
    pbt_dir.mkdir()
    (pbt_dir / "test_pbt_wire.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("ALL_STATE_TRANSITION", "I-W-001")
def test_pbt():
    pass
""",
        encoding="utf-8",
    )

    scan = MOD.scan_compliance_tests(
        tmp_path, ["I-C-001", "I-W-001", "I-W-002", "I-W-003"]
    )
    assert scan.live_invariants == frozenset({"I-C-001", "I-W-001", "I-W-002"})
    assert "I-W-003" not in scan.live_invariants
    assert scan.xfail_invariants == {
        "I-W-002": ("test_demo_compliance.py::test_xfailed",)
    }
    assert scan.diff_pbt_invariants == frozenset({"I-C-001", "I-W-001"})


def test_check_rfc_coverage_flags_missing_live_test_and_prod_xfail(
    tmp_path: Path,
) -> None:
    """Static AST scan rejects missing live tests and production_grade xfails."""
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=_valid_status_doc(),
        invariants=_valid_invariants(),
    )
    spec_dir = tmp_path / "spec_tests"
    spec_dir.mkdir()
    (spec_dir / "test_demo_compliance.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("I-T-901")
@pytest.mark.xfail(strict=True)
def test_prod_xfail():
    pass
""",
        encoding="utf-8",
    )

    errors, _ = MOD.check_rfc_coverage(
        index_path, inv_dir, tmp_path, spec_tests_dir=spec_dir
    )
    assert any(
        "production_grade requirement links to I-T-901 with xfail" in e for e in errors
    )
    assert any(
        "I-K-902 has no live @pytest.mark.spec_invariant test" in e for e in errors
    )


def test_check_rfc_coverage_reports_diff_pbt_ratio(tmp_path: Path) -> None:
    """Backed REQs linked to Diff/PBT tests are counted in the Diff/PBT column."""
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_SAMPLE_RFC,
        status_doc=_valid_status_doc(),
        invariants=_valid_invariants(),
    )
    spec_dir = tmp_path / "spec_tests"
    spec_dir.mkdir()
    pbt_dir = spec_dir / "pbt"
    pbt_dir.mkdir()
    (pbt_dir / "test_pbt_wire.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("I-T-901")
def test_pbt_one():
    pass
""",
        encoding="utf-8",
    )
    (spec_dir / "test_demo_compliance.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("I-K-902")
def test_live_two():
    pass
""",
        encoding="utf-8",
    )

    errors, summaries = MOD.check_rfc_coverage(
        index_path, inv_dir, tmp_path, spec_tests_dir=spec_dir
    )
    assert errors == []
    assert summaries[0].backed_reqs == 1
    assert summaries[0].diff_pbt_reqs == 1
    report = MOD.format_report(summaries, details=False)
    assert "Diff/PBT" in report
    assert "1/1" in report


def test_scan_compliance_tests_discovers_subdirectories(tmp_path: Path) -> None:
    """scan_compliance_tests recursively scans compliance/ and pbt/ subdirectories."""
    pbt_dir = tmp_path / "pbt"
    pbt_dir.mkdir()
    (pbt_dir / "test_pbt_wire.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("I-T-901")
def test_pbt_one():
    pass
""",
        encoding="utf-8",
    )
    compliance_dir = tmp_path / "compliance"
    compliance_dir.mkdir()
    (compliance_dir / "test_demo_compliance.py").write_text(
        """
import pytest

@pytest.mark.spec_invariant("I-K-902")
def test_live_two():
    pass
""",
        encoding="utf-8",
    )

    scan = MOD.scan_compliance_tests(tmp_path, ("I-T-901", "I-K-902"))
    assert scan.live_invariants == frozenset({"I-T-901", "I-K-902"})
    assert scan.diff_pbt_invariants == frozenset({"I-T-901"})


_MULTI_SUBSECTION_RFC = """\
1.  Parent Rule

   Implementations MUST enforce parent.

1.1.  Sub A

   Implementations MUST enforce A.

1.2.  Sub B

   Implementations MUST enforce B.

1.3.  Sub C

   Implementations MUST enforce C.

1.4.  Sub D

   Implementations MUST enforce D.
"""


@pytest.mark.parametrize(
    "requirements",
    [
        [
            {
                "id": "REQ-9999-1-1",
                "summary": "Implemented mega-bundle.",
                "status": "implemented",
                "maturity": "basic",
            }
        ],
        [
            {
                "id": "REQ-9999-1-1",
                "summary": "Partial mega-bundle.",
                "status": "partial",
                "maturity": "basic",
            }
        ],
        [
            {
                "id": "REQ-9999-1-1",
                "summary": "Partial item in mixed bundle.",
                "status": "partial",
                "maturity": "basic",
            },
            {
                "id": "REQ-9999-1-2",
                "summary": "Pending item in mixed bundle.",
                "status": "not_implemented",
                "maturity": "none",
            },
        ],
    ],
    ids=["implemented", "partial", "mixed-partial-and-pending"],
)
def test_check_rfc_coverage_rejects_active_section_exceeding_covers_cap(
    tmp_path: Path,
    requirements: list[dict[str, Any]],
) -> None:
    """Any section with an implemented/partial REQ and > MAX_ACTIVE_COVERS covers fails."""
    doc = {
        "rfc": "RFC 9999",
        "title": "Granularity Cap Test RFC",
        "sections": [
            {
                "id": "1",
                "covers": ["1.1", "1.2", "1.3", "1.4"],
                "title": "Over-bundled Parent",
                "requirements": requirements,
            }
        ],
    }
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_MULTI_SUBSECTION_RFC,
        status_doc=doc,
        invariants={},
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert any(
        "RFC 9999 section 1: active section covers 4 sub-sections (max 3)" in err
        for err in errors
    )


def test_check_rfc_coverage_allows_active_section_at_covers_cap(tmp_path: Path) -> None:
    """An active section with exactly MAX_ACTIVE_COVERS (3) covers passes."""
    doc = {
        "rfc": "RFC 9999",
        "title": "Granularity Boundary Test RFC",
        "sections": [
            {
                "id": "1",
                "covers": ["1.1", "1.2", "1.3"],
                "title": "Cohesive Group",
                "requirements": [
                    {
                        "id": "REQ-9999-1-1",
                        "summary": "Cohesive active group.",
                        "status": "implemented",
                        "maturity": "basic",
                    }
                ],
            },
            {
                "id": "1.4",
                "title": "Separate Sub D",
                "requirements": [
                    {
                        "id": "REQ-9999-1.4-1",
                        "summary": "Independent sub-section.",
                        "status": "not_implemented",
                        "maturity": "none",
                    }
                ],
            },
        ],
    }
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_MULTI_SUBSECTION_RFC,
        status_doc=doc,
        invariants={},
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []


@pytest.mark.parametrize(
    "status",
    ["not_implemented", "out_of_scope"],
    ids=["not_implemented", "out_of_scope"],
)
def test_check_rfc_coverage_allows_inactive_coarse_bundle_above_covers_cap(
    tmp_path: Path,
    status: str,
) -> None:
    """Unstarted not_implemented/out_of_scope-only bundles may exceed MAX_ACTIVE_COVERS."""
    doc = {
        "rfc": "RFC 9999",
        "title": "Unstarted Coarse Bundle RFC",
        "sections": [
            {
                "id": "1",
                "covers": ["1.1", "1.2", "1.3", "1.4"],
                "title": "Unstarted Bundle",
                "requirements": [
                    {
                        "id": "REQ-9999-1-1",
                        "summary": "Unstarted coarse bundle.",
                        "status": status,
                        "maturity": "none",
                    }
                ],
            }
        ],
    }
    index_path, inv_dir = _write_fixture(
        tmp_path,
        rfc_text=_MULTI_SUBSECTION_RFC,
        status_doc=doc,
        invariants={},
    )
    errors, _ = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []


def test_section_weighted_summary_reflects_coarse_pending_bundles(
    tmp_path: Path,
) -> None:
    """A coarse not_implemented bundle lowers section-weighted percentages vs REQ-weighted."""
    doc_done = {
        "rfc": "RFC 9999",
        "title": "Small Implemented RFC",
        "non_applicable_sections": [
            {"id": "1.1", "reason": "Boilerplate."},
            {"id": "2.1", "reason": "Boilerplate."},
            {"id": "A", "reason": "Boilerplate."},
        ],
        "sections": [
            {
                "id": "2",
                "title": "Core",
                "requirements": [
                    {
                        "id": "REQ-9999-2-1",
                        "summary": "Implemented rule.",
                        "status": "implemented",
                        "maturity": "production_grade",
                        "invariants": ["I-T-901"],
                    }
                ],
            }
        ],
    }
    doc_pending = {
        "rfc": "RFC 9998",
        "title": "Coarse Pending RFC",
        "sections": [
            {
                "id": "1",
                "covers": ["1.1", "1.2", "1.3", "1.4"],
                "title": "Unstarted 5-section bundle",
                "requirements": [
                    {
                        "id": "REQ-9998-1-1",
                        "summary": "Pending bundle.",
                        "status": "not_implemented",
                        "maturity": "none",
                    }
                ],
            }
        ],
    }
    invs = {
        "I-T-901": {
            "id": "I-T-901",
            "citations": [{"doc": "rfc9999.txt", "section": "Section 2"}],
        }
    }
    index_path, inv_dir = _write_multi_rfc_fixture(
        tmp_path,
        rfcs=[
            ("RFC 9999", "rfc9999", _SAMPLE_RFC, doc_done),
            ("RFC 9998", "rfc9998", _MULTI_SUBSECTION_RFC, doc_pending),
        ],
        invariants=invs,
    )
    errors, summaries = MOD.check_rfc_coverage(index_path, inv_dir, tmp_path)
    assert errors == []

    report = MOD.format_report(summaries, details=False)
    # REQ-weighted: 1/2 = 50.0% across all metrics
    assert (
        "OVERALL  |     2 |    1 |     0 |       1 |  50.0% |  50.0% |  1/2 |  50.0%"
        in report
    )
    # Section-weighted: 1/6 = 16.7% across all metrics
    assert (
        "Section-weighted (6 tracked sections): 16.7% Prod | 16.7% Impl | 16.7% Spec"
        in report
    )


def test_format_report_lists_active_xfail_invariants(tmp_path: Path) -> None:
    """format_report surfaces active xfail invariant IDs in the summary footer."""
    doc = {
        "rfc": "RFC 9999",
        "title": "Sample RFC",
        "non_applicable_sections": [
            {"id": "1.1", "reason": "Boilerplate."},
            {"id": "A", "reason": "Informative appendix."},
        ],
        "sections": [
            {
                "id": "2",
                "covers": ["2.1"],
                "title": "Core Rules",
                "requirements": [
                    {
                        "id": "REQ-9999-2-1",
                        "summary": "Basic rule with xfail.",
                        "status": "partial",
                        "maturity": "basic",
                        "invariants": ["I-W-901"],
                    }
                ],
            }
        ],
    }
    invs = {
        "I-W-901": {
            "id": "I-W-901",
            "citations": [{"doc": "rfc9999.txt", "section": "Section 2"}],
        }
    }
    index_path, inv_dir = _write_multi_rfc_fixture(
        tmp_path,
        rfcs=[("RFC 9999", "rfc9999", _SAMPLE_RFC, doc)],
        invariants=invs,
    )
    spec_tests_dir = tmp_path / "spec_tests"
    spec_tests_dir.mkdir()
    (spec_tests_dir / "test_demo.py").write_text(
        "@pytest.mark.spec_invariant('I-W-901')\n"
        "@pytest.mark.xfail(strict=True, reason='gap')\n"
        "def test_gap():\n"
        "    pass\n",
        encoding="utf-8",
    )

    errors, summaries = MOD.check_rfc_coverage(
        index_path, inv_dir, tmp_path, spec_tests_dir=spec_tests_dir
    )
    assert errors == []
    report = MOD.format_report(summaries, details=False)
    assert "Invariants with xfail tests: 1 (I-W-901)" in report


def test_scan_compliance_tests_resolves_starred_module_constants(
    tmp_path: Path,
) -> None:
    """Static scanner expands `*CONST` module-level string sequences in spec_invariant markers."""
    (tmp_path / "test_corpus.py").write_text(
        '_CORPUS_IDS: tuple[str, ...] = ("I-W-901", "I-W-902")\n'
        '_EXTRA_IDS = frozenset({"I-W-903"})\n'
        "@pytest.mark.spec_invariant(*_CORPUS_IDS)\n"
        "def test_live():\n"
        "    pass\n"
        "@pytest.mark.spec_invariant(*_EXTRA_IDS)\n"
        "@pytest.mark.xfail(strict=True, reason='gap')\n"
        "def test_gap():\n"
        "    pass\n",
        encoding="utf-8",
    )

    scan = MOD.scan_compliance_tests(tmp_path, ("I-W-901", "I-W-902", "I-W-903"))
    assert scan.live_invariants == frozenset({"I-W-901", "I-W-902", "I-W-903"})
    assert scan.xfail_invariants == {"I-W-903": ("test_corpus.py::test_gap",)}


def test_scan_compliance_tests_marks_differential_compliance_files(
    tmp_path: Path,
) -> None:
    """Differential compliance modules count toward Diff/PBT coverage."""
    (tmp_path / "test_component_schema.py").write_text(
        "@pytest.mark.spec_invariant('I-W-005')\ndef test_schema():\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "test_vtimezone_differential.py").write_text(
        "@pytest.mark.spec_invariant('I-W-007')\ndef test_vtz():\n    pass\n",
        encoding="utf-8",
    )

    scan = MOD.scan_compliance_tests(tmp_path, ("I-W-005", "I-W-007"))
    assert scan.diff_pbt_invariants == frozenset({"I-W-005", "I-W-007"})
