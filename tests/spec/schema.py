"""Core Pydantic schema and automated citation verifier for clean-room RFC specs.

Provides shared citation verification (`RfcCitation`, `verify_citation`), clean-room
vocabulary guards (`FORBIDDEN_IMPLEMENTATION_TERMS`), authority levels (`AuthorityLevel`),
and policy-mode models (`PolicyMode`, `ModeOption`, `load_modes`, `verify_mode`) used by
`tests/spec/invariants/`, `tests/spec/modes/`, and `tests/spec/scenarios/`.
"""

from __future__ import annotations

from enum import StrEnum
import functools
import gzip
import pathlib
import re

from pydantic import BaseModel, ConfigDict, Field

SPEC_DIR = pathlib.Path(__file__).resolve().parent
MODES_DIR = SPEC_DIR / "modes"
RFC_DIR = SPEC_DIR / "rfcs"

AVAILABLE_DOCS = {
    "rfc5545.txt": RFC_DIR / "rfc5545.txt.gz",
    "rfc5546.txt": RFC_DIR / "rfc5546.txt.gz",
    "rfc6638.txt": RFC_DIR / "rfc6638.txt.gz",
    "rfc6868.txt": RFC_DIR / "rfc6868.txt.gz",
    "rfc7529.txt": RFC_DIR / "rfc7529.txt.gz",
    "rfc7953.txt": RFC_DIR / "rfc7953.txt.gz",
    "rfc7986.txt": RFC_DIR / "rfc7986.txt.gz",
    "rfc8536.txt": RFC_DIR / "rfc8536.txt.gz",
    "rfc8607.txt": RFC_DIR / "rfc8607.txt.gz",
    "rfc8984.txt": RFC_DIR / "rfc8984.txt.gz",
    "rfc9073.txt": RFC_DIR / "rfc9073.txt.gz",
    "rfc9074.txt": RFC_DIR / "rfc9074.txt.gz",
    "rfc9253.txt": RFC_DIR / "rfc9253.txt.gz",
    "draft-ietf-calext-jscalendar-icalendar.txt": RFC_DIR
    / "draft-ietf-calext-jscalendar-icalendar.txt.gz",
}

FORBIDDEN_IMPLEMENTATION_TERMS = [
    "store.py",
    "test_store.py",
    "iter.py",
    "component.py",
    "recur_adapter.py",
    "_apply_edit",
    "_apply_delete",
    "_prepare_update",
    "_match_item",
    "_match_items",
    "_prune_invalid_exdates",
    "_ensure_timezone",
    "RulesetIterable",
    "FilteredRecurrenceIterable",
    "GenericStore",
    "EventStore",
    "TodoStore",
    "copy_and_validate",
    "SIBBLING",
]


class AuthorityLevel(StrEnum):
    """Authority level of a specification invariant."""

    RFC_5545 = "RFC_5545"  # Hard requirement in RFC 5545
    RFC_5546 = "RFC_5546"  # Hard requirement in RFC 5546 (iTIP)
    RFC_6638 = "RFC_6638"  # CalDAV scheduling iCalendar parameters (RFC 6638)
    RFC_6868 = "RFC_6868"  # Hard requirement in RFC 6868 (parameter value encoding)
    RFC_7529 = (
        "RFC_7529"  # Hard requirement in RFC 7529 (non-Gregorian recurrence rules)
    )
    RFC_7953 = "RFC_7953"  # Hard requirement in RFC 7953 (calendar availability)
    RFC_7986 = "RFC_7986"  # Hard requirement in RFC 7986 (new iCalendar properties)
    RFC_8536 = "RFC_8536"  # Hard requirement in RFC 8536 (TZif format)
    RFC_8607 = "RFC_8607"  # CalDAV managed attachments iCalendar syntax (RFC 8607)
    RFC_8984_CALEXT = (
        "RFC_8984_CALEXT"  # Formal model in RFC 8984 / jscalendar-icalendar
    )
    RFC_9073 = "RFC_9073"  # Hard requirement in RFC 9073 (event publishing extensions)
    RFC_9074 = "RFC_9074"  # Hard requirement in RFC 9074 (VALARM extensions)
    RFC_9253 = "RFC_9253"  # Hard requirement in RFC 9253 (iCalendar relationships)
    STORE_POLICY = (
        "STORE_POLICY"  # Abstract store design contract (where RFCs are silent)
    )
    ALGEBRAIC_API = (
        "ALGEBRAIC_API"  # Mathematical / set-theoretic API law (no RFC clause)
    )


class RfcCitation(BaseModel):
    """Exact citation to a bundled RFC/draft (`str.splitlines()`, counting `\\f` as a line break)."""

    model_config = ConfigDict(extra="forbid")

    doc: str  # Key in AVAILABLE_DOCS
    section: str  # e.g., "Section 3.8.4.4"
    line_start: int = Field(ge=1)  # 1-based inclusive start line in doc
    line_end: int = Field(ge=1)  # 1-based inclusive end line in doc
    verbatim_quote: str  # Exact substring from that line window


class ModeOption(BaseModel):
    """One reasonable alternative for a decision the RFCs leave open."""

    model_config = ConfigDict(extra="forbid")

    id: str  # e.g., "NEW_UID"
    summary: str
    consequences: list[str] = Field(default_factory=list)
    # RFC text supporting this option, if any.
    citations: list[RfcCitation] = Field(default_factory=list)


