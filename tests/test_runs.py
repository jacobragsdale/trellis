"""A run end to end: what it loads, how it solves each portfolio, what its snapshot holds, and how a replay solves
it again from the snapshot alone."""

import json
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from builders import Clock, Rows, loader
from fi_core.storage import Root
from pandas.testing import assert_frame_equal
from toys.basic import ITEMS, POSITIONS, Position

import trellis
from trellis import models
from trellis.cli import main
from trellis.runs import replay_run, run_model
from trellis.schema import Id, Row
from trellis.snapshots import Replayed, read_info, read_inputs, read_results
from trellis.testing import AS_OF, frame

TOY = models.load("toys.basic")
HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P1", "item_id": "B"}, {"portfolio_id": "P2", "item_id": "A"}, default={"amount": 1.0})
ITEMS_FRAME = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})


def params(tmp_path: Path, **values: object) -> Path:
    path = tmp_path / "params.json"
    path.write_text(json.dumps(values))
    return path


def toy_run(tmp_path: Path, source: Rows | None = None, **values: object) -> tuple[Root, str]:
    root = Root.at(tmp_path / "snapshots")
    source = source or Rows({POSITIONS: HELD, ITEMS: ITEMS_FRAME})
    ran = run_model(loader(source), root, TOY, params(tmp_path, **values), as_of_date=AS_OF, portfolio_ids=["P1", "P2"], labels={"purpose": "test"}, clock=Clock())
    return root, str(ran.run_id)


def test_a_run_records_what_it_was_asked_with_which_code_and_data_and_when(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path, pick="A")

    info = read_info(root / run_id)

    assert (info.run_id, info.trellis_version, info.model.module) == (run_id, trellis.__version__, "toys.basic")
    assert (info.as_of_date, info.portfolios, info.labels) == (AS_OF, ["P1", "P2"], {"purpose": "test"})
    assert info.params == {"pick": "A", "fail": [], "reject": []}  # defaults included
    assert info.params_file is not None
    assert info.params_file.path.endswith("params.json")
    assert info.finished_at is not None
    assert info.started_at < info.loaded_at < info.finished_at
    assert info.datasets is not None
    assert {name: (read.source, read.layer, read.rows, read.dropped) for name, read in info.datasets.items()} == {"items": ("oracle", "source", 2, 0), "positions": ("mssql", "source", 3, 0)}
    assert (info.state, info.environment, info.patches) == ("solved", None, [])


def test_an_older_snapshot_with_decided_state_still_opens(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)
    path = tmp_path / "snapshots" / run_id / "run.json"
    metadata = json.loads(path.read_text())
    metadata["state"] = "decided"
    path.write_text(json.dumps(metadata))

    assert read_info(root / run_id).state == "solved"
    assert read_results(root / run_id).tables


def test_a_snapshot_holds_each_dataset_as_loaded_and_every_portfolios_results(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)

    inputs = read_inputs(root / run_id, {"positions": POSITIONS, "items": ITEMS})
    results = read_results(root / run_id)

    assert_frame_equal(inputs["positions"], HELD)  # dtypes included: replay must solve on exactly what the run loaded
    assert_frame_equal(inputs["items"], ITEMS_FRAME)
    assert results.portfolios[["portfolio_id", "status"]].to_dict("records") == [{"portfolio_id": "P1", "status": "accepted"}, {"portfolio_id": "P2", "status": "accepted"}]
    assert results.tables["picks"].to_dict("records") == [{"portfolio_id": p, "item_id": "A", "amount": 1000.0} for p in ("P1", "P2")]
    assert results.metrics["value"].tolist() == [2.0, 1.0]  # each portfolio saw its own positions alone


class Lot(Position):
    """A position as it would be had `POSITIONS` gained a column since the run, with a default."""

    lot: str = "main"


class Untaxed(Position):
    """A position as it would be had `POSITIONS` gained a column since the run, with no default."""

    tax_lot: str


class Held(Row):
    """A position as it would be had `POSITIONS` dropped `amount` since the run."""

    portfolio_id: Id
    item_id: Id


def test_a_snapshot_reads_a_column_its_row_model_gained_since_as_the_fields_default(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)

    positions = read_inputs(root / run_id, {"positions": replace(POSITIONS, row=Lot)})["positions"]

    assert_frame_equal(positions.drop(columns="lot"), HELD)
    assert positions["lot"].tolist() == ["main"] * 3


