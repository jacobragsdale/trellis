"""The model: splits each portfolio's budget across its best-scoring items, in proportion to their scores. This file
is its table of contents: the params it takes, the data it reads, the tables and numbers it returns, what its runs
send where, who owns it and when it runs, and its hooks. The README beside it states what it does.

To add a param, add a field to `Params`, with a docstring under it. To read a new dataset, declare it in `datasets/`
and add it to `Data`. To return another table, declare its row model here and add a `Table` to `Results`."""

from dataclasses import dataclass
from typing import Annotated

import pandas as pd
import trellis
from pydantic import Field
from trellis import Id, Output, Table

from trellis.example import outputs
from trellis.example.datasets.portfolios import PORTFOLIOS
from trellis.example.datasets.positions import POSITIONS
from trellis.example.datasets.scores import SCORES


class Params(trellis.Params):
    top: Annotated[int, Field(ge=1)] = 3
    """How many of a portfolio's items share its budget: those that score best."""
    min_score: Annotated[float, Field(ge=0)] = 0.0
    """The least an item must score to share the budget."""


class Data(trellis.Datasets):
    portfolios = PORTFOLIOS
    positions = POSITIONS
    scores = SCORES.given(item_ids=positions["item_id"])


class Target(trellis.Row):
    """What one item of a portfolio gets."""

    item_id: Id
    amount: float
    """The part of the portfolio's budget the item gets, in the portfolio's units."""


class Results(trellis.Results):
    targets = Table(Target, key=("item_id",))


class Outputs(trellis.Outputs):
    targets = Output(outputs.targets, to="targets_file")


Meta = trellis.Meta(
    owner=trellis.Owner(team="Contoso Quant", primary="quant@contoso.com", slack="#contoso-quant-alerts"),
    runbook="A failed run changed nothing downstream: rerun it once its data has landed.",
    schedule="30 6 * * 1-5",
)
"""Who owns the model, and when a scheduler runs it: `trellis manifest` and `trellis describe` read it."""


class Metrics(trellis.Metrics):
    items: float
    """How many items share the budget."""
    allocated: float
    """How much of the budget is allocated, in the portfolio's units."""


@dataclass(frozen=True)
class RunInputs:
    """Fixed inputs prepared once for every portfolio in the run."""

    scores: pd.Series
    """Every item's score, by its id."""


@dataclass(frozen=True)
class Portfolio:
    """What the model receives to solve one portfolio."""

    portfolio_id: str
    budget: float
    candidates: pd.DataFrame
    """A row per item the portfolio holds that has a score: `item_id` and `score`."""


def prepare_run(data: Data, params: Params) -> RunInputs:
    return RunInputs(scores=data.scores.set_index("item_id")["score"])


def prepare_portfolio(data: Data, inputs: RunInputs, params: Params) -> Portfolio:
    [budget] = data.portfolios["budget"]  # the portfolio's own row of the listing
    items = data.positions["item_id"].drop_duplicates()
    candidates = pd.DataFrame({"item_id": items, "score": items.map(inputs.scores)}).dropna(subset=["score"])
    return Portfolio(portfolio_id=str(data.portfolio_id), budget=float(budget), candidates=candidates.reset_index(drop=True))


def solve(portfolio: Portfolio, inputs: RunInputs, params: Params) -> Results:
    eligible = portfolio.candidates[portfolio.candidates["score"] >= params.min_score]
    if eligible.empty:
        return Results(reasons=[f"no item scores at least {params.min_score}"])
    chosen = eligible.sort_values(["score", "item_id"], ascending=[False, True]).head(params.top)
    amounts = portfolio.budget * chosen["score"] / chosen["score"].sum()
    targets = pd.DataFrame({"item_id": chosen["item_id"], "amount": amounts})
    return Results(targets=targets, metrics=Metrics(items=len(targets), allocated=float(amounts.sum())))
