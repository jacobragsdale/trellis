"""Portfolios that compete for a scarce item decide one at a time, as the model's plan, a `trellis.Plan.series`, says,
each given the accepted results of those before it in `earlier`; a replay decides every portfolio again, in the plan its
params make."""

import json
import types
from pathlib import Path

import pandas as pd
import pytest
from builders import Clock, Rows, loader
from fi_core.storage import Root
from toys.scarce import BUDGETS

import trellis
from trellis import models
from trellis.deciding import Earlier, Outcome, Stacked, Unit, UnitDecided, decide_all
from trellis.models import read
from trellis.plan import Plan
from trellis.runs import Run, replay_run, run_model
from trellis.snapshots import RunInfo, read_info, read_results
from trellis.testing import AS_OF, frame

SCARCE = models.load("toys.scarce")
CASH_HELD = {"P1": 100_000.0, "P2": 60_000.0, "P3": 80_000.0}  # largest first: P1, then P3, then P2
SOURCE = Rows({BUDGETS: frame(BUDGETS, *({"portfolio_id": p, "cash": q} for p, q in CASH_HELD.items()))})


def bought(ran: Run) -> dict[str, float]:
    """What each portfolio bought, 0 where it bought nothing or was rejected."""
    buys = ran.tables.buys
    return {o.portfolio_id: float(buys.loc[buys["portfolio_id"] == o.portfolio_id, "quantity"].sum()) for o in ran.outcomes}


def params(tmp_path: Path, **values: object) -> Path:
    (path := tmp_path / f"params-{len(list(tmp_path.glob('params-*')))}.json").write_text(json.dumps(values))
    return path


def run(root: Root, tmp_path: Path, *, workers: int = 1, **values: object) -> Run:
    return run_model(loader(SOURCE), root, SCARCE, params(tmp_path, **values), as_of_date=AS_OF, portfolio_ids=list(CASH_HELD), workers=workers, clock=Clock())


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "prepared-in-workers"])
def test_portfolios_decide_in_turn_in_the_models_plan_each_given_what_those_before_it_took(tmp_path: Path, workers: int) -> None:
    root = Root.at(tmp_path / "snapshots")

    ran = run(root, tmp_path, workers=workers)

    assert bought(ran) == {"P1": 100_000.0, "P2": 0.0, "P3": 50_000.0}  # P1 first, then P3 takes the 50,000 left
    assert read_info(root / str(ran.run_id)).plan == Plan.series(["P1", "P3", "P2"])
    summary = ran.summary().splitlines()
    assert summary[1] == "plan: series: P1, P3, P2"
    assert [line.split()[0] for line in summary[3:6]] == ["P1", "P3", "P2"]  # its rows in that order too


def test_a_rejected_portfolios_results_are_not_given_to_those_after_it(tmp_path: Path) -> None:
    assert bought(run(Root.at(tmp_path), tmp_path, reject=["P1"])) == {"P1": 0.0, "P2": 60_000.0, "P3": 80_000.0}


def test_a_replay_decides_every_portfolio_again_in_the_plan_its_params_make(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path)

    replayed = replay_run(root / str(ran.run_id), root, params=params(tmp_path, order=["P2", "P3", "P1"]))

    assert bought(replayed) == {"P1": 10_000.0, "P2": 60_000.0, "P3": 80_000.0}  # P2, then P3, then P1 the 10,000 left
    assert read_info(root / str(replayed.run_id)).plan == Plan.series(["P2", "P3", "P1"])


def test_a_plan_that_drops_a_portfolio_fails_the_run_before_any_decides(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"toys\.scarce\.plan leaves out portfolios \['P2'\]"):
        run(Root.at(tmp_path), tmp_path, order=["P1", "P3"])


def test_a_plan_that_names_a_portfolio_twice_or_one_not_ready_fails_the_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"places portfolios \['P1'\] more than once"):
        run(Root.at(tmp_path), tmp_path, order=["P1", "P3", "P2", "P1"])
    with pytest.raises(ValueError, match=r"places portfolios \['P9'\], which are not among the run's portfolios"):
        run(Root.at(tmp_path), tmp_path, order=["P1", "P3", "P2", "P9"])