def test_a_snapshot_whose_row_model_gained_a_column_with_no_default_fails_naming_the_dataset_and_the_column(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)

    with pytest.raises(ValueError, match=r"^positions does not match Untaxed:\n  - tax_lot: missing, and Untaxed has no default for it"):
        read_inputs(root / run_id, {"positions": replace(POSITIONS, row=Untaxed)})


def test_a_snapshot_ignores_a_column_its_row_model_dropped_since(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)

    positions = read_inputs(root / run_id, {"positions": replace(POSITIONS, row=Held)})["positions"]

    assert_frame_equal(positions, HELD.drop(columns="amount"))


def test_a_source_that_returns_a_column_short_fails_as_a_snapshot_would_not(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"^positions does not match Position:\n  - amount: missing, and Position has no default for it"):
        toy_run(tmp_path, Rows({POSITIONS: HELD.drop(columns="amount"), ITEMS: ITEMS_FRAME}))


def test_a_portfolio_that_fails_or_is_rejected_leaves_the_others_solved(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path, fail=["P1"], reject=["P2"])

    results = read_results(root / run_id)

    assert results.portfolios.set_index("portfolio_id")["status"].to_dict() == {"P1": "rejected", "P2": "rejected"}
    assert results.reasons.to_numpy().tolist() == [
        ["P1", "ValueError: cannot solve P1, at tests/toys/basic.py:56 in solve"],  # the error, and the model's line that raised it
        ["P2", "the params reject it"],
    ]
    assert results.tables["picks"]["portfolio_id"].tolist() == ["P2"]  # a rejected portfolio's results are saved too


def test_a_run_from_python_gives_the_accepted_portfolios_tables_and_every_solved_ones(tmp_path: Path) -> None:
    ran = run_model(loader(Rows({POSITIONS: HELD, ITEMS: ITEMS_FRAME})), Root.at(tmp_path), TOY, params(tmp_path, reject=["P2"]), as_of_date=AS_OF, portfolio_ids=["P1", "P2"])

    assert ran.tables.picks["portfolio_id"].tolist() == ["P1"]
    assert ran.all.picks["portfolio_id"].tolist() == ["P1", "P2"]
    assert ran.status["status"].tolist() == ["accepted", "rejected"]
    lines = ran.summary().splitlines()
    assert lines[0] == f"run {ran.run_id}"
    assert lines[1].split() == ["portfolio_id", "status", "seconds", "positions"]  # a column per metric
    assert [line.split()[:2] for line in lines[2:4]] == [["P1", "accepted"], ["P2", "rejected"]]
    assert lines[4:] == ["P2: the params reject it"]


def test_results_that_do_not_match_their_row_model_reject_the_portfolio_naming_the_table_and_the_column(tmp_path: Path) -> None:
    """`pick` is an item's id, which is at most 64 characters."""
    root, run_id = toy_run(tmp_path, pick="X" * 65)

    reasons = read_results(root / run_id).reasons["reason"].tolist()

    assert reasons == [reasons[0]] * 2
    assert reasons[0].startswith(f"table picks.item_id at item_id '{'X' * 65}': String should have at most 64 characters")


def test_a_replay_solves_as_the_run_did_from_its_snapshot_alone(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path, reject=["P2"])

    replayed = replay_run(root / run_id, root, workers=1)

    assert [o.reasons for o in replayed.outcomes] == [[], ["the params reject it"]]
    info = read_info(root / str(replayed.run_id))
    assert (info.replay and info.replay.of, info.params["reject"]) == (run_id, ["P2"])
    assert {name: read.layer for name, read in (info.datasets or {}).items()} == {"items": f"run:{run_id}", "positions": f"run:{run_id}"}


def test_a_replay_with_other_params_records_them_and_a_replay_of_a_replay_solves_every_portfolio(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)

    other = replay_run(root / run_id, root, params=params(tmp_path, pick="B"))
    again = replay_run(root / str(other.run_id), root)

    assert other.all.picks["item_id"].tolist() == ["B", "B"]
    assert [o.portfolio_id for o in again.outcomes] == ["P1", "P2"]
    assert read_info(root / str(other.run_id)).params["pick"] == "B"
    assert read_info(root / str(other.run_id)).replay == Replayed(of=run_id)


