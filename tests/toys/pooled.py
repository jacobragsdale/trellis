"""A toy model for the core's tests of portfolios solved together in plain pandas: every portfolio's holding of an item
is scaled down so that, across portfolios, no item exceeds the pool's cap, in one call for the whole run, its one group,
`all`, returned as each portfolio's results. A portfolio with no scored positions is rejected; one whose positions are all zero
needs no target, and is accepted with none."""

from typing import Annotated

import pandas as pd
from pydantic import Field

import trellis
from trellis.schema import Id


class Managed(trellis.Row):
    portfolio_id: Id


class Position(trellis.Row):
    portfolio_id: Id
    item_id: Id
    amount: float


class Score(trellis.Row):
    item_id: Id
    score: float


PORTFOLIOS = trellis.Dataset("portfolios", Managed, source="mssql", query="managed.sql", key=("portfolio_id",))
POSITIONS = trellis.Dataset("positions", Position, source="mssql", query="holdings.sql", key=("portfolio_id", "item_id"), per="portfolio_id")
SCORES = trellis.Dataset("scores", Score, source="oracle", query="scores.sql", key=("item_id",), needs={"item_ids": list[str]})


class Params(trellis.Params):
    pool_cap: float = 100.0
    """The most of each item every portfolio together may hold."""
    negative: list[str] = Field(default_factory=list)
    """Portfolios given a negative target, which their row model refuses."""
    stranger: bool = False
    """Whether a target names a portfolio that is not being solved."""
    nan: list[str] = Field(default_factory=list)
    """Portfolios whose `allocated` metric is not a number."""


class Data(trellis.Datasets):
    portfolios = PORTFOLIOS
    positions = POSITIONS
    scores = SCORES.given(item_ids=positions["item_id"])


class Target(trellis.Row):
    item_id: Id
    amount: Annotated[float, Field(ge=0)]


class Results(trellis.Results):
    targets = trellis.Table(Target, key=("item_id",))


class Metrics(trellis.Metrics):
    allocated: float
    """Total amount allocated to the portfolio."""


def solve_group(group: trellis.Group[Data], inputs: Data, params: Params) -> trellis.Decisions:  # noqa: ARG001
    # `group.data` is sliced to the ready portfolios; `inputs` is the run's whole Data.
    ids = list(group.portfolio_ids)
    df = group.data.positions.merge(group.data.scores, on="item_id", how="inner")
    eligible = set(df["portfolio_id"])
    reasons = {portfolio_id: ["no scored positions"] for portfolio_id in ids if portfolio_id not in eligible}

    total = df.groupby("item_id")["amount"].transform("sum")
    scale = (params.pool_cap / total).clip(upper=1.0).fillna(0.0)
    targets = df[["portfolio_id", "item_id"]].assign(amount=df["amount"] * scale)
    targets = targets[targets["amount"] > 0]  # an item already at zero needs no target
    targets.loc[targets["portfolio_id"].isin(params.negative), "amount"] = -1.0
    if params.stranger:
        targets = pd.concat([targets, pd.DataFrame({"portfolio_id": ["STRANGER"], "item_id": ["A"], "amount": [1.0]})], ignore_index=True)

    results = {
        portfolio_id: Results(
            targets=targets.loc[targets["portfolio_id"] == portfolio_id, ["item_id", "amount"]],
            metrics={"allocated": float("nan") if portfolio_id in params.nan else float(targets.loc[targets["portfolio_id"] == portfolio_id, "amount"].sum())},
            reasons=reasons.get(portfolio_id, []),
        )
        for portfolio_id in {*ids, *targets["portfolio_id"]}
    }
    return trellis.Decisions(dict(sorted(results.items())))
