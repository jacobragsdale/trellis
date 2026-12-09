"""trellis: one run loop for every portfolio model. A model is a module that declares its `Params`, `Data` and
`Results`, and decides each portfolio in a pure `decide`, or groups of them in `decide_group`, as its `plan` says;
trellis loads the data, decides the portfolios in parallel, checks each one's results against the tables it declares,
and saves every run as a snapshot that replays.

`trellis.load`, `trellis.decide`, `trellis.run`, `trellis.replay` and `trellis.sweep` run a model from Python, as its
`main.py` or a notebook does (`trellis.api`). They load on first use, so that model code, which imports `trellis` for its
base classes, imports no source or driver."""

from importlib.metadata import version
from typing import TYPE_CHECKING

from trellis.contract import Datasets, Decisions, Group, Metrics, Params, Reject, Results, Table, Tables
from trellis.data.dataset import Dataset, Provider
from trellis.data.graph import AS_OF, compute
from trellis.data.shadow import ShadowReport, ShadowRoute
from trellis.errors import InvalidData, NotReady, Unavailable
from trellis.labels import ORCHESTRATOR_RUN_ID_LABEL, REQUEST_ID_LABEL, RUN_KIND_LABEL, SCHEDULE_LABEL, STANDARD_LABELS, TRIGGERED_BY_LABEL, RunKind
from trellis.meta import Meta, Owner, Runbook, Schedule, Sla
from trellis.outputs import Excel, Message, Output, Outputs
from trellis.plan import Plan
from trellis.schema import Row

if TYPE_CHECKING:
    from trellis.api import decide, load, load_arrow, replay, run, sweep
    from trellis.runs import Run

__version__ = version("trellis")
__all__ = [
    "AS_OF",
    "ORCHESTRATOR_RUN_ID_LABEL",
    "REQUEST_ID_LABEL",
    "RUN_KIND_LABEL",
    "SCHEDULE_LABEL",
    "STANDARD_LABELS",
    "TRIGGERED_BY_LABEL",
    "Dataset",
    "Datasets",
    "Decisions",
    "Excel",
    "Group",
    "InvalidData",
    "Message",
    "Meta",
    "Metrics",
    "NotReady",
    "Output",
    "Outputs",
    "Owner",
    "Params",
    "Plan",
    "Provider",
    "Reject",
    "Results",
    "Row",
    "Run",
    "RunKind",
    "Runbook",
    "Schedule",
    "ShadowReport",
    "ShadowRoute",
    "Sla",
    "Table",
    "Tables",
    "Unavailable",
    "__version__",
    "compute",
    "decide",
    "load",
    "load_arrow",
    "replay",
    "run",
    "sweep",
]


def __getattr__(name: str) -> object:
    if name in ("load", "load_arrow", "decide", "run", "replay", "sweep", "Run"):  # `Run` for an output's annotation, which model code never evaluates
        from trellis import api  # noqa: PLC0415 -- on first use alone: see the module's docstring

        return getattr(api, name)
    msg = f"module 'trellis' has no attribute {name!r}"
    raise AttributeError(msg)
