"""Research on saved runs, from the snapshot alone: sweeps of params variants, regressions of recent runs against
today's code, one portfolio solved again on a saved run's data, and a model described for agents."""

import json
from pathlib import Path

import pandas as pd
import pytest
from builders import EXAMPLE, Clock, Rows, loader
from fi_core.data.layers import FolderLayer, SnapshotLayer
from fi_core.storage import Root
from pandas.testing import assert_frame_equal
from toys.basic import ITEMS, POSITIONS
from toys.scarce import BUDGETS

from trellis import models, research
from trellis.cli import main
from trellis.plan import Plan
from trellis.runs import open_snapshot, run_model
from trellis.testing import AS_OF, frame

SOURCE = Rows(
    {
        POSITIONS: frame(POSITIONS, {"portfolio_id": "P1"}, {"portfolio_id": "P2"}, {"portfolio_id": "P3"}, default={"item_id": "A", "amount": 1.0}),
        ITEMS: frame(ITEMS, {"item_id": "A", "score": 1.0}),
        BUDGETS: frame(BUDGETS, {"portfolio_id": "P1", "cash": 1_000_000.0}, {"portfolio_id": "P2", "cash": 60_000.0}, {"portfolio_id": "P3", "cash": 80_000.0}),
    }
)


def saved(tmp_path: Path, model: str, *, labels: dict[str, str] | None = None, **values: object) -> Root:
    root = Root.at(tmp_path / "snapshots")
    (tmp_path / "params.json").write_text(json.dumps(values))
    ran = run_model(loader(SOURCE), root, models.load(model), tmp_path / "params.json", as_of_date=AS_OF, portfolio_ids=["P1", "P2", "P3"], labels=labels or {}, clock=Clock())
    return root / str(ran.run_id)


def variants(tmp_path: Path, **files: dict[str, object]) -> list[Path]:
    (directory := tmp_path / "variants").mkdir()
    for name, values in files.items():
        (directory / f"{name}.json").write_text(json.dumps(values))
    return sorted(directory.glob("*.json"))


def test_a_sweep_solves_the_snapshot_once_per_variant_into_one_table(tmp_path: Path) -> None:
    snapshot = open_snapshot(saved(tmp_path, "toys.basic"))

    table = research.sweep(snapshot, variants(tmp_path, a={"pick": "A"}, failing={"fail": ["P1", "P2", "P3"]}, rejecting={"reject": ["P2"]}))

    assert table.groupby("variant")["accepted"].sum().to_dict() == {"a": 3, "failing": 0, "rejecting": 2}
    assert list(table.columns) == ["variant", "portfolio_id", "accepted", "seconds", "positions", "reasons"]  # `positions` is the toy's metric


def test_a_sweep_refuses_a_misspelled_variant_before_any_solves(tmp_path: Path) -> None:
    snapshot = open_snapshot(saved(tmp_path, "toys.basic"))

    with pytest.raises(ValueError, match=r"bad\.json"):
        research.sweep(snapshot, variants(tmp_path, a={"pick": "A"}, bad={"pik": "A"}))


