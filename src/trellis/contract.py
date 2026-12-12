"""The model contract: the base classes a model's module subclasses, and the `Results` its `solve` returns.

A model is a module, its `model.py`, that exports `Params`, `Data`, `Results` and `solve(portfolio, shared, params)`,
`solve_group(group, shared, params)` or both, plus any of the hooks `prepare_run`, `prepare_portfolio` and `plan`,
and optionally `Metrics` and `GroupMetrics`. `plan(data, shared, params)` runs before `prepare_portfolio` and returns a
`trellis.Plan` of the run's portfolios: which solve alone, which together in a `Group`, and in what order; a `solve`
the plan puts after other steps takes `earlier`, keyword-only. `solve_group` returns `Decisions`: of each portfolio's
`Results`, from `Results.stacked(...)`, or from `group.solve_each(...)`. A hook raises `Reject` to reject what it
solves with reasons, and no traceback. `trellis.models` loads one.
"""

import logging
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures.process import BrokenProcessPool
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from typing import Any, ClassVar, Literal, Protocol, Self, cast, overload, override

import numpy as np
import pandas as pd
from fi_core.data.dataset import Dataset
from fi_core.data.graph import Column, Union
from fi_core.data.row import empty
from pydantic import BaseModel, ConfigDict

from trellis.errors import ContractError, InvalidData
from trellis.frames import read_saved, validate_result
from trellis.schema import Model, Row

log = logging.getLogger(__name__)


class Params(Model):
    """Base for a model's parameters, and for any model nested in them. Strict: an unknown key is refused and no value is
    coerced, so a misspelled key or `"0.05"` for a number in a variant an agent wrote fails before any data loads,
    rather than being ignored. Document each field with a docstring under it: `trellis describe` prints them."""

    model_config = ConfigDict(strict=True)


class Datasets:
    """Base for a model's `Data`. Each class attribute that is a `Dataset` is one the model reads; on an instance, the
    same attribute is that dataset's frame, so `data.positions` is a `DataFrame` that ty checks and editors complete. A
    dataset with `per` is read per portfolio: a portfolio's slice of the data holds its rows alone, and every other
    dataset whole. It declares no datasets of its own: a model declares every dataset it reads.

    A dataset declared as `portfolios` lists the portfolios the model manages, one row each: its query takes only the
    as-of date, a run given no portfolios solves every one it lists, and each portfolio's slice holds its own row."""

    def __init_subclass__(cls, *, abstract: bool = False, **kwargs: object) -> None:
        """Check the class's loading graph as it is defined: every need is filled, and only from datasets it reads,
        their columns among them, with no cycle. Pass `abstract=True` for a shared base mixin whose subclasses complete
        the graph."""
        super().__init_subclass__(**kwargs)
        if not abstract:
            load_order(declared(cls), owner=cls.__qualname__)

    def __init__(self, frames: Mapping[str, pd.DataFrame], *, as_of_date: date | None = None, portfolio_id: str | None = None, portfolio_ids: Sequence[str] | None = None) -> None:
        self.frames = dict(frames)
        """Each dataset's frame, by the dataset's name."""
        self.as_of_date = as_of_date
        """The run's business date; None for an undated dataset graph."""
        self.portfolio_id = portfolio_id
        """The portfolio a slice holds; None for the run's whole data."""
        self.portfolio_ids = list(portfolio_ids) if portfolio_ids is not None else None
        """The portfolios the run's whole data was loaded for, which `trellis.solve` solves unless told otherwise, or
        those of a group's slice, `group.data`; None for one portfolio's slice, or data built by hand
        without them."""

    @override
    def __repr__(self) -> str:
        tables = ", ".join(f"{name}={len(frame)} rows" for name, frame in self.frames.items())
        scope = [f"as_of_date={self.as_of_date!r}"] if self.as_of_date is not None else []
        if self.portfolio_id is not None:
            scope.append(f"portfolio_id={self.portfolio_id!r}")
        elif self.portfolio_ids is not None:
            scope.append(f"portfolio_ids={len(self.portfolio_ids)}")
        parts = ", ".join(part for part in (tables, *scope) if part)
        return f"{type(self).__qualname__}({parts})"


LISTING = "portfolios"
"""The attribute of a model's `Data` that lists its portfolios, if it declares one."""


def declared(data: type[Datasets]) -> dict[str, Dataset]:
    """The datasets a `Data` class reads, by attribute, its base classes' included."""
    found: dict[str, Dataset] = {name: value for klass in reversed(data.__mro__) for name, value in vars(klass).items() if isinstance(value, Dataset)}
    names = [dataset.name for dataset in found.values()]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        msg = f"{data.__qualname__} reads two datasets named {repeated}: each needs its own name, which names its frame and its snapshot file"
        raise TypeError(msg)
    return found


