"""A toy model for the core's tests of table destinations: `toys.basic`, whose one output, `picks`, is its accepted
portfolios' picks with the run's `as_of_date`, to the destination `ledger`."""

import pandas as pd
from toys.basic import Data, Metrics, Params, Results, decide

import trellis

__all__ = ["Data", "Metrics", "Outputs", "Params", "Results", "decide"]


def picks(run: trellis.Run) -> pd.DataFrame:
    assert run.data.as_of_date is not None  # a model's run always has its date
    return run.tables.picks.assign(as_of_date=pd.Timestamp(run.data.as_of_date))


class Outputs(trellis.Outputs):
    picks = trellis.Output(picks, to="ledger")
