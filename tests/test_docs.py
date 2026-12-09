"""The docs that ship with trellis hang together: every page a new repo, the example and the agent guide point at
exists, every relative link and anchor resolves, every fenced Python block compiles and each that stands alone runs,
and every table of exit codes says what `fi_job_contract.exit_codes` does."""

import ast
import builtins
import re
import textwrap
from pathlib import Path

import pytest
from fi_job_contract.exit_codes import ExitCode

from trellis.cli import EXIT_CODES, main

PACKAGE = Path(__file__).parent.parent / "src" / "trellis"
PAGES = sorted((PACKAGE / "docs").rglob("*.md"))
ROOT = Path(__file__).parent.parent
LINKED = [*PAGES, ROOT / "README.md", *(ROOT / "docs" / name for name in ("design.md", "shared-datasets-design.md", "porting-changelog.md"))]
BLOCKS = [
    (page, index, textwrap.dedent(code))
    for page in [*PAGES, ROOT / "README.md"]
    for index, (_, code) in enumerate(re.findall(r"^( *)```python\n(.*?)^\1```", page.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL))
]
"""Every fenced Python block, a list item's dedented."""


def anchors(page: Path) -> set[str]:
    """GitHub's anchors for a page's headings."""
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in re.findall(r"^#+ (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)}


def test_every_page_a_new_repo_the_example_and_the_agent_guide_name_exists(capsys: pytest.CaptureFixture[str]) -> None:
    """The agent guide, a new repo's AGENTS.md and the example's READMEs name pages as `trellis docs PAGE`; the new
    repo's README names them in its table's guide column."""
    guidance = [PACKAGE / "docs" / "agent-guide.md", PACKAGE / "templates" / "repo" / "AGENTS.md", *(PACKAGE / "example").rglob("README.md"), PACKAGE / "templates" / "shared" / "README.md"]
    named = {page for file in guidance for page in re.findall(r"trellis docs ([\w/-]+)", file.read_text(encoding="utf-8")) if page != "PAGE"}
    named |= set(re.findall(r"\| `((?:how-to/)?[\w-]+)` \|$", (PACKAGE / "templates" / "repo" / "README.md").read_text(encoding="utf-8"), re.MULTILINE))

    for page in sorted(named):
        assert main(["docs", page]) == 0, page
    assert {"agent-guide", "tutorial"} <= named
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


def free_names(tree: ast.Module) -> set[str]:
    """The names a block reads that it never binds, nor Python does: what it needs from the page around it."""
    bound = set(dir(builtins))
    for node in ast.walk(tree):
        match node:
            case ast.Name(ctx=ast.Store() | ast.Del()):
                bound.add(node.id)
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                bound.add(node.name)
            case ast.arg():
                bound.add(node.arg)
            case ast.Import() | ast.ImportFrom():
                bound.update((alias.asname or alias.name).partition(".")[0] for alias in node.names)
            case ast.TypeVar() | ast.ParamSpec() | ast.TypeVarTuple():
                bound.add(node.name)
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)} - bound


def stands_alone(tree: ast.Module) -> bool:
    """A block that binds every name it reads, imports nothing of a model repo's, and calls nothing that runs a model."""
    imports_repo = any(isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "models" for node in ast.walk(tree))
    called = {node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "") for node in ast.walk(tree) if isinstance(node, ast.Call)}
    runs = bool(called & {"run", "load", "replay", "sweep", "decide"})
    return not (free_names(tree) or imports_repo or runs)


@pytest.mark.parametrize(("page", "index", "code"), BLOCKS, ids=[f"{page.stem}-{index}" for page, index, _ in BLOCKS])
def test_every_python_block_compiles_and_each_that_stands_alone_runs(page: Path, index: int, code: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = ast.parse(code, filename=f"{page.name} block {index}")
    if not stands_alone(tree):
        return
    monkeypatch.chdir(tmp_path)

    exec(compile(tree, f"{page.name} block {index}", "exec"), {"__name__": f"docs_{page.stem}_{index}"})  # noqa: S102 -- the docs' own examples


def test_some_python_blocks_stand_alone_and_run() -> None:
    assert sum(stands_alone(ast.parse(code)) for _, _, code in BLOCKS) >= 3


@pytest.mark.parametrize("page", [PACKAGE / "docs" / "reference.md", PACKAGE / "docs" / "agent-guide.md"], ids=lambda page: page.name)
def test_every_exit_code_table_lists_the_shared_codes(page: Path) -> None:
    rows = re.findall(r"^\| `?(\d+)`? \| (.+) \|$", page.read_text(encoding="utf-8"), re.MULTILINE)

    assert {int(code) for code, _ in rows} >= {int(code) for code in ExitCode} - {0}
    assert {int(code) for code, _ in rows} <= {int(code) for code in ExitCode}
    assert "exit 70" not in page.read_text(encoding="utf-8")


def test_the_command_lines_exit_codes_are_the_shared_codes() -> None:
    listed = [int(code) for code in re.findall(r"^  (\d+) ", EXIT_CODES, re.MULTILINE)]

    assert listed == [int(code) for code in ExitCode]