def _check_dataset_node(attribute: str, dataset: Dataset, by_name: Mapping[str, Dataset], *, owner: str) -> None:
    if unfilled := sorted(set(dataset.needs) - set(dataset.fills)):
        msg = f"{owner}.{attribute}: dataset {dataset.name} needs {unfilled}: fill each with {attribute} = {dataset.name.upper()}.given({unfilled[0]}=...)"
        raise TypeError(msg)
    if attribute == LISTING:
        if dataset.needs:
            msg = f"{owner}.{attribute}: the listing of the model's portfolios takes only the as-of date, and needs nothing"
            raise TypeError(msg)
        if dataset.per is not None:
            msg = f"{owner}.{attribute}: the listing of the model's portfolios must not set per={dataset.per!r}; it lists the portfolios rather than reading per portfolio"
            raise TypeError(msg)
        if PORTFOLIO_ID not in dataset.row.model_fields:
            msg = f"{owner}.{attribute}: the listing row {dataset.row.__name__} must declare a {PORTFOLIO_ID!r} field"
            raise TypeError(msg)
    for need, fill in dataset.fills.items():
        for column in fill.columns if isinstance(fill, Union) else (fill,) if isinstance(fill, Column) else ():
            target = column.dataset_name
            if target not in by_name:
                msg = f"{owner}.{attribute}: need {need} is filled from dataset {target}, which {owner} does not read: add it"
                raise TypeError(msg)
            if column.column not in by_name[target].row.model_fields:
                msg = f"{owner}.{attribute}: need {need} is filled from {column!r}, and {target} has no column {column.column!r}"
                raise TypeError(msg)
        if missing := [name for name in fill.datasets() if name not in by_name]:
            msg = f"{owner}.{attribute}: need {need} is computed from datasets {missing}, which {owner} does not read: add them"
            raise TypeError(msg)


def load_order(datasets: Mapping[str, Dataset], *, owner: str = "Data") -> list[str]:
    """The datasets' names in an order that loads each after every dataset its fills read, the declared order where it
    is free, once each one's needs are checked: every need filled, every fill naming a dataset of `datasets` by its
    name and a column its row has, and no cycle. A failure is a `TypeError` that names the dataset and what to write."""
    by_name = {dataset.name: dataset for dataset in datasets.values()}
    for attribute, dataset in datasets.items():
        _check_dataset_node(attribute, dataset, by_name, owner=owner)
    order: list[str] = []
    visiting: list[str] = []

    def visit(name: str) -> None:
        if name in order:
            return
        if name in visiting:
            cycle = [*visiting[visiting.index(name) :], name]
            msg = f"{owner}: its datasets' needs form a cycle, {' -> '.join(cycle)}: no dataset can load first"
            raise TypeError(msg)
        visiting.append(name)
        for dependency in by_name[name].depends_on():
            visit(dependency)
        visiting.pop()
        order.append(name)

    for name in by_name:
        visit(name)
    return order


class Metrics(Model):
    """Base for a model's optional `Metrics`: one float field per number it reports for sweeps, each with a docstring.
    `trellis describe` prints them, and `Results` takes an instance as its `metrics`."""


PORTFOLIO_ID = "portfolio_id"
"""The column `trellis` adds to a result table when it stacks portfolios' tables, which a result row never has."""


class _Tables(Protocol):
    """What has a frame per result table: a `Results`, or a run's stacked tables."""

    @property
    def tables(self) -> Mapping[str, pd.DataFrame]: ...


