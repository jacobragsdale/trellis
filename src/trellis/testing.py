"""What a model repo's tests use from trellis: the contract tests, and builders for behaviour tests.

`ContractTests` holds the contract tests of one model, which its `tests/test_contract.py` subclasses. They are plain
tests, which run like any other, in the IDE's test panel too.

The builders make frames from a few partial rows, each filled from a default row a test gives, so a test states only
the fields it is about, and a model's `Data` from those frames. Every frame is validated by its dataset's row model, as
a load validates it.

    positions = frame(POSITIONS, {"item_id": "A"}, {"item_id": "B", "amount": 5.0}, default={"portfolio_id": "P1", "amount": 1.0})
    data = trellis.testing.data(Data, positions=positions, portfolio_id="P1")

`group` makes the `trellis.Group` a model's `solve_group` is given, from its portfolios or a `Data`.
"""

import math
import pickle
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import fields, is_dataclass, replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MemberDescriptorType, ModuleType
from typing import cast
from unittest.mock import patch

import grimp
import numpy as np
import pandas as pd
from fi_core import logs
from fi_core import testing as core
from fi_core.data.dataset import Dataset, sql_binds
from fi_core.data.layers import FOLDER_SUFFIXES
from fi_core.data.row import columns as row_columns
from fi_core.data.row import conform, empty
from fi_core.data.row import frame as row_frame
from fi_core.errors import ContractError as CoreContractError
from fi_core.storage import Root
from pydantic import BaseModel

import trellis
from trellis import manifest, models, research, solving
from trellis.contract import LISTING, Datasets, Group, Params, Results, declared
from trellis.models import LoadedModel
from trellis.plan import Plan
from trellis.runs import Snapshot, read_params
from trellis.snapshots import read_info
from trellis.solving import GroupOutcome, WorkerContext, plan_portfolios, prepare_one

TRELLIS_IO = (
    "trellis.destinations", "trellis.publish", "trellis.snapshots", "trellis.runs", "trellis.api", "trellis.research", "trellis.context",
    "trellis.settings", "trellis.cli", "trellis.manifest", "trellis.new",
)  # fmt: skip
"""The modules of `trellis` that do I/O."""
FORBIDDEN = (
    *TRELLIS_IO,
    "fi_core.data.loader", "fi_core.data.layers", "fi_core.storage", "fi_core.files", "fi_core.http", "fi_core.drivers", "fi_core.environments",
    "fi_core.logs", "fi_core.manifest", "fi_core.status", "fi_core.testing", "fi_core.io", "fi_core.auth", "fi_core.cli",
    "oracledb", "mssql_python", "pyodbc", "pymssql", "cx_Oracle", "sqlalchemy", "psycopg", "psycopg2", "snowflake", "httpx", "requests", "urllib3",
    "aiohttp", "openpyxl", "azure", "msal", "truststore", "dotenv",
)  # fmt: skip
"""What a model's code may not reach through its imports: a source, the loader, storage, outputs, logging's setup, a
database driver, an HTTP client, dotenv, or a workbook writer."""


class ContractError(CoreContractError):
    """A model breaks the contract; the message says how, and what to do."""


