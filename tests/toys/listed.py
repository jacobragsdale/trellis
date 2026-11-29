"""A toy model for the core's tests of a model that lists its portfolios, in `listed.csv` beside it: it buys 1,000 of
A in each portfolio it decides."""

from pathlib import Path

import trellis
from trellis.schema import Id


class Listed(trellis.Row):
    portfolio_id: Id


class Params(trellis.Params):
    pass


class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Listed, source="file", query=Path(__file__).with_name("listed.csv"), key=("portfolio_id",))


def decide(portfolio: Data, market: Data, params: Params) -> trellis.Decision:  # noqa: ARG001
    return trellis.Decision(buy={"A": 1000.0})