@dataclass(frozen=True)
class Table:
    """One table a decision returns, declared on a model's `Results`: its row model and its key, the columns whose
    values no two of one portfolio's rows share. On an instance, the attribute is the table's frame."""

    row: type[Row]
    key: tuple[str, ...]
    name: str = field(default="", compare=False)
    """The attribute it is declared as, which names it in the run and its snapshot."""

    def __post_init__(self) -> None:
        if PORTFOLIO_ID in self.row.model_fields:
            msg = f"{self.row.__name__} has a {PORTFOLIO_ID} field: a result row never does, since trellis adds the column when it stacks portfolios' tables"
            raise TypeError(msg)
        if isinstance(self.key, str):
            msg = f"the key of a table of {self.row.__name__} must be a tuple of column names, not str {self.key!r}: write key=({self.key!r},)"
            raise TypeError(msg)
        if missing := [column for column in self.key if column not in self.row.model_fields]:
            msg = f"the key of a table of {self.row.__name__} names {missing}, which are not its fields: key it by fields of {self.row.__name__}"
            raise TypeError(msg)
        if repeated := sorted({column for column in self.key if self.key.count(column) > 1}):
            msg = f"the key of a table of {self.row.__name__} repeats columns {repeated}: name each key column once"
            raise ValueError(msg)

    def __set_name__(self, owner: type, name: str) -> None:
        object.__setattr__(self, "name", name)

    @overload
    def __get__(self, instance: None, owner: type) -> Self: ...
    @overload
    def __get__(self, instance: _Tables, owner: type) -> pd.DataFrame: ...
    def __get__(self, instance: _Tables | None, owner: type) -> Self | pd.DataFrame:
        return self if instance is None else instance.tables[self.name]

    def validate(self, frame: pd.DataFrame) -> pd.DataFrame:
        """`frame` as this table's typed frame: exactly its row's columns, a field with a default filled where its
        column is missing, and its key unique. A failure raises `ValueError`, naming the table and the column."""
        return validate_result(self.row, frame, name=self.name, key=self.key)

    def empty(self) -> pd.DataFrame:
        return empty(self.row)

    def read_saved(self, frame: pd.DataFrame) -> pd.DataFrame:
        """A snapshot's stacked frame of this table, with `portfolio_id` first, typed by the row model as it is now: a
        column the row gained since is filled with its default, and one it dropped is ignored."""
        if PORTFOLIO_ID not in frame.columns:
            msg = f"table {self.name} has no {PORTFOLIO_ID} column"
            raise InvalidData(msg, reasons=(msg,))
        typed = read_saved(self.row, frame.drop(columns=PORTFOLIO_ID).reset_index(drop=True), name=f"table {self.name}")
        ids = frame[PORTFOLIO_ID].astype("str").reset_index(drop=True)
        return typed.assign(**{PORTFOLIO_ID: ids})[[PORTFOLIO_ID, *self.row.model_fields]]


RESERVED = frozenset({"metrics", "reasons", "tables", "group_metrics", "group_reasons", "stacked", "declared", "validated"})
"""Names no result table may have: the keywords of `Results` and `Results.stacked`, and its methods."""


def _metric_value(name: str, value: object) -> float:
    if isinstance(value, bool | np.bool_) or not isinstance(value, int | float | np.integer | np.floating):
        msg = f"metric {name} must be a number, not {type(value).__name__} {value!r}"
        raise TypeError(msg)
    return float(value)


class Results:
    """Base for a model's `Results`: the tables one portfolio's decision returns, each declared as a `Table`, with the
    numbers it reports and its reasons to reject. A portfolio is accepted when its hooks raised nothing and its results
    carry no reasons.

        class Results(trellis.Results):
            targets = Table(Target, key=("item_id",))

        Results(targets=frame, metrics=Metrics(...), reasons=["..."])

    `metrics` and `reasons` are keywords of every `Results`; every other keyword is a declared table, and a table not
    given is empty. A metric whose value is None is left out. Each frame is checked against its row model straight after
    `solve` returns."""

    _declared: ClassVar[dict[str, Table]] = {}

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        cls._declared = {name: value for klass in reversed(cls.__mro__) for name, value in vars(klass).items() if isinstance(value, Table)}
        if reserved := sorted(RESERVED & set(cls._declared)):
            msg = f"{cls.__qualname__} declares a table named {reserved}, which every Results reserves: name it otherwise"
            raise TypeError(msg)

    def __init__(self, *, metrics: BaseModel | Mapping[str, float | None] | None = None, reasons: str | Iterable[str] = (), **tables: pd.DataFrame) -> None:
        if unknown := sorted(set(tables) - set(self._declared)):
            msg = f"{type(self).__qualname__} has no table named {unknown}: it declares {sorted(self._declared) or 'none'}, besides metrics and reasons"
            raise TypeError(msg)
        self.tables: dict[str, pd.DataFrame] = {name: tables.get(name, table.empty()) for name, table in self._declared.items()}
        """Each table's frame, by its name; as returned until `trellis` validates them."""
        values = metrics.model_dump() if isinstance(metrics, BaseModel) else dict(metrics or {})
        self.metrics: dict[str, float] = {str(name): _metric_value(str(name), value) for name, value in values.items() if value is not None}
        """Numbers the model reports for sweeps, by name, those that are None left out."""
        self.reasons: list[str] = _texts(reasons)
        """Why the portfolio may not be accepted; empty when it may."""

    @classmethod
    def declared(cls) -> dict[str, Table]:
        """The tables the class declares, by name, its base classes' included."""
        return dict(cls._declared)

    @classmethod
    def stacked(
        cls,
        *,
        metrics: pd.DataFrame | None = None,
        reasons: Mapping[str, str | Iterable[str]] | None = None,
        group_metrics: BaseModel | Mapping[str, float | None] | None = None,
        group_reasons: str | Iterable[str] = (),
        **tables: pd.DataFrame,
    ) -> Decisions:
        """A group's decisions as one frame per table, stacked across its portfolios, for `solve_group` to return:
        each table a frame with `portfolio_id` and its row's columns; `metrics` a frame with `portfolio_id` and a column
        per metric; `reasons` each rejected portfolio's reasons, by id; and the group's own `group_metrics` and
        `group_reasons`, which reject every portfolio of the group. A ready portfolio with no rows in a table gets an
        empty one. `trellis` checks the frames against the row models, and a row that fails rejects its portfolio
        alone."""
        if unknown := sorted(set(tables) - set(cls._declared)):
            msg = f"{cls.__qualname__} has no table named {unknown}: it declares {sorted(cls._declared) or 'none'}, besides metrics, reasons, group_metrics and group_reasons"
            raise TypeError(msg)
        by_portfolio = {str(portfolio_id): _texts(found) for portfolio_id, found in (reasons or {}).items()}
        return Decisions._of(stacked=_Stacked(cls, dict(tables), metrics, by_portfolio), metrics=group_metrics, reasons=group_reasons)  # noqa: SLF001 -- its twin, in this module

    @classmethod
    def _assembled(cls, tables: Mapping[str, pd.DataFrame], metrics: Mapping[str, float], reasons: Iterable[str]) -> Self:
        """Results built from frames already checked against their row models."""
        built = cls.__new__(cls)
        built.tables, built.metrics, built.reasons = dict(tables), dict(metrics), list(reasons)
        return built

    def validated(self) -> Self:
        """These results with every table checked against its row model; a failure raises `ValueError`, naming the
        table and the column."""
        return self._assembled({name: self._declared[name].validate(frame) for name, frame in self.tables.items()}, self.metrics, self.reasons)

    @override
    def __repr__(self) -> str:
        tables = ", ".join(f"{name}={len(frame)} rows" for name, frame in self.tables.items())
        return f"{type(self).__qualname__}({tables}, metrics={self.metrics}, reasons={self.reasons})"


