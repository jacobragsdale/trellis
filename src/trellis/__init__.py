"""trellis: one run loop for every portfolio model. A model is a module that declares its `Params` and `Data` and decides
each portfolio's trades in a pure `decide`; trellis loads the data, runs the model in parallel, rounds and checks each
decision, and saves every run as a snapshot that replays.

`trellis.run`, `trellis.replay` and `trellis.sweep` run a model from Python, as its `main.py` does (`trellis.api`). They load
on first use, so that model code, which imports `trellis` for its base classes, imports no source or driver."""

from importlib.metadata import version
from typing import TYPE_CHECKING

from trellis.contract import Datasets, Decision, Metrics, Params, SolverStats
from trellis.data.dataset import Dataset
from trellis.schema import Row

if TYPE_CHECKING:
    from trellis.api import replay, run, sweep

__version__ = version("trellis")
__all__ = ["Dataset", "Datasets", "Decision", "Metrics", "Params", "Row", "SolverStats", "__version__", "replay", "run", "sweep"]


def __getattr__(name: str) -> object:
    if name in ("run", "replay", "sweep"):
        from trellis import api  # noqa: PLC0415 -- on first use alone: see the module's docstring

        return getattr(api, name)
    msg = f"module 'trellis' has no attribute {name!r}"
    raise AttributeError(msg)
