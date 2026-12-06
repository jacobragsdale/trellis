"""The docs that ship with trellis hang together: every page the skills and the contract point at exists, and every
relative link and anchor in the docs resolves."""

import re
from pathlib import Path

import pytest

from trellis.cli import main

PACKAGE = Path(__file__).parent.parent / "src" / "trellis"
PAGES = sorted((PACKAGE / "docs").rglob("*.md"))
LINKED = [*PAGES, Path(__file__).parent.parent / "README.md", Path(__file__).parent.parent / "docs" / "design.md", Path(__file__).parent.parent / "docs" / "shared-datasets-design.md"]


def anchors(page: Path) -> set[str]:
    """GitHub's anchors for a page's headings."""
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in re.findall(r"^#+ (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)}


def test_every_page_the_skills_the_contract_and_a_new_repo_name_exists(capsys: pytest.CaptureFixture[str]) -> None:
    """The skills, the contract block and the example's READMEs name pages as `trellis docs PAGE`; the new repo's README
    names them in its table's guide column."""
    guidance = [*(PACKAGE / "skills").rglob("*.md"), PACKAGE / "templates" / "contract.md", *(PACKAGE / "example").rglob("README.md"), PACKAGE / "templates" / "shared" / "README.md"]
    named = {page for file in guidance for page in re.findall(r"trellis docs ([\w/-]+)", file.read_text(encoding="utf-8")) if page != "PAGE"}
    named |= set(re.findall(r"\| `((?:how-to/)?[\w-]+)` \|$", (PACKAGE / "templates" / "repo" / "README.md").read_text(encoding="utf-8"), re.MULTILINE))

    for page in sorted(named):
        assert main(["docs", page]) == 0, page
    assert named
    printed = capsys.readouterr()
    assert "# Build, replay and sweep your first model" in printed.out
    assert printed.err == ""  # nothing but the page, for an agent that pipes it


@pytest.mark.parametrize("page", LINKED, ids=lambda page: page.name)
def test_every_relative_link_and_anchor_resolves(page: Path) -> None:
    for target, anchor in re.findall(r"\]\((?!https?://)([^)#\s]*)(?:#([^)\s]+))?\)", page.read_text(encoding="utf-8")):
        linked = (page.parent / target).resolve() if target else page
        assert linked.exists(), f"{page.name} links to {target}"
        if anchor:
            assert anchor in anchors(linked), f"{page.name} links to {target}#{anchor}"
