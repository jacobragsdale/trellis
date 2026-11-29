"""A toy model for the core's tests of a run that fails while deciding: `toys.basic`, whose `prepare_shared` raises when
its params say so, after the run's data has loaded and been saved."""

from pydantic import Field
from toys.basic import Data, Results, decide

import trellis

__all__ = ["Data", "Params", "Results", "decide", "prepare_shared"]


class Params(trellis.Params):
    pick: str = "A"
    fail: list[str] = Field(default_factory=list)
    reject: list[str] = Field(default_factory=list)
    explode: bool = False
    """Whether `prepare_shared` raises, which fails the whole run."""


def prepare_shared(data: Data, params: Params) -> Data:
    if params.explode:
        msg = "the shared state cannot be built"
        raise RuntimeError(msg)
    return data
