"""trellis's guidance for agents in this repo, `AGENTS.md`'s trellis block and the `trellis-*` skills in `.agents/skills/`,
matches the installed trellis: `uv run trellis sync` rewrites them after an upgrade."""

from pathlib import Path

from trellis.testing import check_agent_files


def test_the_agent_files_match_the_installed_trellis() -> None:
    check_agent_files(Path(__file__).parents[1])
