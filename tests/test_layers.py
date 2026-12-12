"""Where a run's datasets come from: the first layer that has each, a folder or a saved run, and otherwise its source;
patches over them as each lands; a run saved in two phases, so one that fails while solving replays; and solving
frames in memory."""

import json
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from builders import Clock, Rows, loader
from fi_core.data.layers import FolderLayer, Patches, SnapshotLayer
from fi_core.storage import Root
from toys import basic
from toys.basic import ITEMS, POSITIONS
from toys.grown import NOTES

import trellis
from trellis import models
from trellis.runs import Snapshot, latest, load_model, replay_run, run_model, saved_runs
from trellis.snapshots import read_info
from trellis.testing import AS_OF, data, frame

HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0})
SCORED = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})
BASIC = models.load("toys.basic")


def folder(tmp_path: Path, name: str, **files: str) -> Path:
    (path := tmp_path / name).mkdir()
    for file, text in files.items():
        (path / file.replace("__", ".")).write_text(text)
    return path


def test_a_folder_layer_answers_the_datasets_it_has_and_their_sources_the_rest(tmp_path: Path) -> None:
    source = Rows({POSITIONS: HELD, ITEMS: SCORED})
    layer = FolderLayer(Root.at(folder(tmp_path, "data", items__csv="item_id,score\nA,9\n")))

    loaded = load_model(loader(source), BASIC, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], layers=[layer])

    assert loaded.frames["items"]["score"].tolist() == [9.0]
    assert loaded.frames["positions"]["item_id"].tolist() == ["A", "B"]
    assert {query for query, _ in source.fetches} == {"positions.sql"}
    assert (loaded.reads["items"].layer, loaded.reads["positions"].layer) == (f"folder:{layer.root.location}", "source")


def test_a_saved_run_answers_what_it_saved_and_a_dataset_gained_since_is_read_from_its_source_with_its_needs_from_the_saved_frames(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    (params := tmp_path / "params.json").write_text("{}")
    saved = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, BASIC, params, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], clock=Clock())
    source = Rows({NOTES: pd.DataFrame({"item_id": ["A", "B"], "note": ["new", "old"]})})

    loaded = load_model(loader(source), models.load("toys.grown"), as_of_date=AS_OF, portfolio_ids=["P1", "P2"], layers=[SnapshotLayer(root / str(saved.run_id))])

    assert [(query, params["item_ids"]) for query, params in source.fetches] == [("notes.sql", ("A", "B"))]  # only the new dataset, its need from the saved positions
    assert loaded.frames["notes"]["note"].tolist() == ["new", "old"]
    assert {name: read.layer for name, read in loaded.reads.items()} == {"items": f"run:{saved.run_id}", "notes": "source", "positions": f"run:{saved.run_id}"}


def test_a_patch_upserts_by_key_keeping_the_columns_it_does_not_set(tmp_path: Path) -> None:
    patches = Patches([Root.at(folder(tmp_path, "whatif", items__csv="item_id,score\nB,5\nC,7\n"))])

    loaded = load_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), BASIC, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], patches=patches)

    assert loaded.frames["items"].to_dict("records") == [{"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 5.0}, {"item_id": "C", "score": 7.0}]
    assert [(applied.dataset, applied.upserted, applied.deleted) for applied in loaded.patches] == [("items", 2, 0)]


def test_a_patch_deletes_the_keys_it_lists(tmp_path: Path) -> None:
    patches = Patches([Root.at(folder(tmp_path, "whatif", items__delete__csv="item_id\nA\n"))])

    loaded = load_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), BASIC, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], patches=patches)

    assert loaded.frames["items"]["item_id"].tolist() == ["B"]
    assert [(applied.upserted, applied.deleted) for applied in loaded.patches] == [(0, 1)]


def test_a_patch_applies_as_its_dataset_lands_so_a_dataset_that_needs_it_loads_what_the_patch_says(tmp_path: Path) -> None:
    """P1 is patched to hold D, so the notes the grown toy needs are of A, B and D."""
    patches = Patches([Root.at(folder(tmp_path, "whatif", positions__csv="portfolio_id,item_id,amount\nP1,D,3\n"))])
    source = Rows({POSITIONS: HELD, ITEMS: SCORED, NOTES: pd.DataFrame({"item_id": ["A", "B", "D"], "note": ["a", "b", "d"]})})

    load_model(loader(source), models.load("toys.grown"), as_of_date=AS_OF, portfolio_ids=["P1", "P2"], patches=patches)

    assert [params["item_ids"] for query, params in source.fetches if query == "notes.sql"] == [("A", "B", "D")]


