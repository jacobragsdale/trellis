"""Sequential model state, worker boundaries, reconstruction and model contract tests."""

import json
import socket
from dataclasses import replace
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import Annotated, Never

import numpy as np
import pandas as pd
import pytest
from fi_core.storage import Root
from pydantic import AfterValidator, Field
from toys import inventory as inv

import trellis
from trellis import models, research, testing
from trellis.errors import ContractError
from trellis.runs import open_snapshot, replay_run
from trellis.snapshots import read_info
from trellis.solving import plan_portfolios

MODEL = models.load("toys.inventory")


def fixture(folder: Path, requests: dict[str, int], **params: object) -> Path:
    path = folder / "fixture"
    path.mkdir()
    (path / "fixture.json").write_text('{"as_of_date":"2026-10-16"}')
    pd.DataFrame({"portfolio_id": list(requests), "requested": list(requests.values())}).to_csv(path / "portfolios.csv", index=False)
    (folder / "params.json").write_text(json.dumps(params))
    return path


def run(folder: Path, requests: dict[str, int], *, workers: int = 1, **params: object) -> trellis.Run:
    return trellis.run(inv, params=params, data=fixture(folder, requests, **params), workers=workers, snapshots=folder, env_file=None)


def inspect_state(folder: Path, ran: trellis.Run, pid: str) -> object:
    return trellis.state_before(inv, str(ran.run_id), portfolio_id=pid, snapshots=folder, env_file=None)


@pytest.mark.parametrize("fault", ["reject", "exception", "duplicate", "invalid", "nan", "reason"])
def test_only_checked_acceptances_consume_supply_and_empty_acceptances_count(tmp_path: Path, fault: str) -> None:
    ran = run(tmp_path, {"A": 6, "B": 2, "C": 0, "D": 4}, fault=fault)
    assert ran.tables.orders.quantity.tolist() == [60, 40]
    assert ran.status.set_index("portfolio_id")["status"].to_dict() == {"A": "accepted", "B": "rejected", "C": "accepted", "D": "accepted"}
    assert inspect_state(tmp_path, ran, "D") == inv.State(40, ("A", "C"), 2)
    assert [o.metrics.get("before") for o in ran.outcomes if o.accepted] == [100, 40, 40]
    testing.check_state(MODEL, tmp_path / "fixture", tmp_path / "params.json")


@pytest.mark.parametrize(("fault", "skip", "members"), [("", [], "FE"), ("whole", [], ""), ("stacked", [], "E"), ("", ["F"], "E"), ("", ["E", "F"], "")])
def test_groups_and_branches_use_plan_order_and_one_common_prefix(tmp_path: Path, fault: str, skip: list[str], members: str) -> None:
    ran = run(tmp_path, dict.fromkeys("GFEDCBA", 1), shape="nested", fault=fault, skip=skip, workers=2)
    expected = {"A": "", "B": "A", "C": "AB", "D": "A", "F": "ABCD", "E": "ABCD", "G": "ABCD" + members}
    for o in ran.outcomes:
        prefix = expected[o.portfolio_id]
        before = 100 - 10 * len(prefix)
        if o.accepted:
            assert o.metrics["before"] == before
        assert inspect_state(tmp_path, ran, o.portfolio_id) == inv.State(before, tuple(prefix), len(prefix))
    assert trellis.state_before(inv, str(ran.run_id), group_id="B", snapshots=tmp_path, env_file=None) == inv.State(60, tuple("ABCD"), 4)
    testing.check_state(MODEL, tmp_path / "fixture", tmp_path / "params.json")
    replay = replay_run(Root.at(tmp_path) / str(ran.run_id), Root.at(tmp_path))
    pd.testing.assert_frame_equal(replay.status.drop(columns="seconds"), ran.status.drop(columns="seconds"))
    pd.testing.assert_frame_equal(replay.all.orders, ran.all.orders)


