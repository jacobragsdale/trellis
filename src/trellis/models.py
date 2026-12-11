"""Finding and loading models. A repo lists its models as entry points in the `trellis.models` group, by name, each the
module path of its `model.py`, such as `models.income.model`, and a run names one; a module path names a model too.
Worker processes import a model by its module path."""

import importlib
import inspect
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType

from trellis.contract import Datasets, Metrics, Params, Results
from trellis.meta import Meta
from trellis.outputs import Outputs

GROUP = "trellis.models"
HOOKS = ("prepare_shared", "prepare_portfolio", "plan")
"""The hooks a model may define besides `decide` and `decide_group`."""
RENAMED = {
    "prepare_market": "rename prepare_market to prepare_shared, which takes the same arguments",
    "reserve": "delete reserve: export plan, returning trellis.Plan.series(ids), and give decide a keyword-only earlier, the accepted results of the portfolios before it",
    "check": "delete check: decide returns its own reasons to reject, in its Results",
    "order": (
        "rename order(portfolios, shared, params) to plan(data, shared, params), which takes the run's Data and returns trellis.Plan.series(ids); "
        "decide takes earlier keyword-only: decide(portfolio, shared, params, *, earlier)"
    ),
    "groups": "rename groups(portfolios, shared, params) to plan(data, shared, params), which takes the run's Data and returns trellis.Plan.groups({group_id: ids})",
    "decide_together": (
        "rename decide_together to decide_group(group, shared, params), which takes a trellis.Group, its portfolios in group.portfolios, its data in group.data and its id in group.id, "
        "and returns trellis.Decisions"
    ),
}
"""Hooks of an earlier `trellis`, which a model may no longer define, with what to do instead."""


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
    decide: Callable[..., object] | None
    """Decides one portfolio alone; None for a model that decides only groups."""
    prepare_shared: Callable[..., object] | None
    prepare_portfolio: Callable[..., object] | None
    plan: Callable[..., object] | None
    """Defined, it runs after `prepare_shared` and before `prepare_portfolio`, taking `(data, shared, params)`, and says
    how the listed portfolios decide, as a `trellis.Plan`; without it, a model with `decide` decides each portfolio
    alone, at once, and one with `decide_group` every listed portfolio in one group, `all`."""
    metrics: type[Metrics] | None
    outputs: type[Outputs] | None = None
    """What its runs render and deliver; None for a model that declares none."""
    meta: Meta | None = None
    """Optional operational contract (`Meta = trellis.Meta(...)`) for scheduled execution."""
    decide_group: Callable[..., object] | None = None
    """Decides a group of portfolios at once, in one call; None for a model that decides each portfolio alone."""
    group_metrics: type[Metrics] | None = None
    """What a model that decides groups reports for each group, its `GroupMetrics`; None for one that declares none."""
    takes_earlier: bool = False
    """Its `decide` takes `earlier`, keyword-only, so its plan may decide a portfolio after other steps."""

    @property
    def takes_params(self) -> bool:
        """It declares its own `Params`; one that does not runs with `trellis.Params()`, and needs no params file."""
        return self.params is not Params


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
    `Data` `trellis.Datasets`, and its `Results` `trellis.Results`. A model that takes no params declares no `Params`,
    and runs with `trellis.Params()`, which takes none."""
    params, data, results, metrics, group_metrics, outputs, meta = (getattr(module, attr, None) for attr in ("Params", "Data", "Results", "Metrics", "GroupMetrics", "Outputs", "Meta"))
    params = Params if params is None else params
    if not (isinstance(params, type) and issubclass(params, Params)):
        msg = f"model {name}: {module.__name__}.Params must subclass trellis.Params, which refuses unknown keys and coercion"
        raise TypeError(msg)
    if not (isinstance(data, type) and issubclass(data, Datasets)):
        msg = f"model {name}: {module.__name__}.Data must subclass trellis.Datasets"
        raise TypeError(msg)
    if not (isinstance(results, type) and issubclass(results, Results)):
        msg = f"model {name}: {module.__name__}.Results must subclass trellis.Results, and declare the tables decide returns, if any"
        raise TypeError(msg)
    for attr, found in (("Metrics", metrics), ("GroupMetrics", group_metrics)):
        if found is not None and not (isinstance(found, type) and issubclass(found, Metrics)):
            msg = f"model {name}: {module.__name__}.{attr} must subclass trellis.Metrics"
            raise TypeError(msg)
    if old := [f"{hook}: {fix}" for hook, fix in RENAMED.items() if hasattr(module, hook)]:
        msg = f"model {name}: {module.__name__} defines hooks trellis no longer calls; " + "; ".join(old)
        raise TypeError(msg)
    decide, group = getattr(module, "decide", None), getattr(module, "decide_group", None)
    hooks = {hook: getattr(module, hook, None) for hook in HOOKS}
    takes_earlier = _check_hooks(name, module, decide, group, hooks, group_metrics=group_metrics)
    file = getattr(module, "__file__", None)  # a namespace package, or a module built in memory, has none
    directory = Path(file).parent if file else Path.cwd()
    if outputs is not None and not (isinstance(outputs, type) and issubclass(outputs, Outputs)):
        msg = f"model {name}: {module.__name__}.Outputs must subclass trellis.Outputs"
        raise TypeError(msg)
    if meta is not None and not isinstance(meta, Meta):
        msg = f"model {name}: {module.__name__}.Meta must be a trellis.Meta instance, as Meta = trellis.Meta(owner=..., runbook=...)"
        raise TypeError(msg)
    return LoadedModel(
        name,
        module.__name__,
        directory,
        params,
        data,
        results,
        decide,
        metrics=metrics,
        outputs=outputs,
        meta=meta,
        decide_group=group,
        group_metrics=group_metrics,
        takes_earlier=takes_earlier,
        **hooks,
    )


def _check_hooks(name: str, module: ModuleType, decide: object, group: object, hooks: Mapping[str, object], *, group_metrics: object) -> bool:
    """The model decides with `decide`, `decide_group`, or both, which needs `plan` to say which portfolios each decides;
    only a model with `decide_group` reports `GroupMetrics`; and only one with `plan` gives `decide` `earlier`. Each hook
    takes its three positional arguments. Returns whether `decide` takes `earlier`."""
    where = f"model {name}: {module.__name__}"
    if decide is None and group is None:
        msg = f"{where} has no decide(portfolio, shared, params) function, nor decide_group(group, shared, params)"
        raise TypeError(msg)
    for hook, found in (("decide", decide), ("decide_group", group), *hooks.items()):
        if found is not None and not callable(found):
            msg = f"{where}.{hook} is not a function"
            raise TypeError(msg)
    planned = hooks["plan"] is not None
    if decide is not None and group is not None and not planned:
        msg = f"{where} exports both decide and decide_group, and no plan: export plan(data, shared, params), which says which portfolios decide alone and which together"
        raise TypeError(msg)
    if group_metrics is not None and group is None:
        msg = f"{where} exports GroupMetrics, which only a model that exports decide_group reports: delete it, or report them as Metrics"
        raise TypeError(msg)
    _check_arity(where, "decide_group", group, "decide_group(group, shared, params)")
    _check_arity(where, "plan", hooks["plan"], "plan(data, shared, params)")
    takes_earlier = _check_arity(where, "decide", decide, "decide(portfolio, shared, params)")
    if takes_earlier and not planned:
        msg = f"{where}.decide takes earlier, and the model exports no plan, so nothing decides before a portfolio: delete earlier, or export plan"
        raise TypeError(msg)
    return takes_earlier


def _check_arity(where: str, hook: str, function: object, signature: str) -> bool:
    """`function` takes three positional arguments, unless it takes any number; returns whether it takes `earlier`,
    which must be keyword-only."""
    if function is None:
        return False
    try:
        parameters = inspect.signature(function).parameters  # ty: ignore[invalid-argument-type] -- checked callable
    except TypeError, ValueError:  # a builtin or a C function: nothing to check
        return False
    kinds = [parameter.kind for parameter in parameters.values()]
    earlier = parameters.get("earlier")
    if earlier is not None and hook != "decide":
        msg = f"{where}.{hook} takes earlier: read group.earlier instead" if hook == "decide_group" else f"{where}.{hook} takes earlier, which only decide takes"
        raise TypeError(msg)
    if earlier is not None and earlier.kind is not inspect.Parameter.KEYWORD_ONLY:
        msg = f"{where}.decide takes earlier as a positional argument: make it keyword-only, {signature[:-1]}, *, earlier)"
        raise TypeError(msg)
    if inspect.Parameter.VAR_POSITIONAL not in kinds:
        count = sum(kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD) for kind in kinds)
        if count != 3:
            msg = f"{where}.{hook} takes {count} positional arguments; write {signature}"
            raise TypeError(msg)
    return earlier is not None