def test_a_patch_that_breaks_its_datasets_rules_fails_the_load_and_one_that_names_no_dataset_is_refused(tmp_path: Path) -> None:
    bad = Patches([Root.at(folder(tmp_path, "bad", items__csv="item_id,score\nA,high\n"))])
    misspelled = Patches([Root.at(folder(tmp_path, "misspelled", itmes__csv="item_id,score\nA,1\n"))])

    with pytest.raises(trellis.InvalidData, match=r"items\.score: row 0: Failed to parse string: 'high'"):
        load_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), BASIC, as_of_date=AS_OF, portfolio_ids=["P1"], patches=bad)
    with pytest.raises(LookupError, match=r"itmes.csv names no dataset the run reads"):
        load_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), BASIC, as_of_date=AS_OF, portfolio_ids=["P1"], patches=misspelled)


def test_a_run_that_fails_while_solving_leaves_its_data_saved_and_replays(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    fragile = models.load("toys.fragile")

    with pytest.raises(RuntimeError, match="the shared state cannot be built"):
        run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, fragile, {"explode": True}, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], clock=Clock())

    [failed] = root.children()
    assert read_info(failed).state == "loaded"
    assert saved_runs(root) == []  # a listing skips a run that did not solve
    replayed = replay_run(failed, root, params={"explode": False})
    assert replayed.ok
    assert read_info(root / str(replayed.run_id)).state == "solved"


def test_latest_is_the_newest_run_that_solved_replays_aside(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    first = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, BASIC, {}, as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())
    second = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, BASIC, {}, as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())
    replay_run(root / str(first.run_id), root)

    assert latest([root], BASIC).name == second.run_id


def test_solve_solves_frames_built_with_trellis_testing_in_memory() -> None:
    built = data(basic.Data, positions=HELD, items=SCORED)

    ran = trellis.solve(basic, built, {"reject": ["P2"]}, portfolios=["P1", "P2"])

    assert ran.run_id is None
    assert ran.status.set_index("portfolio_id")["status"].to_dict() == {"P1": "accepted", "P2": "rejected"}
    assert ran.tables.picks["portfolio_id"].tolist() == ["P1"]
    assert ran.summary().splitlines()[0] == "run (not saved)"


def test_params_may_be_a_mapping_or_an_instance_of_the_models_params_and_a_mapping_is_strict(tmp_path: Path) -> None:
    root = Root.at(tmp_path)
    source = Rows({POSITIONS: HELD, ITEMS: SCORED})

    by_mapping = run_model(loader(source), root, BASIC, {"pick": "B"}, as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())
    by_instance = run_model(loader(source), root, BASIC, basic.Params(pick="C"), as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())

    assert (by_mapping.tables.picks["item_id"].tolist(), by_instance.tables.picks["item_id"].tolist()) == (["B"], ["C"])
    assert read_info(root / str(by_mapping.run_id)).params_file is None
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        run_model(loader(source), root, BASIC, {"pik": "B"}, as_of_date=AS_OF, portfolio_ids=["P1"])
    assert json.loads((Path(root.path) / str(by_instance.run_id) / "run.json").read_text())["params"]["pick"] == "C"


def test_reopened_runs_show_only_accepted_results_by_default(tmp_path: Path) -> None:
    root = Root.at(tmp_path)
    ran = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, BASIC, {"reject": ["P2"]}, as_of_date=AS_OF, portfolio_ids=["P1", "P2"])
    reopened = trellis.open_run(tmp_path / str(ran.run_id))
    for run in (ran, reopened):
        status = run.status
        status["status"] = "rejected"
        assert run.tables.picks["portfolio_id"].tolist() == ["P1"]
        metrics, reasons = run.metrics, run.reasons
        metrics["note"] = 1
        reasons["note"] = 2
        assert "note" not in run.metrics
        assert "note" not in run.reasons
    pd.testing.assert_frame_equal(ran.tables.picks, reopened.tables["picks"])
    pd.testing.assert_frame_equal(ran.all.picks, reopened.all.picks)
    pd.testing.assert_frame_equal(ran.status, reopened.status)


def test_replay_requires_every_input_before_source_access(tmp_path: Path) -> None:
    root = Root.at(tmp_path)
    ran = run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), root, BASIC, {}, as_of_date=AS_OF, portfolio_ids=["P1", "P2"])
    assert ran.info is not None
    snapshot = Snapshot(root / str(ran.run_id), ran.info, models.load("toys.grown"))
    with pytest.raises(ValueError, match="notes"):
        replay_run(snapshot, root)
    layer = FolderLayer(Root.at(folder(tmp_path, "supplement", notes__csv="item_id,note\nA,frozen\n")))
    assert replay_run(snapshot, root, layers=[layer]).data.frames["notes"].note.tolist() == ["frozen"]


def test_in_memory_solves_isolate_mutating_prepare_run() -> None:
    def increment(inputs: basic.Data, _params: basic.Params) -> basic.Data:
        inputs.positions["amount"] += 1
        return inputs

    model = replace(BASIC, prepare_run=increment)
    inputs = basic.Data({"positions": HELD.copy(), "items": SCORED.copy()}, portfolio_ids=["P1", "P2"])
    for _ in range(2):
        assert trellis.solve(model, inputs, params={}).ok
        pd.testing.assert_frame_equal(inputs.positions, HELD)