class ContractTests:
    """The contract tests of one model. Subclass it in the model's `tests/test_contract.py`, with `model` set to the
    model's `model.py` module:

        class TestContract(ContractTests):
            model = model

    The model's default params validate, and so do its `Meta` and each scheduled job's params, and its manifest builds;
    every portfolio of its fixture is accepted with them, and reports exactly the
    metrics its `Metrics` declares, and each group those its `GroupMetrics` requires, and no other; its plan of the
    fixture's portfolios places each once, in a step the model can solve; what its `prepare_portfolio` returns
    pickles, as it must to reach a worker process; each SQL file binds exactly what its dataset takes; its code
    cannot reach I/O through its imports; and no `.env` file is committed to git. `params` and `fixture` are relative
    to the model's folder. A model that lists no portfolios of its own sets `portfolios`, the fixture's.
    `require_meta = True` fails a model that declares no `Meta`, as one a scheduler runs must."""

    model: ModuleType
    params = "params/default.json"
    fixture = "tests/fixture"
    portfolios: Sequence[str] | None = None
    require_meta = False

    @property
    def _loaded(self) -> LoadedModel:
        return models.read(models.name_of(self.model), self.model)

    def test_its_default_params_validate(self) -> None:
        check_params(self._loaded, self._loaded.directory / self.params)

    def test_every_portfolio_of_its_fixture_is_accepted(self) -> None:
        check_fixture(self._loaded, self._loaded.directory / self.fixture, self._loaded.directory / self.params, portfolios=self.portfolios)

    def test_its_plan_of_its_fixture_holds_each_portfolio_once(self) -> None:
        check_plan(self._loaded, self._loaded.directory / self.fixture, self._loaded.directory / self.params, portfolios=self.portfolios)

    def test_what_it_prepares_pickles(self) -> None:
        check_pickles(self._loaded, self._loaded.directory / self.fixture, self._loaded.directory / self.params, portfolios=self.portfolios)

    def test_its_state_reconstructs_without_mutation(self) -> None:
        check_state(self._loaded, self._loaded.directory / self.fixture, self._loaded.directory / self.params, portfolios=self.portfolios, compare=self.assert_state_equal)

    def assert_state_equal(self, expected: object, actual: object, where: str) -> None:
        """Override for an opaque state type. Compare all state that can influence a decision."""
        _equal(expected, actual, where)

    def test_its_queries_bind_what_its_datasets_take(self) -> None:
        check_queries(self._loaded)

    def test_its_code_cannot_reach_io_through_its_imports(self) -> None:
        check_imports(self._loaded)

    def test_its_meta_and_scheduled_params_are_valid(self) -> None:
        check_meta(self._loaded, required=self.require_meta)

    def test_its_manifest_builds(self) -> None:
        check_manifest(self._loaded)

    def test_no_env_files_are_committed_to_git(self) -> None:
        check_no_committed_env_files(self._loaded)


def check_params(model: LoadedModel, params: Path) -> None:
    __tracebackhide__ = True
    if not params.exists() and not model.takes_params:
        return
    if not params.exists():
        msg = f"{model.name} has no default params: add {params}"
        raise ContractError(msg)
    read_params(model, params)


def check_fixture(model: LoadedModel, fixture: Path, params: Path, *, portfolios: Sequence[str] | None = None) -> None:
    """Load every dataset from the fixture, with `trellis.load`, solve every portfolio it lists, or `portfolios` for a
    model that lists none, with the default params, with `trellis.solve`, and require each to be accepted, reporting
    only the metrics its `Metrics` declares."""
    __tracebackhide__ = True
    if not (fixture / "fixture.json").exists():
        msg = f"{model.name} has no fixture: add {fixture}, a file per dataset and fixture.json with its as_of_date"
        raise ContractError(msg)
    datasets = declared(model.data)
    if missing := sorted(dataset.name for dataset in datasets.values() if not any((fixture / f"{dataset.name}{suffix}").exists() for suffix in FOLDER_SUFFIXES)):
        msg = f"{model.name}'s fixture {fixture} has no file for {missing}: add NAME.csv or NAME.parquet for each"
        raise ContractError(msg)
    if LISTING not in datasets and not bool(portfolios):
        msg = f"{model.name} lists no portfolios of its own: set `portfolios` on its contract tests to the fixture's, or declare a `portfolios` dataset"
        raise ContractError(msg)
    data = trellis.load(model, data=fixture, env_file=None, portfolios=portfolios)
    values, _ = read_params(model, params)
    with core.audit_no_io():
        ran = trellis.solve(model, data, values)
    if rejected := [f"{outcome.portfolio_id}: {'; '.join(outcome.reasons)}" for outcome in ran.outcomes if not outcome.accepted]:
        msg = f"{model.name} rejects portfolios of its fixture {fixture}:\n" + "\n".join(rejected)
        raise ContractError(msg)
    check_agg_weights(model, ran)
    declared_metrics = set(model.metrics.model_fields) if model.metrics else set()
    if wrong := sorted({name for outcome in ran.outcomes if outcome.stacked is not None for name in outcome.metrics} ^ declared_metrics):
        msg = f"{model.name}'s decisions report metrics its Metrics does not declare, or declares metrics they do not report: {wrong}"
        raise ContractError(msg)
    check_group_metrics(model, ran.group_outcomes)


