"""How a run saves its snapshot: its data in a thread while its portfolios decide, joined however deciding ends and
before anything it decided is saved or rendered, and each table as Parquet compressed with zstd, which reads back with
its dtypes. Each test's storage is local disk that records each file as it lands and holds back the ones the test
names until an event the model's hook sets."""

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

import pandas as pd
import pyarrow.parquet as pq
import pytest
from builders import Clock, Landing, Rows, loader
from fi_core.data import Agg, Format, Row, arrow_schema
from fi_core.storage import Root
from pandas.testing import assert_frame_equal
from toys.basic import ITEMS, POSITIONS

from trellis import models
from trellis.contract import Datasets, Params
from trellis.runs import Run, replay_run, run_model
from trellis.snapshots import read_frame, read_info, read_inputs, write_frame
from trellis.testing import AS_OF, frame

REPORTING = models.load("toys.reporting")  # `toys.basic`, with outputs the run renders into its snapshot
HELD = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A"}, {"portfolio_id": "P2", "item_id": "B"}, default={"amount": 1.0})
SCORED = frame(ITEMS, {"item_id": "A", "score": 1.0}, {"item_id": "B", "score": 2.0})
INPUTS = {"inputs/positions.parquet", "inputs/items.parquet"}
WAIT = 30.0
"""Seconds a held file waits for its event: far longer than a run here takes, so only a run that never sets it fails."""


def held_until(event: threading.Event, names: Callable[[str], bool]) -> Callable[[str], None]:
    """A hold that keeps each file `names` picks, by its path in the run's folder, from landing until `event` is set."""

    def hold(path: str) -> None:
        _, _, name = path.partition("/")
        if names(name) and not event.wait(WAIT):
            msg = f"{name} was held for {WAIT}s and the model never set its event"
            raise TimeoutError(msg)

    return hold


def in_folder(storage: Landing) -> list[str]:
    """What landed, in order, by path in the run's folder."""
    return [path.partition("/")[2] for path in storage.landed]


def run(storage: Landing, model: models.LoadedModel) -> Run:
    return run_model(loader(Rows({POSITIONS: HELD, ITEMS: SCORED})), storage.root(), model, {}, as_of_date=AS_OF, portfolio_ids=["P1", "P2"], clock=Clock())


def test_a_run_saves_its_data_while_its_portfolios_decide_and_before_anything_it_decided(tmp_path: Path) -> None:
    deciding = threading.Event()

    def prepare_shared(data: Datasets, params: Params) -> Datasets:  # noqa: ARG001
        deciding.set()
        return data

    # a run that saved its data before deciding would wait here for a decision that never starts
    storage = Landing(tmp_path / "snapshots", held_until(deciding, lambda name: name in INPUTS))

    ran = run(storage, replace(REPORTING, prepare_shared=prepare_shared))

    landed = in_folder(storage)
    loaded = landed.index("run.json")
    assert set(landed[:loaded]) == INPUTS
    assert landed.count("run.json") == 2
    decided = [name for name in landed[loaded + 1 :] if name != "run.json"]
    assert {"portfolios.parquet", "reasons.parquet", "metrics.parquet", "results/picks.parquet"} <= set(decided)
    assert any(name.startswith("outputs/") for name in decided)  # rendered after the data had saved, too
    assert read_info(storage.root() / str(ran.run_id)).state == "decided"


def test_a_run_that_fails_while_deciding_has_saved_its_data_when_it_raises_and_replays(tmp_path: Path) -> None:
    failing = threading.Event()

    def prepare_shared(data: Datasets, params: Params) -> Datasets:  # noqa: ARG001
        failing.set()
        msg = "the shared state cannot be built"
        raise RuntimeError(msg)

    # `run.json` lands only once deciding has failed: the run must wait for it before it raises
    storage = Landing(tmp_path / "snapshots", held_until(failing, lambda name: name == "run.json"))

    with pytest.raises(RuntimeError, match="the shared state cannot be built"):
        run(storage, replace(REPORTING, prepare_shared=prepare_shared))

    assert set(in_folder(storage)) == {*INPUTS, "run.json"}
    [failed] = storage.root().children()
    assert read_info(failed).state == "loaded"
    assert_frame_equal(read_inputs(failed, {"positions": POSITIONS})["positions"], HELD)
    assert replay_run(failed, Root.at(tmp_path / "replays")).ok


def test_a_run_whose_data_does_not_save_saves_and_renders_nothing_it_decided(tmp_path: Path) -> None:
    def hold(path: str) -> None:
        if path.endswith("/inputs/items.parquet"):
            msg = "the share is full"
            raise OSError(msg)

    storage = Landing(tmp_path / "snapshots", hold)

    with pytest.raises(OSError, match="the share is full"):
        run(storage, REPORTING)

    assert in_folder(storage) == ["inputs/positions.parquet"]  # the phase's other writes finished; no run.json stands for it


def test_a_hook_that_changes_its_data_in_place_leaves_the_snapshot_each_dataset_as_loaded(tmp_path: Path) -> None:
    changed = threading.Event()

    def prepare_shared(data: Datasets, params: Params) -> Datasets:  # noqa: ARG001
        positions = data.frames["positions"]
        positions.loc[:, "amount"] = 0.0
        changed.set()
        return data

    # the data saves only once the hook has changed it, so the save must hold the frames as they loaded
    storage = Landing(tmp_path / "snapshots", held_until(changed, lambda name: name in INPUTS))

    run(storage, replace(REPORTING, prepare_shared=prepare_shared))

    [saved] = storage.root().children()
    assert_frame_equal(read_inputs(saved, {"positions": POSITIONS})["positions"], HELD)


def test_a_table_saves_as_zstd_parquet_and_reads_back_with_its_dtypes(tmp_path: Path) -> None:
    class SampleRow(Row):
        portfolio_id: str
        count: int
        amount: Annotated[float, Format("money", 2, currency="USD"), Agg("sum")] | None = None
        held: bool
        rating: Literal["low", "mid", "high"]
        as_of: date
        at: datetime

    table = SampleRow.of(
        pd.DataFrame(
            {
                "portfolio_id": ["P1", "P2", "P3"],
                "count": [1, -2, 3],
                "amount": [1.5, float("nan"), -0.25],
                "held": [True, False, True],
                "rating": ["low", "high", "low"],
                "as_of": [date(2026, 10, 16), date(2026, 10, 17), date(2026, 10, 18)],
                "at": pd.to_datetime(["2026-10-16 13:00", "2026-10-16 13:01", "2026-10-16 13:02"], utc=True),
            }
        )
    )
    file = Root.at(tmp_path) / "table.parquet"

    write_frame(file, table, schema=arrow_schema(SampleRow))

    assert_frame_equal(read_frame(file), table)  # canonical dtypes, ordered categories, date32 and time zones preserved
    stored_table = file.read_arrow_table()
    assert stored_table.schema.field("amount").metadata is not None
    assert b"basis.format" in stored_table.schema.field("amount").metadata
    stored = pq.ParquetFile(file.path).metadata
    assert {stored.row_group(0).column(i).compression for i in range(stored.num_columns)} == {"ZSTD"}
