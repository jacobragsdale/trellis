"""Layers and patches: where a run's datasets come from when not from their sources, and the small changes laid over
them. Each dataset of a run is answered by the first layer that has it, and otherwise by its source:

- a folder of files, one per dataset, `NAME.csv` or `NAME.parquet`, such as a model's fixture;
- a saved run, whose `inputs/NAME.parquet` holds each dataset as it loaded.

A layer answers a dataset whole, cut to the run's portfolios where the dataset has `per`, and its needs are not
computed. On top, a patch folder holds files that change rows by key as each dataset lands, so what depends on a
dataset sees it patched: `NAME.csv` or `NAME.parquet` upserts, a matching row taking the file's columns and keeping its
others, and a new key appended with nulls where the file has no column; `NAME.delete.csv` lists keys to delete. A
patched frame is validated again, always as `fail`.

Fixtures, replaying a saved run after the model gains a dataset, and what-ifs on production data are all layers and
patches. Reading files, these run in the parent process alone."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

import pandas as pd

from trellis.data.dataset import Dataset
from trellis.data.frames import column_values, empty_frame, to_columns
from trellis.errors import InvalidData
from trellis.schema import Model
from trellis.sources import Columns
from trellis.sources.file import FileSource
from trellis.storage import Root

type Part = tuple[pd.DataFrame, pd.DataFrame]
type Fetch = Callable[[Dataset], Part]
"""Reads a dataset from a file through the run's loader, so it is validated and recorded as any load is."""


class Layer(Protocol):
    """Somewhere a run's datasets may be read from instead of their sources."""

    @property
    def name(self) -> str:
        """How the run's record names it: `folder:PATH` or `run:RUN_ID`."""
        ...

    def answers(self, dataset: Dataset) -> bool: ...

    def read(self, dataset: Dataset, fetch: Fetch) -> Part:
        """The dataset whole, validated: its rows, and those it dropped."""
        ...

    def as_of_date(self) -> date | None:
        """The date its data is of, which a run takes unless it is given one; None where it does not say."""
        ...


@dataclass(frozen=True)
class FolderLayer:
    """A folder of files, one per dataset, `NAME.parquet` or `NAME.csv`, and `fixture.json` with its date."""

    root: Root

    @property
    def name(self) -> str:
        return f"folder:{self.root.location}"

    def file(self, dataset: Dataset) -> Root | None:
        return next((file for suffix in (".parquet", ".csv") if (file := self.root / f"{dataset.name}{suffix}").exists()), None)

    def answers(self, dataset: Dataset) -> bool:
        return self.file(dataset) is not None

    def read(self, dataset: Dataset, fetch: Fetch) -> Part:
        file = self.file(dataset)
        if file is None:
            msg = f"{self.root.location} has no file for {dataset.name}"
            raise FileNotFoundError(msg)
        return fetch(dataset.file(file.location if "://" in file.location else Path(file.location)))

    def as_of_date(self) -> date | None:
        if not (file := self.root / "fixture.json").exists():
            return None
        return date.fromisoformat(json.loads(file.read_bytes())["as_of_date"])


@dataclass(frozen=True)
class SnapshotLayer:
    """A saved run: each dataset as it loaded, in its `inputs/`, read through the row model as it is now."""

    root: Root

    @property
    def name(self) -> str:
        return f"run:{self.root.name}"

    def answers(self, dataset: Dataset) -> bool:
        return (self.root / "inputs" / f"{dataset.name}.parquet").exists()

    def read(self, dataset: Dataset, fetch: Fetch) -> Part:  # noqa: ARG002 -- a snapshot is read as saved, not fetched
        file = self.root / "inputs" / f"{dataset.name}.parquet"
        try:
            frame = dataset.to_frame(to_columns(file.read_frame()[0]), saved=True)
        except ValueError as error:
            error.add_note(f"while reading {file.location}")
            raise
        return frame, pd.DataFrame(columns=[*dataset.row.model_fields, "reason"])

    def as_of_date(self) -> date | None:
        return date.fromisoformat(json.loads((self.root / "run.json").read_bytes())["as_of_date"])


def is_snapshot(root: Root) -> bool:
    return (root / "run.json").exists()


class Patched(Model):
    """One patch file applied, as the run's record lists it."""

    folder: str
    dataset: str
    upserted: int = 0
    """Rows the file changed or added."""
    deleted: int = 0