def test_regress_lists_every_value_row_and_status_that_today_s_code_changes(tmp_path: Path) -> None:
    """The saved run is edited as an older version of the model would have solved it: P1 picked more of A, P2 also
    picked B, and P3 was rejected."""
    snapshot = saved(tmp_path, "toys.basic", labels={"purpose": "production"})
    saved(tmp_path, "toys.basic", labels={"purpose": "research"})
    picks = pd.read_parquet(Path(snapshot.path) / "results" / "picks.parquet").copy()
    picks.loc[picks["portfolio_id"] == "P1", "amount"] = 2000.0
    picks = pd.concat([picks, pd.DataFrame({"portfolio_id": ["P2"], "item_id": ["B"], "amount": [5.0]})], ignore_index=True)
    picks.to_parquet(Path(snapshot.path) / "results" / "picks.parquet", index=False)
    portfolios = pd.read_parquet(Path(snapshot.path) / "portfolios.parquet").copy()
    portfolios.loc[portfolios["portfolio_id"] == "P3", "status"] = "rejected"
    portfolios.to_parquet(Path(snapshot.path) / "portfolios.parquet", index=False)

    changes = research.regress(models.load("toys.basic"), snapshot.parent, labels={"purpose": "production"})

    assert changes.drop(columns="run_id").to_dict("records") == [
        {"portfolio_id": "P1", "status_before": "accepted", "status_after": "accepted", "table": "picks", "key": '{"item_id": "A"}', "column": "amount", "before": "2000.0", "after": "1000.0"},
        {"portfolio_id": "P2", "status_before": "accepted", "status_after": "accepted", "table": "picks", "key": '{"item_id": "B"}', "column": None, "before": '{"amount": 5.0}', "after": None},
        {"portfolio_id": "P3", "status_before": "rejected", "status_after": "accepted", "table": None, "key": None, "column": None, "before": None, "after": None},
    ]
    assert research.regress(models.load("toys.basic"), snapshot.parent, labels={"purpose": "research"}).empty


def test_regress_lists_a_changed_metric_and_takes_floats_within_its_tolerance_as_the_same(tmp_path: Path) -> None:
    snapshot = saved(tmp_path, "toys.basic")
    metrics = pd.read_parquet(Path(snapshot.path) / "metrics.parquet").copy()
    metrics.loc[(metrics["portfolio_id"] == "P1") & (metrics["metric"] == "positions"), "value"] = 7.0
    metrics.to_parquet(Path(snapshot.path) / "metrics.parquet", index=False)
    picks = pd.read_parquet(Path(snapshot.path) / "results" / "picks.parquet").copy()
    picks.loc[picks["portfolio_id"] == "P1", "amount"] += 1e-9
    picks.to_parquet(Path(snapshot.path) / "results" / "picks.parquet", index=False)

    exact = research.regress(models.load("toys.basic"), snapshot.parent)
    tolerant = research.regress(models.load("toys.basic"), snapshot.parent, atol=1e-6)

    metric = {"portfolio_id": "P1", "status_before": "accepted", "status_after": "accepted", "table": None, "key": None, "column": "positions", "before": "7.0", "after": "1.0"}
    assert [row["column"] for row in exact.to_dict("records")] == ["amount", "positions"]
    assert tolerant.drop(columns="run_id").to_dict("records") == [metric]


def test_one_portfolio_solved_again_on_a_saved_runs_data_hands_back_what_it_solved(tmp_path: Path) -> None:
    model = models.load("trellis.example.model")
    ran = run_model(loader(Rows({})), Root.at(tmp_path), model, EXAMPLE / "params" / "default.json", as_of_date=AS_OF, layers=[FolderLayer(Root.at(EXAMPLE / "tests" / "fixture"))])

    again = run_model(
        loader(Rows({})), Root.at(tmp_path), model, EXAMPLE / "params" / "default.json", as_of_date=AS_OF, portfolio_ids=["P1"], layers=[SnapshotLayer(Root.at(tmp_path) / str(ran.run_id))]
    )

    [outcome] = again.outcomes
    assert outcome.accepted
    assert outcome.results is not None
    assert outcome.results.targets["item_id"].tolist() == ["A", "B", "C"]  # ty: ignore[missing-attribute] -- the example's Results
    assert_frame_equal(again.tables.targets, ran.tables.targets[ran.tables.targets["portfolio_id"] == "P1"].reset_index(drop=True))


def test_a_subset_of_a_series_run_on_a_saved_runs_data_is_planned_afresh(tmp_path: Path) -> None:
    """Largest cash first: in the run, P1 takes 1,000,000 of the 1,100,000, P3 80,000, and P2 the 20,000 left; on its
    own, P2 is first, and takes all it can."""
    snapshot = saved(tmp_path, "toys.scarce", supply=1_100_000.0)

    again = run_model(loader(Rows({})), snapshot.parent, models.load("toys.scarce"), tmp_path / "params.json", as_of_date=AS_OF, portfolio_ids=["P2"], layers=[SnapshotLayer(snapshot)])

    assert again.tables.buys["quantity"].tolist() == [60_000.0]
    assert again.plan == Plan.series(["P2"])


