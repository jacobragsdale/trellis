"""A toy model for the core's tests of parallelism inside a group: a top-down allocation, which asks each portfolio what
it wants with `group.map_portfolios`, splits the supply in proportion, then solves each portfolio alone with
`group.solve_each`. It has no `prepare_portfolio`, so each portfolio is its slice of the data. Its params make a
portfolio's solve raise, reject it, or kill its worker."""

import multiprocessing
import os
from pathlib import Path

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Listed(trellis.Row):
    portfolio_id: Id
    sleeve: Id
    cash: float


PORTFOLIOS = trellis.Dataset("portfolios", Listed, source="mssql", query="allocated.sql", key=("portfolio_id",))


class Params(trellis.Params):
    supply: float = 100_000.0
    """What each group splits."""
    by_sleeve: bool = False
    """A group per sleeve, at once, rather than one group of every portfolio."""
    fail: list[str] = Field(default_factory=list)
    """Portfolios whose solve raises."""
    refuse: list[str] = Field(default_factory=list)
    """Portfolios whose solve raises `trellis.Reject`."""
    closure: bool = False
    """Whether `solve_group` passes `solve_each` a function defined inside it, which no worker can import."""
    die: list[str] = Field(default_factory=list)
    """Portfolios whose solve kills its worker process."""
    die_once: str | None = None
    """A file: those of `die` die only until it exists, and make it, so a retry solves."""


class Data(trellis.Datasets):
    portfolios = PORTFOLIOS


class Buy(trellis.Row):
    item_id: Id
    quantity: float


class Results(trellis.Results):
    buys = trellis.Table(Buy, key=("item_id",))


class GroupMetrics(trellis.Metrics):
    asked: float
    """What the group's portfolios asked for in all."""


def plan(data: Data, inputs: Data, params: Params) -> trellis.Plan:  # noqa: ARG001
    if not params.by_sleeve:
        return trellis.Plan.group("all", data.portfolio_ids or [])
    sleeves = data.portfolios.groupby("sleeve", sort=True)["portfolio_id"].agg(list)
    return trellis.Plan.groups({str(sleeve): list(members) for sleeve, members in sleeves.items()})


def asks(portfolio: Data, inputs: Data, params: Params, scale: float) -> float:  # noqa: ARG001
    """What a portfolio asks for: its cash, scaled."""
    return float(portfolio.portfolios["cash"].sum()) * scale


def solve_with_budget(portfolio: Data, inputs: Data, params: Params, budget: float) -> Results:  # noqa: ARG001
    """One portfolio's solve, given its share of the supply."""
    portfolio_id = str(portfolio.portfolio_id)
    if portfolio_id in params.die and not (params.die_once is not None and Path(params.die_once).exists()):
        if multiprocessing.parent_process() is None:
            msg = "a toy may only kill a worker process, not the tests'"
            raise RuntimeError(msg)
        if params.die_once is not None:
            Path(params.die_once).touch()
        os._exit(1)
    if portfolio_id in params.fail:
        msg = f"the solver crashed on {portfolio_id}"
        raise RuntimeError(msg)
    if portfolio_id in params.refuse:
        reason = f"{portfolio_id} is held back"
        raise trellis.Reject(reason)
    return Results(buys=pd.DataFrame({"item_id": ["NEW"], "quantity": [budget // 1000 * 1000]}))


def solve_group(group: trellis.Group[Data], inputs: Data, params: Params) -> trellis.Decisions:  # noqa: ARG001
    asked = group.map_portfolios(asks, common=1.0)
    total = sum(asked.values())
    budgets = {portfolio_id: params.supply * want / total if total else 0.0 for portfolio_id, want in asked.items()}
    if params.closure:

        def inner(portfolio: Data, inputs: Data, params: Params, budget: float) -> Results:
            return solve_with_budget(portfolio, inputs, params, budget)

        return group.solve_each(inner, each=budgets)
    return group.solve_each(solve_with_budget, each=budgets, metrics=GroupMetrics(asked=total))