def check_plan(model: LoadedModel, fixture: Path, params: Path, *, portfolios: Sequence[str] | None = None) -> Plan | None:
    """The model's plan of its fixture's portfolios, with the default params: each portfolio placed once, alone
    only with `solve`, in a group only with `solve_group`, and after another step only with a `solve` that takes
    `state`. A plan that breaks that fails here, before any preparation or decision."""
    __tracebackhide__ = True
    if (found := _fixture(model, fixture, params, portfolios)) is None:
        return None
    data, values = found
    try:
        return plan_portfolios(model, values, data, data.portfolio_ids or []).plan
    except (TypeError, ValueError) as error:
        msg = f"{model.name}'s plan of its fixture {fixture} is wrong: {error}"
        raise ContractError(msg) from error


def check_pickles(model: LoadedModel, fixture: Path, params: Path, *, portfolios: Sequence[str] | None = None) -> None:
    """What `prepare_run` and `prepare_portfolio` return for the fixture pickles, and unpickles, as it must to reach a
    worker process: a solver's model, an open file or a lambda does not."""
    __tracebackhide__ = True
    if (found := _fixture(model, fixture, params, portfolios)) is None:
        return
    data, values = found
    inputs = model.prepare_run(data, values) if model.prepare_run else data
    items: list[tuple[str, object]] = [("prepare_run", inputs)]
    if model.prepare_portfolio is not None and bool(data.portfolio_ids):
        context = WorkerContext(model.module, values, data, inputs)
        context.__dict__["model"] = model
        prepared = prepare_one(context, data.portfolio_ids[0])
        if prepared.error is not None:
            msg = f"{model.name}'s prepare_portfolio failed for {prepared.portfolio_id}: {prepared.error}"
            raise ContractError(msg)
        items.append((f"prepare_portfolio for {prepared.portfolio_id}", prepared.prepared))
    for hook, value in items:
        try:
            pickle.loads(pickle.dumps(value))  # noqa: S301 -- what the model itself made, a moment ago
        except Exception as error:
            msg = f"{model.name}'s {hook} returns what does not pickle, so it cannot reach a worker process: {type(error).__name__}: {error}; return plain data, frames, dicts and numbers"
            raise ContractError(msg) from error


def _snapshot(value: object, where: str) -> object:
    """An independent copy, including objects nested inside frames."""
    try:
        return pickle.loads(pickle.dumps(value))  # noqa: S301 -- just made from the fixture
    except Exception as error:
        msg = f"{where} does not pickle: {error}"
        raise ContractError(msg) from error


def _equal(expected: object, actual: object, where: str) -> None:
    """Exact structural comparison. Never reduce frames or arrays to a truth value."""
    if type(actual) is not type(expected):
        msg = f"{where}: expected {type(expected).__name__}, got {type(actual).__name__}"
        raise ContractError(msg)
    try:
        _compare(expected, actual, where)
    except (AssertionError, ValueError, TypeError) as error:
        if isinstance(error, ContractError):
            raise
        msg = f"{where}: {error}"
        raise ContractError(msg) from error


def _compare(expected: object, actual: object, where: str) -> None:
    if isinstance(expected, pd.DataFrame) and isinstance(actual, pd.DataFrame):
        pd.testing.assert_frame_equal(expected, actual, check_exact=True, check_index_type=True, check_column_type=True)
    elif isinstance(expected, pd.Series) and isinstance(actual, pd.Series):
        pd.testing.assert_series_equal(expected, actual, check_exact=True, check_index_type=True)
    elif isinstance(expected, pd.Index) and isinstance(actual, pd.Index):
        pd.testing.assert_index_equal(expected, actual, exact=True)
    elif isinstance(expected, np.ndarray) and isinstance(actual, np.ndarray):
        np.testing.assert_array_equal(expected, actual, strict=True)
    elif isinstance(expected, Datasets | Results | BaseModel):
        _equal(vars(expected), vars(actual), where)
    elif is_dataclass(expected) and not isinstance(expected, type):
        for field in fields(expected):
            _equal(getattr(expected, field.name), getattr(actual, field.name), f"{where}.{field.name}")
    elif isinstance(expected, Mapping) and isinstance(actual, Mapping):
        _equal(list(expected), list(actual), f"{where} keys")
        for key, value in expected.items():
            _equal(value, cast("Mapping[object, object]", actual)[key], f"{where}[{key!r}]")
    elif isinstance(expected, list | tuple) and isinstance(actual, list | tuple):
        _equal(len(expected), len(actual), f"{where} length")
        for i, (left, right) in enumerate(zip(expected, actual, strict=True)):
            _equal(left, right, f"{where}[{i}]")
    else:
        _scalar(expected, actual, where)