class PolicyMode(BaseModel):
    """A first-order store design decision where the RFCs are silent or in conflict.

    Modes are recorded (not decided) so that scenarios can pin the option they assume
    and the choice can be evaluated with the consequences of each option visible.
    """

    model_config = ConfigDict(extra="forbid")

    id: str  # snake_case; matches the corresponding `PolicyConfig` field in the oracle
    title: str
    question: str
    spec_gap: str  # Why the RFCs do not settle this question
    # Evidence of the gap (or of a conflicting recommendation).
    citations: list[RfcCitation]
    options: list[ModeOption] = Field(min_length=2)
    open_questions: list[str] = Field(default_factory=list)


def _normalize_rfc_text(text: str) -> str:
    """Strip RFC page headers/footers and collapse whitespace for quote verification."""
    cleaned_lines: list[str] = []
    skip_post_ff = False
    for line in text.splitlines():
        if "\x0c" in line:
            skip_post_ff = True
            continue
        if skip_post_ff:
            if line.strip() == "":
                continue
            skip_post_ff = False
            continue
        if re.search(r"\[Page \d+\]\s*$", line):
            continue
        cleaned_lines.append(line)
    return re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()


@functools.lru_cache(maxsize=16)
def _load_rfc_lines(doc: str) -> list[str]:
    """Decompress and cache the lines of an RFC document from tests/spec/rfcs/*.txt.gz."""
    path = AVAILABLE_DOCS[doc]
    text = gzip.decompress(path.read_bytes()).decode("utf-8", errors="replace")
    return text.splitlines()


def verify_citation(citation: RfcCitation) -> list[str]:
    """Verify a single RfcCitation byte-for-byte against the full RFC in tests/spec/rfcs/."""
    if citation.doc not in AVAILABLE_DOCS:
        return [
            f"Unknown doc '{citation.doc}'. Must be one of {list(AVAILABLE_DOCS.keys())}"
        ]
    path = AVAILABLE_DOCS[citation.doc]
    if not path.exists():
        return [f"Doc file missing on disk: {path}"]

    all_lines = _load_rfc_lines(citation.doc)
    total_lines = len(all_lines)
    if citation.line_end > total_lines:
        return [
            f"{citation.doc}: line range {citation.line_start}..{citation.line_end} "
            f"out of bounds (1..{total_lines})"
        ]
    if citation.line_start > citation.line_end:
        return [
            f"{citation.doc}: line_start ({citation.line_start}) > line_end ({citation.line_end})"
        ]

    errors: list[str] = []
    if len(citation.verbatim_quote.strip()) < 20:
        errors.append(
            f"{citation.doc} ({citation.section}): verbatim_quote is too short (<20 chars)"
        )

    window_text = "\n".join(all_lines[citation.line_start - 1 : citation.line_end])
    norm_window = _normalize_rfc_text(window_text)
    norm_quote = _normalize_rfc_text(citation.verbatim_quote)
    if norm_quote not in norm_window:
        errors.append(
            f"{citation.doc} ({citation.section}, L{citation.line_start}-L{citation.line_end}): "
            f"verbatim_quote not found in specified line window.\n"
            f"  Quote (normalized): {norm_quote!r}\n"
            f"  Window (normalized): {norm_window[:300]!r}..."
        )
    return errors


def load_modes(modes_dir: pathlib.Path = MODES_DIR) -> dict[str, PolicyMode]:
    """Load every PolicyMode from `modes/<mode_id>.json`, keyed by mode id."""
    modes: dict[str, PolicyMode] = {}
    for child in sorted(modes_dir.glob("*.json")):
        mode = PolicyMode.model_validate_json(child.read_text(encoding="utf-8"))
        if mode.id != child.stem:
            raise ValueError(
                f"Mode file {child.name} declares mismatched id {mode.id!r}"
            )
        if mode.id in modes:
            raise ValueError(f"Duplicate mode id: {mode.id}")
        modes[mode.id] = mode
    return modes


def verify_mode(mode: PolicyMode) -> list[str]:
    """Verify a PolicyMode's structure and citations."""
    errors: list[str] = []
    if not re.fullmatch(r"[a-z][a-z0-9_]*", mode.id):
        errors.append(f"Mode {mode.id!r}: id must be snake_case")
    option_ids = [opt.id for opt in mode.options]
    if len(option_ids) != len(set(option_ids)):
        errors.append(f"Mode {mode.id}: duplicate option ids {option_ids}")
    errors.extend(
        f"Mode {mode.id}: option id {opt_id!r} must be UPPER_SNAKE_CASE"
        for opt_id in option_ids
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", opt_id)
    )
    if len(mode.spec_gap.strip()) < 40:
        errors.append(f"Mode {mode.id}: spec_gap is too brief (<40 chars).")
    if not mode.citations:
        errors.append(f"Mode {mode.id}: must cite the RFC text that leaves the gap.")
    for cit in mode.citations:
        errors.extend(f"Mode {mode.id}: {e}" for e in verify_citation(cit))
    for opt in mode.options:
        for cit in opt.citations:
            errors.extend(f"Mode {mode.id}/{opt.id}: {e}" for e in verify_citation(cit))
    return errors