@pytest.mark.parametrize(
    ("shape", "fault", "error"),
    [("parallel", "", r"next_state for B at a parallel join.*X overbooked"), ("chains", "fatal", "next_state for A.*Reject.*in solve"), ("groups", "legacy", r"group\.earlier was removed")],
)
@pytest.mark.parametrize("workers", [1, 2])
def test_fatal_state_errors_leave_only_loaded_snapshot(tmp_path: Path, shape: str, fault: str, error: str, workers: int) -> None:
    with pytest.raises(ContractError, match=error):
        run(tmp_path, {"A": 8, "B": 8, "C": 0, "D": 0}, shape=shape, fault=fault, workers=workers)
    [saved] = tmp_path.glob("*/run.json")
    assert read_info(Root.at(saved.parent)).state == "loaded"
    assert not (saved.parent / "outputs").exists()
    with pytest.raises(ValueError, match="completed solve"):
        trellis.state_before(inv, saved.parent.name, portfolio_id="A", snapshots=tmp_path, env_file=None)


def test_inspection_never_solves_or_plans_and_refuses_incomplete_data(tmp_path: Path) -> None:
    ran = run(tmp_path, {"A": 6, "B": 3})

    def fail(*_: object, **_kwargs: object) -> Never:
        pytest.fail("unexpected hook")

    no_solve = replace(MODEL, plan=fail, solve=fail, prepare_portfolio=fail)
    rid = str(ran.run_id)
    assert trellis.state_before(no_solve, rid, portfolio_id="B", snapshots=tmp_path, env_file=None) == inv.State(40, ("A",), 1)
    with pytest.raises(ValueError, match="exactly one"):
        trellis.state_before(inv, rid, portfolio_id="B", group_id="B")
    with pytest.raises(ValueError, match="exactly one"):
        trellis.state_before(inv, rid)
    with pytest.raises(ValueError, match="outside"):
        inspect_state(tmp_path, ran, "Z")
    file = tmp_path / rid / "run.json"
    info = json.loads(file.read_text())
    assert info["state_contract_version"] == 1
    blotter = {"blotter_id": rid, "approver": "reviewer", "approved_at": info["finished_at"], "content_hash": "abc", "sources": {"A": rid}}
    for key, value, match in [("blotter", blotter, "blotter"), ("state_contract_version", None, "version"), ("state_contract_version", 77, "version"), ("plan", None, "saved plan")]:
        file.write_text(json.dumps({**info, key: value}))
        with pytest.raises(ValueError, match=match):
            inspect_state(tmp_path, ran, "B")
    file.write_text(json.dumps(info))
    (tmp_path / rid / "results/orders.parquet").unlink()
    with pytest.raises(ValueError, match="Missing saved result"):
        inspect_state(tmp_path, ran, "B")


def test_sweep_variants_and_subset_start_fresh(tmp_path: Path) -> None:
    ran = run(tmp_path, {"A": 6, "B": 4})
    saved = open_snapshot(Root.at(tmp_path) / str(ran.run_id))
    swept = research.sweep(saved, [("lo", {"supply": 60}), ("hi", {"supply": 120})], workers=2)
    assert swept.before.tolist() == [60, 0, 120, 60]
    subset = trellis.run(inv, data=str(ran.run_id), portfolios=["B"], snapshots=tmp_path, params={}, env_file=None)
    assert inspect_state(tmp_path, subset, "B") == inv.State(100)


def test_plan_and_empty_listing_skip_state_and_terminal_update_is_checked(tmp_path: Path) -> None:
    data = trellis.load(inv, data=fixture(tmp_path, {"A": 3}), env_file=None)

    def forbidden(*_: object, **_kwargs: object) -> None:
        socket.getaddrinfo("contoso.invalid", 80)

    model = replace(MODEL, initial_state=forbidden)
    assert plan_portfolios(model, inv.Params(), data, ["A"]).plan is not None
    assert not trellis.solve(model, data, {}, portfolios=["Z"]).ok
    for hook in ("initial_state", "next_state"):
        with pytest.raises(ContractError, match=f"{hook}.*blocked I/O"):
            trellis.solve(replace(MODEL, **{hook: forbidden}), data, {})
    with pytest.raises(ContractError, match="initial_state returned None"):
        trellis.solve(replace(MODEL, initial_state=lambda *_: None), data, {})
    with pytest.raises(ContractError, match="next_state for A returned int"):
        trellis.solve(replace(MODEL, next_state=lambda *_, **_kw: 0), data, {})


