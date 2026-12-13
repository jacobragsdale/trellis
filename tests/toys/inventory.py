"""Small allocation model with explicit order and failure injection for state tests."""

import time
from dataclasses import dataclass
from typing import Annotated

import pandas as pd
from pydantic import AfterValidator, Field

import trellis


def _units(packs: int) -> int:
    return packs * 10


class Listing(trellis.Row):
    portfolio_id: str
    requested: Annotated[int, AfterValidator(_units)]


class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Listing, source="file", query="portfolio.csv", key=("portfolio_id",))


class Params(trellis.Params):
    supply: int = 100
    shape: str = "series"
    fault: str = ""
    skip: list[str] = Field(default_factory=list)


class Order(trellis.Row):
    item_id: str
    quantity: Annotated[int, Field(ge=0), AfterValidator(_units)]


class Results(trellis.Results):
    orders = trellis.Table(Order, key=("item_id",))


@dataclass(frozen=True)
class State:
    left: int
    seen: tuple[str, ...] = ()
    count: int = 0


def plan(data: Data, inputs: Data, params: Params) -> trellis.Plan:  # noqa: ARG001
    ids = sorted(data.portfolio_ids or [])
    if params.shape == "nested":
        return trellis.Plan.series(["A", trellis.Plan.parallel([trellis.Plan.series(["B", "C"]), "D"]), trellis.Plan.group("B", ["F", "E"]), "G"])
    if params.shape == "chains":
        return trellis.Plan.chains([ids[:2], ids[2:]])
    if params.shape == "parallel":
        return trellis.Plan.parallel(ids)
    if params.shape == "groups":
        return trellis.Plan.groups({"one": ids[:2], "two": ids[2:]})
    return trellis.Plan.series(ids)


def initial_state(inputs: Data, params: Params) -> State:  # noqa: ARG001
    return State(params.supply)


def prepare_portfolio(data: Data, inputs: Data, params: Params) -> tuple[str, int]:  # noqa: ARG001
    if data.portfolio_id in params.skip:
        msg = "unready"
        raise trellis.Reject(msg)
    return str(data.portfolio_id), int(data.portfolios.requested.iloc[0])


def solve(portfolio: tuple[str, int], inputs: Data, params: Params, *, state: State) -> Results:  # noqa: ARG001
    pid, request = portfolio
    if params.shape == "nested" and pid == "B":
        time.sleep(0.03)
    fault = params.fault if pid == "B" else ""
    if fault == "reject":
        msg = "infeasible"
        raise trellis.Reject(msg)
    if fault == "exception":
        msg = "failed"
        raise ArithmeticError(msg)
    amount = min(state.left, request) // 10
    orders = pd.DataFrame({"item_id": ["X"], "quantity": [-1 if fault == "invalid" else amount]}) if amount else Results.orders.empty()
    if fault == "duplicate":
        orders = pd.concat([orders, orders])
    return Results(orders=orders, metrics={"before": state.left, "count": float("nan") if fault == "nan" else 1}, reasons=["rejected"] if fault == "reason" else [])


def solve_group(group: trellis.Group[Data, tuple[str, int]], inputs: Data, params: Params, *, state: State) -> trellis.Decisions:
    if params.fault == "legacy":
        _ = group.earlier  # ty: ignore[missing-attribute] -- the removed spelling must fail at runtime
    members = {pid: solve(group.portfolios[pid], inputs, params, state=state) for pid in reversed(group.portfolio_ids)}
    if params.fault == "stacked":
        return Results.stacked(
            orders=pd.concat([result.orders.assign(portfolio_id=pid) for pid, result in members.items()]),
            metrics=pd.DataFrame([{"portfolio_id": pid, **result.metrics} for pid, result in members.items()]),
            reasons={"F": "held"},
        )
    return trellis.Decisions(members, reasons=["whole group"] if params.fault == "whole" else [])


def next_state(results: Results, inputs: Data, params: Params, *, state: State, portfolio_id: str) -> State:  # noqa: ARG001
    if portfolio_id == "A" and params.fault == "fatal":
        msg = "broken update"
        raise trellis.Reject(msg)
    if "portfolio_id" in results.orders or len(results.orders.columns) != 2:
        msg = "invalid table"
        raise ValueError(msg)
    left = state.left - int(results.orders.quantity.sum())
    if left < 0:
        msg = f"item X overbooked by {-left}"
        raise ValueError(msg)
    return State(left, (*state.seen, portfolio_id), state.count + int(results.metrics["count"]))
