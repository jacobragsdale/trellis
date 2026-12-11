"""trellis: one run loop for every portfolio model. A model is a module that declares its `Params`, `Data` and
`Results`, and decides each portfolio in a pure `decide`, or groups of them in `decide_group`, as its `plan` says;
trellis loads the data, decides the portfolios in parallel, checks each one's results against the tables it declares,
and saves every run as a snapshot that replays.

`trellis.load`, `trellis.load_arrow`, `trellis.open_run`, `trellis.decide`, `trellis.describe`, `trellis.run`,
`trellis.replay` and `trellis.sweep` run or inspect a model from Python, as its `main.py` or a notebook does
(`trellis.api`). They load on first use, so that model code, which imports `trellis` for its base classes, imports no
source or driver."""

import importlib
from importlib.metadata import version
from typing import TYPE_CHECKING

from fi_core.data.dataset import Cursor, Dataset, FetchContext, Http, NextLink, Provider
from fi_core.data.graph import AS_OF, compute
from fi_core.data.shadow import ShadowReport, ShadowRoute

from trellis.contract import Datasets, Decisions, Group, Metrics, Params, Reject, Results, Table, Tables
from trellis.errors import ContractError, InvalidData, NotReady, PartialPublishError, RunError, SchemaError, Unavailable, WorkerDiedError
from trellis.labels import ORCHESTRATOR_RUN_ID_LABEL, REQUEST_ID_LABEL, RUN_KIND_LABEL, SCHEDULE_LABEL, STANDARD_LABELS, TRIGGERED_BY_LABEL, RunKind
from trellis.meta import Meta, Owner, Runbook, Schedule, Sla
from trellis.outputs import Excel, Message, Output, Outputs
from trellis.plan import Plan
from trellis.schema import Agg, Aggregate, Format, FormatKind, Id, MaxLength, Precision, Row, RunId, ScopeBind, Step, UtcDatetime, Zone, decimal, empty, scope

if TYPE_CHECKING:
    from trellis.api import decide, describe, load, load_arrow, open_run, replay, run, sweep
    from trellis.runs import Run
    from trellis.snapshots import OpenedRun

__version__ = version("trellis")
__all__ = [
    "AS_OF",
    "ORCHESTRATOR_RUN_ID_LABEL",
    "REQUEST_ID_LABEL",
    "RUN_KIND_LABEL",
    "SCHEDULE_LABEL",
    "STANDARD_LABELS",
    "TRIGGERED_BY_LABEL",
    "Agg",
    "Aggregate",
    "ContractError",
    "Cursor",
    "Dataset",
    "Datasets",
    "Decisions",
    "Excel",
    "FetchContext",
    "Format",
    "FormatKind",
    "Group",
    "Http",
    "Id",
    "InvalidData",
    "MaxLength",
    "Message",
    "Meta",
    "Metrics",
    "NextLink",
    "NotReady",
    "OpenedRun",
    "Output",
    "Outputs",
    "Owner",
    "Params",
    "PartialPublishError",
    "Plan",
    "Precision",
    "Provider",
    "Reject",
    "Results",
    "Row",
    "Run",
    "RunError",
    "RunId",
    "RunKind",
    "Runbook",
    "Schedule",
    "SchemaError",
    "ScopeBind",
    "ShadowReport",
    "ShadowRoute",
    "Sla",
    "Step",
    "Table",
    "Tables",
    "Unavailable",
    "UtcDatetime",
    "WorkerDiedError",
    "Zone",
    "__version__",
    "compute",
    "decide",
    "decimal",
    "describe",
    "empty",
    "load",
    "load_arrow",
    "open_run",
    "replay",
    "run",
    "scope",
    "sweep",
]


def __getattr__(name: str) -> object:
    if name in ("load", "load_arrow", "open_run", "OpenedRun", "decide", "describe", "run", "replay", "sweep", "Run"):  # `Run` for an output's annotation, which model code never evaluates
        # On first use alone, and by name, so no import graph, the contract tests' or import-linter's, has an edge to it
        return getattr(importlib.import_module("trellis.api"), name)
    msg = f"module 'trellis' has no attribute {name!r}"
    raise AttributeError(msg)
