"""What a model repo's tests use from trellis: the contract tests, and builders for behaviour tests.

`ContractTests` holds the contract tests of one model, which its `tests/test_contract.py` subclasses, and
`check_agent_files` the check of the repo's agent files, which its `tests/test_agent_files.py` calls. They are plain
tests, which run like any other, in the IDE's test panel too.

The builders make frames from a few partial rows, each filled from a default row a test gives, so a test states only
the fields it is about, and a model's `Data` from those frames. Every frame is validated by its dataset's row model, as
a load validates it.

    positions = frame(POSITIONS, {"item_id": "A"}, {"item_id": "B", "amount": 5.0}, default={"portfolio_id": "P1", "amount": 1.0})
    data = trellis.testing.data(Data, positions=positions, portfolio_id="P1")
"""

import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from types import ModuleType

import grimp
import pandas as pd

from trellis import models, sync
from trellis.contract import LISTING, Datasets, declared
from trellis.data.dataset import Dataset
from trellis.data.frames import empty_frame
from trellis.data.loader import Loader, load_data
from trellis.decide import decide_all
from trellis.models import LoadedModel
from trellis.runs import from_dir, read_params
from trellis.sources.file import FileSource

FORBIDDEN = (
    "trellis.sources.sql", "trellis.sources.oracle", "trellis.sources.mssql", "trellis.sources.rest", "trellis.sources.file", "trellis.sources.environments",
    "trellis.data.loader", "trellis.storage", "trellis.snapshots", "trellis.runs",
    "trellis.api", "trellis.research", "trellis.context", "trellis.settings", "trellis.cli", "oracledb", "mssql_python", "pyodbc",
    "pymssql", "cx_Oracle", "sqlalchemy", "psycopg", "psycopg2", "snowflake", "httpx", "requests", "urllib3", "aiohttp",
)  # fmt: skip
"""What a model's code may not reach through its imports: a source, the loader, outputs, a database driver or
an HTTP client."""


class ContractError(AssertionError):
    """A model breaks the contract; the message says how, and what to do."""


class ContractTests:
    """The contract tests of one model. Subclass it in the model's `tests/test_contract.py`, with `model` set to the
    model's `model.py` module:

        class TestContract(ContractTests):
            model = model

    The model's default params validate; every portfolio of its fixture is accepted with them, and reports exactly the
    metrics its `Metrics` declares; each SQL file binds exactly what its dataset takes; and its code cannot reach I/O
    through its imports. `params` and `fixture` are
    relative to the model's folder. A model that lists no portfolios of its own sets `portfolios`, the fixture's."""

    model: ModuleType
    params = "params/default.json"
    fixture = "tests/fixture"
    portfolios: Sequence[str] | None = None

    @property
    def _loaded(self) -> LoadedModel:
        return models.read(models.name_of(self.model), self.model)

    def test_its_default_params_validate(self) -> None:
        check_params(self._loaded, self._loaded.directory / self.params)

    def test_every_portfolio_of_its_fixture_is_accepted(self) -> None:
        check_fixture(self._loaded, self._loaded.directory / self.fixture, self._loaded.directory / self.params, portfolios=self.portfolios)

    def test_its_queries_bind_what_its_datasets_take(self) -> None:
        check_queries(self._loaded)

    def test_its_code_cannot_reach_io_through_its_imports(self) -> None:
        check_imports(self._loaded)


def check_params(model: LoadedModel, params: Path) -> None:
    __tracebackhide__ = True
    if not params.exists():
        msg = f"{model.name} has no default params: add {params}"
        raise ContractError(msg)
    read_params(model, params)


def check_fixture(model: LoadedModel, fixture: Path, params: Path, *, portfolios: Sequence[str] | None = None) -> None:
    """Load every dataset from the fixture, decide every portfolio it lists, or `portfolios` for a model that lists
    none, with the default params, and require each to be accepted, reporting only the metrics its `Metrics`
    declares."""
    __tracebackhide__ = True
    if not (fixture / "fixture.json").exists():
        msg = f"{model.name} has no fixture: add {fixture}, a file per dataset and fixture.json with its as_of_date"
        raise ContractError(msg)
    datasets = {attribute: from_dir(dataset, fixture) for attribute, dataset in declared(model.data).items()}
    if missing := sorted(dataset.name for dataset in datasets.values() if dataset.source != "file"):
        msg = f"{model.name}'s fixture {fixture} has no file for {missing}: add NAME.csv or NAME.parquet for each"
        raise ContractError(msg)
    as_of_date = date.fromisoformat(json.loads((fixture / "fixture.json").read_text(encoding="utf-8"))["as_of_date"])
    if LISTING not in datasets and not portfolios:
        msg = f"{model.name} lists no portfolios of its own: set `portfolios` on its contract tests to the fixture's, or declare a `portfolios` dataset"
        raise ContractError(msg)
    portfolio_ids = None if LISTING in datasets else list(portfolios or ())
    loaded = load_data(Loader({"file": FileSource()}), datasets, as_of_date, portfolio_ids)
    outcomes = decide_all(model, read_params(model, params)[0], model.data(loaded.frames, as_of_date=as_of_date), loaded.portfolio_ids, workers=1).outcomes
    if rejected := [f"{outcome.portfolio_id}: {'; '.join(outcome.reasons)}" for outcome in outcomes if not outcome.accepted]:
        msg = f"{model.name} rejects portfolios of its fixture {fixture}:\n" + "\n".join(rejected)
        raise ContractError(msg)
    declared_metrics = set(model.metrics.model_fields) if model.metrics else set()
    if wrong := sorted({name for outcome in outcomes if outcome.results for name in outcome.results.metrics} ^ declared_metrics):
        msg = f"{model.name}'s decisions report metrics its Metrics does not declare, or declares metrics they do not report: {wrong}"
        raise ContractError(msg)


