"""The pytest plugin a model repo gets with trellis: the e2e suite's safeguards, which refuse to run anywhere but QA and to
write anywhere but the allowlist, and its smoke case."""

import os
import sys
from pathlib import Path

import pytest
from fi_core.storage import Root
from toys.basic import ITEMS, POSITIONS

from trellis.pytest_plugin import QA, qa_problems
from trellis.settings import Settings
from trellis.testing import frame


def settings(**values: object) -> Settings:
    return Settings.model_validate({"snapshot_root": "//qa-share/trellis/snapshots", "environment": "qa"} | values)


@pytest.mark.parametrize(
    ("values", "writes", "problems"),
    [
        ({}, ["//qa-share/trellis/snapshots"], []),
        ({"environment": "prod"}, ["//qa-share/trellis/snapshots"], ["FI_ENVIRONMENT (prod) is not qa, which trellis_e2e_environment names"]),
        ({"environment": None}, ["//qa-share/trellis/snapshots"], ["FI_ENVIRONMENT (not set) is not qa"]),
        ({}, [], ["the snapshot root, TRELLIS_SNAPSHOT_ROOT or the environment's snapshot_root (//qa-share/trellis/snapshots), is not in trellis_e2e_writes"]),
    ],
    ids=["qa", "production", "no-environment", "unlisted-snapshot-root"],
)
def test_the_e2e_suite_refuses_any_environment_but_qa_and_any_write_outside_the_allowlist(values: dict[str, object], writes: list[str], problems: list[str]) -> None:
    found = qa_problems(settings(**values), environment="qa", writes=writes)

    assert [problem[: len(expected)] for problem, expected in zip(found, problems, strict=False)] == problems
    assert len(found) == len(problems)


def test_the_qa_fixture_refuses_to_run_outside_qa(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRELLIS_ENVIRONMENT", "prod")
    pytester.makepyfile("def test_smoke(trellis_qa) -> None:\n    raise AssertionError('ran outside QA')\n")

    result = pytester.runpytest("-p", "no:randomly")

    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*refusing to run the e2e suite outside QA*", "FI_ENVIRONMENT (prod) is not qa*"])


def test_qa_picks_portfolios_with_a_select_alone(tmp_path: Path) -> None:
    (query := tmp_path / "portfolios.sql").write_text("-- every portfolio\nDELETE FROM positions")

    with pytest.raises(ValueError, match="is not a SELECT"):
        QA(settings(), ["trellis"], tmp_path).portfolios(query, source="warehouse")


def test_the_smoke_case_runs_replays_and_compares_a_models_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Against files standing in for QA: the run's command is this interpreter's trellis, as an image's is."""
    data = tmp_path / "data"
    data.mkdir()
    frame(POSITIONS, {"portfolio_id": "P1"}, {"portfolio_id": "P2"}, default={"item_id": "A", "amount": 1.0}).to_csv(data / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "A", "score": 1.0}).to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text("{}")
    root = tmp_path / "qa-snapshots"
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(root))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(Path(__file__).parent), *sys.path]))
    qa = QA(Settings(), [sys.executable, "-m", "trellis"], tmp_path)

    ran = qa.smoke("toys.basic", params, ["P1", "P2"], "--data", str(data), "--as-of", "2026-10-16")

    assert ran.exit_code == 0
    assert len(Root.at(root).children()) == 2  # the run and its replay


def test_qa_picks_the_first_portfolios_a_model_lists() -> None:
    """`toys.listed` lists P1, P2 and P3 in a file, which stands in for QA's table."""
    assert QA(settings(environment=None), ["trellis"], Path()).listed("toys.listed", count=2) == ["P1", "P2"]


def test_qa_problems_normalizes_paths_and_smoke_rejects_exit_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Trailing slash and relative paths normalize cleanly against rootpath
    rel_settings = Settings.model_validate({"snapshot_root": "qa/snapshots/", "environment": "qa"})
    assert qa_problems(rel_settings, environment="qa", writes=[str(tmp_path / "qa" / "snapshots")], relative_to=tmp_path) == []

    # QA.smoke fails loudly if the run exits 5 (all portfolios rejected)
    data = tmp_path / "data"
    data.mkdir()
    frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A", "amount": 1.0}).to_csv(data / "positions.csv", index=False)
    frame(ITEMS, {"item_id": "A", "score": 1.0}).to_csv(data / "items.csv", index=False)
    (params := tmp_path / "params.json").write_text('{"reject": ["P1"]}')
    root = tmp_path / "qa-snapshots"
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(root))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(Path(__file__).parent), *sys.path]))
    qa = QA(Settings(), [sys.executable, "-m", "trellis"], tmp_path)

    with pytest.raises(AssertionError, match="exited with 5"):
        qa.smoke("toys.basic", params, ["P1"], "--data", str(data), "--as-of", "2026-10-16")
