import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import pandas as pd
import pyarrow as pa
import pytest
from fi_core.data import Agg, Dataset, Format, Row
from fi_core.data.layers import FolderLayer
from fi_core.data.loader import Loader
from fi_core.environments import Environment
from fi_core.files import FileSource
from fi_core.storage import Root
from pydantic import Field

import trellis
from trellis import Output, Outputs, Results, Table, models, publish, research
from trellis.contract import stack
from trellis.example import model as example_model
from trellis.runs import Run, latest, load_run, open_snapshot, replay_run
from trellis.snapshots import Code, RunInfo, read_info
from trellis.solving import Outcome, Stacked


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


def test_blotter_kind_original_overwrite_and_content_hash_integrity(tmp_path: Path) -> None:
    """Blotters have kind='blotter', original=False, never hijack latest/regress, refuse overwrite, and hash content."""
    fixture = Path(example_model.__file__).parent / "tests" / "fixture"
    env_file = tmp_path / "environments.toml"
    env_file.write_text(f'[environments.dev]\ndata = ["{fixture.as_posix()}"]\n')
    env_dotenv = tmp_path / ".env"
    env_dotenv.write_text(f"FI_ENVIRONMENTS={env_file}\nFI_ENVIRONMENT=dev\n")

    ran = trellis.run(example_model, env_file=env_dotenv, as_of="2026-10-16", snapshots=tmp_path)
    assert ran.run_id is not None
    assert ran.info is not None
    base_info: RunInfo = ran.info
    root = Root.at(tmp_path)
    snap_folder = root / ran.run_id
    data = open_snapshot(snap_folder).data

    class OrderRow(Row):
        item_id: str
        amount: float

    class ReviewedResults(Results):
        orders = Table(OrderRow, key=("item_id",))

    def _orders_out(r: Run) -> pd.DataFrame:
        return r.tables.orders.assign(as_of_date=r.data.as_of_date)

    class ReviewedOutputs(Outputs):
        orders = Output(_orders_out, to="orders_tbl", reviewed=True)

    def _assemble(blotter_id: str, amount: float) -> tuple[Root, RunInfo]:
        res = ReviewedResults(orders=pd.DataFrame({"item_id": ["X1"], "amount": [amount]}))
        stacked = Stacked(stack(ReviewedResults, [("P1", res)]).tables)
        outcomes = [Outcome(portfolio_id="P1", reasons=[], metrics={}, seconds=0.05, stacked=stacked)]
        folder, _ = publish.assemble_blotter(
            root,
            blotter_id=blotter_id,
            base_info=base_info,
            approver="pm@contoso.com",
            sources={"P1": base_info.run_id},
            outcomes=outcomes,
            data=data,
            results=ReviewedResults,
            outputs=ReviewedOutputs,
            run_builder=lambda rid, inf, d, rcls, outs: Run(rid, inf, d, rcls, list(outs)),
            clock=lambda: datetime(2026, 12, 10, 14, 30, tzinfo=UTC),
        )
        return folder, read_info(folder)

    b1_folder, b1_info = _assemble("blotter-1", 100.0)
    _, b2_info = _assemble("blotter-2", 250.0)

    # Blotter has kind == "blotter", original == False, and schema_version == 1
    assert b1_info.kind == "blotter"
    assert b1_info.original is False
    assert b1_info.schema_version == 1
    assert b1_info.blotter is not None
    assert b2_info.blotter is not None
    assert b1_info.blotter.content_hash != b2_info.blotter.content_hash

    # Refuses overwriting an existing blotter folder
    with pytest.raises(FileExistsError, match="already exists"):
        _assemble("blotter-1", 100.0)

    # Blotter never hijacks latest() or crashes regress()
    loaded_model = models.load("trellis.example.model")
    assert latest([root], loaded_model) == snap_folder
    changes = research.regress(loaded_model, root)
    assert changes.empty

    # OpenedRun is frozen and exposes lazy outputs/dropped/shadow plus forward-compatible extra="ignore"
    raw_info = json.loads((b1_folder / "run.json").read_bytes())
    raw_info["future_field"] = {"from": "trellis-0.9"}
    (b1_folder / "run.json").write_bytes(json.dumps(raw_info).encode("utf-8"))
    opened = trellis.open_run(b1_folder.location)
    assert opened.info.kind == "blotter"
    assert "orders" in opened.outputs
    assert list(opened.dropped) == []
    assert list(opened.shadow) == []
    with pytest.raises(AttributeError):
        opened.info = b2_info  # ty: ignore[invalid-assignment] -- verifying frozen dataclass


