"""Finding and loading models. A repo lists its models as entry points in the `trellis.models` group, by name, each the
module path of its `model.py`, such as `models.income.model`, and a run names one; a module path names a model too.
Worker processes import a model by its module path."""

import importlib
import inspect
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType
from typing import cast

from trellis.contract import Datasets, Metrics, Params, Results
from trellis.meta import Meta
from trellis.outputs import Outputs

GROUP = "trellis.models"
HOOKS = ("prepare_run", "prepare_portfolio", "plan")
"""The hooks a model may define besides `solve` and `solve_group`."""
RENAMED = {
    "prepare_shared": "rename prepare_shared to prepare_run, which takes the same arguments",
    "decide": "rename decide to solve, which takes the same arguments",
    "decide_group": "rename decide_group to solve_group, which takes the same arguments",
    "prepare_market": "rename prepare_market to prepare_run, which takes the same arguments",
    "reserve": "delete reserve: export plan, returning trellis.Plan.series(ids), and give solve a keyword-only earlier, the accepted results of the portfolios before it",
    "check": "delete check: solve returns its own reasons to reject, in its Results",
    "order": (
        "rename order(portfolios, shared, params) to plan(data, shared, params), which takes the run's Data and returns trellis.Plan.series(ids); "
        "solve takes earlier keyword-only: solve(portfolio, shared, params, *, earlier)"
    ),
    "groups": "rename groups(portfolios, shared, params) to plan(data, shared, params), which takes the run's Data and returns trellis.Plan.groups({group_id: ids})",
    "decide_together": (
        "rename decide_together to solve_group(group, shared, params), which takes a trellis.Group, its portfolios in group.portfolios, its data in group.data and its id in group.id, "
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
    solve: Callable[..., object] | None
    """Solves one portfolio alone; None for a model that solves only groups."""
    prepare_run: Callable[..., object] | None
    prepare_portfolio: Callable[..., object] | None
    plan: Callable[..., object] | None
    """Defined, it runs after `prepare_run` and before `prepare_portfolio`, taking `(data, shared, params)`, and says
    how the listed portfolios solve, as a `trellis.Plan`; without it, a model with `solve` solves each portfolio
    alone, at once, and one with `solve_group` every listed portfolio in one group, `all`."""
    metrics: type[Metrics] | None
    outputs: type[Outputs] | None = None
    """What its runs render and deliver; None for a model that declares none."""
    meta: Meta | None = None
    """Optional operational contract (`Meta = trellis.Meta(...)`) for scheduled execution."""
    solve_group: Callable[..., object] | None = None
    """Solves a group of portfolios at once, in one call; None for a model that solves each portfolio alone."""
    group_metrics: type[Metrics] | None = None
    """What a model that solves groups reports for each group, its `GroupMetrics`; None for one that declares none."""
    takes_earlier: bool = False
    """Its `solve` takes `earlier`, keyword-only, so its plan may solve a portfolio after other steps."""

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
    is_entry_point = name in models
    path = models[name] if is_entry_point else name
    if not path or not path.strip() or path.startswith(".") or path.endswith(".") or ".." in path:
        if is_entry_point:
            msg = f"model entry point {name!r} points to invalid module path {path!r}"
        else:
            msg = f"no model {name!r}: it is not an entry point in {GROUP} ({', '.join(sorted(models)) or 'none installed'}), nor a valid module path"
        raise LookupError(msg)
    try:
        module = importlib.import_module(path)
    except ModuleNotFoundError as error:
        if error.name is None or not error.name or not f"{path}.".startswith(f"{error.name}."):
            raise  # the model's own module imports something that is missing
        if is_entry_point:
            msg = f"model entry point {name!r} points to missing module {path!r}: fix [project.entry-points.{GROUP!r}] or reinstall the package"
        else:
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
        msg = f"model {name}: {module.__name__}.Results must subclass trellis.Results, and declare the tables solve returns, if any"
        raise TypeError(msg)
    for attr, found in (("Metrics", metrics), ("GroupMetrics", group_metrics)):
        if found is not None and not (isinstance(found, type) and issubclass(found, Metrics)):
            msg = f"model {name}: {module.__name__}.{attr} must subclass trellis.Metrics"
            raise TypeError(msg)
    if old := [f"{hook}: {fix}" for hook, fix in RENAMED.items() if callable(getattr(module, hook, None))]:
        msg = f"model {name}: {module.__name__} defines hooks trellis no longer calls; " + "; ".join(old)
        raise TypeError(msg)
    solve_fn, group_fn, prepare_run_fn, prepare_portfolio_fn, plan_fn, takes_earlier = _check_hooks(name, module, group_metrics=group_metrics)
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
        solve_fn,
        prepare_run=prepare_run_fn,
        prepare_portfolio=prepare_portfolio_fn,
        plan=plan_fn,
        metrics=metrics,
        outputs=outputs,
        meta=meta,
        solve_group=group_fn,
        group_metrics=group_metrics,
        takes_earlier=takes_earlier,
    )


type _Hook = Callable[..., object] | None


def _callable_hook(where: str, module: ModuleType, hook: str) -> _Hook:
    found: object = getattr(module, hook, None)
    if found is None:
        return None
    if not callable(found):
        msg = f"{where}.{hook} is not a function"
        raise TypeError(msg)
    return cast("Callable[..., object]", found)


def _check_hooks(name: str, module: ModuleType, *, group_metrics: object) -> tuple[_Hook, _Hook, _Hook, _Hook, _Hook, bool]:
    """The model solves with `solve`, `solve_group`, or both, which needs `plan` to say which portfolios each solves;
    only a model with `solve_group` reports `GroupMetrics`; and only one with `plan` gives `solve` `earlier`. Each hook
    binds its expected positional arguments. Returns `(solve, solve_group, prepare_run, prepare_portfolio, plan,
    takes_earlier)`."""
    where = f"model {name}: {module.__name__}"
    if getattr(module, "solve", None) is None and getattr(module, "solve_group", None) is None:
        msg = f"{where} has no solve(portfolio, shared, params) function, nor solve_group(group, shared, params)"
        raise TypeError(msg)
    solve = _callable_hook(where, module, "solve")
    group = _callable_hook(where, module, "solve_group")
    prepare_run = _callable_hook(where, module, "prepare_run")
    prepare_portfolio = _callable_hook(where, module, "prepare_portfolio")
    plan = _callable_hook(where, module, "plan")
    planned = plan is not None
    if solve is not None and group is not None and not planned:
        msg = f"{where} exports both solve and solve_group, and no plan: export plan(data, shared, params), which says which portfolios solve alone and which together"
        raise TypeError(msg)
    if group_metrics is not None and group is None:
        msg = f"{where} exports GroupMetrics, which only a model that exports solve_group reports: delete it, or report them as Metrics"
        raise TypeError(msg)
    _check_arity(where, "prepare_run", prepare_run, "prepare_run(data, params)", expected=2)
    _check_arity(where, "prepare_portfolio", prepare_portfolio, "prepare_portfolio(data, shared, params)", expected=3)
    _check_arity(where, "plan", plan, "plan(data, shared, params)", expected=3)
    _check_arity(where, "solve_group", group, "solve_group(group, shared, params)", expected=3)
    takes_earlier = _check_arity(where, "solve", solve, "solve(portfolio, shared, params)", expected=3, allow_earlier=True)
    if takes_earlier and not planned:
        msg = f"{where}.solve takes earlier, and the model exports no plan, so nothing solves before a portfolio: delete earlier, or export plan"
        raise TypeError(msg)
    return solve, group, prepare_run, prepare_portfolio, plan, takes_earlier


def _check_arity(where: str, hook: str, function: _Hook, signature: str, *, expected: int, allow_earlier: bool = False) -> bool:
    """Verify `function` can be bound with `expected` positional arguments (plus optional keyword-only `earlier` when
    `allow_earlier=True`), with no extra required keyword-only arguments. Returns whether it takes `earlier`."""
    if function is None:
        return False
    try:
        parameters = inspect.signature(function).parameters
    except TypeError, ValueError:  # a builtin or a C function: nothing to check
        return False
    earlier = parameters.get("earlier")
    if earlier is not None:
        if not allow_earlier:
            msg = f"{where}.{hook} takes earlier: read group.earlier instead" if hook == "solve_group" else f"{where}.{hook} takes earlier, which only solve takes"
            raise TypeError(msg)
        if earlier.kind is not inspect.Parameter.KEYWORD_ONLY:
            msg = f"{where}.{hook} takes earlier as a positional argument: make it keyword-only, {signature[:-1]}, *, earlier)"
            raise TypeError(msg)
    required_kw = [
        param.name for param in parameters.values() if param.kind is inspect.Parameter.KEYWORD_ONLY and param.default is inspect.Parameter.empty and not (allow_earlier and param.name == "earlier")
    ]
    if required_kw:
        msg = f"{where}.{hook} requires keyword-only arguments {required_kw}; write {signature}"
        raise TypeError(msg)
    positional = [param for param in parameters.values() if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    min_pos = sum(param.default is inspect.Parameter.empty for param in positional)
    max_pos = len(positional)
    has_var_pos = any(param.kind is inspect.Parameter.VAR_POSITIONAL for param in parameters.values())
    if has_var_pos:
        if min_pos > expected:
            msg = f"{where}.{hook} requires at least {min_pos} positional arguments; write {signature}"
            raise TypeError(msg)
    elif not min_pos <= expected <= max_pos:
        if max_pos < expected:
            detail = f"takes {max_pos} positional arguments"
        elif min_pos == max_pos:
            detail = f"takes {min_pos} positional arguments"
        else:
            detail = f"requires at least {min_pos} positional arguments"
        msg = f"{where}.{hook} {detail}; write {signature}"
        raise TypeError(msg)
    return earlier is not None
