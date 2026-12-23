#!/usr/bin/env python3
"""Build the pdoc documentation site for ical with embedded markdown guides."""

from __future__ import annotations

import argparse
import re
import sys
import types
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, cast

import pdoc.doc
import pdoc.extract
import pdoc.render

ROOT_DIR = Path(__file__).resolve().parent.parent
ICAL_DIR = ROOT_DIR / "ical"
GUIDES_SRC_DIR = ROOT_DIR / "guides"
TEMPLATE_DIR = GUIDES_SRC_DIR / "templates"
DEFAULT_OUTPUT_DIR = ROOT_DIR / "docs"
GITHUB_BLOB_BASE = "https://github.com/allenporter/ical/blob/main"

# Match markdown links to relative .md targets (excluding external URLs).
_GUIDE_LINK_RE = re.compile(
    r"(\[[^\]]+\]\()((?!https?://|mailto:|#|/)[^)#\s]+\.md)(#[^)\s]*)?(\))"
)


@dataclass(frozen=True)
class GuideSpec:
    """Specification for a standalone Markdown document rendered as a pdoc page."""

    slug: str
    title: str
    section: str
    path: Path

    @property
    def modulename(self) -> str:
        return f"ical.guides.{self.slug}"


GUIDE_SPECS: list[GuideSpec] = [
    # Using ical (Library How-To Guides)
    GuideSpec(
        slug="timelines",
        title="Querying Calendars & Timelines",
        section="Using ical",
        path=GUIDES_SRC_DIR / "timelines.md",
    ),
    GuideSpec(
        slug="store",
        title="Managing Events & To-Dos",
        section="Using ical",
        path=GUIDES_SRC_DIR / "store.md",
    ),
    GuideSpec(
        slug="compatibility",
        title="Calendar Compatibility",
        section="Using ical",
        path=GUIDES_SRC_DIR / "compatibility.md",
    ),
    # Technical Articles
    GuideSpec(
        slug="recurrence",
        title="Recurrence Rules & Generation",
        section="Technical Articles",
        path=GUIDES_SRC_DIR / "recurrence.md",
    ),
    GuideSpec(
        slug="recurrence-editing",
        title="Recurrence Editing & Overrides",
        section="Technical Articles",
        path=GUIDES_SRC_DIR / "recurrence-editing.md",
    ),
    GuideSpec(
        slug="timezone",
        title="Timezones, DST Folds & TZif",
        section="Technical Articles",
        path=GUIDES_SRC_DIR / "timezone.md",
    ),
    GuideSpec(
        slug="tzif",
        title="RFC 8536 & TZif Timezone Data",
        section="Technical Articles",
        path=GUIDES_SRC_DIR / "tzif.md",
    ),
    GuideSpec(
        slug="verification",
        title="Specification & Model Checking",
        section="Technical Articles",
        path=GUIDES_SRC_DIR / "verification.md",
    ),
    # Architecture
    GuideSpec(
        slug="architecture",
        title="Architecture & Module Map",
        section="Architecture",
        path=ROOT_DIR / "ARCHITECTURE.md",
    ),
]


def get_guide_names(guides_src_dir: Path) -> list[str]:
    """Find all guide markdown files (excluding the index page) and return their stems."""
    if not guides_src_dir.exists():
        return []
    md_files = sorted(guides_src_dir.glob("*.md"))
    return [f.stem for f in md_files if f.name != "index.md"]