def _attributes(value: object) -> dict[object, object]:
    """Include instance fields and inherited slots of plain classes without value equality."""
    found: dict[object, object] = dict(getattr(value, "__dict__", {}))
    for cls in type(value).__mro__:
        if "__slots__" in vars(cls):
            for name, descriptor in vars(cls).items():
                if isinstance(descriptor, MemberDescriptorType):
                    with suppress(AttributeError):  # An unset base slot may be hidden by a subclass.
                        found[cls, name] = descriptor.__get__(value)
    return found


def _scalar(expected: object, actual: object, where: str) -> None:
    if isinstance(expected, float | np.floating) and isinstance(actual, float | np.floating) and math.isnan(expected) and math.isnan(actual):
        return
    if expected is not actual and type(expected).__eq__ is object.__eq__:
        if attributes := _attributes(expected):
            _equal(attributes, _attributes(actual), where)
            return
        msg = f"{where}: {type(expected).__qualname__} needs value equality. For opaque state, override assert_state_equal"
        raise ContractError(msg)
    if expected is not actual and expected != actual:
        msg = f"{where}: expected {expected!r}, got {actual!r}"
        raise ContractError(msg)


type _Compare = Callable[[object, object, str], None]


def _watched(model: LoadedModel, compare: _Compare) -> LoadedModel:
    """Protect inputs even on rejection, and keep independent copies to detect later writes through aliases."""
    history: list[tuple[object, object, str]] = []

    def watch(name: str, hook: Callable[..., object] | None) -> Callable[..., object] | None:
        if hook is None:
            return None

        def checked(*args: object, **kwargs: object) -> object:
            first = args[0]
            who = kwargs.get("portfolio_id") or logs.bound().get("portfolio_id") or logs.bound().get("group_id")
            where = f"{model.name}.{name}" + (f" for {who}" if who else "")
            fixed = (first.data, dict(first.portfolios), *args[1:]) if isinstance(first, Group) else args
            before = _snapshot(fixed, where)
            try:
                value = hook(*args, **kwargs)
            finally:
                try:
                    _equal(before, fixed, f"{where} changed an argument")
                    for old, current, origin in history:
                        compare(old, current, f"{where} changed state from {origin}")
                except AssertionError as error:
                    raise CoreContractError(str(error)) from error
            if name in ("initial_state", "next_state"):
                copy = _snapshot(value, where)
                compare(copy, value, f"{where} pickle round trip")
                history.append((copy, value, where))
            return value

        return checked

    return replace(model, outputs=None, **{name: watch(name, getattr(model, name)) for name in (*models.HOOKS, "solve", "solve_group")})


def _decision(unit: solving.UnitSolved) -> object:
    group = unit.group
    return ([(o.portfolio_id, o.reasons, o.metrics, o.results) for o in unit.outcomes], (group.group_id, group.portfolio_ids, group.metrics, group.reasons) if group else None)