def test_replace_portfolios_clears_zero_row_portfolio_and_empty_as_of_date(tmp_path: Path) -> None:
    """Empty pa.null() as_of_date delivers cleanly and replace_portfolios clears a portfolio re-solving with 0 rows."""

    class OrderRow(Row):
        item_id: str
        amount: float

    class OrderResults(Results):
        orders = Table(OrderRow, key=("item_id",))

    def _orders_out(r: Run) -> pd.DataFrame:
        return r.tables.orders.assign(as_of_date=r.data.as_of_date)

    class OrderOutputs(Outputs):
        orders = Output(_orders_out, to="orders_tbl")

    ran = trellis.run(example_model, data="tests/fixture", env_file=None, snapshots=tmp_path)
    assert ran.run_id is not None
    assert ran.info is not None
    root = Root.at(tmp_path)
    data = open_snapshot(root / ran.run_id).data
    env = Environment(
        name="dev", file="test.toml", base=tmp_path, destinations={"orders_tbl": {"kind": "parquet-table", "root": str(tmp_path / "tables"), "table": "orders", "mode": "replace_portfolios"}}
    )

    # First run writes rows for both P1 and P2
    res_p1 = OrderResults(orders=pd.DataFrame({"item_id": ["A"], "amount": [100.0]}))
    res_p2 = OrderResults(orders=pd.DataFrame({"item_id": ["B"], "amount": [200.0]}))
    first_outcomes = [
        Outcome(portfolio_id="P1", reasons=[], metrics={}, seconds=0.01, stacked=Stacked(stack(OrderResults, [("P1", res_p1)]).tables)),
        Outcome(portfolio_id="P2", reasons=[], metrics={}, seconds=0.01, stacked=Stacked(stack(OrderResults, [("P2", res_p2)]).tables)),
    ]
    b1, _ = publish.assemble_blotter(
        root,
        blotter_id="batch-1",
        base_info=ran.info,
        approver="pm@contoso.com",
        sources={"P1": ran.run_id, "P2": ran.run_id},
        outcomes=first_outcomes,
        data=data,
        results=OrderResults,
        outputs=OrderOutputs,
        run_builder=lambda rid, inf, d, rcls, outs: Run(rid, inf, d, rcls, list(outs)),
        clock=lambda: datetime(2026, 12, 10, 14, 0, tzinfo=UTC),
    )
    assert publish.deliver(b1, env)["orders"].state == "delivered"
    initial_rows = (Root.at(tmp_path / "tables") / "orders.parquet").read_arrow_table().to_pylist()
    assert sorted(row["portfolio_id"] for row in initial_rows) == ["P1", "P2"]

    # Second run re-solves P1 with 0 rows (empty frame whose as_of_date column is pa.null())
    empty_res = OrderResults(orders=pd.DataFrame({"item_id": pd.Series([], dtype="str"), "amount": pd.Series([], dtype="float64")}))
    second_outcomes = [Outcome(portfolio_id="P1", reasons=[], metrics={}, seconds=0.01, stacked=Stacked(stack(OrderResults, [("P1", empty_res)]).tables))]
    b2, _ = publish.assemble_blotter(
        root,
        blotter_id="batch-2",
        base_info=ran.info,
        approver="pm@contoso.com",
        sources={"P1": ran.run_id},
        outcomes=second_outcomes,
        data=data,
        results=OrderResults,
        outputs=OrderOutputs,
        run_builder=lambda rid, inf, d, rcls, outs: Run(rid, inf, d, rcls, list(outs)),
        clock=lambda: datetime(2026, 12, 10, 15, 0, tzinfo=UTC),
    )
    rendered_table = (b2 / "outputs" / "orders.parquet").read_arrow_table()
    assert rendered_table.num_rows == 0
    assert pa.types.is_null(rendered_table.schema.field("as_of_date").type)

    assert publish.deliver(b2, env)["orders"].state == "delivered"
    after_rows = (Root.at(tmp_path / "tables") / "orders.parquet").read_arrow_table().to_pylist()
    # P1's stale order was cleared while P2's remained intact
    assert [row["portfolio_id"] for row in after_rows] == ["P2"]