def rewrite_guide_links(
    content: str,
    guide_names: set[str],
    *,
    is_index: bool,
) -> str:
    """Rewrite relative markdown guide links to pdoc HTML targets.

    Links to sibling guides (for example, ``recurrence.md`` or ``./timezone.md#folds``)
    are rewritten to ``guides/<name>.html`` when rendered from ``guides/index.md``
    (which pdoc outputs at ``docs/ical/guides.html``) or to ``<name>.html`` from
    sibling guide pages (which pdoc outputs at ``docs/ical/guides/<name>.html``).
    Links to ``index.md`` from a sibling guide become ``../guides.html``.
    Parent-directory repo-relative links (for example, ``../CONTRIBUTING.md`` or
    ``../ARCHITECTURE.md``) are rewritten to GitHub blob URLs (or ``architecture.html``
    when targeting the embedded ``ARCHITECTURE.md`` page) so they do not 404 on
    GitHub Pages.
    """

    def _replace(match: re.Match[str]) -> str:
        prefix, target, anchor, suffix = match.groups()
        anchor_str = anchor or ""
        normalized = target.removeprefix("./")

        if normalized.startswith("../"):
            repo_rel = normalized[3:]
            if repo_rel == "ARCHITECTURE.md" and "architecture" in guide_names:
                rewritten = (
                    f"guides/architecture.html{anchor_str}"
                    if is_index
                    else f"architecture.html{anchor_str}"
                )
                return f"{prefix}{rewritten}{suffix}"
            return f"{prefix}{GITHUB_BLOB_BASE}/{repo_rel}{anchor_str}{suffix}"

        # Links from root-level embedded docs like ARCHITECTURE.md to guides/<name>.md
        if normalized.startswith("guides/"):
            guide_target = normalized.removeprefix("guides/")
            if "/" not in guide_target:
                stem = guide_target.removesuffix(".md")
                if stem in guide_names:
                    rewritten = (
                        f"guides/{stem}.html{anchor_str}"
                        if is_index
                        else f"{stem}.html{anchor_str}"
                    )
                    return f"{prefix}{rewritten}{suffix}"

        if "/" in normalized:
            if not is_index and normalized in ("ical/tzif/README.md",):
                return f"{prefix}{GITHUB_BLOB_BASE}/{normalized}{anchor_str}{suffix}"
            return match.group(0)

        stem = normalized.removesuffix(".md")
        if stem == "index":
            rewritten = (
                f"guides.html{anchor_str}"
                if is_index
                else f"../guides.html{anchor_str}"
            )
            return f"{prefix}{rewritten}{suffix}"
        if stem in guide_names:
            rewritten = (
                f"guides/{stem}.html{anchor_str}"
                if is_index
                else f"{stem}.html{anchor_str}"
            )
            return f"{prefix}{rewritten}{suffix}"
        if normalized == "DESIGN.md":
            return f"{prefix}{GITHUB_BLOB_BASE}/DESIGN.md{anchor_str}{suffix}"
        return match.group(0)

    return _GUIDE_LINK_RE.sub(_replace, content)


class MarkdownGuideModule(pdoc.doc.Module):
    """A virtual pdoc.doc.Module backed directly by a Markdown file on disk."""

    def __init__(self, spec: GuideSpec, guide_names: set[str]) -> None:
        mod = types.ModuleType(spec.modulename)
        raw = spec.path.read_text(encoding="utf-8")
        self._rendered_docstring = rewrite_guide_links(raw, guide_names, is_index=False)
        mod.__doc__ = self._rendered_docstring
        super().__init__(mod)
        self._guide_spec = spec

    @cached_property
    def docstring(self) -> str:
        return self._rendered_docstring

    @cached_property
    def source_file(self) -> Path | None:
        return self._guide_spec.path

    @cached_property
    def source(self) -> str:
        return ""

    @cached_property
    def members(self) -> dict[str, pdoc.doc.Doc]:
        return {}

    @cached_property
    def own_members(self) -> list[pdoc.doc.Doc]:
        return []

    @cached_property
    def submodules(self) -> list[pdoc.doc.Module]:
        return []


class GuideIndexModule(pdoc.doc.Module):
    """Virtual package index for `ical.guides`, backed by `guides/index.md`."""

    def __init__(
        self,
        index_path: Path,
        guide_modules: list[MarkdownGuideModule],
        guide_names: set[str],
    ) -> None:
        mod = types.ModuleType("ical.guides")
        raw = index_path.read_text(encoding="utf-8")
        self._rendered_docstring = rewrite_guide_links(raw, guide_names, is_index=True)
        mod.__doc__ = self._rendered_docstring
        super().__init__(mod)
        self._guide_modules = guide_modules

    @cached_property
    def is_package(self) -> bool:
        return True

    @cached_property
    def docstring(self) -> str:
        return self._rendered_docstring

    @cached_property
    def source(self) -> str:
        return ""

    @cached_property
    def members(self) -> dict[str, pdoc.doc.Doc]:
        return {}

    @cached_property
    def own_members(self) -> list[pdoc.doc.Doc]:
        return []

    @cached_property
    def submodules(self) -> list[pdoc.doc.Module]:
        return list(self._guide_modules)


def _clean_sidebar_toc(toc_html: str | None) -> str:
    """Unwrap redundant outer H1 bullet and strip H3/H4 nesting from sidebar TOC."""
    if not toc_html:
        return ""
    cleaned = toc_html.strip()
    m = re.match(
        r"^\s*<ul>\s*<li>\s*<a\b[^>]*>.*?</a>\s*(<ul>.*</ul>)\s*</li>\s*</ul>\s*$",
        cleaned,
        flags=re.S,
    )
    if m:
        cleaned = m.group(1)
    inner = re.sub(r"^\s*<ul>\s*(.*?)\s*</ul>\s*$", r"\1", cleaned, flags=re.S)
    prev = None
    while prev != inner:
        prev = inner
        inner = re.sub(
            r"\s*<ul>\s*(?:<li>(?:(?!<ul\b).)*?</li>\s*)*</ul>",
            "",
            inner,
            flags=re.S,
        )
    if not re.search(r"<li\b", inner):
        return ""
    return f"<ul>\n{inner}\n</ul>"


