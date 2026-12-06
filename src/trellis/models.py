"""Finding and loading models. A repo lists its models as entry points in the `trellis.models` group, by name, each the
module path of its `model.py`, such as `models.income.model`, and a run names one; a module path names a model too.
Worker processes import a model by its module path."""

import importlib
import inspect
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType

from trellis.contract import Datasets, Metrics, Params, Results
from trellis.meta import Meta
from trellis.outputs import Outputs

GROUP = "trellis.models"
HOOKS = ("prepare_shared", "prepare_portfolio", "order")
"""The hooks a model may define besides `decide`."""
RENAMED = {
    "prepare_market": "rename prepare_market to prepare_shared, which takes the same arguments",
    "reserve": "delete reserve: a model that exports order decides in turn, and its decide takes a fourth argument, earlier, the accepted results of the portfolios before it",
    "check": "delete check: decide returns its own reasons to reject, in its Results",
}
"""Hooks of `trellis` 0.2, which a model of 0.3 may not define, with what to do instead."""


@dataclass(frozen=True)
class LoadedModel:
    """A model's module, read: its classes and hooks. A hook it does not define is None."""

    name: str
    """As the run named it: an entry point's name, or the module path."""
    module: str
    directory: Path
    """The model's folder, where its `model.py` is: what paths in a call from Python are relative to, and which
    checkout's commit a run records."""
    params: type[Params]
    data: type[Datasets]
    results: type[Results]
    decide: Callable[..., object]
    prepare_shared: Callable[..., object] | None
    prepare_portfolio: Callable[..., object] | None
    order: Callable[..., Iterable[str]] | None
    """Defined, it makes the portfolios decide in turn, in the order it returns."""
    metrics: type[Metrics] | None
    outputs: type[Outputs] | None = None
    """What its runs render and deliver; None for a model that declares none."""
    meta: Meta | None = None
    """Optional operational contract (`Meta = trellis.Meta(...)`) for scheduled execution."""


def installed() -> dict[str, str]:
    """Every model the environment lists, by name: its module path."""
    return {point.name: point.value for point in entry_points(group=GROUP)}


def name_of(module: ModuleType) -> str:
    """The name the environment lists a model's module by, or else its module path."""
    return next((name for name, path in installed().items() if path == module.__name__), module.__name__)


def listed(repo: Path) -> dict[str, str]:
    """The models a repo's `pyproject.toml` lists, by name: their module paths."""
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    return dict(pyproject.get("project", {}).get("entry-points", {}).get(GROUP, {}))


def load(name: str) -> LoadedModel:
    """The model an entry point names, or the module at a module path."""
    models = installed()
    path = models.get(name, name)
    try:
        module = importlib.import_module(path)
    except ModuleNotFoundError as error:
        if not (error.name and f"{path}.".startswith(f"{error.name}.")):
            raise  # the model's own module imports something that is missing
        msg = f"no model {name!r}: it is not an entry point in {GROUP} ({', '.join(sorted(models)) or 'none installed'}), nor a module"
        raise LookupError(msg) from error
    return read(name, module)


def read(name: str, module: ModuleType) -> LoadedModel:
    """A model's classes and hooks. Its `Params` must subclass `trellis.Params`, or a misspelled key would be ignored, its
    `Data` `trellis.Datasets`, and its `Results` `trellis.Results`."""
    params, data, results, metrics, outputs, meta = (getattr(module, attr, None) for attr in ("Params", "Data", "Results", "Metrics", "Outputs", "Meta"))
    if not (isinstance(params, type) and issubclass(params, Params)):
        msg = f"model {name}: {module.__name__}.Params must subclass trellis.Params, which refuses unknown keys and coercion"
        raise TypeError(msg)
    if not (isinstance(data, type) and issubclass(data, Datasets)):
        msg = f"model {name}: {module.__name__}.Data must subclass trellis.Datasets"
        raise TypeError(msg)
    if not (isinstance(results, type) and issubclass(results, Results)):
        msg = f"model {name}: {module.__name__}.Results must subclass trellis.Results, and declare the tables decide returns, if any"
        raise TypeError(msg)
    if not callable(decide := getattr(module, "decide", None)):
        msg = f"model {name}: {module.__name__} has no decide(portfolio, shared, params) function"
        raise TypeError(msg)
    if old := [f"{hook}: {fix}" for hook, fix in RENAMED.items() if hasattr(module, hook)]:
        msg = f"model {name}: {module.__name__} defines hooks trellis no longer calls; " + "; ".join(old)
        raise TypeError(msg)
    hooks = {hook: getattr(module, hook, None) for hook in HOOKS}
    _check_decide(name, module, decide, in_turn=hooks["order"] is not None)
    file = getattr(module, "__file__", None)  # a namespace package, or a module built in memory, has none
    directory = Path(file).parent if file else Path.cwd()
    metrics = metrics if isinstance(metrics, type) and issubclass(metrics, Metrics) else None
    if outputs is not None and not (isinstance(outputs, type) and issubclass(outputs, Outputs)):
        msg = f"model {name}: {module.__name__}.Outputs must subclass trellis.Outputs"
        raise TypeError(msg)
    if meta is not None and not isinstance(meta, Meta):
        msg = f"model {name}: {module.__name__}.Meta must be a trellis.Meta instance"
        raise TypeError(msg)
    return LoadedModel(name, module.__name__, directory, params, data, results, decide, metrics=metrics, outputs=outputs, meta=meta, **hooks)


def _check_decide(name: str, module: ModuleType, decide: Callable[..., object], *, in_turn: bool) -> None:
    """`decide` takes `(portfolio, shared, params)`, and a fourth, `earlier`, when the model decides in turn."""
    try:
        parameters = inspect.signature(decide).parameters.values()
    except TypeError, ValueError:  # a builtin or a C function: nothing to check
        return
    if any(parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters):
        return
    count = sum(parameter.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD) for parameter in parameters)
    wanted = 4 if in_turn else 3
    if count != wanted:
        signature = "decide(portfolio, shared, params, earlier)" if in_turn else "decide(portfolio, shared, params)"
        why = "it exports order, so its portfolios decide in turn, and each is given earlier" if in_turn else "it exports no order, so its portfolios decide at once"
        msg = f"model {name}: {module.__name__}.decide takes {count} arguments; write {signature}: {why}"
        raise TypeError(msg)
