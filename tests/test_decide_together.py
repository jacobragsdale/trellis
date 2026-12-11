"""Portfolios whose decisions are coupled decide together: `decide_group` decides a group of them in one call, the groups
of the model's plan in parallel, and a group's error rejects its portfolios alone. A snapshot saves the plan and the
groups, and a replay plans every portfolio afresh."""

import json
import math
import os
import re
import sys
import types
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pandas as pd
import pytest
from builders import Clock, Rows, blas_threads, loader
from fi_core.storage import Root
from pandas.testing import assert_frame_equal
from toys import grouped, pooled
from toys.basic import ITEMS, POSITIONS

import trellis
from trellis import engine, models, testing
from trellis.cli import main
from trellis.contract import Decisions, Table
from trellis.deciding import DEFAULT_GROUP, GroupOutcome, decide_all
from trellis.errors import WorkerDiedError
from trellis.models import LoadedModel, read
from trellis.plan import Plan
from trellis.research import describe, regress, sweep
from trellis.runs import Run, open_snapshot, replay_run, run_model
from trellis.snapshots import read_info, read_results
from trellis.testing import AS_OF, ContractError, check_group_metrics, data, frame

GROUPED = models.load("toys.grouped")
POOLED = models.load("toys.pooled")
SLEEVES = {"P1": ("S1", 60_000.0), "P2": ("S1", 90_000.0), "P3": ("S2", 50_000.0), "P4": ("S2", 30_000.0)}
"""S1's 150,000 of cash shares its 100,000 of supply, two thirds each; S2's 80,000 takes all it asks for."""
GROUPED_SOURCE = Rows({grouped.PORTFOLIOS: frame(grouped.PORTFOLIOS, *({"portfolio_id": p, "sleeve": s, "cash": c} for p, (s, c) in SLEEVES.items()))})
FAIR = {"P1": 40_000.0, "P2": 60_000.0, "P3": 50_000.0, "P4": 30_000.0}

HOLDINGS = frame(
    pooled.POSITIONS,
    {"portfolio_id": "P1", "item_id": "A", "amount": 80.0},
    {"portfolio_id": "P1", "item_id": "B", "amount": 10.0},
    {"portfolio_id": "P2", "item_id": "A", "amount": 40.0},
    {"portfolio_id": "P2", "item_id": "C", "amount": 5.0},
    {"portfolio_id": "P3", "item_id": "A", "amount": 0.0},  # at zero: needs no target
    {"portfolio_id": "P4", "item_id": "D", "amount": 5.0},  # D has no score
)
POOLED_SOURCE = Rows(
    {
        pooled.PORTFOLIOS: frame(pooled.PORTFOLIOS, *({"portfolio_id": p} for p in ("P1", "P2", "P3", "P4"))),
        pooled.POSITIONS: HOLDINGS,
        pooled.SCORES: frame(pooled.SCORES, *({"item_id": item, "score": 1.0} for item in "ABC")),
    }
)


def params(tmp_path: Path, **values: object) -> Path:
    (path := tmp_path / f"params-{len(list(tmp_path.glob('params-*')))}.json").write_text(json.dumps(values))
    return path


def run_grouped(tmp_path: Path, *, workers: int = 1, model: LoadedModel = GROUPED, **values: object) -> Run:
    return run_model(loader(GROUPED_SOURCE), Root.at(tmp_path / "snapshots"), model, params(tmp_path, **values), as_of_date=AS_OF, workers=workers, clock=Clock())


def run_pooled(tmp_path: Path, *, portfolios: list[str] | None = None, **values: object) -> Run:
    return run_model(loader(POOLED_SOURCE), Root.at(tmp_path / "snapshots"), POOLED, params(tmp_path, **values), as_of_date=AS_OF, portfolio_ids=portfolios, clock=Clock())


def bought(ran: Run) -> dict[str, float]:
    buys = ran.tables.buys
    return {o.portfolio_id: float(buys.loc[buys["portfolio_id"] == o.portfolio_id, "quantity"].sum()) for o in ran.outcomes}


def reasons(ran: Run) -> dict[str, list[str]]:
    return {o.portfolio_id: o.reasons for o in ran.outcomes if not o.accepted}


def snapshot(tmp_path: Path, ran: Run) -> Root:
    return Root.at(tmp_path / "snapshots") / str(ran.run_id)


