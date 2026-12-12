"""Running a model from Python, as its `main.py` does: `trellis.run`, `trellis.replay` and `trellis.sweep`, in a repo `trellis new`
made, with paths from the model's folder wherever the process runs, the settings file set for the call alone, and
snapshots in the repo."""

import importlib
import json
import logging
import os
import subprocess
import sys
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest
from fi_core.storage import Root

import trellis
from trellis.new import new_model, new_repo
from trellis.settings import Settings
from trellis.snapshots import read_info


@pytest.fixture
def environ() -> Generator[None]:
    """The process's environment, restored after the test, with no `TRELLIS_*` or `FI_*` variable set."""
    saved = dict(os.environ)
    for name in [name for name in os.environ if name.startswith(("TRELLIS_", "FI_"))]:
        del os.environ[name]
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def repo(tmp_path: Path, on_path: list[str], environ: None, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: ARG001 -- environ restores what the test sets
    """A generated repo, `sma`, with one model, `income`, and a working directory elsewhere, as an IDE's may be."""
    repo = new_repo("sma", "income", directory=tmp_path, index="https://pypi.contoso.com/simple", uv_sync=False)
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
    assert results.status["portfolio_id"].tolist() == ["P1", "P2"]  # every portfolio the fixture lists
    assert set(results.tables.targets["portfolio_id"]) == {"P1", "P2"}
    info = read_info(Root.at(repo / "snapshots") / str(results.run_id))
    assert str(info.as_of_date) == "2026-10-16"  # the fixture's date
    assert info.params_file is not None
    assert info.params_file.path == str(repo / "models" / "income" / "params" / "default.json")
    assert not (repo.parent / "elsewhere" / "snapshots").exists()


def test_a_run_that_needs_a_source_and_has_no_settings_file_says_to_copy_env_example(repo: Path) -> None:  # noqa: ARG001
    with pytest.raises(FileNotFoundError, match=r"copy \.env\.example to \.env"):
        trellis.run(income(), portfolios=["P1"])


def test_the_settings_file_above_the_models_folder_is_set_for_the_run_alone(repo: Path) -> None:
    (repo / ".env").write_text("TRELLIS_WORKERS=2\n")

    results = trellis.run(income(), data="tests/fixture")

    assert results.ok
    assert read_info(Root.at(repo / "snapshots") / str(results.run_id)).workers == 2
    assert not [name for name in os.environ if name.startswith("TRELLIS_") and name != "TRELLIS_LOG_FORMAT"]


def test_the_settings_file_names_the_environments_file_from_its_own_folder(repo: Path) -> None:
    (repo / ".env").write_text((repo / ".env.example").read_text())  # FI_ENVIRONMENTS=environments.example.toml, at the repo's root

    results = trellis.run(income(), data="tests/fixture")

    assert results.ok
    assert (repo / "snapshots" / str(results.run_id)).is_dir()


def test_a_replay_finds_its_run_in_the_repos_snapshots_and_refuses_another_models(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran = trellis.run(income(), data="tests/fixture")
    new_model("ladder", repo=repo, uv_sync=False)
    ladder = importlib.import_module("models.ladder.model")

    monkeypatch.setattr("fi_core.environments.open_loader", lambda *_a, **_kw: pytest.fail("replay opened live sources"))
    replayed = trellis.replay(income(), str(ran.run_id))

    assert replayed.status["portfolio_id"].tolist() == ["P1", "P2"]
    assert replayed.tables.targets.equals(ran.tables.targets)
    with pytest.raises(ValueError, match=r"is a run of models\.income\.model"):
        trellis.replay(ladder, str(ran.run_id))


def test_a_sweep_solves_a_saved_run_once_per_params_file_into_one_table(repo: Path) -> None:
    ran = trellis.run(income(), data="tests/fixture")
    params = repo / "models" / "income" / "params"
    (params / "tight.json").write_text((params / "default.json").read_text().replace('"top": 3', '"top": 1'))

    table = trellis.sweep(income(), str(ran.run_id), params=["params/default.json", "params/tight.json"])

    assert table[["variant", "portfolio_id"]].to_numpy().tolist() == [["default", "P1"], ["default", "P2"], ["tight", "P1"], ["tight", "P2"]]
    assert table.groupby("variant")["items"].sum().to_dict() == {"default": 5.0, "tight": 2.0}


def test_runs_labelled_with_a_study_are_found_by_date_and_give_each_dates_trades_in_one_table(repo: Path) -> None:
    """A study across dates, on the fixture: each date run once with the study's
    label, then found again from each snapshot's `run.json`, and its targets read from its `results/targets.parquet`."""
    snapshots = repo / "snapshots"

    def study_runs(study: str) -> dict[pd.Timestamp, Path]:
        infos = (json.loads(path.read_text()) for path in snapshots.glob("*/run.json"))
        found = {pd.Timestamp(info["as_of_date"]): snapshots / info["run_id"] for info in infos if info["labels"].get("study") == study and not info.get("replay")}
        return dict(sorted(found.items()))

    dates = pd.bdate_range("2026-09-01", "2026-10-30", freq="BME")
    first = trellis.run(income(), as_of=dates[0].date(), data="tests/fixture", labels={"study": "history"})
    trellis.replay(income(), str(first.run_id), labels={"study": "history"})  # a replay of a study's run is not a date of it
    for d in dates.difference(list(study_runs("history"))):
        trellis.run(income(), as_of=d.date(), data="tests/fixture", labels={"study": "history"})
    runs = study_runs("history")
    targets = pd.concat(pd.read_parquet(folder / "results" / "targets.parquet").assign(as_of_date=d) for d, folder in runs.items())

    assert list(runs) == [pd.Timestamp("2026-09-30"), pd.Timestamp("2026-10-30")]
    assert runs[pd.Timestamp("2026-09-30")].name == first.run_id
    assert len(list(snapshots.iterdir())) == 3  # the first date was not run again
    assert targets.groupby("as_of_date")["portfolio_id"].unique().map(sorted).tolist() == [["P1", "P2"], ["P1", "P2"]]


def test_main_py_runs_the_model_when_run_as_a_file_from_anywhere_in_worker_processes(repo: Path) -> None:
    """As an IDE's Run button runs it: `python models/income/main.py`, whose spawned workers import it again; as
    generated, it runs on the fixture, with no settings file."""
    main = repo / "models" / "income" / "main.py"
    assert not (repo / ".env").exists()
    main.write_text(main.read_text().replace('data="tests/fixture")', 'data="tests/fixture", workers=2)'))
    environment = os.environ | {"PYTHONPATH": os.pathsep.join([str(repo), *sys.path])}

    ran = subprocess.run([sys.executable, str(main)], cwd=repo.parent / "elsewhere", env=environment, capture_output=True, text=True, timeout=120, check=False)  # noqa: S603 -- this interpreter

    assert ran.returncode == 0, ran.stderr[-3000:]
    assert ran.stdout.splitlines()[0].startswith("run ")
    assert ran.stdout.count("accepted") == 2
    assert len(list((repo / "snapshots").iterdir())) == 1


def test_load_then_solve_is_a_run_in_memory_that_saves_nothing(repo: Path) -> None:
    data = trellis.load(income(), data="tests/fixture", env_file=None)

    ran = trellis.solve(income(), data)

    assert data.portfolio_ids == ["P1", "P2"]
    assert ran.run_id is None
    assert ran.ok
    assert not (repo / "snapshots").exists()


def test_a_sweep_takes_a_grid_whose_every_combination_overrides_the_saved_runs_params(repo: Path) -> None:  # noqa: ARG001 -- the repo the model is in
    ran = trellis.run(income(), data="tests/fixture")

    table = trellis.sweep(income(), str(ran.run_id), params=[{"top": 2, "min_score": 0.0}], grid={"top": [1, 3], "min_score": [0.0, 3.5]})

    assert list(dict.fromkeys(table["variant"])) == ["top=2,min_score=0.0", "top=1,min_score=0.0", "top=1,min_score=3.5", "top=3,min_score=0.0", "top=3,min_score=3.5"]
    assert table.loc[table["variant"] == "top=3,min_score=3.5", "accepted"].tolist() == [True, False]  # P2's best item scores 3


def test_latest_names_the_newest_run_a_patch_folder_changes_what_a_run_solves_and_a_what_if_is_never_latest(repo: Path) -> None:
    fixture = repo / "models" / "income" / "tests" / "fixture"
    (repo / "served.toml").write_text(f'[environments.dev]\ndata = ["{fixture.as_posix()}"]\n')
    (repo / "served.env").write_text("FI_ENVIRONMENTS=served.toml\nFI_ENVIRONMENT=dev\n")
    first = trellis.run(income(), env_file="served.env", as_of="2026-10-16")  # the environment's own data folder: an original run
    trellis.run(income(), data="tests/fixture")  # on the fixture: a what-if, never latest
    whatif = repo / "models" / "income" / "whatif"
    whatif.mkdir()
    (whatif / "portfolios.csv").write_text("portfolio_id,budget\nP2,900\n")

    patched = trellis.run(income(), data="latest", patches="whatif")
    replayed = trellis.replay(income(), "latest")

    assert patched.tables.targets.groupby("portfolio_id")["amount"].sum().to_dict() == pytest.approx({"P1": 1000.0, "P2": 900.0})
    assert (read_info(Root.at(repo / "snapshots") / str(patched.run_id)).datasets or {})["portfolios"].layer == f"run:{first.run_id}"
    assert replayed.info is not None
    assert replayed.info.replay is not None
    assert replayed.info.replay.of == first.run_id  # the what-if, newer, has patches


def test_a_grid_sets_a_nested_field_by_its_path_and_every_field_it_does_not_name_keeps_the_saved_runs_value() -> None:
    from trellis.api import _grid  # noqa: PLC0415 -- the merge alone; a sweep of the skeleton has no nested group

    saved = {"cap": 0.1, "floors": {"conservative": "AA", "moderate": "A"}}

    by_path = _grid(saved, {"floors.conservative": ["AAA", "A"]})
    by_group = _grid(saved, {"floors": [{"moderate": "BBB"}]})

    assert by_path == [
        ("floors.conservative=AAA", {"cap": 0.1, "floors": {"conservative": "AAA", "moderate": "A"}}),
        ("floors.conservative=A", {"cap": 0.1, "floors": {"conservative": "A", "moderate": "A"}}),
    ]
    assert by_group == [("floors={'moderate': 'BBB'}", {"cap": 0.1, "floors": {"conservative": "AA", "moderate": "BBB"}})]
    assert saved == {"cap": 0.1, "floors": {"conservative": "AA", "moderate": "A"}}
    with pytest.raises(KeyError, match=r"floors has no field 'aggresive'; it has \['conservative', 'moderate'\]"):
        _grid(saved, {"floors.aggresive": ["B"]})
    with pytest.raises(TypeError, match="not a bare str"):
        _grid(saved, {"floors.conservative": "AAA"})


def test_api_never_mutates_os_environ_and_os_environ_wins_over_env_file(repo: Path) -> None:
    (repo / ".env").write_text("TRELLIS_WORKERS=3\nCUSTOM_FROM_DOTENV=yes\n")
    os.environ["TRELLIS_WORKERS"] = "2"
    before = dict(os.environ)

    ran = trellis.run(income(), data="tests/fixture")

    assert dict(os.environ) == before  # os.environ untouched (no clear/mutate)
    assert "CUSTOM_FROM_DOTENV" not in os.environ
    assert read_info(Root.at(repo / "snapshots") / str(ran.run_id)).workers == 2  # os.environ beat .env

    # Explicit non-default missing env_file raises FileNotFoundError
    with pytest.raises(FileNotFoundError, match=r"env_file=\.env\.missing"):
        trellis.run(income(), data="tests/fixture", env_file=".env.missing")

    # Missing default .env still succeeds when FI_ENVIRONMENTS/FI_ENVIRONMENT are set in os.environ
    (repo / ".env").unlink()
    fixture = repo / "models" / "income" / "tests" / "fixture"
    (repo / "env.toml").write_text(f'[environments.dev]\ndata = ["{fixture.as_posix()}"]\n')
    os.environ["FI_ENVIRONMENTS"] = str(repo / "env.toml")
    os.environ["FI_ENVIRONMENT"] = "dev"
    live = trellis.run(income(), as_of="2026-10-16")
    assert live.ok


def test_open_run_aliases_never_reconfigure_logging_and_describe_and_validation(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = repo / "models" / "income" / "tests" / "fixture"
    (repo / "env.toml").write_text(f'[environments.dev]\ndata = ["{fixture.as_posix()}"]\n')
    (repo / ".env").write_text("FI_ENVIRONMENTS=env.toml\nFI_ENVIRONMENT=dev\n")
    first = trellis.run(income(), as_of="2026-10-16")
    second = trellis.run(income(), as_of="2026-10-16")

    monkeypatch.chdir(repo)
    trellis_logger = logging.getLogger("trellis")
    handlers_before = list(trellis_logger.handlers)
    latest_run = trellis.open_run("latest")
    prev_run = trellis.open_run("prev")
    assert latest_run.info.run_id == second.run_id
    assert prev_run.info.run_id == first.run_id
    assert list(trellis_logger.handlers) == handlers_before  # open_run never reconfigures logging

    # Overloaded trellis.describe for module, name, Dataset, and invalid type
    assert trellis.describe(income())["module"] == "models.income.model"
    assert trellis.describe("trellis.example.model")["model"] == "trellis.example.model"
    assert trellis.describe(income().Data.positions)["name"] == "positions"
    with pytest.raises(TypeError, match="describe expects"):
        trellis.describe(123)  # ty: ignore[no-matching-overload] -- testing runtime type guard

    # workers <= 0 and invalid snapshots types fail cleanly
    with pytest.raises(ValueError, match=">= 1"):
        trellis.run(income(), data="tests/fixture", workers=0)
    with pytest.raises(ValueError, match=">= 1"):
        trellis.solve(income(), trellis.load(income(), data="tests/fixture"), workers=-1)
    with pytest.raises(TypeError, match="snapshots must be"):
        trellis.open_run("latest", snapshots=123)  # ty: ignore[invalid-argument-type] -- testing runtime guard


def test_blank_selector_and_snapshot_root_env_vars_normalize_to_none() -> None:
    settings = Settings.from_environ({"TRELLIS_ENVIRONMENTS": "", "TRELLIS_ENVIRONMENT": "   ", "TRELLIS_SNAPSHOT_ROOT": "  "})
    assert (settings.environments, settings.environment, settings.snapshot_root) == (None, None, None)

    # Blank FI_* falls back cleanly to non-blank TRELLIS_*
    fallback = Settings.from_environ({"FI_ENVIRONMENTS": " ", "FI_ENVIRONMENT": "", "TRELLIS_ENVIRONMENTS": "env.toml", "TRELLIS_ENVIRONMENT": "dev"})
    assert (fallback.environments, fallback.environment) == ("env.toml", "dev")
