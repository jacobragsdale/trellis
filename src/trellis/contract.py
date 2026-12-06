"""The model contract: the base classes a model's module subclasses, and the `Results` its `decide` returns.

A model is a module, its `model.py`, that exports `Params`, `Data`, `Results` and `decide(portfolio, shared, params)`,
plus any of the hooks `prepare_shared`, `prepare_portfolio` and `order`, and optionally `Metrics`. A model that exports
`order` decides in turn, and its `decide` takes a fourth argument, `earlier`.
`trellis.models` loads one.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import ClassVar, Protocol, Self, overload, override

import pandas as pd
from pydantic import BaseModel, ConfigDict

from trellis.data.dataset import Dataset
from trellis.data.frames import empty_frame, to_columns, validate_columns, validate_result
from trellis.data.graph import Column, Union
from trellis.schema import Model, Row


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
    as-of date, a run given no portfolios decides every one it lists, and each portfolio's slice holds its own row."""

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Check the class's loading graph as it is defined: every need is filled, and only from datasets it reads,
        their columns among them, with no cycle."""
        super().__init_subclass__(**kwargs)
        load_order(declared(cls), owner=cls.__qualname__)

    def __init__(self, frames: Mapping[str, pd.DataFrame], *, as_of_date: date | None = None, portfolio_id: str | None = None, portfolio_ids: Sequence[str] | None = None) -> None:
        self.frames = dict(frames)
        """Each dataset's frame, by the dataset's name."""
        self.as_of_date = as_of_date
        """The run's business date; None for an undated dataset graph."""
        self.portfolio_id = portfolio_id
        """The portfolio a slice holds; None for the run's whole data."""
        self.portfolio_ids = list(portfolio_ids) if portfolio_ids is not None else None
        """The portfolios the run's whole data was loaded for, which `trellis.decide` decides unless told otherwise; None
        for a slice, or data built by hand."""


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


def load_order(datasets: Mapping[str, Dataset], *, owner: str = "Data") -> list[str]:
    """The datasets' names in an order that loads each after every dataset its fills read, the declared order where it
    is free, once each one's needs are checked: every need filled, every fill naming a dataset of `datasets` by its
    name and a column its row has, and no cycle. A failure is a `TypeError` that names the dataset and what to write."""
    by_name = {dataset.name: dataset for dataset in datasets.values()}
    for attribute, dataset in datasets.items():
        if unfilled := sorted(set(dataset.needs) - set(dataset.fills)):
            msg = f"{owner}.{attribute}: dataset {dataset.name} needs {unfilled}: fill each with {attribute} = {dataset.name.upper()}.given({unfilled[0]}=...)"
            raise TypeError(msg)
        if attribute == LISTING and dataset.needs:
            msg = f"{owner}.{attribute}: the listing of the model's portfolios takes only the as-of date, and needs nothing"
            raise TypeError(msg)
        for need, fill in dataset.fills.items():
            for column in fill.columns if isinstance(fill, Union) else (fill,) if isinstance(fill, Column) else ():
                if column.dataset not in by_name:
                    msg = f"{owner}.{attribute}: need {need} is filled from dataset {column.dataset}, which {owner} does not read: add it"
                    raise TypeError(msg)
                if column.column not in by_name[column.dataset].row.model_fields:
                    msg = f"{owner}.{attribute}: need {need} is filled from {column!r}, and {column.dataset} has no column {column.column!r}"
                    raise TypeError(msg)
            if missing := [name for name in fill.datasets() if name not in by_name]:
                msg = f"{owner}.{attribute}: need {need} is computed from datasets {missing}, which {owner} does not read: add them"
                raise TypeError(msg)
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
        if missing := [column for column in self.key if column not in self.row.model_fields]:
            msg = f"the key of a table of {self.row.__name__} names {missing}, which are not its fields: key it by fields of {self.row.__name__}"
            raise TypeError(msg)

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
        return empty_frame(self.row)

    def read_saved(self, frame: pd.DataFrame) -> pd.DataFrame:
        """A snapshot's stacked frame of this table, with `portfolio_id` first, typed by the row model as it is now: a
        column the row gained since is filled with its default, and one it dropped is ignored."""
        body = to_columns(frame.drop(columns=PORTFOLIO_ID).reset_index(drop=True))
        typed = validate_columns(self.row, body, name=f"table {self.name}", saved=True)[0] if len(frame) else empty_frame(self.row)
        return typed.assign(**{PORTFOLIO_ID: frame[PORTFOLIO_ID].astype("str").to_numpy()})[[PORTFOLIO_ID, *self.row.model_fields]]