# grouped, as a joint solve: prepare_portfolio, plan and GroupMetrics


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "groups-in-workers"])
def test_each_sleeve_decides_together_in_one_call_and_saves_its_groups_and_their_metrics(tmp_path: Path, workers: int) -> None:
    ran = run_grouped(tmp_path, workers=workers)

    assert bought(ran) == FAIR
    assert ran.ok
    info = read_info(snapshot(tmp_path, ran))
    assert info.plan == Plan.groups({"S1": ["P1", "P2"], "S2": ["P3", "P4"]})
    assert ran.groups[["group_id", "portfolios", "accepted", "rejected"]].to_numpy().tolist() == [["S1", 2, 2, 0], ["S2", 2, 2, 0]]
    assert ran.group_members.to_numpy().tolist() == [["S1", "P1"], ["S1", "P2"], ["S2", "P3"], ["S2", "P4"]]
    assert ran.group_metrics.to_numpy().tolist() == [["S1", "objective", -100_000.0], ["S1", "utilization", 1.0], ["S2", "objective", -80_000.0], ["S2", "utilization", 0.8]]
    saved = read_results(snapshot(tmp_path, ran))
    assert saved.groups is not None
    assert saved.group_metrics is not None
    assert saved.groups["group_id"].tolist() == ["S1", "S2"]
    assert_frame_equal(saved.group_metrics, ran.group_metrics)
    assert ran.metrics.groupby("portfolio_id")["value"].sum().to_dict() == FAIR


def test_each_portfolio_is_timed_for_its_share_of_its_groups_call(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path)

    for group in ran.group_outcomes:
        shares = ran.status.set_index("portfolio_id").loc[group.portfolio_ids, "seconds"]
        assert (shares >= group.seconds / len(group.portfolio_ids)).all()
        assert shares.sum() < group.seconds + 1.0  # an equal share, not the whole call each


def test_the_summary_lists_the_groups_with_their_metrics_above_the_portfolios(tmp_path: Path) -> None:
    lines = run_grouped(tmp_path).summary().splitlines()

    assert lines[1:4] == ["plan:", "  parallel:", "    group S1: P1, P2"]
    assert lines[6].split()[:6] == ["group_id", "portfolios", "accepted", "rejected", "seconds", "objective"]
    assert [line.split()[0] for line in lines[7:9]] == ["S1", "S2"]


def test_a_portfolio_that_fails_to_prepare_is_rejected_and_left_out_of_its_group(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path, unprepared=["P2"])

    assert reasons(ran)["P2"][0].startswith("ValueError: cannot prepare P2, at tests/toys/grouped.py:")
    assert bought(ran)["P1"] == 60_000.0  # P1 had S1's supply to itself
    assert read_info(snapshot(tmp_path, ran)).plan == Plan.groups({"S1": ["P1", "P2"], "S2": ["P3", "P4"]})
    assert ran.group_members.to_numpy().tolist() == [["S1", "P1"], ["S2", "P3"], ["S2", "P4"]]


def test_a_portfolio_whose_preparation_rejects_it_is_rejected_with_its_reasons_and_no_traceback(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ran = run_grouped(tmp_path, unready=["P2"])

    assert reasons(ran) == {"P2": ["no cash to invest", "no sleeve to share"]}
    assert not [record for record in caplog.records if bool(record.exc_info)]


def test_a_group_that_rejects_itself_rejects_its_portfolios_with_its_reason(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path, refuse=["S2"])

    assert reasons(ran) == {"P3": ["group S2: the desk holds it back"], "P4": ["group S2: the desk holds it back"]}
    assert next(g for g in ran.group_outcomes if g.group_id == "S2").reasons == ["group S2: the desk holds it back"]


def test_with_no_portfolio_ready_no_group_decides_and_the_snapshot_saves_no_groups(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path, unprepared=list(SLEEVES))

    assert len(reasons(ran)) == 4
    assert ran.group_outcomes == []
    assert read_info(snapshot(tmp_path, ran)).plan == Plan.groups({"S1": ["P1", "P2"], "S2": ["P3", "P4"]})
    assert not (snapshot(tmp_path, ran) / "groups.parquet").exists()


def test_an_infeasible_solve_rejects_its_group_whole_and_omits_its_null_objective(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path, infeasible=["S2"])

    assert reasons(ran) == {"P3": ["group S2: solver infeasible"], "P4": ["group S2: solver infeasible"]}
    assert bought(ran) == {**FAIR, "P3": 0.0, "P4": 0.0}
    assert ran.group_metrics[ran.group_metrics["group_id"] == "S2"].to_numpy().tolist() == [["S2", "utilization", 0.0]]
    assert ran.groups.set_index("group_id").loc["S2", "rejected"] == 2


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "groups-in-workers"])
def test_a_group_that_raises_rejects_its_portfolios_alone_naming_the_line(tmp_path: Path, workers: int) -> None:
    ran = run_grouped(tmp_path, workers=workers, fail=["S1"])

    assert set(reasons(ran)) == {"P1", "P2"}
    assert reasons(ran)["P1"][0].startswith("RuntimeError: the solver crashed on S1, at tests/toys/grouped.py:")
    assert reasons(ran)["P1"][0].endswith("in decide_group")
    assert ran.group_outcomes[0].reasons == reasons(ran)["P1"]
    assert bought(ran)["P3"] == 50_000.0


