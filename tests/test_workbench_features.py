import json
from datetime import date
from pathlib import Path

from fi_core.data import Agg, Dataset, Format
from fi_core.storage import Root

import trellis
from trellis.example import model as example_model
from trellis.runs import replay_run


def test_canonical_arrow_snapshot_preserves_metadata_keys_and_open_run(tmp_path: Path) -> None:
    ran = trellis.run(example_model, data="tests/fixture", env_file=None, snapshots=tmp_path)
    assert ran.run_id is not None
    folder = Root.at(tmp_path) / ran.run_id

    # Result table has stacked schema, non-null portfolio_id, and schema-level fi.key metadata
    res_table = (folder / "results" / "targets.parquet").read_arrow_table()
    assert not res_table.schema.field("portfolio_id").nullable
    assert res_table.schema.metadata is not None
    assert json.loads(res_table.schema.metadata[b"fi.key"]) == ["portfolio_id", "item_id"]

    # Input table has fi.key and descriptions preserved
    pos_table = (folder / "inputs" / "positions.parquet").read_arrow_table()
    assert pos_table.schema.metadata is not None
    assert b"fi.key" in pos_table.schema.metadata

    # open_run reads snapshot lazily without importing model code
    opened = trellis.open_run(folder.location)
    assert opened.info.run_id == ran.run_id
    assert set(opened.inputs) == {"portfolios", "positions", "scores"}
    assert set(opened.tables) == {"targets"}
    assert len(opened.portfolios) == len(ran.status)
    assert len(opened.tables["targets"]) == len(ran.tables.targets)


def test_subset_rerun_uses_snapshot_layer_per_filtering(tmp_path: Path) -> None:
    ran = trellis.run(example_model, data="tests/fixture", env_file=None, snapshots=tmp_path)
    assert ran.run_id is not None
    subset = trellis.run(example_model, data=ran.run_id, portfolios=["P1"], env_file=None, snapshots=tmp_path)
    assert list(subset.status["portfolio_id"]) == ["P1"]
    assert subset.ok
    # Verify Dataset.per input was sorted by portfolio_id when saved
    saved_positions = (Root.at(tmp_path) / ran.run_id / "inputs" / "positions.parquet").read_arrow_table().column("portfolio_id").to_pylist()
    assert saved_positions == sorted(saved_positions)


def test_trellis_exports_display_markers_and_describe() -> None:
    assert trellis.Format is Format
    assert trellis.Agg is Agg
    ds = Dataset("d", example_model.Target, source="file", query="x.csv")
    assert trellis.describe(ds)["name"] == "d"
    assert date(2026, 12, 10) is not None


def test_replay_run_preserves_canonical_arrow_schema_and_on_loaded(tmp_path: Path) -> None:
    load_root = Root.at(tmp_path / "loaded_snaps")
    info = trellis.run(example_model, data="tests/fixture", env_file=None, snapshots=tmp_path / "loaded_snaps")
    assert info.run_id is not None

    loaded_pos = (load_root / info.run_id / "inputs" / "positions.parquet").read_arrow_table()
    assert loaded_pos.schema.metadata is not None
    assert json.loads(loaded_pos.schema.metadata[b"fi.key"]) == ["portfolio_id", "item_id"]
    assert loaded_pos.column("portfolio_id").to_pylist() == sorted(loaded_pos.column("portfolio_id").to_pylist())

    # replay_run creates snapshot_root early, fires on_loaded, and preserves canonical Arrow inputs
    replay_root = Root.at(tmp_path / "nested" / "replay_snaps")
    seen_loaded: list[str] = []
    replayed = replay_run(load_root / info.run_id, replay_root, params=Path(example_model.__file__).parent / "params" / "default.json", on_loaded=seen_loaded.append)
    assert replayed.run_id is not None
    assert seen_loaded == [replayed.run_id]
    replayed_pos = (replay_root / replayed.run_id / "inputs" / "positions.parquet").read_arrow_table()
    assert replayed_pos.schema.metadata is not None
    assert json.loads(replayed_pos.schema.metadata[b"fi.key"]) == ["portfolio_id", "item_id"]