def check_state(model: LoadedModel, fixture: Path, params: Path, *, portfolios: Sequence[str] | None = None, compare: _Compare = _equal) -> None:
    """On a small fixture, save once, then independently reconstruct and re-solve whole steps in reverse order."""
    if not model.uses_state or (found := _fixture(model, fixture, params, portfolios)) is None:
        return
    _, values = found
    live: dict[solving.StepKey, tuple[object, object]] = {}
    original = solving.solve_unit

    def capture(context: WorkerContext, unit: solving.Unit, incoming: object, runner: solving.PoolRunner | None) -> solving.UnitSolved:
        before = _snapshot(incoming, unit.name)
        solved = original(context, unit, incoming, runner)
        live[unit.kind, unit.id] = before, _snapshot(_decision(solved), unit.name)
        return solved

    with TemporaryDirectory() as scratch:
        try:
            with patch.object(solving, "solve_unit", capture):
                ran = trellis.run(_watched(model, compare), data=fixture, params=values, portfolios=portfolios, env_file=None, snapshots=scratch, workers=1)
        except CoreContractError as error:
            raise ContractError(str(error)) from error
        root = Root.at(scratch) / str(ran.run_id)
        info = read_info(root)
        if (plan := info.plan) is None:
            return
        for leaf in reversed(list(plan.leaves())):
            unit = solving.Unit("group" if leaf.kind == "group" else "portfolio", leaf.id, tuple(leaf.portfolios()), fused=True)
            before, decision = live[unit.kind, unit.id]
            context, incoming = research.reconstruct(Snapshot(root, info, model), plan, leaf)
            compare(before, incoming, f"state before {unit.name}")
            repeated = original(context, unit, incoming)
            _equal(decision, _decision(repeated), f"re-solving {unit.name}")


def _fixture(model: LoadedModel, fixture: Path, params: Path, portfolios: Sequence[str] | None) -> tuple[Datasets, Params] | None:
    """The fixture's data and the default params; None when either is missing or wrong, which the params and fixture
    tests report."""
    datasets = declared(model.data)
    if not (fixture / "fixture.json").exists() or (LISTING not in datasets and not bool(portfolios)):
        return None
    if any(not any((fixture / f"{dataset.name}{suffix}").exists() for suffix in FOLDER_SUFFIXES) for dataset in datasets.values()):
        return None
    try:
        values, _ = read_params(model, params)
    except OSError, ValueError:
        return None
    try:
        loaded_data = trellis.load(model, data=fixture, env_file=None, portfolios=portfolios)
    except OSError, ValueError:
        return None
    return loaded_data, values


def check_group_metrics(model: LoadedModel, groups: Sequence[GroupOutcome]) -> None:
    """Each group reports every metric its `GroupMetrics` requires, and none it does not declare; one that may be None
    may be left out, as an infeasible solve's objective."""
    __tracebackhide__ = True
    fields = model.group_metrics.model_fields if model.group_metrics else {}
    required, declared_metrics = {name for name, info in fields.items() if info.is_required()}, set(fields)
    for group in groups:
        if missing := sorted(required - set(group.metrics)):
            msg = f"{model.name}'s group {group.group_id} does not report the metrics its GroupMetrics requires: {missing}"
            raise ContractError(msg)
        if extra := sorted(set(group.metrics) - declared_metrics):
            msg = f"{model.name}'s group {group.group_id} reports metrics its GroupMetrics does not declare: {extra}"
            raise ContractError(msg)


binds = sql_binds
"""The names a SQL file binds, as `%(name)s` for SQL Server or `:name` for Oracle, outside comments and strings."""


def check_agg_weights(model: LoadedModel, ran: object) -> None:
    """Any result column used as a `weighted_mean` weight must be non-negative on the fixture's results."""
    __tracebackhide__ = True
    tables = getattr(ran, "all", None)
    if tables is None:
        return
    for name, table in model.results.declared().items():
        weights = {col.agg.weight for col in row_columns(table.row) if col.agg is not None and col.agg.weight is not None}
        if not weights:
            continue
        frame_ = tables[name]
        for weight_col in sorted(weights):
            if (frame_[weight_col] < 0).any():
                msg = f"{model.name}: result table {name!r} has negative values in weighted_mean weight column {weight_col!r}"
                raise ContractError(msg)