def _texts(found: str | Iterable[str]) -> list[str]:
    return [found] if isinstance(found, str) else [str(item) for item in found]


class Reject(Exception):  # noqa: N818 -- a model raises it to reject, as it would return reasons: not an error
    """Raised by `prepare_portfolio` or `solve` to reject its portfolio, or by `solve_group` to reject its group, with
    reasons, as a business rule does: it is logged at INFO with no traceback, and the reasons are the portfolio's.

        raise trellis.Reject("no cash to invest")

    It keeps a hook's return type the model's own, and works from a helper at any depth. Return `Results(reasons=...)`
    instead to keep the tables and metrics a rejected portfolio reports."""

    def __init__(self, reasons: str | Iterable[str]) -> None:
        self.reasons: tuple[str, ...] = tuple(_texts(reasons))
        """Why: at least one non-blank reason."""
        if not self.reasons:
            msg = "Reject needs at least one reason"
            raise ValueError(msg)
        if any(not reason.strip() for reason in self.reasons):
            msg = "Reject reasons must not be blank"
            raise ValueError(msg)
        super().__init__("; ".join(self.reasons))

    @override
    def __reduce__(self) -> tuple[type[Self], tuple[tuple[str, ...]]]:  # its reasons, not its message, across processes
        return type(self), (self.reasons,)


@dataclass(frozen=True)
class _Stacked:
    """Decisions given as frames stacked across a group's portfolios, by `Results.stacked`."""

    results: type[Results]
    tables: dict[str, pd.DataFrame]
    portfolio_metrics: pd.DataFrame | None
    portfolio_reasons: dict[str, list[str]]