def test_what_is_wrong_with_one_portfolios_results_rejects_that_portfolio_alone(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path, negative=["P1"], nan=["P3"], reject=["P4"])

    found = reasons(ran)
    assert "table buys.quantity at item_id 'NEW': Input should be greater than or equal to 0" in found["P1"][0]
    assert found["P3"] == ["metric allocated is nan, not a finite number"]
    assert found["P4"] == ["the params reject it"]
    assert bought(ran)["P2"] == 60_000.0


@pytest.mark.parametrize(
    ("values", "group", "error"),
    [
        ({"stranger": ["S1"]}, "S1", r"returned results for portfolios \['STRANGER'\], which are not group S1's ready portfolios"),
        ({"group_nan": ["S2"]}, "S2", "reported group metrics that are not finite numbers: metric utilization is nan"),
    ],
    ids=["a-stranger", "a-nan-group-metric"],
)
def test_what_is_wrong_with_a_groups_return_as_a_whole_rejects_the_group(tmp_path: Path, values: dict[str, object], group: str, error: str) -> None:
    ran = run_grouped(tmp_path, **cast("dict[str, Any]", values))

    members = {"S1": {"P1", "P2"}, "S2": {"P3", "P4"}}[group]
    assert set(reasons(ran)) == members
    assert all(re.search(error, reason[0]) for reason in reasons(ran).values())
    assert next(g for g in ran.group_outcomes if g.group_id == group).metrics == {}


def test_a_group_whose_worker_dies_is_tried_again_alone(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path, workers=2, die_once=str(tmp_path / "died"))

    assert (tmp_path / "died").exists()
    assert bought(ran) == FAIR


def test_a_group_whose_worker_dies_again_alone_fails_the_run_naming_it(tmp_path: Path) -> None:
    with pytest.raises(WorkerDiedError, match=r"group S1 killed its worker process twice, the second time alone.*run it with data=RUN_ID and workers=1"):
        run_grouped(tmp_path, workers=2, die=["S1"])

    [folder] = (tmp_path / "snapshots").iterdir()
    assert read_info(Root.at(folder)).state == "loaded"  # its data saved: it replays


@pytest.mark.parametrize(
    ("returned", "error"),
    [
        (lambda: Plan.groups({"S1": ["P1", "P2"], "S2": ["P2", "P3", "P4"]}), (ValueError, r"places portfolios \['P2'\] more than once")),
        (lambda: Plan.groups({1: list(SLEEVES)}), (TypeError, "a group's id is a str")),  # ty: ignore[invalid-argument-type] -- the mistake
        (lambda: Plan.groups({"S1": "P1"}), (TypeError, r"takes a list of portfolio ids, not str 'P1'")),
        (lambda: Plan.groups({"S1": [], "S2": list(SLEEVES)}), (ValueError, r"Plan.group\('S1', ...\) has no portfolios")),
        (lambda: Plan.groups({"S1": ["P1", "P2", "P3"]}), (ValueError, r"leaves out portfolios \['P4'\]")),
        (lambda: Plan.groups({"S1": [*SLEEVES, "P9"]}), (ValueError, r"places portfolios \['P9'\], which are not among the run's portfolios")),
        (lambda: Plan.parallel([Plan.group("S1", ["P1", "P2"]), Plan.group("S1", ["P3", "P4"])]), (ValueError, r"names groups \['S1'\] more than once")),
        (lambda: Plan.parallel(list(SLEEVES)), (TypeError, r"decides portfolios \['P1', 'P2', 'P3', 'P4'\] alone, and the model has no decide")),
        (lambda: {"S1": list(SLEEVES)}, (TypeError, "returned dict, not a trellis.Plan")),
    ],
    ids=["twice", "int-key", "a-str", "empty", "missing", "unknown", "same-id", "alone-without-decide", "a-dict"],
)
def test_a_plan_that_does_not_hold_each_ready_portfolio_once_in_a_step_the_model_decides_fails_the_run(tmp_path: Path, returned: object, error: tuple[type[Exception], str]) -> None:
    with pytest.raises(error[0], match=error[1]):
        run_grouped(tmp_path, model=replace(GROUPED, plan=lambda *_: returned()))  # ty: ignore[not-callable]
    assert not list((tmp_path / "snapshots").glob("*/results")), "no portfolio decided"