@pytest.mark.parametrize(
    ("key", "hook", "message"),
    [
        ("plan", None, "Add plan"),
        ("next_state", None, "Add next_state"),
        ("initial_state", None, "Add initial_state"),
        ("solve", lambda *_: None, "keyword-only state"),
        ("solve", lambda *_, state=None: state, "keyword-only state"),
        ("solve_group", lambda *_, **kw: kw, "keyword-only state"),
        ("next_state", lambda *_, state, **kw: (state, kw), "keyword-only portfolio_id"),
        ("plan", lambda *_, state: state, "cannot take state"),
    ],
)
def test_partial_state_contract_is_refused(key: str, hook: object, message: str) -> None:
    module = ModuleType("bad")
    vars(module).update(vars(inv))
    setattr(module, key, hook)
    with pytest.raises(TypeError, match=message):
        models.read("bad", module)


@pytest.mark.parametrize("mutate", ["state", "inputs", "params", "results"])
def test_contract_detects_nested_mutation_even_on_rejection(tmp_path: Path, mutate: str) -> None:
    path = fixture(tmp_path, {"A": 1, "B": 2})

    def initial(*_: object) -> dict[str, object]:
        return {"values": [np.array([np.nan, 1.0])]}

    def solve(portfolio: object, inputs: inv.Data, params: inv.Params, *, state: dict[str, list[np.ndarray]]) -> inv.Results:  # noqa: ARG001
        if mutate == "state":
            state["values"][0][1] = 7
        if mutate == "params":
            params.skip.append("X")
        if mutate == "inputs":
            inputs.portfolios.index = pd.Index([3, 4])
        if mutate != "results":
            msg = "held"
            raise trellis.Reject(msg)
        return inv.Results()

    def update(results: inv.Results, *_: object, state: object, **_kw: object) -> object:
        results.metrics["changed"] = 2
        return state

    changed = replace(MODEL, initial_state=initial, solve=solve, next_state=update)
    with pytest.raises(testing.ContractError, match="changed"):
        testing.check_state(changed, path, tmp_path / "params.json")


def test_flat_series_makes_one_update_per_acceptance_including_the_last(tmp_path: Path) -> None:
    requests = dict.fromkeys("ABCD", 1)
    data = trellis.load(inv, data=fixture(tmp_path, requests), env_file=None)
    seen = []

    def update(results: inv.Results, inputs: inv.Data, params: inv.Params, *, state: inv.State, portfolio_id: str) -> inv.State:
        seen.append((portfolio_id, state.left))
        return inv.next_state(results, inputs, params, state=state, portfolio_id=portfolio_id)

    model = replace(MODEL, next_state=update)
    for _ in range(2):
        trellis.solve(model, data, {"fault": "reason"})
    assert seen == [("A", 100), ("C", 90), ("D", 80)] * 2
    description = research.describe(MODEL)
    assert description["uses_state"] is True
    assert "takes_earlier" not in description
    hooks = description["hooks"]
    assert isinstance(hooks, list)
    assert "initial_state" in hooks
    assert "next_state" in hooks


def test_old_state_retained_by_a_model_cannot_be_mutated_during_a_later_step(tmp_path: Path) -> None:
    path = fixture(tmp_path, {"A": 1, "B": 1})
    old: list[dict[str, list[int]]] = []

    def solve(*_: object, state: dict[str, list[int]]) -> inv.Results:
        if old:
            old[0]["balances"].append(9)
        old.append(state)
        return inv.Results()

    def update(*_: object, **_kwargs: object) -> dict[str, list[int]]:
        return {"balances": []}

    model = replace(MODEL, initial_state=update, next_state=update, solve=solve)
    with pytest.raises(testing.ContractError, match=r"solve for B changed state from .*initial_state"):
        testing.check_state(model, path, tmp_path / "params.json")


def test_state_on_a_worker_task_must_serialize_and_a_transfer_failure_stops_the_run(tmp_path: Path) -> None:
    path = fixture(tmp_path, {"A": 1, "B": 1}, shape="parallel")
    model = replace(MODEL, initial_state=lambda *_: lambda: 1)
    with pytest.raises(testing.ContractError, match=r"initial_state.*does not pickle"):
        testing.check_state(model, path, tmp_path / "params.json")
    with pytest.raises(ContractError, match="failed to transfer state"):
        trellis.run(model, data=path, params={"shape": "parallel"}, snapshots=tmp_path, workers=2, env_file=None)