def test_a_snapshot_saves_every_portfolios_results_in_the_order_they_decided(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    ran = run(root, tmp_path, supply=1_000_000.0)

    saved = read_results(root / str(ran.run_id))

    assert saved.tables["buys"]["portfolio_id"].tolist() == ["P1", "P2", "P3"]
    assert not (root / str(ran.run_id) / "groups.parquet").exists()  # a plan of no group saves no groups


def test_a_run_saved_before_plans_reads_its_order_as_a_series(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    saved = json.loads(read_info(root / str(run(root, tmp_path).run_id)).model_dump_json())
    del saved["plan"]

    info = RunInfo.model_validate({**saved, "order": ["P1", "P3"], "groups": {"all": ["P1"]}})

    assert info.plan == Plan.series(["P1", "P3"])
    assert RunInfo.model_validate_json(info.model_dump_json()).plan == info.plan


def at_once(portfolio: object, shared: object, params: object) -> None: ...


def positional(portfolio: object, shared: object, params: object, earlier: object) -> None: ...


def keyword(portfolio: object, shared: object, params: object, *, earlier: object) -> None: ...


def two(portfolio: object, shared: object) -> None: ...


def plan(ready: object, shared: object, params: object) -> None: ...


@pytest.mark.parametrize(
    ("hooks", "error"),
    [
        ({"decide": keyword}, "decide takes earlier, and the model exports no plan"),
        ({"decide": positional, "plan": plan}, r"decide takes earlier as a positional argument: make it keyword-only"),
        ({"decide": two}, r"decide takes 2 positional arguments; write decide\(portfolio, shared, params\)"),
        ({"decide": at_once, "order": list}, r"order: rename order\(portfolios, shared, params\) to plan\(data, shared, params\)"),
        ({"decide": keyword, "plan": plan, "reserve": list}, "delete reserve"),
        ({"decide": at_once, "prepare_market": list}, "rename prepare_market to prepare_shared"),
        ({"decide": at_once, "plan": 3}, r"\.plan is not a function"),
    ],
    ids=["earlier-without-plan", "positional-earlier", "two-arguments", "order", "reserve", "prepare-market", "plan-not-a-function"],
)
def test_a_model_whose_hooks_do_not_fit_how_its_portfolios_decide_or_that_defines_an_old_hook_is_refused(hooks: dict[str, object], error: str) -> None:
    model = types.ModuleType("toy")
    vars(model).update(Params=SCARCE.params, Data=SCARCE.data, Results=SCARCE.results, **hooks)

    with pytest.raises(TypeError, match=error):
        read("toy", model)


def test_a_plan_that_puts_a_portfolio_after_another_needs_a_decide_that_takes_earlier(tmp_path: Path) -> None:
    model = types.ModuleType("toy")
    vars(model).update(Params=SCARCE.params, Data=SCARCE.data, Results=SCARCE.results, prepare_shared=SCARCE.prepare_shared, decide=at_once, plan=lambda ready, *_: Plan.series(ready.portfolio_ids))

    with pytest.raises(TypeError, match=r"decides portfolios \['P2', 'P3'\] after other steps, and decide does not take earlier"):
        run_model(loader(SOURCE), Root.at(tmp_path), read("toy", model), params(tmp_path), as_of_date=AS_OF, portfolio_ids=list(CASH_HELD), clock=Clock())


def test_earlier_isolates_in_place_mutations_and_concats_only_read_tables() -> None:
    class RowA(trellis.Row):
        item_id: trellis.Id
        qty: float

    class RowB(trellis.Row):
        item_id: trellis.Id
        note: str

    class TwoTables(trellis.Results):
        buys = trellis.Table(RowA, key=("item_id",))
        notes = trellis.Table(RowB, key=("item_id",))

    earlier = Earlier(TwoTables, None)
    for pid, qty in (("P1", 10.0), ("P2", 20.0)):
        u = Unit("portfolio", pid, (pid,))
        stacked = Stacked(
            {
                "buys": pd.DataFrame({"portfolio_id": pd.Series([pid], dtype="str"), "item_id": pd.Series(["X"], dtype="str"), "qty": [qty]}),
                "notes": pd.DataFrame({"portfolio_id": pd.Series([pid], dtype="str"), "item_id": pd.Series(["X"], dtype="str"), "note": ["ok"]}),
            }
        )
        earlier.add(UnitDecided(u, [Outcome(pid, [], 0.0, {}, stacked, TwoTables)]))

    view1 = earlier.tables()
    buys1 = view1[TwoTables.buys]
    assert earlier.concat_calls == 1  # only `buys` was concatenated; `notes` was never touched
    buys1["hacked"] = 1
    buys1.loc[0, "qty"] = -999.0

    view2 = earlier.tables()
    buys2 = view2[TwoTables.buys]
    assert "hacked" not in buys2.columns
    assert buys2["qty"].tolist() == [10.0, 20.0]
    assert earlier.concat_calls == 1  # folded prefix reused, `notes` still unconcatenated


def test_earlier_mutation_in_one_step_does_not_corrupt_later_steps_or_parallel_siblings() -> None:
    seen: dict[str, tuple[list[str], list[float]]] = {}

    class Buy(trellis.Row):
        item_id: trellis.Id
        quantity: float

    class Res(trellis.Results):
        buys = trellis.Table(Buy, key=("item_id",))

    def plan_fn(data: object, shared: object, params: object) -> Plan:  # noqa: ARG001
        return Plan.series(["P1", Plan.parallel(["P2", "P3"])])

    def decide_fn(portfolio: object, shared: object, params: object, *, earlier: trellis.Tables) -> Res:  # noqa: ARG001
        pid = str(getattr(portfolio, "portfolio_id", ""))
        prev = earlier[Res.buys]
        seen[pid] = (list(prev.columns), prev["quantity"].tolist())
        if len(prev):
            prev["mutated"] = True
            prev.loc[0, "quantity"] = -1.0
        return Res(buys=pd.DataFrame({"item_id": ["NEW"], "quantity": [100.0]}))

    model = types.ModuleType("mutator")
    vars(model).update(Data=SCARCE.data, Results=Res, plan=plan_fn, decide=decide_fn)
    loaded = read("mutator", model)
    frames = {"budgets": frame(BUDGETS, *({"portfolio_id": p, "cash": 100.0} for p in ("P1", "P2", "P3")))}

    decided = decide_all(loaded, trellis.Params(), SCARCE.data(frames, as_of_date=AS_OF), ["P1", "P2", "P3"], workers=1)

    assert all(o.accepted for o in decided.outcomes)
    assert seen["P2"] == (["portfolio_id", "item_id", "quantity"], [100.0])
    assert seen["P3"] == (["portfolio_id", "item_id", "quantity"], [100.0])


def test_error_reason_excludes_synthetic_frames_and_framework_paths() -> None:
    def decide_exec(portfolio: object, shared: object, params: object) -> trellis.Results:  # noqa: ARG001
        exec("raise ValueError('from exec')", {})  # noqa: S102 -- testing <string> frame filtering
        return SCARCE.results()

    model = types.ModuleType("synthetic_tb")
    vars(model).update(Data=SCARCE.data, Results=SCARCE.results, decide=decide_exec)
    loaded = read("synthetic_tb", model)
    frames = {"budgets": frame(BUDGETS, {"portfolio_id": "P1", "cash": 100.0})}

    decided = decide_all(loaded, trellis.Params(), SCARCE.data(frames, as_of_date=AS_OF), ["P1"], workers=1)

    reason = decided.outcomes[0].reasons[0]
    assert reason.startswith("ValueError: from exec")
    assert "<string>" not in reason
    assert "src/trellis/" not in reason
    assert "site-packages" not in reason