_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'", re.DOTALL)
_BINDS = re.compile(r"%\((\w+)\)s|(?<![:\w]):([A-Za-z_]\w*)")


def binds(sql: str) -> set[str]:
    """The names a SQL file binds, as `%(name)s` for SQL Server or `:name` for Oracle, outside comments and strings."""
    return {name for found in _BINDS.finditer(_COMMENTS.sub(" ", sql)) for name in found.groups() if name}


def check_queries(model: LoadedModel) -> None:
    """Each dataset whose query is a SQL file binds every need it takes, and `portfolios` with `per`, and nothing it is
    not given: the as-of date, its needs, and with `per` the batch's portfolios."""
    __tracebackhide__ = True
    problems = []
    for attribute, dataset in declared(model.data).items():
        if not str(dataset.query).endswith(".sql") or not (path := Path(dataset.query)).exists():
            continue
        found = binds(path.read_text(encoding="utf-8"))
        per = {"portfolios"} if dataset.per is not None and attribute != LISTING else set()
        if missing := sorted((set(dataset.needs) | per) - found):
            problems.append(f"{dataset.name}: {path.name} never binds {missing}, which it takes: bind each, as %(name)s or :name")
        if extra := sorted(found - set(dataset.needs) - per - {"as_of_date"}):
            problems.append(f"{dataset.name}: {path.name} binds {extra}, which it is not given: declare each in its needs, and fill it on Data")
    if problems:
        msg = f"{model.name}'s queries do not bind what their datasets take:\n" + "\n".join(problems)
        raise ContractError(msg)


def check_imports(model: LoadedModel) -> None:
    """No module the model's `model.py` imports, directly or not, can reach what `FORBIDDEN` lists. Its `main.py` and
    its tests are not model code: workers never import them."""
    __tracebackhide__ = True
    graph = _graph(model.module.partition(".")[0])
    chains = [chain for forbidden in FORBIDDEN if forbidden in graph.modules for chain in graph.find_shortest_chains(importer=model.module, imported=forbidden, as_packages=True)]
    if chains:
        msg = f"{model.name} can reach I/O through its imports, which model code must not do: data arrives in its Data.\n" + "\n".join(" -> ".join(chain) for chain in sorted(chains))
        raise ContractError(msg)


def _graph(package: str) -> grimp.ImportGraph:
    """The package's import graph, with trellis's: built on each check, which takes milliseconds, so it is never stale."""
    graph = grimp.build_graph(package, "trellis", include_external_packages=True, exclude_type_checking_imports=True)
    if graph.direct_import_exists(importer="trellis", imported="trellis.api"):
        graph.remove_import(importer="trellis", imported="trellis.api")  # `trellis.run` and friends load on first use, which model code never makes
    return graph


def check_agent_files(repo: Path) -> None:
    """`AGENTS.md`'s trellis block and the `trellis-*` skills in the repo at `repo` match the installed trellis."""
    __tracebackhide__ = True
    if stale := sync.stale(repo):
        msg = f"the agent files do not match the installed trellis: run `uv run trellis sync`, which rewrites {', '.join(map(str, stale))}"
        raise ContractError(msg)


AS_OF = date(2026, 10, 16)
"""The as-of date `data` gives a model's `Data` unless told otherwise."""


def frame(dataset: Dataset, *rows: Mapping[str, object], default: Mapping[str, object] | None = None) -> pd.DataFrame:
    """`rows` as `dataset`'s validated frame. Each row's missing fields come from `default`, if given; a field neither
    gives is null."""
    full = [dict(default or {}) | dict(row) for row in rows]
    return dataset.to_frame({name: [row.get(name) for row in full] for name in dataset.row.model_fields}) if full else empty_frame(dataset.row)


def data[D: Datasets](cls: type[D], frames: Mapping[str, pd.DataFrame] | None = None, /, *, as_of_date: date = AS_OF, portfolio_id: str | None = None, **more: pd.DataFrame) -> D:
    """A model's `Data` from frames by attribute name, in a mapping or as keywords, such as `positions=...`; a dataset
    not given has no rows."""
    frames, datasets = {**(frames or {}), **more}, declared(cls)
    if unknown := sorted(set(frames) - set(datasets)):
        msg = f"{cls.__qualname__} reads no datasets named {unknown}; it reads {sorted(datasets)}"
        raise TypeError(msg)
    return cls({dataset.name: frames[name] if name in frames else empty_frame(dataset.row) for name, dataset in datasets.items()}, as_of_date=as_of_date, portfolio_id=portfolio_id)
