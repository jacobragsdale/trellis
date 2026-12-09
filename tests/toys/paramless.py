"""A toy model for the core's tests: `toys.basic`'s data and tables, and no `Params`: it picks `A` for every portfolio."""

import pandas as pd
from toys.basic import Data, Results

import trellis


def decide(portfolio: Data, shared: Data, params: trellis.Params) -> Results:  # noqa: ARG001
    return Results(picks=pd.DataFrame({"item_id": ["A"], "amount": [1.0]}))
