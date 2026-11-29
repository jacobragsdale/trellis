"""A toy model for the core's tests of a model that lists its portfolios, in `listed.csv` beside it: it returns one
row of `picks` for each portfolio it decides."""

from pathlib import Path

import pandas as pd

import trellis
from trellis.schema import Id


class Listed(trellis.Row):
    portfolio_id: Id


class Params(trellis.Params):
    pass


class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Listed, source="file", query=Path(__file__).with_name("listed.csv"), key=("portfolio_id",))


class Pick(trellis.Row):
    item_id: Id


class Results(trellis.Results):
    picks = trellis.Table(Pick, key=("item_id",))


def decide(portfolio: Data, market: Data, params: Params) -> Results:  # noqa: ARG001
    return Results(picks=pd.DataFrame({"item_id": ["A"]}))