class Decisions:
    """What `solve_group` returns for a group: each portfolio's `Results`, the group's own metrics, its
    `GroupMetrics`, and its reasons, which reject every portfolio of the group.

        trellis.Decisions({portfolio_id: Results(...) for portfolio_id in group.portfolio_ids}, metrics=GroupMetrics(...))
        trellis.Decisions(reasons=["the solver found the sleeve infeasible"], metrics=GroupMetrics(objective=None))

    Given results, they hold every ready portfolio of the group, and no other; the group's reasons are added to each.
    A group metric that is None is left out, as an infeasible solve's objective. `Results.stacked` builds one from
    frames stacked across the group's portfolios instead, and `group.solve_each` from a function per portfolio.

    It is one of three kinds, which `kind` says: `each`, a `Results` per portfolio, in `portfolios`, with those rejected
    without results, as `solve_each` rejects one whose function raised, in `failed`; `stacked`, frames stacked across
    the portfolios, in `tables`, `portfolio_metrics` and `portfolio_reasons`; or `rejected`, the group rejected whole by
    its reasons."""

    def __init__(self, portfolios: Mapping[str, Results] | None = None, *, metrics: BaseModel | Mapping[str, float | None] | None = None, reasons: str | Iterable[str] = ()) -> None:
        self._set(None if portfolios is None else {str(portfolio_id): results for portfolio_id, results in portfolios.items()}, {}, None, metrics, reasons)
        if portfolios is None and not self.reasons:
            msg = "Decisions: give each portfolio's results, or reasons to reject the group"
            raise ValueError(msg)

    def _set(
        self, portfolios: dict[str, Results] | None, failed: dict[str, list[str]], stacked: _Stacked | None, metrics: BaseModel | Mapping[str, float | None] | None, reasons: str | Iterable[str]
    ) -> None:
        self.portfolios: dict[str, Results] | None = portfolios
        """For `each` decisions, each portfolio's results, by id; None otherwise."""
        self.failed: dict[str, list[str]] = failed
        """For `each` decisions, each portfolio rejected without results, by id: its reasons."""
        self._stacked = stacked
        values = metrics.model_dump() if isinstance(metrics, BaseModel) else dict(metrics or {})
        self.metrics: dict[str, float] = {str(name): _metric_value(str(name), value) for name, value in values.items() if value is not None}
        """The group's own numbers, by name, those that are None left out."""
        self.reasons: list[str] = _texts(reasons)
        """Why none of the group's portfolios may be accepted; empty when each may, by its own results."""

    @classmethod
    def _of(
        cls,
        *,
        portfolios: dict[str, Results] | None = None,
        failed: dict[str, list[str]] | None = None,
        stacked: _Stacked | None = None,
        metrics: BaseModel | Mapping[str, float | None] | None = None,
        reasons: str | Iterable[str] = (),
    ) -> Self:
        built = cls.__new__(cls)
        built._set(portfolios, dict(failed or {}), stacked, metrics, reasons)  # noqa: SLF001 -- its own constructor
        return built

    @property
    def kind(self) -> Literal["each", "stacked", "rejected"]:
        return "stacked" if self._stacked is not None else "each" if self.portfolios is not None else "rejected"

    @property
    def tables(self) -> dict[str, pd.DataFrame] | None:
        """For `stacked` decisions, each table given, with `portfolio_id`; None otherwise."""
        return None if self._stacked is None else self._stacked.tables

    @property
    def portfolio_metrics(self) -> pd.DataFrame | None:
        """For `stacked` decisions, the frame of each portfolio's metrics given, if any."""
        return None if self._stacked is None else self._stacked.portfolio_metrics

    @property
    def portfolio_reasons(self) -> dict[str, list[str]]:
        """For `stacked` decisions, each rejected portfolio's reasons, by id."""
        return {} if self._stacked is None else self._stacked.portfolio_reasons

    @property
    def results(self) -> type[Results] | None:
        """For `stacked` decisions, the `Results` class that stacked them."""
        return None if self._stacked is None else self._stacked.results

    @override
    def __repr__(self) -> str:
        match self.kind:
            case "each":
                solved = f"{len(self.portfolios or {})} portfolios" + (f", {len(self.failed)} failed" if self.failed else "")
            case "stacked":
                solved = f"stacked {sorted(self.tables or {})}"
            case _:
                solved = "no portfolios"
        return f"Decisions({solved}, metrics={self.metrics}, reasons={self.reasons})"


