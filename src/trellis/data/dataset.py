"""`Dataset`: one table's row schema, source, query and key, and the rules its rows must meet, declared once beside its
row model. A declaration only: importing one opens nothing, so model code can import the row models beside it. The
`Loader` fetches them. On a model's `Data` class, a dataset is a descriptor: the class attribute is the `Dataset`, and
the instance attribute its frame.

Every query takes the as-of date, as `as_of_date`; a dataset read per portfolio, one with `per`, also takes the batch's
portfolio ids, as `portfolios`; and a dataset with `needs` takes their values, which the model's `Data` fills from
other datasets with `.given(...)` (`trellis.data.graph`). Params never change what is loaded, so a sweep can run every
variant from one snapshot."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Protocol, Self, overload

import pandas as pd

from trellis.data.frames import OnInvalid, check_row, empty_frame, to_columns, validate_columns
from trellis.data.graph import RESERVED, Column, Fill, fits, is_list, need_type
from trellis.errors import InvalidData, NotReady
from trellis.schema import Row
from trellis.sources import Columns, SourceName


class _Frames(Protocol):
    @property
    def frames(self) -> Mapping[str, pd.DataFrame]: ...


@dataclass(frozen=True, eq=False)  # by identity: a dataset is a declaration, and its needs and fills are mappings
class Dataset:
    """One table: its row schema, where it comes from, its key, what its query needs, and the rules its rows must
    meet."""

    name: str
    """Names its frame and its snapshot file: unique among a model's datasets."""
    row: type[Row]
    _: KW_ONLY
    source: SourceName
    """The name of a source the environment defines, such as `positions_db`; `file` always exists."""
    query: str | Path
    """A SQL file for a database, a path for a REST API, or a file's path or URL for `file`."""
    key: tuple[str, ...]
    """Columns whose values no two rows share."""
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
    check: Callable[[pd.DataFrame, date], None] | None = None
    """Rules across rows, called with the frame and the as-of date: it raises `ValueError` on rows that disagree, or
    `trellis.NotReady` when the data has not landed, as when it is stale."""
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

    def __post_init__(self) -> None:
        check_row(self.row)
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
        return replace(self, source="file", query=path)

    @property
    def empty_ok(self) -> bool:
        """Whether a load of no rows is acceptable."""
        return self.allow_empty if self.allow_empty is not None else self.per is not None

    def validate(self, columns: Columns, *, saved: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Raw columns, as one fetch returned them, to this dataset's typed frame, and the rows it dropped, as text with
        their reasons. `saved` columns, a snapshot's, may lack a field with a default, and are always held to `fail`."""
        return validate_columns(self.row, columns, name=self.name, key=self.key, on_invalid="fail" if saved else self.on_invalid, saved=saved)

    def to_frame(self, columns: Columns, *, saved: bool = False) -> pd.DataFrame:
        """Raw columns to this dataset's typed frame, every row required to pass: for a test's rows, or a snapshot's."""
        return validate_columns(self.row, columns, name=self.name, key=self.key, saved=saved)[0]

    def finish(self, parts: Sequence[tuple[pd.DataFrame, pd.DataFrame]], as_of_date: date) -> tuple[pd.DataFrame, pd.DataFrame]:
        """The frame and the dropped rows of every fetch of one load, as one frame, held to the rules across fetches:
        a key two fetches share, as when a query ignores its batch's ids, fails under `fail` and drops every row of it
        under `drop`; more than `max_invalid` dropped fails; no rows, where none is not acceptable, is not ready; and
        then `check`. Raises `InvalidData` or `NotReady`."""
        frames = [frame for frame, _ in parts if len(frame)]
        frame = pd.concat(frames, ignore_index=True) if frames else empty_frame(self.row)
        dropped = pd.concat([d for _, d in parts if len(d)], ignore_index=True) if any(len(d) for _, d in parts) else pd.DataFrame(columns=[*self.row.model_fields, "reason"])
        if len(frames) > 1 and (shared := frame.duplicated(list(self.key), keep=False)).any():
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
            msg = f"{self.name}: no rows for {as_of_date}: has its data landed? Set allow_empty=True on the dataset if none is acceptable"
            raise NotReady(msg)
        if self.check is not None:
            try:
                self.check(frame, as_of_date)
            except NotReady:
                raise
            except ValueError as error:
                msg = f"{self.name}: its check failed: {error}"
                raise InvalidData(msg) from error
        return frame, dropped


def _as_text(frame: pd.DataFrame, reason: str) -> pd.DataFrame:
    """Typed rows as dropped rows are saved: each value as text, null as null, with their `reason`."""
    columns = to_columns(frame)
    text = {column: pd.Series([None if value is None else str(value) for value in values], dtype=object) for column, values in columns.items()}
    return pd.DataFrame({**text, "reason": pd.Series([reason] * len(frame), dtype=object)})  # object: a null stays None
