"""A toy model for the core's tests of a run stopped while it solves: `toys.basic`, whose `solve` sleeps for as long as
its params say, in a worker process."""

import time

from pydantic import Field
from toys.basic import Data, Results
from toys.basic import Params as BasicParams
from toys.basic import solve as solve_now

import trellis

__all__ = ["Data", "Params", "Results", "solve"]


class Params(trellis.Params):
    seconds: float = Field(default=60.0)
    """How long each portfolio's decision takes."""


def solve(portfolio: Data, shared: Data, params: Params) -> Results:
    time.sleep(params.seconds)
    return solve_now(portfolio, shared, BasicParams())