def test_describe_tells_an_agent_what_a_model_takes_reads_returns_and_reports(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["describe", "trellis.example.model"]) == 0

    described = json.loads(capsys.readouterr().out)
    assert "share its budget" in described["params"]["properties"]["top"]["description"]
    assert {name: (d["source"], d["per"], d["empty"]) for name, d in described["datasets"].items()} == {
        "portfolios": ("warehouse", None, "not_ready"),
        "positions": ("warehouse", "portfolio_id", "allow"),
        "scores": ("warehouse", None, "not_ready"),
    }
    assert described["results"]["targets"]["key"] == ["item_id"]
    assert set(described["results"]["targets"]["columns"]) == {"item_id", "amount"}
    assert set(described["metrics"]["properties"]) == {"items", "allocated"}
    assert described["hooks"] == ["prepare_run", "prepare_portfolio"]


def test_the_sweep_command_writes_its_table(tmp_path: Path) -> None:
    snapshot = saved(tmp_path, "toys.basic")
    variants(tmp_path, a={"pick": "A"})

    assert main(["sweep", snapshot.path, str(tmp_path / "variants"), "--out", str(tmp_path / "sweep.csv")]) == 0
    assert pd.read_csv(tmp_path / "sweep.csv")["variant"].tolist() == ["a", "a", "a"]


def test_sweep_isolates_prepare_run_mutations_and_parallel_workers_match_serial(tmp_path: Path) -> None:
    import types  # noqa: PLC0415

    import trellis  # noqa: PLC0415

    class MutatingData(trellis.Datasets):
        positions = POSITIONS
        items = ITEMS

    class MutatingParams(trellis.Params):
        scale: float = 1.0

    class Pick(trellis.Row):
        item_id: str
        amount: float

    class MutatingResults(trellis.Results):
        picks = trellis.Table(Pick, key=("item_id",))

    class MutatingMetrics(trellis.Metrics):
        total: float

    def prepare_run(data: MutatingData, params: MutatingParams) -> float:
        # Deliberately mutates data.frames in place; must NOT bleed into subsequent sweep variants
        data.frames["items"] = data.items.assign(score=data.items["score"] * params.scale)
        return float(data.frames["items"]["score"].sum())

    def solve(_portfolio: MutatingData, shared: float, _params: MutatingParams) -> MutatingResults:
        return MutatingResults(picks=pd.DataFrame({"item_id": ["A"], "amount": [shared]}), metrics=MutatingMetrics(total=shared))

    mod = types.ModuleType("mutating_toy")
    mod.Params = MutatingParams  # ty: ignore[missing-attribute]
    mod.Data = MutatingData  # ty: ignore[missing-attribute]
    mod.Results = MutatingResults  # ty: ignore[missing-attribute]
    mod.Metrics = MutatingMetrics  # ty: ignore[missing-attribute]
    mod.prepare_run = prepare_run  # ty: ignore[missing-attribute]
    mod.solve = solve  # ty: ignore[missing-attribute]

    loaded_mut = models.read("mutating_toy", mod)
    root = Root.at(tmp_path / "mut_snaps")
    ran = run_model(loader(SOURCE), root, loaded_mut, {"scale": 1.0}, as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock())
    from trellis.runs import Snapshot  # noqa: PLC0415
    from trellis.snapshots import read_info  # noqa: PLC0415

    snap_root = root / str(ran.run_id)
    snap = Snapshot(snap_root, read_info(snap_root), loaded_mut)
    swept = research.sweep(snap, [("x2", {"scale": 2.0}), ("x3", {"scale": 3.0})])
    assert swept.set_index("variant")["total"].to_dict() == {"x2": 2.0, "x3": 3.0}

    # Multi-worker sweep across variants matches serial sweep exactly
    (tmp_path / "par").mkdir()
    basic_snap = open_snapshot(saved(tmp_path / "par", "toys.basic"))
    vfiles = variants(tmp_path / "par", a={"pick": "A"}, b={"pick": "A", "reject": ["P2"]}, c={"pick": "A", "reject": ["P3"]})
    serial = research.sweep(basic_snap, vfiles, workers=1).drop(columns=["seconds"])
    parallel = research.sweep(basic_snap, vfiles, workers=2).drop(columns=["seconds"])
    assert_frame_equal(serial, parallel)