def test_load_run_and_replay_run_preserve_canonical_arrow_schema_and_on_loaded(tmp_path: Path) -> None:
    loaded_model = models.load("trellis.example.model")
    fixture = Path(example_model.__file__).parent / "tests" / "fixture"
    load_root = Root.at(tmp_path / "loaded_snaps")
    info = load_run(Loader({"file": FileSource()}), load_root, loaded_model, as_of_date=date(2026, 10, 16), layers=[FolderLayer(Root.at(fixture))])

    assert not trellis.open_run((load_root / info.run_id).location, env_file=None).tables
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


def test_blotter_tamper_and_invalid_provenance_refused_on_deliver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Delivering a reviewed output verifies blotter_id, approver, sources, and recomputes content_hash over artifacts."""

    class OrderRow(Row):
        item_id: str
        amount: float

    class ReviewedResults(Results):
        orders = Table(OrderRow, key=("item_id",))

    def _orders_out(r: Run) -> pd.DataFrame:
        return r.tables.orders.assign(batch_id=r.run_id, as_of_date=r.data.as_of_date)

    class ReviewedOutputs(Outputs):
        orders = Output(_orders_out, to="orders_tbl", reviewed=True)

    ran = trellis.run(example_model, data="tests/fixture", env_file=None, snapshots=tmp_path)
    assert ran.run_id is not None
    assert ran.info is not None
    root = Root.at(tmp_path)
    data = open_snapshot(root / ran.run_id).data
    env = Environment(name="dev", file="test.toml", base=tmp_path, destinations={"orders_tbl": {"kind": "parquet-table", "root": str(tmp_path / "tables"), "table": "orders", "mode": "replace_batch"}})

    def _assemble(blotter_id: str, source_portfolio: str = "P1") -> Root:
        res = ReviewedResults(orders=pd.DataFrame({"item_id": ["X1"], "amount": [100.0]}))
        stacked = Stacked(stack(ReviewedResults, [("P1", res)]).tables)
        outcomes = [Outcome(portfolio_id="P1", reasons=[], metrics={}, seconds=0.01, stacked=stacked)]
        folder, _ = publish.assemble_blotter(
            root,
            blotter_id=blotter_id,
            base_info=ran.info,  # ty: ignore[invalid-argument-type] -- asserted non-None above
            approver="pm@contoso.com",
            sources={source_portfolio: ran.run_id},  # ty: ignore[invalid-argument-type] -- asserted non-None above
            outcomes=outcomes,
            data=data,
            results=ReviewedResults,
            outputs=ReviewedOutputs,
            run_builder=lambda rid, inf, d, rcls, outs: Run(rid, inf, d, rcls, list(outs)),
            clock=lambda: datetime(2026, 12, 10, 14, 30, tzinfo=UTC),
        )
        return folder

    with pytest.raises(ValueError, match="missing sources"):
        _assemble("unapproved-portfolio", "P2")
    assert not (root / "unapproved-portfolio").exists()

    # 1. Tampering with rendered output bytes fails content_hash verification
    tampered = _assemble("blotter-tamper")
    (tampered / "outputs" / "orders.parquet").write_bytes(b"corrupted-after-approval")
    with pytest.raises(PermissionError, match="content_hash"):
        publish.deliver(tampered, env)

    # 2. Forged blotter_id mismatch fails verification
    mismatched = _assemble("blotter-mismatch")
    info_m = read_info(mismatched)
    assert info_m.blotter is not None
    forged_m = info_m.model_copy(update={"blotter": info_m.blotter.model_copy(update={"blotter_id": "other-id"})})
    (mismatched / "run.json").write_bytes(forged_m.model_dump_json(indent=2).encode())
    with pytest.raises(PermissionError, match="blotter_id"):
        publish.deliver(mismatched, env)

    # 3. Blank approver fails verification
    blank_approver = _assemble("blotter-blank")
    info_b = read_info(blank_approver)
    assert info_b.blotter is not None
    forged_b = info_b.model_copy(update={"blotter": info_b.blotter.model_copy(update={"approver": "   "})})
    (blank_approver / "run.json").write_bytes(forged_b.model_dump_json(indent=2).encode())
    with pytest.raises(PermissionError, match="approver"):
        publish.deliver(blank_approver, env)

    # 4. Blank TRELLIS_GIT_SHA / TRELLIS_IMAGE (as default Dockerfile ARGs) coerce cleanly to None
    monkeypatch.setenv("TRELLIS_GIT_SHA", "   ")
    monkeypatch.setenv("TRELLIS_IMAGE", "")
    code = Code.of(tmp_path)
    assert code.git_sha is None
    assert code.image is None