def test_spawned_workers_solve_as_this_process_does(tmp_path: Path) -> None:
    root, run_id = toy_run(tmp_path)

    pooled = replay_run(root / run_id, root, workers=2)

    assert_frame_equal(read_results(root / str(pooled.run_id)).tables["picks"], read_results(root / run_id).tables["picks"])


def test_a_run_reads_a_batchs_per_portfolio_datasets_in_one_read_only_transaction(tmp_path: Path) -> None:
    source = Rows({POSITIONS: HELD, ITEMS: ITEMS_FRAME})

    toy_run(tmp_path, source)

    assert source.transactions == 1  # two portfolios, one batch, one source
    assert {params["portfolios"] for query, params in source.fetches if query == str(POSITIONS.query)} == {("P1", "P2")}
    assert [set(params) for query, params in source.fetches if query == str(ITEMS.query)] == [{"as_of_date"}]


@pytest.mark.parametrize("values", [{"pick": 1}, {"pik": "A"}], ids=["wrong-type", "misspelled"])
def test_params_that_break_the_models_schema_fail_before_anything_loads(tmp_path: Path, values: dict[str, object]) -> None:
    source = Rows({POSITIONS: HELD, ITEMS: ITEMS_FRAME})

    with pytest.raises(ValueError, match="params"):
        toy_run(tmp_path, source, **values)

    assert source.fetches == []


def test_the_command_exits_zero_only_when_every_portfolio_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "data"
    data.mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    ITEMS_FRAME.to_parquet(data / "items.parquet", index=False)
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    command = ["run", "toys.basic", "--data", str(data), "--as-of", "2026-10-16", "--portfolios", "P1", "P2", "--params"]

    assert main([*command, str(params(tmp_path))]) == 0
    assert main([*command, str(params(tmp_path, reject=["P1"]))]) == 7
    assert main([*command, str(params(tmp_path, reject=["P1", "P2"]))]) == 5
    [first, _, _] = sorted(path.name for path in (tmp_path / "snapshots").iterdir())
    assert main(["replay", first]) == 0
    assert pd.read_parquet(tmp_path / "snapshots" / first / "portfolios.parquet")["portfolio_id"].tolist() == ["P1", "P2"]


def test_a_model_that_lists_its_portfolios_solves_every_one_it_lists_when_given_none(tmp_path: Path) -> None:
    """`toys.listed` lists P1, P2 and P3."""
    ran = run_model(loader(Rows({})), Root.at(tmp_path), models.load("toys.listed"), params(tmp_path), as_of_date=AS_OF, clock=Clock())

    assert read_info(Root.at(tmp_path) / str(ran.run_id)).portfolios == ["P1", "P2", "P3"]
    assert ran.ok


def test_a_portfolio_given_that_the_model_does_not_list_is_rejected(tmp_path: Path) -> None:
    ran = run_model(loader(Rows({})), Root.at(tmp_path), models.load("toys.listed"), params(tmp_path), as_of_date=AS_OF, portfolio_ids=["P1", "P9"])

    assert [outcome.reasons for outcome in ran.outcomes] == [[], ["not one of the portfolios the model lists on 2026-10-16"]]


def test_a_model_that_lists_no_portfolios_must_be_given_them(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="give the portfolios to solve"):
        run_model(loader(Rows({POSITIONS: HELD, ITEMS: ITEMS_FRAME})), Root.at(tmp_path), TOY, params(tmp_path), as_of_date=AS_OF)


def test_trellis_load_saves_the_data_as_a_run_that_has_not_solved_and_trellis_runs_lists_those_that_did(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    data.mkdir()
    HELD.to_csv(data / "positions.csv", index=False)
    (more := tmp_path / "more").mkdir()
    ITEMS_FRAME.to_parquet(more / "items.parquet", index=False)
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))

    assert main(["load", "toys.basic", "--data", str(data), "--data", str(more), "--as-of", "2026-10-16", "--portfolios", "P1"]) == 0
    loaded = capsys.readouterr().out.splitlines()[0].removeprefix("run ")
    assert main(["replay", loaded]) == 0
    capsys.readouterr()
    assert main(["runs", "toys.basic"]) == 0

    listed = capsys.readouterr().out.splitlines()
    assert read_info(Root.at(tmp_path / "snapshots") / loaded).state == "loaded"
    assert len(listed) == 2  # the header, and the replay: the run that only loaded never solved
    assert listed[1].split(",")[5:7] == ["replay", loaded]  # kind, replay_of
