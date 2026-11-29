"""trellis: one run loop for every portfolio model. A model is a module that declares its `Params`, `Data` and
`Results`, and decides each portfolio in a pure `decide`; trellis loads the data, decides the portfolios in parallel,
checks each one's results against the tables it declares, and saves every run as a snapshot that replays.

`trellis.load`, `trellis.decide`, `trellis.run`, `trellis.replay` and `trellis.sweep` run a model from Python, as its
`main.py` or a notebook does (`trellis.api`). They load on first use, so that model code, which imports `trellis` for its
base classes, imports no source or driver."""

from importlib.metadata import version
from typing import TYPE_CHECKING

from trellis.contract import Datasets, Metrics, Params, Results, Table, Tables
from trellis.data.dataset import Dataset
from trellis.data.graph import AS_OF, compute
from trellis.errors import InvalidData, NotReady, Unavailable
from trellis.outputs import Excel, Message, Output, Outputs
from trellis.schema import Row

if TYPE_CHECKING:
    from trellis.api import decide, load, replay, run, sweep
    from trellis.runs import Run

__version__ = version("trellis")
__all__ = [
    "AS_OF",
    "Dataset",
    "Datasets",
    "Excel",
    "InvalidData",
    "Message",
    "Metrics",
    "NotReady",
    "Output",
    "Outputs",
    "Params",
    "Results",
    "Row",
    "Run",
    "Table",
    "Tables",
    "Unavailable",
    "__version__",
    "compute",
    "decide",
    "load",
    "replay",
    "run",
    "sweep",
]


def __getattr__(name: str) -> object:
    if name in ("load", "decide", "run", "replay", "sweep", "Run"):  # `Run` for an output's annotation, which model code never evaluates
        from trellis import api  # noqa: PLC0415 -- on first use alone: see the module's docstring

        return getattr(api, name)
    msg = f"module 'trellis' has no attribute {name!r}"
    raise AttributeError(msg)