class Tables:
    """A frame per result table, each stacked across portfolios with `portfolio_id` first, by the table's name: a run's
    `tables` and `all`, and `earlier`. `tables.targets`, `tables["targets"]` and `tables[Results.targets]` are the
    `targets` table, the last checked by ty; iterating gives the names."""

    def __init__(self, tables: Mapping[str, pd.DataFrame], *, _resolve: Callable[[str], pd.DataFrame] | None = None, _names: Iterable[str] = ()) -> None:
        self._tables: dict[str, pd.DataFrame] = dict(tables)
        self._resolve = _resolve
        self._names: tuple[str, ...] = tuple(_names) if _resolve is not None else tuple(self._tables)
        self._known: frozenset[str] = frozenset(self._names)

    @property
    def tables(self) -> dict[str, pd.DataFrame]:
        return {name: self._get(name) for name in self._names}

    def _raw(self, name: str) -> pd.DataFrame:
        if name not in self._tables:
            if self._resolve is None or name not in self._known:
                raise KeyError(name)
            self._tables[name] = self._resolve(name)
        return self._tables[name]

    def _get(self, name: str) -> pd.DataFrame:
        return self._raw(name).copy(deep=False)

    def _accepted(self, status: pd.DataFrame) -> Tables:
        """Keep only eligible rows, lazily for saved runs."""
        ids = frozenset(status.loc[status["status"] == "accepted", PORTFOLIO_ID])

        def select(name: str) -> pd.DataFrame:
            table = self._raw(name)
            return table[table[PORTFOLIO_ID].isin(ids)].reset_index(drop=True)

        return Tables({}, _resolve=select, _names=self._names)

    @override
    def __getstate__(self) -> dict[str, object]:
        resolved = {name: self._raw(name) for name in self._names}
        return {"_tables": resolved, "_resolve": None, "_names": self._names, "_known": self._known}

    def __getattr__(self, name: str) -> pd.DataFrame:
        if name.startswith("_") or name == "tables":  # what pickle and copy look up before the instance has its tables
            raise AttributeError(name)
        try:
            return self._get(name)
        except KeyError:
            msg = f"no result table {name!r}: the tables are {sorted(self._names) or 'none'}"
            raise AttributeError(msg) from None

    def __getitem__(self, key: str | Table) -> pd.DataFrame:
        """A table by its name, or by the `Table` its `Results` declares, which is its empty frame if these tables
        lack it."""
        if isinstance(key, Table):
            if key.name in self._known:
                return self._get(key.name)
            return key.empty().assign(**{PORTFOLIO_ID: pd.Series(dtype="str")})[[PORTFOLIO_ID, *key.row.model_fields]]
        try:
            return self._get(key)
        except KeyError:
            msg = f"no result table {key!r}: the tables are {sorted(self._names) or 'none'}; index by a Table (Results.{key}) for an empty frame when absent"
            raise KeyError(msg) from None

    def __iter__(self) -> Iterator[str]:
        return iter(self._names)

    def __len__(self) -> int:
        return len(self._names)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, Table):
            return key.name in self._known
        return isinstance(key, str) and key in self._known

    @override
    def __repr__(self) -> str:
        return f"Tables({', '.join(f'{name}={len(self._raw(name))} rows' for name in self._names)})"


class Runner(Protocol):
    """How a group solved in the run's own process sends `map_portfolios` and `solve_each` calls to the run's worker
    processes: `fn(portfolio, shared, params, arg)` for each `(portfolio_id, arg)`, each answered `(True, value)`, or with
    `isolate`, `(False, reasons)` for a call that raised."""

    def __call__(self, fn: Callable[..., object], items: Sequence[tuple[str, object]], *, isolate: bool) -> list[tuple[bool, object]]: ...


