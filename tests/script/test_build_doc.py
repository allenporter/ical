import sys
from pathlib import Path

import pytest

# Add root folder to sys.path so we can import script.build_doc
ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from script.build_doc import (  # noqa: E402
    GUIDE_SPECS,
    GuideIndexModule,
    GuideSpec,
    MarkdownGuideModule,
    _clean_sidebar_toc,
    get_child_modules,
    get_guide_names,
    load_all_modules,
    rewrite_guide_links,
)

GUIDE_NAMES = {
    "architecture",
    "compatibility",
    "recurrence",
    "timezone",
    "verification",
}


def test_guide_specs_exist() -> None:
    """Every registered guide spec points to an existing Markdown file."""
    assert GUIDE_SPECS
    for spec in GUIDE_SPECS:
        assert spec.path.exists(), f"Missing guide file for {spec.slug}: {spec.path}"
        assert spec.modulename == f"ical.guides.{spec.slug}"


def test_get_guide_names(tmp_path: Path) -> None:
    """Test discovering guide names, ignoring index.md and filtering correctly."""
    guides_dir = tmp_path / "guides"
    guides_dir.mkdir()

    assert get_guide_names(guides_dir) == []
    assert get_guide_names(tmp_path / "does_not_exist") == []

    (guides_dir / "index.md").touch()
    (guides_dir / "recurrence.md").touch()
    (guides_dir / "timezone.md").touch()
    (guides_dir / "another-guide.md").touch()

    assert get_guide_names(guides_dir) == [
        "another-guide",
        "recurrence",
        "timezone",
    ]


@pytest.mark.parametrize(
    ("text", "is_index", "expected"),
    [
        pytest.param(
            "[Recurrence](recurrence.md)",
            True,
            "[Recurrence](guides/recurrence.html)",
            id="index-sibling-guide",
        ),
        pytest.param(
            "[Recurrence](./recurrence.md)",
            True,
            "[Recurrence](guides/recurrence.html)",
            id="index-dot-slash-guide",
        ),
        pytest.param(
            "[Timezones](timezone.md#dst-folds)",
            True,
            "[Timezones](guides/timezone.html#dst-folds)",
            id="index-guide-with-anchor",
        ),
        pytest.param(
            "[Guides](index.md)",
            True,
            "[Guides](guides.html)",
            id="index-self-link",
        ),
        pytest.param(
            "[Guides](index.md#top)",
            True,
            "[Guides](guides.html#top)",
            id="index-self-link-with-anchor",
        ),
        pytest.param(
            "[Recurrence](recurrence.md)",
            False,
            "[Recurrence](recurrence.html)",
            id="guide-sibling-guide",
        ),
        pytest.param(
            "[Recurrence](./recurrence.md)",
            False,
            "[Recurrence](recurrence.html)",
            id="guide-dot-slash-guide",
        ),
        pytest.param(
            "[Timezones](timezone.md#dst-folds)",
            False,
            "[Timezones](timezone.html#dst-folds)",
            id="guide-sibling-with-anchor",
        ),
        pytest.param(
            "[All Guides](index.md)",
            False,
            "[All Guides](../guides.html)",
            id="guide-to-index",
        ),
        pytest.param(
            "[All Guides](./index.md#overview)",
            False,
            "[All Guides](../guides.html#overview)",
            id="guide-to-index-dot-slash-anchor",
        ),
        pytest.param(
            "[`ical.compat`](compatibility.md)",
            False,
            "[`ical.compat`](compatibility.html)",
            id="guide-code-label",
        ),
        pytest.param(
            "[Recurrence](guides/recurrence.md#rrule)",
            False,
            "[Recurrence](recurrence.html#rrule)",
            id="architecture-to-guides-subdir",
        ),
        pytest.param(
            "[Architecture](../ARCHITECTURE.md#parsing)",
            False,
            "[Architecture](architecture.html#parsing)",
            id="guide-parent-architecture",
        ),
    ],
)
def test_rewrite_guide_links_rewrites_known_guides(
    text: str, is_index: bool, expected: str
) -> None:
    """Known relative .md guide links are rewritten for pdoc HTML paths."""
    assert rewrite_guide_links(text, GUIDE_NAMES, is_index=is_index) == expected


@pytest.mark.parametrize(
    ("text", "is_index"),
    [
        pytest.param(
            "[Recurrence](guides/recurrence.html)",
            True,
            id="index-existing-html",
        ),
        pytest.param(
            "[Recurrence](recurrence.html#section)",
            False,
            id="guide-existing-html-anchor",
        ),
        pytest.param(
            "[External](https://example.com/recurrence.md)",
            False,
            id="external-https-md",
        ),
        pytest.param(
            "[External](http://example.com/index.md#top)",
            True,
            id="external-http-md",
        ),
        pytest.param(
            "[Unknown](other.md)",
            False,
            id="unknown-guide-md",
        ),
        pytest.param(
            "[Parent HTML](../guides.html)",
            False,
            id="parent-relative-html",
        ),
    ],
)
def test_rewrite_guide_links_leaves_non_guide_links_untouched(
    text: str, is_index: bool
) -> None:
    """Existing .html links, external URLs, and non-guide .md links are preserved."""
    assert rewrite_guide_links(text, GUIDE_NAMES, is_index=is_index) == text