def test_a_pool_sets_a_one_thread_blas_for_its_workers_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(engine.BLAS_THREADS, raising=False)

    with engine.Workers(blas_threads, None, 2) as pool:
        seen = [pool.submit(portfolio_id).result() for portfolio_id in ("P1", "P2")]

    assert seen == ["1", "1"]
    assert engine.BLAS_THREADS not in os.environ


# pooled, in pandas: no prepare_portfolio, no groups, Results.stacked


def test_a_whole_run_decides_in_one_call_from_frames_stacked_across_portfolios(tmp_path: Path) -> None:
    ran = run_pooled(tmp_path)

    targets = ran.tables.targets
    assert targets[["portfolio_id", "item_id"]].to_numpy().tolist() == [["P1", "A"], ["P1", "B"], ["P2", "A"], ["P2", "C"]]
    assert targets["amount"].tolist() == pytest.approx([80 * 100 / 120, 10.0, 40 * 100 / 120, 5.0])
    assert reasons(ran) == {"P4": ["no scored positions"]}
    assert ran.status.set_index("portfolio_id").loc["P3", "status"] == "accepted"  # at zero, it needs no target
    assert read_info(snapshot(tmp_path, ran)).plan == Plan.group(DEFAULT_GROUP, ["P1", "P2", "P3", "P4"])
    assert ran.metrics.set_index("portfolio_id").loc["P3", "value"] == 0.0


def test_a_stacked_row_that_fails_its_row_model_rejects_its_portfolio_alone(tmp_path: Path) -> None:
    ran = run_pooled(tmp_path, negative=["P2"], nan=["P1"])

    found = reasons(ran)
    assert found["P1"] == ["metric allocated is nan, not a finite number"]
    assert "table targets.amount at portfolio_id 'P2', item_id 'A': Input should be greater than or equal to 0" in found["P2"][0]
    assert set(found) == {"P1", "P2", "P4"}


def test_a_stacked_row_of_a_portfolio_not_being_decided_rejects_the_group(tmp_path: Path) -> None:
    ran = run_pooled(tmp_path, stranger=True)

    assert {o.reasons[0] for o in ran.outcomes} == {"ValueError: table targets has rows of portfolios ['STRANGER'], which are not this group's ready portfolios"}


def test_a_portfolio_the_model_does_not_list_is_rejected_and_left_out_of_the_groups_data(tmp_path: Path) -> None:
    ran = run_pooled(tmp_path, portfolios=["P1", "P9"])

    assert reasons(ran) == {"P9": ["not one of the portfolios the model lists on 2026-10-16"]}
    assert read_info(snapshot(tmp_path, ran)).plan == Plan.group(DEFAULT_GROUP, ["P1"])


def test_a_behaviour_test_calls_decide_group_with_a_group_of_a_slice_and_reads_its_decisions() -> None:
    sliced = data(pooled.Data, positions=HOLDINGS[HOLDINGS["portfolio_id"].isin(["P1", "P4"])], scores=frame(pooled.SCORES, {"item_id": "A", "score": 1.0}), portfolio_ids=["P1", "P4"])
    group = testing.group(data=sliced, params=pooled.Params())

    decisions = pooled.decide_group(group, sliced, pooled.Params())

    assert decisions.tables is not None
    assert decisions.tables["targets"][["portfolio_id", "item_id", "amount"]].to_numpy().tolist() == [["P1", "A", 80.0]]
    assert decisions.portfolio_reasons == {"P4": ["no scored positions"]}
    assert decisions.portfolio_metrics is not None
    assert decisions.portfolio_metrics["allocated"].tolist() == [80.0, 0.0]
    assert (decisions.portfolios, decisions.metrics, decisions.reasons, decisions.kind) == (None, {}, [], "stacked")
    assert group.id == DEFAULT_GROUP
    assert group.portfolios["P4"].positions["item_id"].tolist() == ["D"]


