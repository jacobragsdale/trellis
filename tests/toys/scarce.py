"""A toy model for the core's tests of `reserve`: portfolios compete for a new item, `NEW`, whose supply is scarce. Each
buys as much as its cash allows, from what the portfolios before it left, largest cash first."""

from collections.abc import Mapping
from dataclasses import dataclass

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Budget(trellis.Row):
    portfolio_id: Id
    cash: float


BUDGETS = trellis.Dataset("budgets", Budget, source="mssql", query="budgets.sql", key=("portfolio_id",))


class Params(trellis.Params):
    supply: float = 150_000.0
    reject: list[str] = Field(default_factory=list)
    """Portfolios whose results carry a reason, and so reserve nothing."""
    order: list[str] | None = None
    """The order portfolios decide in, as given; null: largest cash first."""


class Data(trellis.Datasets):
    budgets = BUDGETS


class Buy(trellis.Row):
    item_id: Id
    quantity: float


class Results(trellis.Results):
    buys = trellis.Table(Buy, key=("item_id",))


@dataclass(frozen=True)
class Supply:
    left: float


@dataclass(frozen=True)
class Portfolio:
    portfolio_id: str
    cash: float


def prepare_market(data: Data, params: Params) -> Supply:  # noqa: ARG001
    return Supply(params.supply)


def prepare_portfolio(data: Data, market: Supply, params: Params) -> Portfolio:  # noqa: ARG001
    return Portfolio(str(data.portfolio_id), float(data.budgets["cash"].sum()))


def order(portfolios: Mapping[str, Portfolio], market: Supply, params: Params) -> list[str]:  # noqa: ARG001
    return params.order if params.order is not None else sorted(portfolios, key=lambda portfolio_id: (-portfolios[portfolio_id].cash, portfolio_id))


def decide(portfolio: Portfolio, market: Supply, params: Params) -> Results:
    quantity = min(portfolio.cash, market.left) // 1000 * 1000
    buys = pd.DataFrame({"item_id": ["NEW"], "quantity": [quantity]}) if quantity else pd.DataFrame({"item_id": [], "quantity": []})
    return Results(buys=buys, reasons=["the params reject it"] if portfolio.portfolio_id in params.reject else [])


def reserve(market: Supply, results: Results) -> Supply:
    return Supply(market.left - float(results.buys["quantity"].sum()))