def test_regress_handles_keyless_added_dropped_tables_columns_corrupt_folders_and_passed_model(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    snapshot = saved(tmp_path, "toys.basic")

    # Corrupt sibling snapshot folder is logged as a warning and skipped instead of crashing
    bad_dir = Path(snapshot.parent.path) / "01999999-9999-7999-9999-999999999999"
    bad_dir.mkdir()
    (bad_dir / "run.json").write_text("{corrupt json")

    # Add an extra column to the saved result table AND an extra dropped table that current model no longer emits
    picks_file = Path(snapshot.path) / "results" / "picks.parquet"
    picks = pd.read_parquet(picks_file).assign(legacy_note="old")
    picks.to_parquet(picks_file, index=False)
    pd.DataFrame({"portfolio_id": ["P1"], "tag": ["gone"]}).to_parquet(Path(snapshot.path) / "results" / "retired.parquet", index=False)

    with caplog.at_level("WARNING"):
        changes = research.regress(models.load("toys.basic"), snapshot.parent)

    assert any("skipping corrupt snapshot" in rec.message for rec in caplog.records)
    assert set(changes["table"].dropna()) == {"picks", "retired"}
    assert "legacy_note" in set(changes["column"].dropna())

    # Keyless table (key=()) and passed modified model (different from saved.model)
    import dataclasses  # noqa: PLC0415

    basic_model = models.load("toys.basic")
    (tmp_path / "keyless").mkdir()
    keyless_snap = saved(tmp_path / "keyless", "toys.basic")
    # Overwrite saved table with a parquet having no fi.key metadata and drop key on Results copy
    kpicks = Path(keyless_snap.path) / "results" / "picks.parquet"
    pd.read_parquet(kpicks).to_parquet(kpicks, index=False)

    def modified_solve(portfolio: object, shared: object, params: object) -> object:
        assert basic_model.solve is not None
        res = basic_model.solve(portfolio, shared, params)
        res.tables["picks"] = res.tables["picks"].assign(amount=999.0)  # ty: ignore[missing-attribute]
        return res

    modified_model = dataclasses.replace(basic_model, solve=modified_solve)
    mod_changes = research.regress(modified_model, keyless_snap.parent)
    assert not mod_changes.empty
    assert set(mod_changes["after"].dropna()) == {"999.0"}


def test_regression_compares_reasons_even_when_status_and_results_match(tmp_path: Path) -> None:
    root = saved(tmp_path, "toys.basic", reject=["P2"])
    path = Path(root.path) / "reasons.parquet"
    reasons = pd.read_parquet(path)
    reasons["reason"] = "Missing data"
    reasons.to_parquet(path, index=False)
    changes = research.regress(models.load("toys.basic"), root.parent)
    assert set(changes["table"]) == {"reasons"}
    assert set(changes["portfolio_id"]) == {"P2"}
    assert "Missing data" in changes.to_string()
    assert "the params reject it" in changes.to_string()


def test_diff_catches_reason_changes_with_no_metrics(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = saved(tmp_path, "toys.basic", reject=["P2"])
    second = saved(tmp_path, "toys.basic", reject=["P2"])
    for snap in [first, second]:
        path = Path(snap.path) / "metrics.parquet"
        pd.read_parquet(path).iloc[:0].to_parquet(path, index=False)
    assert main(["diff", first.path, second.path]) == 0
    reasons = Path(second.path) / "reasons.parquet"
    pd.read_parquet(reasons).assign(reason="Infeasible").to_parquet(reasons, index=False)
    assert main(["diff", first.path, second.path]) == 5
    assert "Infeasible" in capsys.readouterr().out
