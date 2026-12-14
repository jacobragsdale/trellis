"""trellis: one run loop for every portfolio model. A model is a module that declares its `Params`, `Data` and
`Results`, and solves each portfolio in a pure `solve`, or groups of them in `solve_group`, as its `plan` says;
trellis loads the data, solves the portfolios in parallel, checks each one's results against the tables it declares,
and saves every run as a snapshot that replays.

`trellis.load`, `trellis.open_run`, `trellis.solve`, `trellis.describe`, `trellis.run`, `trellis.replay`,
`trellis.state_before`, `trellis.sweep` and `trellis.regress` run or inspect a model from Python, as its `main.py` or a
notebook does (`trellis.api`). They load on first use, so that model code, which imports `trellis` for its base
classes, imports no source or driver."""

import importlib
from importlib.metadata import version
from typing import TYPE_CHECKING

from fi_core.data.dataset import Dataset, FileQuery, Provider
from fi_core.data.graph import AS_OF, compute
from fi_core.meta import Meta, Owner

from trellis.contract import Datasets, Decisions, Group, Metrics, Params, Reject, Results, Table, Tables
from trellis.errors import ContractError, InvalidData, NotReady, RunError, SchemaError, Unavailable, WorkerDiedError
from trellis.outputs import Output, Outputs
from trellis.plan import Plan
from trellis.schema import Agg, Aggregate, Format, FormatKind, Id, MaxLength, Precision, Row, RunId, ScopeBind, Step, UtcDatetime, Zone, decimal, empty, scope

if TYPE_CHECKING:
    from trellis.api import describe, load, open_run, regress, replay, run, solve, state_before, sweep
    from trellis.runs import Run
    from trellis.snapshots import OpenedRun

__version__ = version("trellis")
__all__ = [
    "AS_OF",
    "Agg",
    "Aggregate",
    "ContractError",
    "Dataset",
    "Datasets",
    "Decisions",
    "FileQuery",
    "Format",
    "FormatKind",
    "Group",
    "Id",
    "InvalidData",
    "MaxLength",
    "Meta",
    "Metrics",
    "NotReady",
    "OpenedRun",
    "Output",
    "Outputs",
    "Owner",
    "Params",
    "Plan",
    "Precision",
    "Provider",
    "Reject",
    "Results",
    "Row",
    "Run",
    "RunError",
    "RunId",
    "SchemaError",
    "ScopeBind",
    "Step",
    "Table",
    "Tables",
    "Unavailable",
    "UtcDatetime",
    "WorkerDiedError",
    "Zone",
    "__version__",
    "compute",
    "decimal",
    "describe",
    "empty",
    "load",
    "open_run",
    "regress",
    "replay",
    "run",
    "scope",
    "solve",
    "state_before",
    "sweep",
]

_LAZY = frozenset({"load", "open_run", "OpenedRun", "solve", "describe", "run", "replay", "state_before", "sweep", "regress", "Run"})


def __getattr__(name: str) -> object:
    if name in _LAZY:
        # On first use alone, and by name, so no import graph, the contract tests' or import-linter's, has an edge to it
        return getattr(importlib.import_module("trellis.api"), name)
    msg = f"module 'trellis' has no attribute {name!r}"
    raise AttributeError(msg)
