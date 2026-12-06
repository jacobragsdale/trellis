"""`Dataset` and `Provider`: one table's row schema, backend provider(s), key and rules, declared once beside its row
model. A declaration only: importing one opens nothing, so model code can import the row models beside it. The `Loader`
fetches them. On a model's `Data` class, a dataset is a descriptor: the class attribute is the `Dataset`, and the
instance attribute its frame.

A simple dataset names one `source` and `query`; a shared dataset migrating across backends declares named `providers`,
each with its own `source`, `query`, optional column `rename` and pure `transform`, selected by the environment without
changing consumers.

Every `trellis` model query takes the as-of date, as `as_of_date`; a dataset read per portfolio, one with `per`, also
takes the batch's portfolio ids, as `portfolios`; and a dataset with `needs` takes their values, which a model's `Data`
fills from other datasets with `.given(...)` (`trellis.data.graph`). Standalone loads via `Loader.load` may omit
`as_of_date` and `portfolios` when the dataset does not use them. Params never change what is loaded, so a sweep can
run every variant from one snapshot.

A dataset that says `cacheable` may be answered by a `Loader`'s cache instead of its source; `cache_key` names one of
its loads, purely, from its name, provider, row schema and binds. The core keeps no cache and decides no freshness."""

import hashlib
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Protocol, Self, cast, overload

import pandas as pd
import pyarrow as pa

from trellis.data.frames import OnInvalid, arrow_schema, check_row, empty_frame, to_arrow, to_columns, validate_columns
from trellis.data.graph import RESERVED, Column, Fill, fits, is_list, need_type
from trellis.errors import InvalidData, NotReady
from trellis.schema import Row
from trellis.sources import Columns, SourceName

type Check = Callable[[pd.DataFrame, date], None] | Callable[[pd.DataFrame], None]


class _Frames(Protocol):
    @property
    def frames(self) -> Mapping[str, pd.DataFrame]: ...


@dataclass(frozen=True)
class Provider:
    """One backend implementation of a dataset: its source, its query, and optional pre-validation column mapping."""

    source: SourceName
    """The name of a source the environment defines, such as `positions_db`; `file` always exists."""
    query: str | Path
    """A SQL file for a database, a path for a REST API, or a file's path or URL for `file`."""
    rename: Mapping[str, str] = field(default_factory=dict)
    """Raw column renames applied before validation, `{raw_column: row_field}`, so differing backend column names map
    to the canonical `Row` without duplicating adapters."""
    transform: Callable[[Columns], Columns] | None = None
    """Pure column transform applied after `rename` and before validation, for unit conversions, flattening, or derived
    fields that a backend does not produce directly."""
    batch_size: int | None = None
    """How many values one call sends for this provider; None falls back to the dataset's or source's."""
    timeout: float | None = None
    """Seconds one call may take for this provider; None falls back to the dataset's or source's."""
    max_rows: int | None = None
    """The most rows one call may return for this provider; None falls back to the dataset's or source's."""

    def __post_init__(self) -> None:
        if any(value is not None and value <= 0 for value in (self.batch_size, self.timeout, self.max_rows)):
            msg = f"provider ({self.source}, {self.query}): batch_size, timeout and max_rows are positive where given"
            raise ValueError(msg)
        targets = list(self.rename.values())
        if len(set(targets)) != len(targets):
            msg = f"provider ({self.source}, {self.query}): rename maps more than one column to the same target: {dict(self.rename)}"
            raise ValueError(msg)

    def prepare(self, columns: Columns, *, name: str) -> Columns:
        """Apply `rename` and `transform` to raw columns before validation."""
        if self.rename:
            mapped: Columns = {}
            for column, values in columns.items():
                target = self.rename.get(column, column)
                if target in mapped:
                    msg = f"{name}: provider rename maps more than one column to {target!r}"
                    raise InvalidData(msg)
                mapped[target] = values
            columns = mapped
        if self.transform is not None:
            columns = self.transform(columns)
        return columns