class Group[D: Datasets = Datasets, P = D]:
    """Portfolios solved together, as `solve_group` is given them.
    `trellis.Group[Data, Portfolio]`, with the model's `Data` and what its `prepare_portfolio` returns, types them.

    - `id`: the group's id, as `Plan.group` named it.
    - `portfolio_ids`: its ready portfolios, in the plan's order.
    - `portfolios`: each one by id, as `prepare_portfolio` returned it, or without that hook, its slice of the data.
    - `data`: the run's data cut to the group's portfolios: each dataset with `per`, and the listing, holds their rows
      alone, and every other dataset is whole, with `portfolio_ids` set.
    - `earlier`: the accepted result rows of every step before the group in the plan's series, in the plan's order.

    `map_portfolios` and `solve_each` call a function on each of its portfolios, in parallel when the run can."""

    def __init__(
        self,
        id: str,  # noqa: A002 -- the name a group's id has everywhere
        portfolio_ids: Sequence[str],
        *,
        portfolios: Mapping[str, P] | Callable[[str], P],
        data: D | Callable[[], D],
        shared: object = None,
        params: Params | None = None,
        earlier: Tables | Callable[[], Tables] | None = None,
        runner: Runner | None = None,
        reason: Callable[[str, Exception], str] | None = None,
        context: Callable[[str], AbstractContextManager[None]] | None = None,
    ) -> None:
        self.id = id
        self.portfolio_ids: tuple[str, ...] = tuple(portfolio_ids)
        self._portfolios = portfolios
        self._data = data
        self._shared, self._params = shared, params
        self._earlier = earlier
        self._runner = runner
        self._reason = reason or _reason
        self._context = context

    @cached_property
    def earlier(self) -> Tables:
        """The accepted result rows of every step before this group in the plan's series, resolved when first read;
        empty for the first."""
        found = self._earlier
        if found is None:
            return Tables({})
        return found if isinstance(found, Tables) else found()

    @cached_property
    def portfolios(self) -> Mapping[str, P]:
        """Each portfolio, by id: what `prepare_portfolio` returned, or without it, the portfolio's slice of the data,
        sliced when first read."""
        found = self._portfolios
        if isinstance(found, Mapping):
            return cast("Mapping[str, P]", found)
        return _Lazy(self.portfolio_ids, cast("Callable[[str], P]", found))

    @cached_property
    def data(self) -> D:
        """The run's data cut to the group's portfolios, cut when first read."""
        found = self._data
        return cast("Callable[[], D]", found)() if not isinstance(found, Datasets) else cast("D", found)

    @overload
    def map_portfolios[R](self, fn: Callable[[P, Any, Any, None], R], *, state: None = None, each: None = None) -> dict[str, R]: ...
    @overload
    def map_portfolios[A, R](self, fn: Callable[[P, Any, Any, A], R], *, state: A, each: None = None) -> dict[str, R]: ...
    @overload
    def map_portfolios[A, R](self, fn: Callable[[P, Any, Any, A], R], *, state: None = None, each: Mapping[str, A]) -> dict[str, R]: ...
    def map_portfolios[A, R](self, fn: Callable[[P, Any, Any, A], R], *, state: A | None = None, each: Mapping[str, A] | None = None) -> dict[str, R]:
        """`fn(portfolio, shared, params, arg)` for each portfolio, by id, in the group's order: `arg` is `each[id]`,
        or else `state`, for all. `fn` must be a function defined at the top level of a module, so that worker processes
        can import it: a group solved in the run's own process sends each call to the run's workers. An error raises,
        as from any code of `solve_group`."""
        results = self._run(_importable(fn, "map_portfolios"), self._items(state, each, "map_portfolios"), isolate=False)
        return {portfolio_id: cast("R", value) for portfolio_id, (_, value) in zip(self.portfolio_ids, results, strict=True)}

    @overload
    def solve_each(
        self, fn: Callable[[P, Any, Any, None], Results], *, state: None = None, each: None = None, metrics: BaseModel | Mapping[str, float | None] | None = None, reasons: str | Iterable[str] = ()
    ) -> Decisions: ...
    @overload
    def solve_each[A](
        self, fn: Callable[[P, Any, Any, A], Results], *, state: A, each: None = None, metrics: BaseModel | Mapping[str, float | None] | None = None, reasons: str | Iterable[str] = ()
    ) -> Decisions: ...
    @overload
    def solve_each[A](
        self, fn: Callable[[P, Any, Any, A], Results], *, state: None = None, each: Mapping[str, A], metrics: BaseModel | Mapping[str, float | None] | None = None, reasons: str | Iterable[str] = ()
    ) -> Decisions: ...
    def solve_each[A](
        self,
        fn: Callable[[P, Any, Any, A], Results],
        *,
        state: A | None = None,
        each: Mapping[str, A] | None = None,
        metrics: BaseModel | Mapping[str, float | None] | None = None,
        reasons: str | Iterable[str] = (),
    ) -> Decisions:
        """Solve each portfolio of the group alone, with `fn(portfolio, shared, params, arg)`, which returns its
        `Results`, as `map_portfolios` calls it, and return the group's `Decisions`, with its `metrics` and `reasons`. An
        error in one portfolio's call rejects that portfolio alone, naming the line, as `trellis.Reject` does with its
        reasons."""
        results = self._run(_importable(fn, "solve_each"), self._items(state, each, "solve_each"), isolate=True)
        solved = {portfolio_id: cast("Results", value) for portfolio_id, (ok, value) in zip(self.portfolio_ids, results, strict=True) if ok}
        failed = {portfolio_id: cast("list[str]", value) for portfolio_id, (ok, value) in zip(self.portfolio_ids, results, strict=True) if not ok}
        return Decisions._of(portfolios=solved, failed=failed, metrics=metrics, reasons=reasons)  # noqa: SLF001 -- its twin, in this module

    def _items[A](self, state: A | None, each: Mapping[str, A] | None, where: str) -> list[tuple[str, object]]:
        if each is None:
            return [(portfolio_id, state) for portfolio_id in self.portfolio_ids]
        if state is not None:
            msg = f"group.{where}: give state, for every portfolio, or each, by portfolio id, not both"
            raise TypeError(msg)
        if missing := [portfolio_id for portfolio_id in self.portfolio_ids if portfolio_id not in each]:
            msg = f"group.{where}: each has no value for portfolios {missing[:5]} of group {self.id}: give one for each of its portfolios"
            raise ValueError(msg)
        if unknown := sorted(set(each) - set(self.portfolio_ids)):
            msg = f"group.{where}: each has values for portfolios {unknown[:5]}, which are not group {self.id}'s"
            raise ValueError(msg)
        return [(portfolio_id, each[portfolio_id]) for portfolio_id in self.portfolio_ids]

    def _run(self, fn: Callable[..., object], items: Sequence[tuple[str, object]], *, isolate: bool) -> list[tuple[bool, object]]:
        """Each call across the run's workers, given a runner; else here, in turn."""
        if self._runner is not None:
            return self._runner(fn, items, isolate=isolate)
        found: list[tuple[bool, object]] = []
        for portfolio_id, arg in items:
            ctx = self._context(portfolio_id) if self._context is not None else nullcontext()
            with ctx:
                if not isolate:
                    found.append((True, fn(self.portfolios[portfolio_id], self._shared, self._params, arg)))
                    continue
                try:
                    found.append((True, fn(self.portfolios[portfolio_id], self._shared, self._params, arg)))
                except Reject as rejected:
                    log.info("rejected %s", portfolio_id, extra={"reasons": list(rejected.reasons)[:20]})
                    found.append((False, list(rejected.reasons)))
                except ContractError, BrokenProcessPool:
                    raise
                except Exception as error:  # noqa: BLE001 -- one portfolio's error rejects it alone
                    found.append((False, [self._reason(portfolio_id, error)]))
        return found

    @override
    def __repr__(self) -> str:
        earlier = repr(self.__dict__["earlier"]) if "earlier" in self.__dict__ else "<lazy>" if callable(self._earlier) else repr(self._earlier or Tables({}))
        return f"Group({self.id!r}, {len(self.portfolio_ids)} portfolios, earlier={earlier})"


