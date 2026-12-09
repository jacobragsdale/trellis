"""A toy model for the core's tests of a run stopped while it decides: `toys.basic`, whose `decide` sleeps for as long as
its params say, in a worker process."""

import time

from pydantic import Field
from toys.basic import Data, Results
from toys.basic import Params as BasicParams
from toys.basic import decide as decide_now

import trellis

__all__ = ["Data", "Params", "Results", "decide"]


class Params(trellis.Params):
    seconds: float = Field(default=60.0)
    """How long each portfolio's decision takes."""


def decide(portfolio: Data, shared: Data, params: Params) -> Results:
    time.sleep(params.seconds)
    return decide_now(portfolio, shared, BasicParams())