@dataclass(frozen=True, eq=False)  # by identity: a dataset is a declaration, and its needs and fills are mappings
class Dataset:
    """One table: its row schema, where it comes from (a single `source` and `query`, or named `providers`), its key,
    what its query needs, and the rules its rows must meet."""

    name: str
    """Names its frame and its snapshot file: unique among a model's datasets."""
    row: type[Row]
    _: KW_ONLY
    key: tuple[str, ...]
    """Columns whose values no two rows share."""
    source: SourceName | None = None
    """The name of a source the environment defines, such as `positions_db`; `file` always exists. Omit when using
    `providers`."""
    query: str | Path | None = None
    """A SQL file for a database, a path for a REST API, or a file's path or URL for `file`. Omit when using
    `providers`."""
    providers: Mapping[str, Provider] = field(default_factory=dict)
    """Named backend implementations, such as `{"legacy": Provider(...), "project_one": Provider(...)}`. Mutually
    exclusive with `source` and `query`."""
    default_provider: str | None = None
    """Which entry of `providers` is used when the environment does not select one; defaults to the first declared."""
    needs: Mapping[str, object] = field(default_factory=dict)
    """The values its query takes beyond the as-of date, by name, each with its type: `str`, `int`, `float`, `date`,
    `datetime`, or `list[...]` of one, such as `{"item_ids": list[str]}`. A model's `Data` fills them with
    `.given(...)`."""
    per: str | None = None
    """The column that slices it per portfolio, such as `portfolio_id`: it is read in batches of the run's portfolios,
    and each portfolio's hooks see its own rows. None reads it whole."""
    on_invalid: OnInvalid = "fail"
    """`fail`: a row that fails validation fails the load. `drop`: it is left out, and saved, with its reason, in the
    run's `dropped/`."""
    max_invalid: float = 0.01
    """With `drop`, the most of its rows that may be dropped before the load fails, as a fraction."""
    allow_empty: bool | None = None
    """Whether no rows is acceptable; a load with none fails as not ready otherwise. None: true with `per`, false
    without."""
    check: Check | None = None
    """Rules across rows, called with `(frame, as_of_date)` or `(frame)` for undated datasets: it raises `ValueError`
    on rows that disagree, or `trellis.NotReady` when the data has not landed, as when it is stale."""
    batch_size: int | None = None
    """How many portfolios one call sends; None: its source's."""
    timeout: float | None = None
    """Seconds one call may take; None: its source's."""
    max_rows: int | None = None
    """The most rows one call may return; None: its source's."""
    batch_on: str | None = None
    """The list that is sent in batches: `portfolios` for a dataset with `per`, and otherwise its only list need. A
    dataset with two list needs and no `per` names one."""
    fills: Mapping[str, Fill] = field(default_factory=dict)
    """What fills each need, as `.given(...)` sets it."""
    cacheable: bool = False
    """Whether a `Loader` given a cache may answer a load of it from that cache, by `cache_key`, and keep each load
    that passes validation and `check`. False: it is always read from its layer or source."""

    def __post_init__(self) -> None:
        check_row(self.row)
        self._check_providers()
        fields = self.row.model_fields
        if missing := [column for column in self.key if column not in fields]:
            msg = f"dataset {self.name}: its key names {missing}, which are not fields of {self.row.__name__}"
            raise TypeError(msg)
        if self.per is not None and self.per not in fields:
            msg = f"dataset {self.name}: per={self.per!r} is not a field of {self.row.__name__}: name the column that holds each row's portfolio id"
            raise TypeError(msg)
        self._check_needs()
        if any(value is not None and value <= 0 for value in (self.batch_size, self.timeout, self.max_rows)):
            msg = f"dataset {self.name}: batch_size, timeout and max_rows are positive where given"
            raise ValueError(msg)
        if not 0 <= self.max_invalid <= 1:
            msg = f"dataset {self.name}: max_invalid is a fraction of its rows, from 0 to 1, not {self.max_invalid}"
            raise ValueError(msg)

    def _check_providers(self) -> None:
        if self.providers:
            if self.source is not None or self.query is not None:
                msg = f"dataset {self.name}: give either source and query, or providers, not both"
                raise TypeError(msg)
            if self.default_provider is None:
                object.__setattr__(self, "default_provider", next(iter(self.providers)))
            elif self.default_provider not in self.providers:
                msg = f"dataset {self.name}: default_provider={self.default_provider!r} is not one of its providers, {sorted(self.providers)}"
                raise ValueError(msg)
        else:
            if self.default_provider is not None:
                msg = f"dataset {self.name}: default_provider={self.default_provider!r} requires providers"
                raise ValueError(msg)
            if self.source is None or self.query is None:
                msg = f"dataset {self.name}: give both source and query, or providers"
                raise TypeError(msg)

    def _check_needs(self) -> None:
        for name, annotation in self.needs.items():
            need_type(name, annotation, dataset=self.name)
        if reserved := sorted(set(self.needs) & set(RESERVED)):
            msg = f"dataset {self.name}: {reserved} are binds every query takes, not needs: name the need otherwise"
            raise TypeError(msg)
        lists = [name for name, annotation in self.needs.items() if is_list(annotation)]
        if self.batch_on is None:
            if self.per is None and len(lists) > 1:
                msg = f"dataset {self.name}: it has two list needs, {lists}, and no per: say which is sent in batches, with batch_on"
                raise TypeError(msg)
            object.__setattr__(self, "batch_on", "portfolios" if self.per is not None else lists[0] if lists else None)
        elif self.batch_on != "portfolios" and self.batch_on not in lists:
            msg = f"dataset {self.name}: batch_on={self.batch_on!r} is not one of its list needs, {lists}{', nor portfolios' if self.per else ''}"
            raise TypeError(msg)
        elif self.batch_on == "portfolios" and self.per is None:
            msg = f"dataset {self.name}: batch_on='portfolios' needs per, the column that holds each row's portfolio id"
            raise TypeError(msg)
        if unknown := sorted(set(self.fills) - set(self.needs)):
            msg = f"dataset {self.name}: it has no need named {unknown}; its needs are {sorted(self.needs) or 'none'}"
            raise TypeError(msg)
        for name, fill in self.fills.items():
            if not fits(self.needs[name], fill):
                msg = f"dataset {self.name}: need {name} is {self.needs[name]!r}, which {fill!r} cannot fill: a column fills a list of its values' type"
                raise TypeError(msg)

    def provider(self, name: str | None = None) -> Provider:
        """One backend `Provider` of this dataset: `name` if given, else its default provider (or its single
        `(source, query)` wrapped as a `Provider`)."""
        if self.providers:
            chosen = self.default_provider if name is None else name
            if chosen is None or chosen not in self.providers:
                msg = f"dataset {self.name}: no provider {chosen!r}; its providers are {sorted(self.providers)}"
                raise LookupError(msg)
            return self.providers[chosen]
        if name is not None:
            msg = f"dataset {self.name}: no provider {name!r}; it declares a single source ({self.source}) and no named providers"
            raise LookupError(msg)
        return Provider(source=cast("SourceName", self.source), query=cast("str | Path", self.query))

    def all_providers(self) -> dict[str | None, Provider]:
        """Every backend `Provider` this dataset declares, keyed by provider name (`None` for a single-source dataset)."""
        return dict(self.providers.items()) if self.providers else {None: self.provider()}

    def using(self, name: str) -> Dataset:
        """This dataset pinned to one named provider from its `providers`, e.g. `PRICES.using("project_one")`."""
        chosen = self.provider(name)
        return replace(self, providers={name: chosen}, default_provider=name)

    def given(self, **fills: Fill) -> Dataset:
        """This dataset with its needs filled: `SCORES.given(item_ids=positions["item_id"])`. Each need is filled by a
        column of another dataset, a union of columns, or `trellis.compute(fn, *inputs)`."""
        return replace(self, fills={**self.fills, **fills})

    def __getitem__(self, column: str) -> Column:
        """One of its columns, as the values that fill another dataset's list need: `positions["item_id"]`."""
        if column not in self.row.model_fields:
            msg = f"dataset {self.name} has no column {column!r}: its columns are {list(self.row.model_fields)}"
            raise KeyError(msg)
        return Column(self.name, column, self.row.model_fields[column].annotation)

    def depends_on(self) -> tuple[str, ...]:
        """The names of the datasets its fills read, which load before it."""
        return tuple(dict.fromkeys(name for fill in self.fills.values() for name in fill.datasets()))

    @overload
    def __get__(self, instance: None, owner: type) -> Self: ...
    @overload
    def __get__(self, instance: _Frames, owner: type) -> pd.DataFrame: ...
    def __get__(self, instance: _Frames | None, owner: type) -> Self | pd.DataFrame:
        return self if instance is None else instance.frames[self.name]

    def file(self, path: str | Path) -> Dataset:
        """The same dataset read from a Parquet or CSV file, for a what-if or a test: `positions = POSITIONS.file(...)`."""
        return replace(self, source="file", query=path, providers={}, default_provider=None)

    @property
    def empty_ok(self) -> bool:
        """Whether a load of no rows is acceptable."""
        return self.allow_empty if self.allow_empty is not None else self.per is not None

    def arrow_schema(self) -> pa.Schema:
        """Canonical PyArrow schema derived from this dataset's `row` model."""
        return arrow_schema(self.row)

    def cache_key(self, provider: str | None, binds: Mapping[str, object]) -> str:
        """A deterministic SHA-256 hex digest naming one load of this dataset: its name, the `provider` that answers it
        (None for a single source), its row schema, as canonical JSON of its Arrow fields and its fields' rules, and its
        `binds`, sorted by name. A change to any of them is another key, so a cache never answers with rows of another
        schema, provider or bind. A list and a tuple of the same values are the same bind; a date and its text are
        not."""
        fields = [[item.name, str(item.type), item.nullable] for item in self.arrow_schema()]
        schema = {"arrow": fields, "rules": self.row.model_json_schema(mode="validation")}
        canonical = {name: _canonical(value, dataset=self.name, bind=name) for name, value in sorted(binds.items())}
        text = json.dumps([self.name, provider, schema, canonical], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()

    def validate(self, columns: Columns, *, saved: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Raw columns, as one fetch returned them, to this dataset's typed frame, and the rows it dropped, as text with
        their reasons. `saved` columns, a snapshot's, may lack a field with a default, and are always held to `fail`."""
        return validate_columns(self.row, columns, name=self.name, key=self.key, on_invalid="fail" if saved else self.on_invalid, saved=saved)

    def to_frame(self, columns: Columns, *, saved: bool = False) -> pd.DataFrame:
        """Raw columns to this dataset's typed frame, every row required to pass: for a test's rows, or a snapshot's."""
        return validate_columns(self.row, columns, name=self.name, key=self.key, saved=saved)[0]

    def to_arrow(self, columns: Columns, *, saved: bool = False) -> pa.Table:
        """Raw columns validated against `row` and returned as a PyArrow Table conforming to `arrow_schema()`."""
        return to_arrow(self.row, self.to_frame(columns, saved=saved))

    def finish(self, parts: Sequence[tuple[pd.DataFrame, pd.DataFrame]], as_of_date: date | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
        """The frame and the dropped rows of every fetch of one load, as one frame, held to the rules across fetches:
        a key two fetches share, as when a query ignores its batch's ids, fails under `fail` and drops every row of it
        under `drop`; more than `max_invalid` dropped fails; no rows, where none is not acceptable, is not ready; and
        then `check`. Raises `InvalidData` or `NotReady`."""
        frames = [frame for frame, _ in parts if len(frame)]
        frame = pd.concat(frames, ignore_index=True) if frames else empty_frame(self.row)
        dropped = pd.concat([d for _, d in parts if len(d)], ignore_index=True) if any(len(d) for _, d in parts) else pd.DataFrame(columns=[*self.row.model_fields, "reason"])
        if len(frames) > 1 and self.key and (shared := frame.duplicated(list(self.key), keep=False)).any():
            examples = frame.loc[shared, list(self.key)].head(3).to_dict("records")
            if self.on_invalid == "fail":
                msg = f"{self.name}: duplicate {self.key} across batches, e.g. {examples}: does the query filter on its batch's ids?"
                raise InvalidData(msg, _as_text(frame.loc[shared], "a key another batch returned too"))
            dropped = pd.concat([dropped, _as_text(frame.loc[shared], f"{', '.join(self.key)} returned by more than one batch")], ignore_index=True)
            frame = frame.loc[~shared].reset_index(drop=True)
        if (rows := len(frame) + len(dropped)) and len(dropped) / rows > self.max_invalid:
            msg = f"{self.name}: {len(dropped)} of {rows} rows fail validation, more than its max_invalid of {self.max_invalid:.2%}"
            raise InvalidData(msg, dropped)
        if rows == 0 and not self.empty_ok:
            when = f" for {as_of_date}" if as_of_date is not None else ""
            msg = f"{self.name}: no rows{when}: has its data landed? Set allow_empty=True on the dataset if none is acceptable"
            raise NotReady(msg)
        if self.check is not None:
            try:
                _run_check(self.check, frame, as_of_date, name=self.name)
            except NotReady:
                raise
            except ValueError as error:
                msg = f"{self.name}: its check failed: {error}"
                raise InvalidData(msg) from error
        return frame, dropped


def _run_check(check: Check, frame: pd.DataFrame, as_of_date: date | None, *, name: str) -> None:
    """Invoke a dataset's `check` with `(frame)` for a 1-arg undated check, or `(frame, as_of_date)` for a 2-arg check."""
    signature = inspect.signature(check)
    positional = [p for p in signature.parameters.values() if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in signature.parameters.values())
    if len(positional) == 1 and not has_varargs:
        cast("Callable[[pd.DataFrame], None]", check)(frame)
        return
    if as_of_date is None:
        if len(positional) >= 2 and positional[1].default is not inspect.Parameter.empty:
            cast("Callable[[pd.DataFrame], None]", check)(frame)
            return
        msg = f"{name}: its check takes as_of_date, which was not given"
        raise TypeError(msg)
    cast("Callable[[pd.DataFrame, date], None]", check)(frame, as_of_date)


def _canonical(value: object, *, dataset: str, bind: str) -> object:
    """A bind as plain JSON for `Dataset.cache_key`: a date or datetime tagged, so it never equals its text, and a list
    or tuple as a list."""
    match value:
        case None | bool() | int() | float() | str():
            return value
        case datetime():
            return {"$datetime": value.isoformat()}
        case date():
            return {"$date": value.isoformat()}
        case tuple() | list():
            return [_canonical(item, dataset=dataset, bind=bind) for item in cast("Sequence[object]", value)]
        case _:
            msg = f"dataset {dataset}: bind {bind}={value!r} is a {type(value).__name__}, which no cache key holds: a bind is a str, int, float, date, datetime, or a list of one"
            raise TypeError(msg)


def _as_text(frame: pd.DataFrame, reason: str) -> pd.DataFrame:
    """Typed rows as dropped rows are saved: each value as text, null as null, with their `reason`."""
    columns = to_columns(frame)
    text = {column: pd.Series([None if value is None else str(value) for value in values], dtype=object) for column, values in columns.items()}
    return pd.DataFrame({**text, "reason": pd.Series([reason] * len(frame), dtype=object)})  # object: a null stays None