@dataclass(frozen=True)
class Patches:
    """Patch folders, applied in order as each dataset lands."""

    folders: Sequence[Root]
    applied: list[Patched] = field(default_factory=list)
    """What applied, as the run's record lists it; filled as datasets land."""

    def check(self, names: Sequence[str]) -> None:
        """Refuse a patch file that names no dataset the run reads: a misspelled file would otherwise patch nothing."""
        for folder in self.folders:
            if not folder.is_dir():
                msg = f"patches {folder.location} is not a folder"
                raise FileNotFoundError(msg)
            for file in folder.children():
                stem = file.name.removesuffix(".csv").removesuffix(".parquet").removesuffix(".delete")
                if file.name.endswith((".csv", ".parquet")) and stem not in names:
                    msg = f"patch {file.location} names no dataset the model reads: the datasets are {sorted(names)}"
                    raise LookupError(msg)

    def apply(self, dataset: Dataset, frame: pd.DataFrame) -> pd.DataFrame:
        """`frame` with every patch of `dataset` applied, in folder order, and validated again, always as `fail`."""
        for folder in self.folders:
            upserts = next((file for suffix in (".parquet", ".csv") if (file := folder / f"{dataset.name}{suffix}").exists()), None)
            deletes = folder / f"{dataset.name}.delete.csv"
            if upserts is None and not deletes.exists():
                continue
            upserted = deleted = 0
            columns = to_columns(frame)
            if upserts is not None:
                columns, upserted = _upsert(dataset, columns, _read(upserts), where=upserts.location)
            if deletes.exists():
                columns, deleted = _delete(dataset, columns, _read(deletes), where=deletes.location)
            try:
                frame = dataset.to_frame(columns) if columns else empty_frame(dataset.row)
            except InvalidData as error:
                error.add_note(f"while patching {dataset.name} from {folder.location}")
                raise
            self.applied.append(Patched(folder=folder.location, dataset=dataset.name, upserted=upserted, deleted=deleted))
        return frame


def _read(file: Root) -> Columns:
    return FileSource().fetch(file.location, {})


def _keys(dataset: Dataset, columns: Columns, *, where: str) -> list[tuple[object, ...]]:
    """Each row's key, typed by the row model, so a patch's `"5"` matches a frame's `5`."""
    if missing := [k for k in dataset.key if k not in columns]:
        msg = f"{where}: a patch of {dataset.name} needs its key columns, and {missing} is missing"
        raise InvalidData(msg)
    typed = [column_values(dataset.row, k, columns[k], name=f"{where}: {dataset.name}") for k in dataset.key]
    return list(zip(*typed, strict=True)) if typed else []


def _upsert(dataset: Dataset, columns: Columns, patch: Columns, *, where: str) -> tuple[Columns, int]:
    if unknown := sorted(set(patch) - set(dataset.row.model_fields)):
        msg = f"{where}: {dataset.name} has no columns {unknown}: a patch sets columns of its row model alone"
        raise InvalidData(msg)
    fields = list(dataset.row.model_fields)
    merged = {column: list(columns.get(column, [])) for column in fields}
    position = {key: i for i, key in enumerate(_keys(dataset, merged, where=where))} if merged and merged[fields[0]] else {}
    keys = _keys(dataset, patch, where=where)
    for j, key in enumerate(keys):
        if (i := position.get(key)) is not None:
            for column, values in patch.items():
                merged[column][i] = values[j]
        else:
            position[key] = len(merged[fields[0]])
            for column in fields:
                merged[column].append(patch[column][j] if column in patch else None)
    return merged, len(keys)


def _delete(dataset: Dataset, columns: Columns, patch: Columns, *, where: str) -> tuple[Columns, int]:
    if not columns:
        return columns, 0
    doomed = set(_keys(dataset, patch, where=where))
    keep = [i for i, key in enumerate(_keys(dataset, columns, where=where)) if key not in doomed]
    rows = len(next(iter(columns.values())))
    return {column: [values[i] for i in keep] for column, values in columns.items()}, rows - len(keep)


def first_date(layers: Sequence[Layer]) -> date | None:
    """The date of the first layer that says one."""
    return layers[0].as_of_date() if layers else None


def answering(layers: Sequence[Layer], datasets: Mapping[str, Dataset]) -> dict[str, Layer]:
    """The layer that answers each dataset that one does, by the dataset's name: the first that has it."""
    return {dataset.name: layer for dataset in datasets.values() for layer in [next((layer for layer in layers if layer.answers(dataset)), None)] if layer is not None}
