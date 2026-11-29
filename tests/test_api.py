"""Running a model from Python, as its `main.py` does: `trellis.run`, `trellis.replay` and `trellis.sweep`, in a repo `trellis new`
made, with paths from the model's folder wherever the process runs, the settings file set for the call alone, snapshots
in the repo, and no orders."""

import importlib
import json
import os
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest

import trellis
from trellis.new import new_model, new_repo
from trellis.snapshots import read_info
from trellis.storage import Root


@pytest.fixture
def environ() -> Generator[None]:
    """The process's environment, restored after the test, with no `TRELLIS_*` variable set."""
    saved = dict(os.environ)
    for name in [name for name in os.environ if name.startswith("TRELLIS_")]:
        del os.environ[name]
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def repo(tmp_path: Path, on_path: list[str], environ: None, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: ARG001 -- environ restores what the test sets
    """A generated repo, `sma`, with one model, `income`, and a working directory elsewhere, as an IDE's may be."""
    repo = new_repo("sma", "income", directory=tmp_path, index="https://pypi.firm/simple", uv_sync=False)
    on_path.insert(0, str(repo))
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    return repo


def income() -> ModuleType:
    """The generated repo's model, importable once the fixture puts the repo on the path."""
    return importlib.import_module("models.income.model")


def test_a_run_reads_paths_from_the_models_folder_and_saves_in_the_repos_snapshots(repo: Path) -> None:
    results = trellis.run(income(), data="tests/fixture")

    assert results.ok
    assert results.decisions["portfolio_id"].tolist() == ["P1", "P2"]  # every portfolio the fixture lists
    assert set(results.trades["portfolio_id"]) == {"P1", "P2"}
    info = read_info(Root.at(repo / "snapshots") / results.run_id)
    assert str(info.as_of_date) == "2026-10-16"  # the fixture's date
    assert info.params_file.path == str(repo / "models" / "income" / "params" / "default.json")
    assert not (repo.parent / "elsewhere" / "snapshots").exists()


def test_a_run_that_needs_a_source_and_has_no_settings_file_says_to_copy_env_example(repo: Path) -> None:  # noqa: ARG001
    with pytest.raises(FileNotFoundError, match=r"copy \.env\.example to \.env"):
        trellis.run(income(), portfolios=["P1"])


def test_the_settings_file_above_the_models_folder_is_set_for_the_run_alone_and_writes_no_orders(repo: Path) -> None:
    """The settings file configures an orders table, which a run that wrote orders would fail to reach."""
    (repo / ".env").write_text("TRELLIS_WORKERS=2\nTRELLIS_ORDERS__CONNECTION_STRING=Server=nowhere.invalid\nTRELLIS_ORDERS__TABLE=trading.orders\n")

    results = trellis.run(income(), data="tests/fixture")

    assert results.ok
    assert read_info(Root.at(repo / "snapshots") / results.run_id).workers == 2
    assert not [name for name in os.environ if name.startswith("TRELLIS_") and name != "TRELLIS_LOG_FORMAT"]


def test_a_replay_finds_its_run_in_the_repos_snapshots_and_refuses_another_models(repo: Path) -> None:
    ran = trellis.run(income(), data="tests/fixture")
    new_model("ladder", repo=repo, uv_sync=False)
    ladder = importlib.import_module("models.ladder.model")

    replayed = trellis.replay(income(), ran.run_id, portfolios=["P1"])

    assert replayed.decisions["portfolio_id"].tolist() == ["P1"]
    assert replayed.trades.equals(ran.trades[ran.trades["portfolio_id"] == "P1"])
    with pytest.raises(ValueError, match=r"is a run of models\.income\.model"):
        trellis.replay(ladder, ran.run_id)


def test_a_sweep_decides_a_saved_run_once_per_params_file_into_one_table(repo: Path) -> None:
    ran = trellis.run(income(), data="tests/fixture")
    params = repo / "models" / "income" / "params"
    (params / "tight.json").write_text((params / "default.json").read_text().replace('"max_turnover": 0.25', '"max_turnover": 0.01'))

    table = trellis.sweep(income(), ran.run_id, params=["params/default.json", "params/tight.json"])

    assert table[["variant", "portfolio_id"]].to_numpy().tolist() == [["default", "P1"], ["default", "P2"], ["tight", "P1"], ["tight", "P2"]]
    assert table.groupby("variant")["turnover"].sum()["tight"] < table.groupby("variant")["turnover"].sum()["default"]


def test_runs_labelled_with_a_study_are_found_by_date_and_give_each_dates_trades_in_one_table(repo: Path) -> None:
    """The loop that how-to/compare-a-model-with-history.md shows, on the fixture: each date run once with the study's
    label, then found again from each snapshot's `run.json`, and its trades read from its `trades.parquet`."""
    snapshots = repo / "snapshots"

    def study_runs(study: str) -> dict[pd.Timestamp, Path]:
        infos = (json.loads(path.read_text()) for path in snapshots.glob("*/run.json"))
        found = {pd.Timestamp(info["as_of_date"]): snapshots / info["run_id"] for info in infos if info["labels"].get("study") == study and not info.get("replay")}
        return dict(sorted(found.items()))

    dates = pd.bdate_range("2026-09-01", "2026-10-30", freq="BME")
    first = trellis.run(income(), as_of=dates[0].date(), data="tests/fixture", labels={"study": "history"})
    trellis.replay(income(), first.run_id, labels={"study": "history"})  # a replay of a study's run is not a date of it
    for d in dates.difference(list(study_runs("history"))):
        trellis.run(income(), as_of=d.date(), data="tests/fixture", labels={"study": "history"})
    runs = study_runs("history")
    trades = pd.concat(pd.read_parquet(folder / "trades.parquet").assign(as_of_date=d) for d, folder in runs.items())

    assert list(runs) == [pd.Timestamp("2026-09-30"), pd.Timestamp("2026-10-30")]
    assert runs[pd.Timestamp("2026-09-30")].name == first.run_id
    assert len(list(snapshots.iterdir())) == 3  # the first date was not run again
    assert trades.groupby("as_of_date")["portfolio_id"].unique().map(sorted).tolist() == [["P1", "P2"], ["P1", "P2"]]


def test_main_py_runs_the_model_when_run_as_a_file_from_anywhere_in_worker_processes(repo: Path) -> None:
    """As an IDE's Run button runs it: `python models/income/main.py`, whose spawned workers import it again."""
    main = repo / "models" / "income" / "main.py"
    main.write_text(main.read_text().replace('env=".env")', 'env=".env", data="tests/fixture", workers=2)'))
    environment = os.environ | {"PYTHONPATH": os.pathsep.join([str(repo), *sys.path])}

    ran = subprocess.run([sys.executable, str(main)], cwd=repo.parent / "elsewhere", env=environment, capture_output=True, text=True, timeout=120, check=False)  # noqa: S603 -- this interpreter

    assert ran.returncode == 0, ran.stderr[-3000:]
    assert ran.stdout.splitlines()[0].startswith("run ")
    assert ran.stdout.count("accepted") == 2
    assert len(list((repo / "snapshots").iterdir())) == 1