class Results:
    """Base for a model's `Results`: the tables one portfolio's decision returns, each declared as a `Table`, with the
    numbers it reports and its reasons to reject. A portfolio is accepted when its hooks raised nothing and its results
    carry no reasons.

        class Results(trellis.Results):
            targets = Table(Target, key=("item_id",))

        Results(targets=frame, metrics=Metrics(...), reasons=["..."])

    `metrics` and `reasons` are keywords of every `Results`; every other keyword is a declared table, and a table not
    given is empty. Each frame is checked against its row model straight after `decide` returns."""

    _declared: ClassVar[dict[str, Table]] = {}

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        cls._declared = {name: value for klass in reversed(cls.__mro__) for name, value in vars(klass).items() if isinstance(value, Table)}
        if reserved := sorted({"metrics", "reasons", "tables"} & set(cls._declared)):
            msg = f"{cls.__qualname__} declares a table named {reserved}, which every Results reserves: name it otherwise"
            raise TypeError(msg)

    def __init__(self, *, metrics: BaseModel | Mapping[str, float] | None = None, reasons: Iterable[str] = (), **tables: pd.DataFrame) -> None:
        if unknown := sorted(set(tables) - set(self._declared)):
            msg = f"{type(self).__qualname__} has no table named {unknown}: it declares {sorted(self._declared) or 'none'}, besides metrics and reasons"
            raise TypeError(msg)
        self.tables: dict[str, pd.DataFrame] = {name: tables.get(name, table.empty()) for name, table in self._declared.items()}
        """Each table's frame, by its name; as returned until `trellis` validates them."""
        values = metrics.model_dump() if isinstance(metrics, BaseModel) else dict(metrics or {})
        self.metrics: dict[str, float] = {str(name): float(value) for name, value in values.items()}
        """Numbers the model reports for sweeps, by name."""
        self.reasons: list[str] = [str(reason) for reason in ([reasons] if isinstance(reasons, str) else reasons)]
        """Why the portfolio may not be accepted; empty when it may."""

    @classmethod
    def declared(cls) -> dict[str, Table]:
        """The tables the class declares, by name, its base classes' included."""
        return dict(cls._declared)

    def validated(self) -> Self:
        """These results with every table checked against its row model; a failure raises `ValueError`, naming the
        table and the column."""
        checked = type(self).__new__(type(self))
        checked.tables = {name: self._declared[name].validate(frame) for name, frame in self.tables.items()}
        checked.metrics, checked.reasons = dict(self.metrics), list(self.reasons)
        return checked

    @override
    def __repr__(self) -> str:
        tables = ", ".join(f"{name}={len(frame)} rows" for name, frame in self.tables.items())
        return f"{type(self).__qualname__}({tables}, metrics={self.metrics}, reasons={self.reasons})"


class Tables:
    """A frame per result table, each stacked across portfolios with `portfolio_id` first, by the table's name: a run's
    `tables` and `all`. `tables.targets` is the `targets` table; iterating gives the names."""

    def __init__(self, tables: Mapping[str, pd.DataFrame]) -> None:
        self.tables: dict[str, pd.DataFrame] = dict(tables)

    def __getattr__(self, name: str) -> pd.DataFrame:
        if name.startswith("_") or name == "tables":  # what pickle and copy look up before the instance has its tables
            raise AttributeError(name)
        try:
            return self.tables[name]
        except KeyError:
            msg = f"no result table {name!r}: the tables are {sorted(self.tables) or 'none'}"
            raise AttributeError(msg) from None

    def __getitem__(self, name: str) -> pd.DataFrame:
        return self.tables[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self.tables)

    @override
    def __repr__(self) -> str:
        return f"Tables({', '.join(f'{name}={len(frame)} rows' for name, frame in self.tables.items())})"


def stack(results: type[Results], decided: Iterable[tuple[str, Results]]) -> Tables:
    """Each of `results`' tables across portfolios, as `decided` gives them, with a `portfolio_id` column first; its key
    is then `("portfolio_id", *key)`. A table no portfolio returned a row of is empty, with its row model's columns."""
    frames: dict[str, list[pd.DataFrame]] = {name: [] for name in results.declared()}
    for portfolio_id, result in decided:
        for name, frame in result.tables.items():
            if len(frame):
                frames[name].append(frame.assign(**{PORTFOLIO_ID: portfolio_id}).astype({PORTFOLIO_ID: "str"}))
    stacked = {}
    for name, table in results.declared().items():
        found = pd.concat(frames[name], ignore_index=True) if frames[name] else table.empty().assign(**{PORTFOLIO_ID: pd.Series(dtype="str")})
        stacked[name] = found[[PORTFOLIO_ID, *table.row.model_fields]]
    return Tables(stacked)
