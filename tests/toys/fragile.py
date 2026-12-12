"""A toy model for the core's tests of a run that fails while solving: `toys.basic`, whose `prepare_run` raises when
its params say so, after the run's data has loaded and been saved."""

from pydantic import Field
from toys.basic import Data, Results, solve

import trellis

__all__ = ["Data", "Params", "Results", "prepare_run", "solve"]


class Params(trellis.Params):
    pick: str = "A"
    fail: list[str] = Field(default_factory=list)
    reject: list[str] = Field(default_factory=list)
    explode: bool = False
    """Whether `prepare_run` raises, which fails the whole run."""


def prepare_run(data: Data, params: Params) -> Data:
    if params.explode:
        msg = "the shared state cannot be built"
        raise RuntimeError(msg)
    return data
