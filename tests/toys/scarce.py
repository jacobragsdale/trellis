"""A toy model for the core's tests of solving one at a time: portfolios compete for a new item, `NEW`, whose supply is scarce.
Each buys as much as its cash allows, from what the accepted portfolios before it left, largest cash first: its plan is
a series."""

from dataclasses import dataclass

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Budget(trellis.Row):
    portfolio_id: Id
    cash: float


BUDGETS = trellis.Dataset("budgets", Budget, source="mssql", query="budgets.sql", key=("portfolio_id",), per="portfolio_id")


class Params(trellis.Params):
    supply: float = 150_000.0
    reject: list[str] = Field(default_factory=list)
    """Portfolios whose results carry a reason, and so take nothing from those after them."""
    order: list[str] | None = None
    """The order portfolios solve in, as given; null: largest cash first."""


class Data(trellis.Datasets):
    budgets = BUDGETS


class Buy(trellis.Row):
    item_id: Id
    quantity: float


class Results(trellis.Results):
    buys = trellis.Table(Buy, key=("item_id",))


@dataclass(frozen=True)
class RunInputs:
    total: float


@dataclass(frozen=True)
class Portfolio:
    portfolio_id: str
    cash: float


def prepare_run(data: Data, params: Params) -> RunInputs:  # noqa: ARG001
    return RunInputs(params.supply)


def prepare_portfolio(data: Data, inputs: RunInputs, params: Params) -> Portfolio:  # noqa: ARG001
    return Portfolio(str(data.portfolio_id), float(data.budgets["cash"].sum()))


def plan(data: Data, inputs: RunInputs, params: Params) -> trellis.Plan:  # noqa: ARG001
    """Largest cash first, then by id."""
    if params.order is not None:
        return trellis.Plan.series(params.order)
    cash = data.budgets.groupby("portfolio_id")["cash"].sum().to_dict()
    return trellis.Plan.series(sorted(data.portfolio_ids or [], key=lambda portfolio_id: (-float(cash.get(portfolio_id, 0.0)), portfolio_id)))


def initial_state(inputs: RunInputs, params: Params) -> float:  # noqa: ARG001
    return inputs.total


def next_state(results: Results, inputs: RunInputs, params: Params, *, state: float, portfolio_id: str) -> float:  # noqa: ARG001
    return state - float(results.buys["quantity"].sum())


def solve(portfolio: Portfolio, inputs: RunInputs, params: Params, *, state: float) -> Results:  # noqa: ARG001
    quantity = min(portfolio.cash, state) // 1000 * 1000
    buys = pd.DataFrame({"item_id": ["NEW"], "quantity": [quantity]}) if quantity else pd.DataFrame({"item_id": [], "quantity": []})
    return Results(buys=buys, reasons=["the params reject it"] if portfolio.portfolio_id in params.reject else [])
