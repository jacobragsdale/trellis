"""The tables a decision returns, held to their rows, by `fi_core.data.row.conform`, the boundary every table crosses.
And the one place a typed
frame becomes the Arrow table a snapshot saves, and back. Pure: no I/O."""

import functools
import math
from collections import Counter
from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
from fi_core.data.row import Row, arrow_schema, conform, empty, frame
from fi_core.errors import InvalidData

STACKED_BY = "portfolio_id"
"""The column a stacked result table names each row's portfolio by."""


def to_arrow(frame_: pd.DataFrame, schema: pa.Schema) -> pa.Table:
    """A frame `conform` typed, as a table in `schema`: what a snapshot saves, and `frame` reads back to the same frame."""
    return pa.Table.from_pandas(frame_.reset_index(drop=True), schema=schema, preserve_index=False)


@functools.cache
def stacked_schema(row: type[Row]) -> pa.Schema:
    """`row`'s schema with `portfolio_id` first: a result table stacked across portfolios."""
    return pa.schema([pa.field(STACKED_BY, pa.string(), nullable=False), *arrow_schema(row)])


def typed(row: type[Row], frames: Sequence[pd.DataFrame], *, name: str) -> pd.DataFrame:
    """Frames this code built, as one frame held to `row`, for what others read, such as a snapshot's records of each
    portfolio. A field no frame has, such as `gap` when no solve was an integer one, is null or its default; a column
    `row` has no field for is an error, so the schema cannot fall behind the code."""
    rows = [part for part in frames if len(part)]
    if not rows:
        return empty(row)
    return frame(conform(pd.concat(rows, ignore_index=True), row, name=name, missing="default")[0])


def _check_unique_columns(data: pd.DataFrame, *, where: str) -> None:
    if data.columns.has_duplicates:
        repeated = sorted(name for name, count in Counter(str(column) for column in data.columns).items() if count > 1)
        msg = f"{where} has duplicate columns {repeated}"
        raise ValueError(msg)


def _filled(row: type[Row], data: pd.DataFrame, *, name: str) -> pd.DataFrame:
    """Check `data`'s columns against `row`: refuse duplicate columns, unknown columns, and missing
    required columns (optional columns with defaults are filled by `conform`), and return `data` with a clean index."""
    _check_unique_columns(data, where=f"table {name}")
    if unknown := sorted(str(column) for column in data.columns if column not in row.model_fields):
        msg = f"table {name} has columns {unknown}, which {row.__name__} has no fields for: return exactly its columns"
        raise ValueError(msg)
    if missing := [column for column, info in row.model_fields.items() if column not in data.columns and info.is_required()]:
        msg = f"table {name} has no {missing[0]} column, and {row.__name__}.{missing[0]} has no default"
        raise ValueError(msg)
    return data.reset_index(drop=True)


def validate_result(row: type[Row], data: object, *, name: str, key: Sequence[str] = ()) -> pd.DataFrame:
    """A table a model's `solve` returned, as `row`'s typed frame: exactly `row`'s columns, a field with a default
    filled where its column is missing, and `key` unique. A failure raises `ValueError`, naming the table and the
    column."""
    if not isinstance(data, pd.DataFrame):
        msg = f"table {name} is a {type(data).__name__}, not a pandas DataFrame"
        raise TypeError(msg)
    data = _filled(row, data, name=name)
    if not len(data):
        return empty(row)
    return frame(conform(data, row, name=f"table {name}", key=key, missing="default")[0])


def nonfinite(metrics: Mapping[str, float]) -> list[str]:
    """Why each metric that is not a finite number may not be saved: a snapshot's metrics are finite floats."""
    return [
        f"metric {name} is {value!r}, not a finite number"
        for name, value in metrics.items()
        if isinstance(value, bool | np.bool_) or not (isinstance(value, float | int | np.floating | np.integer) and math.isfinite(value))
    ]


def read_saved(row: type[Row], data: pd.DataFrame, *, name: str) -> pd.DataFrame:
    """A snapshot's frame of `row`, as the row is now: a column the row gained since is filled with its default, and
    one it dropped is ignored. Raises `InvalidData` when a column the row needs, with no default, is missing."""
    if not len(data):
        return empty(row)
    try:
        return frame(conform(data, row, name=name, extra="ignore", missing="default", stored=True)[0])
    except InvalidData as error:
        error.add_note(f"{name} was saved before {row.__name__} changed: give a field it gained a default, or run the date again")
        raise