def get_child_modules(
    parent_name: str, all_modules: dict[str, pdoc.doc.Module]
) -> list[pdoc.doc.Module]:
    """Return direct public child API modules under `parent_name`."""
    prefix = f"{parent_name}."
    return [
        mod
        for name, mod in sorted(all_modules.items())
        if name.startswith(prefix)
        and "." not in name[len(prefix) :]
        and not name[len(prefix) :].startswith("_")
        and name != "ical.guides"
    ]


def configure_pdoc() -> None:
    """Configure pdoc templates, globals, and sidebar navigation metadata."""
    pdoc.render.configure(
        docformat="restructuredtext",
        edit_url_map={
            "ical": f"{GITHUB_BLOB_BASE}/ical/",
        },
        footer_text="ical — Python RFC 5545 iCalendar Library",
        mermaid=True,
        search=True,
        show_source=True,
        template_directory=TEMPLATE_DIR,
    )

    sections_order: list[str] = []
    sections_map: dict[str, list[dict[str, str]]] = {}
    page_titles: dict[str, str] = {
        "ical": "Overview & Quickstart",
        "ical.guides": "Guides & Technical Articles",
    }
    edit_urls: dict[str, str] = {
        "ical": f"{GITHUB_BLOB_BASE}/README.md",
    }

    for spec in GUIDE_SPECS:
        if not spec.path.exists():
            continue
        if spec.section not in sections_map:
            sections_order.append(spec.section)
            sections_map[spec.section] = []
        sections_map[spec.section].append(
            {"module": spec.modulename, "title": spec.title}
        )
        page_titles[spec.modulename] = spec.title
        rel_path = spec.path.relative_to(ROOT_DIR).as_posix()
        edit_urls[spec.modulename] = f"{GITHUB_BLOB_BASE}/{rel_path}"

    nav_guide_sections = [
        {"title": sec, "items": sections_map[sec]} for sec in sections_order
    ]

    env_globals = cast(dict[str, Any], pdoc.render.env.globals)
    env_globals["nav_guide_sections"] = nav_guide_sections
    env_globals["nav_page_titles"] = page_titles
    env_globals["nav_edit_urls"] = edit_urls
    env_globals["get_child_modules"] = get_child_modules
    pdoc.render.env.filters["clean_sidebar_toc"] = _clean_sidebar_toc


def load_all_modules() -> dict[str, pdoc.doc.Module]:
    """Load all public Python modules in `ical` plus virtual Markdown guide modules."""
    all_modules: dict[str, pdoc.doc.Module] = {}
    for mod_name in pdoc.extract.walk_specs([str(ICAL_DIR)]):
        all_modules[mod_name] = pdoc.doc.Module.from_name(mod_name)

    guide_names = {spec.slug for spec in GUIDE_SPECS if spec.path.exists()}
    guide_modules = [
        MarkdownGuideModule(spec, guide_names)
        for spec in GUIDE_SPECS
        if spec.path.exists()
    ]

    index_path = GUIDES_SRC_DIR / "index.md"
    if guide_modules and index_path.exists():
        all_modules["ical.guides"] = GuideIndexModule(
            index_path, guide_modules, guide_names
        )
        for gmod in guide_modules:
            all_modules[gmod.modulename] = gmod

    return all_modules


def build_site(output_dir: Path) -> None:
    """Render the complete documentation site to `output_dir`."""
    configure_pdoc()
    all_modules = load_all_modules()

    output_dir.mkdir(parents=True, exist_ok=True)

    for module in all_modules.values():
        out = pdoc.render.html_module(module, all_modules)
        outfile = output_dir / f"{module.fullname.replace('.', '/')}.html"
        outfile.parent.mkdir(parents=True, exist_ok=True)
        outfile.write_bytes(out.encode("utf-8"))

    index = pdoc.render.html_index(all_modules)
    if index:
        (output_dir / "index.html").write_bytes(index.encode("utf-8"))

    search = pdoc.render.search_index(all_modules)
    if search:
        (output_dir / "search.js").write_bytes(search.encode("utf-8"))

    print(f"Built {len(all_modules)} documentation pages in {output_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build ical pdoc documentation.")
    parser.add_argument(
        "-o",
        "--output-directory",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Output directory for rendered HTML files (default: docs/)",
    )
    args = parser.parse_args()

    if not GUIDES_SRC_DIR.exists() or not (GUIDES_SRC_DIR / "index.md").exists():
        print("Error: guides/ directory or index.md not found.", file=sys.stderr)
        return 1

    try:
        build_site(args.output_directory.resolve())
    except Exception as e:
        print(f"Error building documentation: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
