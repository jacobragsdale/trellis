"""The example `trellis new` copies, run end to end on its fixture, as a model repo's contract tests run it."""

from pathlib import Path

import pytest
from builders import EXAMPLE, Rows, loader
from fi_core.data.layers import FolderLayer
from fi_core.storage import Root

from trellis import models
from trellis.cli import main
from trellis.runs import replay_run, run_model
from trellis.snapshots import read_info, read_results
from trellis.testing import AS_OF

EXAMPLE_MODEL = models.load("trellis.example.model")


def run_example(tmp_path: Path) -> tuple[Root, str]:
    root = Root.at(tmp_path)
    ran = run_model(loader(Rows({})), root, EXAMPLE_MODEL, EXAMPLE / "params" / "default.json", as_of_date=AS_OF, layers=[FolderLayer(Root.at(EXAMPLE / "tests" / "fixture"))])
    return root, str(ran.run_id)


def test_the_example_splits_each_budget_across_its_top_three_items_by_score(tmp_path: Path) -> None:
    """P1 holds A, B, C and D, scoring 4, 3, 2 and 1, and has 1,000 to allocate; P2 holds B and E, scoring 3 and 1, and
    has 500."""
    root, run_id = run_example(tmp_path)

    results = read_results(root / run_id)
    targets = results.tables["targets"].set_index(["portfolio_id", "item_id"])["amount"].to_dict()

    assert results.portfolios["status"].tolist() == ["accepted", "accepted"]
    assert targets == pytest.approx({("P1", "A"): 4000 / 9, ("P1", "B"): 3000 / 9, ("P1", "C"): 2000 / 9, ("P2", "B"): 375.0, ("P2", "E"): 125.0})
    assert set(results.metrics["metric"]) == {"items", "allocated"}


def test_the_example_replays_to_the_same_results(tmp_path: Path) -> None:
    root, run_id = run_example(tmp_path)

    replayed = replay_run(root / run_id, root)

    assert read_results(root / str(replayed.run_id)).tables["targets"].equals(read_results(root / run_id).tables["targets"])


def test_trellis_run_on_the_fixture_decides_as_of_its_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """As a run from Python does: the fixture's rows are of the date in its `fixture.json`."""
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path))

    assert main(["run", "trellis.example.model", "--params", str(EXAMPLE / "params" / "default.json"), "--data", str(EXAMPLE / "tests" / "fixture")]) == 0

    run_id = capsys.readouterr().out.splitlines()[0].removeprefix("run ")
    assert read_info(Root.at(tmp_path) / run_id).as_of_date == AS_OF


def test_example_builders_docstring_example_and_id_import() -> None:
    from trellis.example import model as example_model  # noqa: PLC0415
    from trellis.example.tests.builders import params, portfolio, shared  # noqa: PLC0415

    items = ({"item_id": "A", "score": 4.0}, {"item_id": "B", "score": 1.0})
    results = example_model.decide(portfolio(*items, budget=100.0), shared(*items), params(top=1))

    assert results.targets.to_dict("records") == [{"item_id": "A", "amount": 100.0}]
    assert "from trellis.schema import Id" not in (EXAMPLE / "model.py").read_text(encoding="utf-8")
    assert 'data="tests/fixture"' in (EXAMPLE / "README.md").read_text(encoding="utf-8") or "tests/fixture" in (EXAMPLE / "README.md").read_text(encoding="utf-8")
