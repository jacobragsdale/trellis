"""`trellis sync`: the contract block in a model repo's `AGENTS.md`, which it rewrites, and what the repo wrote around it,
which it keeps as written."""

from pathlib import Path

from trellis import sync


def test_what_a_repo_writes_around_the_block_is_kept_as_written(tmp_path: Path) -> None:
    sync.sync(tmp_path)
    agents = tmp_path / "AGENTS.md"
    written = f"# Agent guide\n\nNotes before.\n\n{agents.read_text()}\n## This repo\n\nNotes after, below a blank line.\n"
    agents.write_text(written)

    assert sync.stale(tmp_path) == []
    assert sync.sync(tmp_path) == []
    assert agents.read_text() == written


def test_a_stale_block_is_rewritten_and_the_notes_around_it_kept(tmp_path: Path) -> None:
    sync.sync(tmp_path)
    agents = tmp_path / "AGENTS.md"
    agents.write_text(f"Notes before.\n\n{agents.read_text().replace('Written by', 'Once written by')}\n## Notes after\n")

    assert sync.sync(tmp_path) == [Path("AGENTS.md")]
    assert agents.read_text() == f"Notes before.\n\n{sync.block()}\n\n## Notes after\n"


def test_a_skills_reference_files_are_copied_with_it_and_one_it_no_longer_ships_is_removed(tmp_path: Path) -> None:
    sync.sync(tmp_path)
    skill = tmp_path / ".agents" / "skills" / "trellis-change-a-model"
    (skill / "references" / "rules.md").write_text("a reference an older trellis shipped\n")

    assert sorted(path.name for path in (skill / "references").iterdir()) == ["datasets.md", "deciding.md", "outputs.md", "params.md", "rules.md", "shared-and-portfolio.md"]
    assert sync.stale(tmp_path) == [Path(".agents/skills/trellis-change-a-model/references/rules.md")]
    assert sync.sync(tmp_path) == [Path(".agents/skills/trellis-change-a-model/references/rules.md")]
    assert not (skill / "references" / "rules.md").exists()
    assert sync.stale(tmp_path) == []


def test_the_contract_block_points_at_the_skill_for_changing_a_model(tmp_path: Path) -> None:
    sync.sync(tmp_path)

    assert ".agents/skills/trellis-change-a-model/" in (tmp_path / "AGENTS.md").read_text()
    assert (tmp_path / ".agents" / "skills" / "trellis-change-a-model" / "SKILL.md").read_text().startswith("---\nname: trellis-change-a-model\n")
