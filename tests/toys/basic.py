"""A toy model for the core's tests: it returns one row of a table `picks` for every portfolio, and fails, or rejects,
the portfolios its params name."""

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Position(trellis.Row):
    portfolio_id: Id
    item_id: Id
    amount: float


class Item(trellis.Row):
    item_id: Id
    score: float


POSITIONS = trellis.Dataset("positions", Position, source="mssql", query="positions.sql", key=("portfolio_id", "item_id"), per="portfolio_id")
ITEMS = trellis.Dataset("items", Item, source="oracle", query="items.sql", key=("item_id",))


class Params(trellis.Params):
    pick: str = "A"
    fail: list[str] = Field(default_factory=list)
    """Portfolios whose decision raises."""
    reject: list[str] = Field(default_factory=list)
    """Portfolios whose results carry a reason."""


class Data(trellis.Datasets):
    positions = POSITIONS
    items = ITEMS


class Pick(trellis.Row):
    item_id: Id
    amount: float


class Results(trellis.Results):
    picks = trellis.Table(Pick, key=("item_id",))


class Metrics(trellis.Metrics):
    positions: float
    """How many positions the portfolio holds."""


def decide(portfolio: Data, shared: Data, params: Params) -> Results:  # noqa: ARG001
    if portfolio.portfolio_id in params.fail:
        msg = f"cannot decide {portfolio.portfolio_id}"
        raise ValueError(msg)
    reasons = ["the params reject it"] if portfolio.portfolio_id in params.reject else []
    picks = pd.DataFrame({"item_id": [params.pick], "amount": [1000.0]})
    return Results(picks=picks, metrics=Metrics(positions=len(portfolio.positions)), reasons=reasons)