def check_no_committed_env_files(model: LoadedModel) -> None:
    """When the model lives in a git checkout, no `.env*` file except `.env.example` may be tracked, and `.env` must be ignored."""
    __tracebackhide__ = True
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=model.directory, capture_output=True, text=True, check=False, timeout=10)  # noqa: S607
    except OSError, subprocess.TimeoutExpired:
        return
    if root.returncode != 0:
        return
    repo = Path(root.stdout.strip())
    try:
        tracked = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True, check=False, timeout=10)  # noqa: S607
        ignored = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=repo, capture_output=True, text=True, check=False, timeout=10)  # noqa: S607
    except OSError, subprocess.TimeoutExpired:
        return
    if tracked.returncode == 0:
        bad = [path for path in tracked.stdout.splitlines() if Path(path).name.startswith(".env") and Path(path).name != ".env.example"]
        if bad:
            msg = f"{model.name}: tracked .env files in git ({bad}): untrack them and keep secrets out of git"
            raise ContractError(msg)
    if ignored.returncode != 0:
        msg = f"{model.name}: .env is not ignored by .gitignore in {repo}"
        raise ContractError(msg)


def check_queries(model: LoadedModel) -> None:
    """Each dataset whose query is a SQL file (for every declared provider) binds every need it takes, and `portfolios`
    with `per`, and nothing it is not given: the as-of date, its needs, and with `per` the batch's portfolios."""
    __tracebackhide__ = True
    problems = []
    for attribute, dataset in declared(model.data).items():
        for provider_name, provider in dataset.all_providers().items():
            if not isinstance(provider.query, str | Path) or not str(provider.query).endswith(".sql") or not (path := Path(provider.query)).exists():
                continue
            found = binds(path.read_text(encoding="utf-8"))
            per = {"portfolios"} if dataset.per is not None and attribute != LISTING else set()
            label = f"{dataset.name}[{provider_name}]" if provider_name is not None else dataset.name
            if missing := sorted((set(dataset.needs) | per) - found):
                problems.append(f"{label}: {path.name} never binds {missing}, which it takes: bind each, as %(name)s or :name")
            if extra := sorted(found - set(dataset.needs) - per - {"as_of_date"}):
                problems.append(f"{label}: {path.name} binds {extra}, which it is not given: declare each in its needs, and fill it on Data")
    if problems:
        msg = f"{model.name}'s queries do not bind what their datasets take:\n" + "\n".join(problems)
        raise ContractError(msg)


def check_imports(model: LoadedModel) -> None:
    """No module the model's `model.py` imports, directly or not, can reach what `FORBIDDEN` lists, through
    `fi_core.testing.check_imports`, nor a module of `trellis` that does I/O. Its `main.py` and its tests are not model
    code: workers never import them."""
    __tracebackhide__ = True
    try:
        core.check_imports(model.module, FORBIDDEN)
    except CoreContractError as error:
        msg = f"{model.name} can reach I/O through its imports, which model code must not do: data arrives in its Data.\n{error}"
        raise ContractError(msg) from error
    graph = grimp.build_graph(*dict.fromkeys((model.module.partition(".")[0], "trellis")), include_external_packages=True, exclude_type_checking_imports=True)
    if chains := sorted(chain for target in TRELLIS_IO if target in graph.modules for chain in graph.find_shortest_chains(importer=model.module, imported=target, as_packages=True)):
        msg = f"{model.name} can reach I/O through its imports, which model code must not do: data arrives in its Data.\n" + "\n".join(" -> ".join(chain) for chain in chains)
        raise ContractError(msg)


def check_meta(model: LoadedModel, *, required: bool = False) -> None:
    """The model's `Meta`, which `trellis.models` validated as it loaded, and each job it schedules, whose params file
    must exist and validate; a model without `Meta` passes unless it is `required`."""
    __tracebackhide__ = True
    if model.meta is None:
        if required:
            msg = f"{model.name} declares no Meta: add `Meta = trellis.Meta(owner=..., runbook=...)` to its model.py, as every scheduled model must"
            raise ContractError(msg)
        return
    try:
        manifest.resolve_scheduled_params(model)
    except (OSError, ValueError) as error:
        msg = f"{model.name}'s scheduled params are wrong: {error}"
        raise ContractError(msg) from error