def _reason(portfolio_id: str, error: Exception) -> str:
    log.error("could not solve %s", portfolio_id, exc_info=error)
    return f"{type(error).__name__}: {error}"


class _Lazy[P](Mapping[str, P]):
    """Each portfolio by id, made when first read."""

    def __init__(self, portfolio_ids: Sequence[str], make: Callable[[str], P]) -> None:
        self._ids, self._make, self._made = list(portfolio_ids), make, dict[str, P]()
        self._known = set(self._ids)

    @override
    def __getitem__(self, portfolio_id: str) -> P:
        if portfolio_id not in self._known:
            raise KeyError(portfolio_id)
        if portfolio_id not in self._made:
            self._made[portfolio_id] = self._make(portfolio_id)
        return self._made[portfolio_id]

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(self._ids)

    @override
    def __len__(self) -> int:
        return len(self._ids)


def _importable[F: Callable[..., object]](fn: F, where: str) -> F:
    """`fn`, which worker processes must be able to import by its module and name: a function defined at the top level
    of a module, not a lambda, a closure, or a method of an instance. Checked with one worker too, so a test finds it."""
    module, name = getattr(fn, "__module__", None), getattr(fn, "__qualname__", "")
    found: object = sys.modules.get(module) if module else None
    for part in name.split("."):
        found = getattr(found, part, None)
    if found is not fn:
        msg = f"group.{where} takes a function defined at the top level of a module, so worker processes can import it, not {name or fn!r}: define it beside solve_group"
        raise TypeError(msg)
    return fn


def stack(results: type[Results], solved: Iterable[tuple[str, Results]]) -> Tables:
    """Each of `results`' tables across portfolios, as `solved` gives them, with a `portfolio_id` column first; its key
    is then `("portfolio_id", *key)`. A table no portfolio returned a row of is empty, with its row model's columns."""
    declared_tables = results.declared()
    frames: dict[str, list[pd.DataFrame]] = {name: [] for name in declared_tables}
    owners: dict[str, list[str]] = {name: [] for name in declared_tables}
    for portfolio_id, result in solved:
        for name, frame in result.tables.items():
            if len(frame):
                frames[name].append(frame)
                owners[name].append(portfolio_id)
    stacked = {}
    for name, table in declared_tables.items():
        parts = frames[name]
        if len(parts) == 1:
            found = parts[0].reset_index(drop=True)
            found[PORTFOLIO_ID] = pd.Series(owners[name][0], index=found.index, dtype="str")
        elif parts:
            found = pd.concat(parts, ignore_index=True)
            ids = np.repeat(np.array(owners[name], dtype=object), [len(frame) for frame in parts])
            found[PORTFOLIO_ID] = pd.Series(ids, dtype="str")  # once per table, not once per portfolio
        else:
            found = table.empty().assign(**{PORTFOLIO_ID: pd.Series(dtype="str")})
        stacked[name] = found[[PORTFOLIO_ID, *table.row.model_fields]]
    return Tables(stacked)
