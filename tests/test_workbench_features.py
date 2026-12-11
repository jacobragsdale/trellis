import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import pandas as pd
import pytest
from fi_core.data import Agg, Dataset, Format, Row
from fi_core.environments import Environment
from fi_core.storage import Root
from pydantic import Field

import trellis
from trellis import Output, Outputs, Results, Table, publish
from trellis.contract import stack
from trellis.deciding import Outcome, Stacked
from trellis.example import model as example_model
from trellis.runs import Run, open_snapshot
from trellis.snapshots import RunInfo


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

    # env= raises clear rename error on standalone Dataset load
    with pytest.raises(TypeError, match="env_file="):
        trellis.load(example_model.Data.positions, env=".env")


def test_reviewed_output_refuses_unapproved_publish_and_accepts_assembled_blotter(tmp_path: Path) -> None:
    class OrderRow(Row):
        item_id: str
        amount: Annotated[float, Format("money", 2, currency="USD"), Agg("sum")] = Field(title="Amount")

    class ReviewedResults(Results):
        orders = Table(OrderRow, key=("item_id",))

    def _orders_out(r: Run) -> pd.DataFrame:
        return r.tables.orders.assign(batch_id=r.run_id, as_of_date=r.data.as_of_date)

    class ReviewedOutputs(Outputs):
        orders = Output(_orders_out, to="orders_tbl", reviewed=True)

    ran = trellis.run(example_model, data="tests/fixture", env_file=None, snapshots=tmp_path)
    assert ran.run_id is not None
    snap_folder = Root.at(tmp_path) / ran.run_id

    # Render a reviewed output into the unapproved morning run
    data = open_snapshot(snap_folder).data
    fake_run = Run(ran.run_id, ran.info, data, ReviewedResults, [])
    statuses = publish.render(ReviewedOutputs, fake_run, snap_folder)
    assert statuses["orders"].reviewed is True

    env = Environment(
        name="dev",
        file="test.toml",
        base=tmp_path,
        destinations={"orders_tbl": {"kind": "parquet-table", "root": str(tmp_path / "tables"), "table": "orders", "mode": "replace_batch", "batch_column": "batch_id"}},
    )
    # Publishing unapproved run must fail with PermissionError
    with pytest.raises(PermissionError, match="reviewed=True"):
        publish.deliver(snap_folder, env)

    # Assemble an approved blotter folder and deliver two incremental batches via replace_batch
    assert ran.info is not None
    base_info: RunInfo = ran.info

    def _make_blotter(blotter_id: str, portfolio_id: str, amount: float) -> Root:
        res = ReviewedResults(orders=pd.DataFrame({"item_id": ["X1"], "amount": [amount]}))
        stacked = Stacked(stack(ReviewedResults, [(portfolio_id, res)]).tables)
        batch_outcomes = [Outcome(portfolio_id=portfolio_id, reasons=[], metrics={}, seconds=0.05, stacked=stacked)]
        folder, blotter_statuses = publish.assemble_blotter(
            Root.at(tmp_path),
            blotter_id=blotter_id,
            base_info=base_info,
            approver="pm@contoso.com",
            sources={portfolio_id: base_info.run_id},
            outcomes=batch_outcomes,
            data=data,
            results=ReviewedResults,
            outputs=ReviewedOutputs,
            run_builder=lambda rid, inf, d, rcls, outs: Run(rid, inf, d, rcls, list(outs)),
            clock=lambda: datetime(2026, 12, 10, 14, 30, tzinfo=UTC),
        )
        assert blotter_statuses["orders"].reviewed is True
        return folder

    b1 = _make_blotter("blotter-0930", "P1", 100.0)
    b2 = _make_blotter("blotter-1100", "P2", 250.0)

    d1 = publish.deliver(b1, env)
    assert d1["orders"].state == "delivered"
    d2 = publish.deliver(b2, env)
    assert d2["orders"].state == "delivered"

    # Both batches survive (replace_batch did not wipe the earlier 09:30 batch)
    written = (Root.at(tmp_path / "tables") / "orders.parquet").read_arrow_table().to_pylist()
    assert sorted((row["batch_id"], row["portfolio_id"], row["amount"]) for row in written) == [("blotter-0930", "P1", 100.0), ("blotter-1100", "P2", 250.0)]

    # Re-delivering blotter-0930 replaces only blotter-0930 cleanly
    d1_again = publish.deliver(b1, env, again=frozenset({"orders"}))
    assert d1_again["orders"].state == "delivered"
    written_after = (Root.at(tmp_path / "tables") / "orders.parquet").read_arrow_table().to_pylist()
    assert len(written_after) == 2

    # replace_portfolios replaces only matching (as_of_date, portfolio_id)
    env_p = Environment(
        name="dev", file="test.toml", base=tmp_path, destinations={"orders_tbl": {"kind": "parquet-table", "root": str(tmp_path / "tables_p"), "table": "orders", "mode": "replace_portfolios"}}
    )
    assert publish.deliver(b1, env_p, again=frozenset({"orders"}))["orders"].state == "delivered"
    assert publish.deliver(b2, env_p, again=frozenset({"orders"}))["orders"].state == "delivered"
    written_p = (Root.at(tmp_path / "tables_p") / "orders.parquet").read_arrow_table().to_pylist()
    assert sorted(row["portfolio_id"] for row in written_p) == ["P1", "P2"]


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