# the contract, checked as the model loads


def together(group: object, shared: object, params: object) -> None: ...


def together_earlier(group: object, shared: object, params: object, *, earlier: object) -> None: ...


def at_once(portfolio: object, shared: object, params: object) -> None: ...


class NotMetrics:
    pass


@pytest.mark.parametrize(
    ("hooks", "error"),
    [
        ({}, "has no decide\\(portfolio, shared, params\\) function, nor decide_group"),
        ({"decide": at_once, "decide_group": together}, "exports both decide and decide_group, and no plan"),
        ({"decide_together": together}, "rename decide_together to decide_group"),
        ({"decide_group": together, "groups": dict}, "rename groups"),
        ({"decide": at_once, "GroupMetrics": GROUPED.group_metrics}, "exports GroupMetrics, which only a model that exports decide_group reports"),
        ({"decide": at_once, "Metrics": NotMetrics}, "Metrics must subclass trellis.Metrics"),
        ({"decide_group": together, "GroupMetrics": NotMetrics}, "GroupMetrics must subclass trellis.Metrics"),
        ({"decide_group": together_earlier}, "decide_group takes earlier: read group.earlier instead"),
        ({"decide_group": at_once, "plan": 1}, "plan is not a function"),
    ],
    ids=["neither", "both-without-plan", "decide-together", "groups", "group-metrics-with-decide", "metrics", "group-metrics", "earlier", "plan-not-callable"],
)
def test_a_model_that_mixes_how_its_portfolios_decide_is_refused(hooks: dict[str, object], error: str) -> None:
    model = types.ModuleType("toy")
    vars(model).update(Params=GROUPED.params, Data=GROUPED.data, Results=GROUPED.results, **hooks)

    with pytest.raises(TypeError, match=error):
        read("toy", model)


@pytest.mark.parametrize("name", ["group_metrics", "group_reasons", "stacked", "declared", "validated"])
def test_a_table_may_not_take_a_name_results_reserves(name: str) -> None:
    with pytest.raises(TypeError, match="which every Results reserves"):
        type("Bad", (trellis.Results,), {name: Table(grouped.Buy, key=("item_id",))})


def test_decisions_need_results_or_reasons_and_stacked_tables_must_be_declared() -> None:
    with pytest.raises(ValueError, match="give each portfolio's results, or reasons to reject the group"):
        Decisions()
    with pytest.raises(ValueError, match="Reject needs at least one reason"):
        trellis.Reject([])
    with pytest.raises(TypeError, match=r"has no table named \['sells'\]"):
        pooled.Results.stacked(sells=pd.DataFrame())