@pytest.mark.parametrize(
    ("text", "is_index", "expected"),
    [
        pytest.param(
            "[Contributing](../CONTRIBUTING.md)",
            False,
            "[Contributing](https://github.com/allenporter/ical/blob/main/CONTRIBUTING.md)",
            id="guide-parent-contributing",
        ),
        pytest.param(
            "[Contributing](../CONTRIBUTING.md)",
            True,
            "[Contributing](https://github.com/allenporter/ical/blob/main/CONTRIBUTING.md)",
            id="index-parent-contributing",
        ),
        pytest.param(
            "[Design](../DESIGN.md#section)",
            False,
            "[Design](https://github.com/allenporter/ical/blob/main/DESIGN.md#section)",
            id="guide-parent-design-with-anchor",
        ),
        pytest.param(
            "[Design](DESIGN.md)",
            False,
            "[Design](https://github.com/allenporter/ical/blob/main/DESIGN.md)",
            id="root-design-link",
        ),
        pytest.param(
            "[TZif README](../ical/tzif/README.md)",
            False,
            "[TZif README](https://github.com/allenporter/ical/blob/main/ical/tzif/README.md)",
            id="guide-parent-nested-readme",
        ),
        pytest.param(
            "[TZif README](ical/tzif/README.md)",
            False,
            "[TZif README](https://github.com/allenporter/ical/blob/main/ical/tzif/README.md)",
            id="architecture-nested-tzif-readme",
        ),
    ],
)
def test_rewrite_guide_links_rewrites_repo_relative_links(
    text: str, is_index: bool, expected: str
) -> None:
    """Repo-relative .md links outside guides are rewritten to GitHub blob URLs."""
    assert rewrite_guide_links(text, GUIDE_NAMES, is_index=is_index) == expected


@pytest.mark.parametrize(
    ("toc_html", "expected"),
    [
        pytest.param(None, "", id="none"),
        pytest.param("", "", id="empty"),
        pytest.param(
            "<ul><li><a href='#top'>Title</a><ul><li><a href='#a'>A</a><ul><li><a href='#sub'>Sub</a></li></ul></li><li><a href='#b'>B</a></li></ul></li></ul>",
            "<ul>\n<li><a href='#a'>A</a></li><li><a href='#b'>B</a></li>\n</ul>",
            id="unwrap-h1-and-strip-h3",
        ),
    ],
)
def test_clean_sidebar_toc(toc_html: str | None, expected: str) -> None:
    """Sidebar TOC unwraps a single H1 wrapper and strips nested H3+ levels."""
    assert _clean_sidebar_toc(toc_html) == expected


def test_virtual_guide_modules(tmp_path: Path) -> None:
    """Virtual guide and index modules rewrite links without touching disk."""
    index_md = tmp_path / "index.md"
    index_md.write_text(
        "# Guides\n\nSee [Recurrence](recurrence.md).\n", encoding="utf-8"
    )
    recur_md = tmp_path / "recurrence.md"
    recur_md.write_text(
        "# Recurrence\n\nBack to [Index](index.md) or [TZ](timezone.md).\n",
        encoding="utf-8",
    )

    spec = GuideSpec(
        slug="recurrence",
        title="Recurrence",
        section="Technical Articles",
        path=recur_md,
    )
    guide_mod = MarkdownGuideModule(spec, {"recurrence", "timezone"})
    assert guide_mod.docstring == (
        "# Recurrence\n\nBack to [Index](../guides.html) or [TZ](timezone.html).\n"
    )
    assert guide_mod.source == ""
    assert guide_mod.members == {}

    index_mod = GuideIndexModule(index_md, [guide_mod], {"recurrence", "timezone"})
    assert index_mod.is_package is True
    assert (
        index_mod.docstring == "# Guides\n\nSee [Recurrence](guides/recurrence.html).\n"
    )
    assert index_mod.submodules == [guide_mod]


def test_load_all_modules_includes_guides_and_compat() -> None:
    """Loading all modules includes virtual guides and public API modules without guides in API nav."""
    all_modules = load_all_modules()
    assert "ical" in all_modules
    assert "ical.compat" in all_modules
    assert "ical.guides" in all_modules
    for spec in GUIDE_SPECS:
        assert spec.modulename in all_modules

    api_children = [m.fullname for m in get_child_modules("ical", all_modules)]
    assert "ical.compat" in api_children
    assert "ical.guides" not in api_children
