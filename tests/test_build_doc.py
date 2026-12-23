import sys
from pathlib import Path

import pytest

# Add root folder to sys.path so we can import script.build_doc
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from script.build_doc import (  # noqa: E402
    get_guide_names,
    rewrite_guide_links,
    temp_guides_setup,
)

GUIDE_NAMES = {"compatibility", "recurrence", "timezone", "verification"}


def test_get_guide_names(tmp_path: Path) -> None:
    """Test discovering guide names, ignoring index.md and filtering correctly."""
    guides_dir = tmp_path / "guides"
    guides_dir.mkdir()

    # Empty directory
    assert get_guide_names(guides_dir) == []

    # Non-existent directory
    assert get_guide_names(tmp_path / "does_not_exist") == []

    # Populate directory
    (guides_dir / "index.md").touch()
    (guides_dir / "recurrence.md").touch()
    (guides_dir / "timezone.md").touch()
    (guides_dir / "another-guide.md").touch()

    # Stems should be sorted alphabetically, excluding index.md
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
            "[TZif README](../ical/tzif/README.md)",
            False,
            "[TZif README](https://github.com/allenporter/ical/blob/main/ical/tzif/README.md)",
            id="guide-parent-nested-readme",
        ),
    ],
)
def test_rewrite_guide_links_rewrites_repo_relative_links(
    text: str, is_index: bool, expected: str
) -> None:
    """Parent-directory repo-relative .md links are rewritten to GitHub blob URLs."""
    assert rewrite_guide_links(text, GUIDE_NAMES, is_index=is_index) == expected


def test_temp_guides_setup(tmp_path: Path) -> None:
    """Test context manager setup, link rewriting, and automatic clean up/restoration."""
    guides_src_dir = tmp_path / "guides"
    guides_src_dir.mkdir()
    (guides_src_dir / "index.md").write_text(
        "See [Recurrence](recurrence.md#rrule) and [HTML](guides/timezone.html).\n",
        encoding="utf-8",
    )
    (guides_src_dir / "recurrence.md").write_text(
        "Back to [Index](index.md) or [Timezones](timezone.md).\n",
        encoding="utf-8",
    )
    (guides_src_dir / "timezone.md").write_text(
        "External [link](https://example.com/recurrence.md).\n",
        encoding="utf-8",
    )

    temp_guides_dir = tmp_path / "ical" / "guides"
    temp_guides_dir.parent.mkdir()
    init_file = tmp_path / "ical" / "__init__.py"

    original_init_content = '__all__ = [\n    "alarm",\n    "calendar",\n]\n'
    init_file.write_text(original_init_content, encoding="utf-8")

    # Before entering context manager, temp guides folder does not exist
    assert not temp_guides_dir.exists()

    with temp_guides_setup(guides_src_dir, temp_guides_dir, init_file):
        # Temp folder exists
        assert temp_guides_dir.exists()

        # Wrapper files created
        assert (temp_guides_dir / "__init__.py").exists()
        assert (temp_guides_dir / "recurrence.py").exists()
        assert (temp_guides_dir / "timezone.py").exists()

        # Content of wrappers includes rewritten markdown files in _src/
        init_wrapper = (temp_guides_dir / "__init__.py").read_text(encoding="utf-8")
        assert ".. include:: _src/index.md" in init_wrapper
        wrapper_content = (temp_guides_dir / "recurrence.py").read_text(
            encoding="utf-8"
        )
        assert ".. include:: _src/recurrence.md" in wrapper_content

        # Rewritten markdown copies have pdoc-compatible HTML links
        assert (temp_guides_dir / "_src" / "index.md").read_text(encoding="utf-8") == (
            "See [Recurrence](guides/recurrence.html#rrule) "
            "and [HTML](guides/timezone.html).\n"
        )
        assert (temp_guides_dir / "_src" / "recurrence.md").read_text(
            encoding="utf-8"
        ) == "Back to [Index](../guides.html) or [Timezones](timezone.html).\n"
        assert (temp_guides_dir / "_src" / "timezone.md").read_text(
            encoding="utf-8"
        ) == "External [link](https://example.com/recurrence.md).\n"

        # ical/__init__.py is modified to include "guides"
        modified_init = init_file.read_text(encoding="utf-8")
        assert '"guides"' in modified_init
        assert '__all__ = [\n    "guides",\n    "alarm",\n' in modified_init

    # After exiting context manager, temp folder is removed and init restored
    assert not temp_guides_dir.exists()
    assert init_file.read_text(encoding="utf-8") == original_init_content


def test_temp_guides_setup_no_guides(tmp_path: Path) -> None:
    """Test context manager raises ValueError if no guides are present."""
    guides_src_dir = tmp_path / "guides"
    guides_src_dir.mkdir()
    temp_guides_dir = tmp_path / "ical" / "guides"
    init_file = tmp_path / "ical" / "__init__.py"

    with (
        pytest.raises(ValueError, match="No guide markdown files found"),
        temp_guides_setup(guides_src_dir, temp_guides_dir, init_file),
    ):
        pass