@pytest.fixture
def nan_model(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """A model that decides one portfolio at a time and reports a metric that is not a number for P2."""
    model = types.ModuleType("nanny")

    def decide(portfolio: object, shared: object, params: object) -> trellis.Results:  # noqa: ARG001
        return grouped.Results(metrics={"allocated": math.nan if getattr(portfolio, "portfolio_id", None) == "P2" else 1.0})

    vars(model).update(Params=grouped.Params, Data=grouped.Data, Results=grouped.Results, decide=decide)
    monkeypatch.setitem(sys.modules, "nanny", model)
    return model


def test_a_metric_that_is_not_finite_rejects_its_portfolio_in_any_model(nan_model: types.ModuleType) -> None:
    loaded = read("nanny", nan_model)
    frames = {"portfolios": frame(grouped.PORTFOLIOS, *({"portfolio_id": p, "sleeve": "S1", "cash": 1.0} for p in ("P1", "P2")))}

    decided = decide_all(loaded, grouped.Params(), grouped.Data(frames, as_of_date=AS_OF), ["P1", "P2"], workers=1)

    assert [o.reasons for o in decided.outcomes] == [[], ["metric allocated is nan, not a finite number"]]
    assert (decided.plan, decided.group_outcomes) == (None, [])


# replay, research and the contract tests


def test_a_full_replay_groups_the_portfolios_afresh(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path)

    replayed = replay_run(snapshot(tmp_path, ran), Root.at(tmp_path / "snapshots"), params=params(tmp_path, solo=True))

    assert list(replayed.groups["group_id"]) == ["P1", "P2", "P3", "P4"]
    assert bought(replayed) == {"P1": 60_000.0, "P2": 90_000.0, "P3": 50_000.0, "P4": 30_000.0}


def test_a_model_that_decides_one_portfolio_at_a_time_saves_no_plan_and_no_groups(tmp_path: Path) -> None:
    root = Root.at(tmp_path / "snapshots")
    held = frame(POSITIONS, {"portfolio_id": "P1", "item_id": "A", "amount": 1.0})
    ran = run_model(
        loader(Rows({POSITIONS: held, ITEMS: frame(ITEMS, {"item_id": "A", "score": 1.0})})), root, models.load("toys.basic"), params(tmp_path), as_of_date=AS_OF, portfolio_ids=["P1"], clock=Clock()
    )

    assert read_info(root / str(ran.run_id)).plan is None
    saved = read_results(root / str(ran.run_id))
    assert (saved.groups, saved.group_metrics) == (None, None)
    assert not (root / str(ran.run_id) / "groups.parquet").exists()
    assert ran.groups.empty
    assert "group" not in ran.summary()


def test_the_replay_command_replays_every_portfolio_and_takes_no_subset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))
    ran = run_grouped(tmp_path)

    saved = str(tmp_path / "snapshots" / str(ran.run_id))

    assert main(["replay", saved]) == 0
    for subset in (["--groups", "S2"], ["--portfolios", "P3"]):
        with pytest.raises(SystemExit) as stopped:
            main(["replay", saved, *subset])
        assert stopped.value.code == 2


def test_a_sweep_gives_each_portfolios_group_and_its_groups_metrics(tmp_path: Path) -> None:
    ran = run_grouped(tmp_path)

    swept = sweep(open_snapshot(snapshot(tmp_path, ran)), [("sleeves", {}), ("solo", {"solo": True})])

    assert list(swept.columns) == ["variant", "portfolio_id", "group_id", "accepted", "seconds", "allocated", "group.objective", "group.utilization", "reasons"]
    assert swept.loc[swept["variant"] == "sleeves", "group_id"].tolist() == ["S1", "S1", "S2", "S2"]
    assert swept.loc[swept["variant"] == "solo", "group_id"].tolist() == ["P1", "P2", "P3", "P4"]  # its plan reads the params


def test_regress_finds_no_change_in_a_model_that_decides_together(tmp_path: Path) -> None:
    run_grouped(tmp_path)

    assert regress(GROUPED, Root.at(tmp_path / "snapshots")).empty


def test_describe_says_the_model_decides_together_and_what_each_group_reports() -> None:
    described = describe(GROUPED)

    assert described["decide"] == ["decide_group"]
    assert described["hooks"] == ["prepare_shared", "prepare_portfolio", "plan"]
    group_metrics = described["group_metrics"]
    assert isinstance(group_metrics, dict)
    assert set(group_metrics["properties"]) == {"objective", "utilization"}  # ty: ignore[invalid-argument-type]
    assert describe(POOLED)["decide"] == ["decide_group"]


def test_the_contract_tests_require_each_groups_required_metrics_and_no_other() -> None:
    def group(**metrics: float) -> GroupOutcome:
        return GroupOutcome("S1", ["P1"], metrics, [], 0.0)

    check_group_metrics(GROUPED, [group(utilization=1.0)])  # objective may be None, and so left out
    with pytest.raises(ContractError, match=r"does not report the metrics its GroupMetrics requires: \['utilization'\]"):
        check_group_metrics(GROUPED, [group(objective=1.0)])
    with pytest.raises(ContractError, match=r"reports metrics its GroupMetrics does not declare: \['gap'\]"):
        check_group_metrics(GROUPED, [group(utilization=1.0, gap=0.0)])
    with pytest.raises(ContractError, match="does not declare"):
        check_group_metrics(POOLED, [group(utilization=1.0)])  # it declares none


def _no_arg_decide(portfolio: float, shared: object, params: object, arg: None) -> trellis.Results:  # noqa: ARG001
    assert arg is None
    return trellis.Results()


def test_group_decide_each_without_state_or_each_passes_none() -> None:
    group = testing.group(portfolios={"P1": 1.0, "P2": 2.0})

    decisions = group.decide_each(_no_arg_decide)

    assert decisions.portfolios is not None
    assert set(decisions.portfolios) == {"P1", "P2"}