def check_manifest(model: LoadedModel) -> None:
    """`trellis manifest` builds the model's jobs, with no environment, as a scheduler's build does."""
    __tracebackhide__ = True
    try:
        manifest.build_repo_manifest([model])
    except (OSError, ValueError) as error:
        msg = f"{model.name}'s manifest does not build: {type(error).__name__}: {error}"
        raise ContractError(msg) from error


AS_OF = date(2026, 10, 16)
"""The as-of date `data` gives a model's `Data` unless told otherwise."""


def frame(dataset: Dataset, *rows: Mapping[str, object], default: Mapping[str, object] | None = None) -> pd.DataFrame:
    """`rows` as `dataset`'s validated frame. Each row's missing fields come from `default`, if given; a field neither
    gives is null."""
    full = [dict(default or {}) | dict(row) for row in rows]
    if not full:
        return empty(dataset.row)
    return row_frame(
        conform(pd.DataFrame({name: [row.get(name) for row in full] for name in dataset.row.model_fields}), dataset.row, name=dataset.name, key=dataset.key, extra=dataset.extra_columns)[0]
    )


def data[D: Datasets](
    cls: type[D], frames: Mapping[str, pd.DataFrame] | None = None, /, *, as_of_date: date = AS_OF, portfolio_id: str | None = None, portfolio_ids: Sequence[str] | None = None, **more: pd.DataFrame
) -> D:
    """A model's `Data` from frames by attribute name, in a mapping or as keywords, such as `positions=...`; a dataset
    not given has no rows. `portfolio_ids` makes it a group's slice, as `group.data` is, or the run's whole data, loaded
    for those portfolios."""
    combined: dict[str, pd.DataFrame] = {**(dict(frames) if frames is not None else {}), **more}
    datasets = declared(cls)
    if unknown := sorted(set(combined) - set(datasets)):
        msg = f"{cls.__qualname__} reads no datasets named {unknown}; it reads {sorted(datasets)}"
        raise TypeError(msg)
    found = {dataset.name: combined[name] if name in combined else empty(dataset.row) for name, dataset in datasets.items()}
    return cls(found, as_of_date=as_of_date, portfolio_id=portfolio_id, portfolio_ids=portfolio_ids)


def group[D: Datasets, P](
    *,
    data: D | None = None,
    portfolios: Mapping[str, P] | None = None,
    id: str = "all",  # noqa: A002 -- the name a group's id has everywhere
    inputs: object = None,
    params: Params | None = None,
) -> Group[D, P]:
    """The `trellis.Group` a model's `solve_group` is given, for a behaviour test: its portfolios, as
    `prepare_portfolio` returns them, by id; or without them, each portfolio's slice of `data`, which `data` builds,
    with `portfolio_ids` set. `group.data` is `data`; `inputs` and `params` are what `map_portfolios` and `solve_each`
    pass their function, as the second and third arguments. Its calls run here, in turn.

        group = trellis.testing.group(data=data(Data, positions=..., portfolio_ids=["P1", "P2"]), params=Params())
        decisions = model.solve_group(group, group.data, Params())"""
    if portfolios is None and data is None:
        msg = "give a group its portfolios, by id, or its data, with portfolio_ids set"
        raise TypeError(msg)
    if portfolios is not None:
        ids = list(portfolios)
    elif data is not None and data.portfolio_ids is not None:
        ids = list(data.portfolio_ids)
    else:
        msg = "a group made from data needs its portfolio_ids: build it with data(Data, ..., portfolio_ids=[...])"
        raise TypeError(msg)
    if data is not None:
        context = WorkerContext("", params if params is not None else Params(), data, inputs)
        sliced: Mapping[str, P] | None = portfolios
        whole: D | None = data
        each = sliced if sliced is not None else cast("Callable[[str], P]", context.portfolio)  # a slice of D, as P defaults to
        return Group[D, P](id, ids, portfolios=each, data=whole, inputs=inputs, params=params)
    return Group[D, P](id, ids, portfolios=portfolios or {}, data=cast("Callable[[], D]", _no_data), inputs=inputs, params=params)


def _no_data() -> Datasets:
    msg = "this group was made without data: give trellis.testing.group(data=...)"
    raise TypeError(msg)