class PlainInputs:
    def __init__(self, supply: int) -> None:
        self.supply = supply


class PortfolioBase:
    __slots__ = ("pid",)


class PlainPortfolio(PortfolioBase):
    # The parent slot remains unset even though the portfolio has a pid.
    __slots__ = ("pid",)

    def __init__(self, pid: str) -> None:
        self.pid = pid


@pytest.mark.parametrize("change", ["none", "inputs", "portfolio"])
def test_plain_classes_are_compared_by_fields_including_slots(tmp_path: Path, change: str) -> None:
    path = fixture(tmp_path, {"A": 1, "B": 2})

    def solve(portfolio: PlainPortfolio, inputs: PlainInputs, _params: inv.Params, *, state: inv.State) -> inv.Results:
        if change == "portfolio":
            portfolio.pid = "other"
        if change == "inputs":
            inputs.supply = 7
        return inv.Results(metrics={"count": 1, "before": state.left})

    model = replace(MODEL, prepare_run=lambda _data, params: PlainInputs(params.supply), prepare_portfolio=lambda data, *_: PlainPortfolio(str(data.portfolio_id)), solve=solve)
    if change == "none":
        testing.check_state(model, path, tmp_path / "params.json")
    else:
        with pytest.raises(testing.ContractError, match="changed an argument"):
            testing.check_state(model, path, tmp_path / "params.json")


class WithSets(inv.Params):
    allowed: frozenset[str] = frozenset("ABCDEF")
    blocks: list[set[str]] = Field(default_factory=lambda: [set("ABC")])


class ConvertSupply(inv.Params):
    supply: Annotated[int, AfterValidator(lambda n: n * 10)] = 100


def test_restored_params_allow_reordered_sets_but_refuse_repeated_unit_conversions(tmp_path: Path) -> None:
    path = fixture(tmp_path, {"A": 1, "B": 2})
    for params in (WithSets, ConvertSupply):
        model = replace(MODEL, params=params)
        ran = trellis.run(model, params={"supply": 10}, data=path, snapshots=tmp_path, env_file=None)
        rid = str(ran.run_id)
        if params is WithSets:
            file = tmp_path / rid / "run.json"
            info = json.loads(file.read_text())
            info["params"]["allowed"].reverse()
            info["params"]["blocks"][0].reverse()
            file.write_text(json.dumps(info))
            assert trellis.state_before(model, rid, portfolio_id="B", snapshots=tmp_path, env_file=None) == inv.State(0, ("A",), 1)
        else:
            with pytest.raises(ValueError, match="Saved params changed"):
                trellis.state_before(model, rid, portfolio_id="B", snapshots=tmp_path, env_file=None)


def test_plan_predecessors_match_an_equivalent_leaf() -> None:
    plan = trellis.Plan.series(["A", trellis.Plan.parallel(["B", "C"]), "D"])
    assert [p.id for p in plan.predecessors(trellis.Plan("portfolio", "D"))] == ["A", "B", "C"]


def test_state_type_name_alone_does_not_activate_hooks() -> None:
    class State(Enum):
        UNKNOWN = "unknown"

    module = ModuleType("ordinary")
    vars(module).update(Data=inv.Data, Results=inv.Results, State=State, solve=lambda *_: inv.Results())
    assert not models.read("ordinary", module).uses_state


def test_group_builders_and_callbacks_reject_retired_keywords() -> None:
    with pytest.raises(TypeError, match="shared"):
        testing.group(portfolios={"A": 1}, shared=1)  # ty: ignore[unknown-argument] -- removed keyword
    with pytest.raises(TypeError, match="earlier"):
        testing.group(portfolios={"A": 1}, earlier=None)  # ty: ignore[unknown-argument] -- removed keyword
    group = testing.group(portfolios={"A": 1}, inputs=1)
    with pytest.raises(TypeError, match="state"):
        group.map_portfolios(inv.solve, state=1)  # ty: ignore[no-matching-overload] -- removed keyword
    with pytest.raises(TypeError, match="state"):
        group.solve_each(inv.solve, state=1)  # ty: ignore[no-matching-overload] -- removed keyword
