"""The tables a decision returns, held to their rows, by `fi_core.data.row.conform`, the boundary every table crosses:
one portfolio's table, a table stacked across a group's portfolios, and a group's metrics. And the one place a typed
frame becomes the Arrow table a snapshot saves, and back. Pure: no I/O."""

import functools
import math
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from typing import cast

import numpy as np
import pandas as pd
import pyarrow as pa
from fi_core.data.row import Row, arrow_schema, conform, empty, frame
from fi_core.errors import InvalidData
from pydantic import create_model

STACKED_BY = "portfolio_id"
"""The column a stacked result table, metrics frame or reasons mapping names each row's portfolio by."""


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


def _filled(row: type[Row], data: pd.DataFrame, *, name: str, extra: Collection[str] = ()) -> pd.DataFrame:
    """Check `data`'s columns against `row` and `extra`: refuse duplicate columns, unknown columns, and missing
    required columns (optional columns with defaults are filled by `conform`), and return `data` with a clean index."""
    _check_unique_columns(data, where=f"table {name}")
    if unknown := sorted(str(column) for column in data.columns if column not in row.model_fields and column not in extra):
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


@functools.cache
def _stacked_row(row: type[Row]) -> type[Row]:
    """`row` with a required `portfolio_id`, to hold a stacked table to the code that holds one portfolio's."""
    return cast("type[Row]", create_model(f"Stacked{row.__name__}", __base__=row, **{STACKED_BY: (str, ...)}))  # ty: ignore[no-matching-overload] -- the field's name is a constant


def validate_stacked_result(row: type[Row], data: object, *, name: str, key: Sequence[str], allowed: Collection[str]) -> tuple[pd.DataFrame, dict[str, list[str]]]:
    """A table stacked across portfolios, as `solve_group` returns it through `Results.stacked`: its typed frame,
    `portfolio_id` first, of the rows of every portfolio whose rows all pass, and each failing portfolio's reasons.
    What is wrong with the frame as a whole, as a missing column, a null or unknown `portfolio_id`, raises `TypeError`
    or `ValueError`; a row that breaks its type, or shares its key with another of its portfolio's rows, fails its
    portfolio alone."""
    if not isinstance(data, pd.DataFrame):
        msg = f"table {name} is a {type(data).__name__}, not a pandas DataFrame"
        raise TypeError(msg)
    if STACKED_BY not in data.columns:
        msg = f"table {name} has no {STACKED_BY} column: a stacked table names each row's portfolio"
        raise ValueError(msg)
    data = _filled(row, data, name=name, extra=(STACKED_BY,))
    ids = data[STACKED_BY].tolist()
    if any(not isinstance(found, str) for found in ids):
        msg = f"table {name} has a {STACKED_BY} that is null or not a str"
        raise ValueError(msg)
    if unknown := sorted(set(ids) - set(allowed)):
        msg = f"table {name} has rows of portfolios {unknown[:5]}, which are not this group's ready portfolios"
        raise ValueError(msg)
    order = [STACKED_BY, *row.model_fields]
    if not len(data):
        return empty(_stacked_row(row))[order], {}
    table, dropped = conform(data, _stacked_row(row), name=f"table {name}", key=(STACKED_BY, *key) if key else (), on_invalid="drop", missing="default")
    good = frame(table)
    failed: dict[str, list[str]] = {}
    seen: dict[str, set[str]] = {}
    for portfolio_id, reason in zip(dropped[STACKED_BY], dropped["reason"], strict=True):
        pid = str(portfolio_id)
        text = str(reason)
        known = seen.setdefault(pid, set())
        if text not in known:
            known.add(text)
            failed.setdefault(pid, []).append(text)
    if failed:
        good = good[~good[STACKED_BY].isin(list(failed))].reset_index(drop=True)
    return good[order], failed


def nonfinite(metrics: Mapping[str, float]) -> list[str]:
    """Why each metric that is not a finite number may not be saved: a snapshot's metrics are finite floats."""
    return [
        f"metric {name} is {value!r}, not a finite number"
        for name, value in metrics.items()
        if isinstance(value, bool | np.bool_) or not (isinstance(value, float | int | np.floating | np.integer) and math.isfinite(value))
    ]


def _read_numeric_metric_column(metric: str, series: pd.Series, ids: list[str], values: dict[str, dict[str, float]], failed: dict[str, list[str]]) -> None:
    arr = series.to_numpy(dtype=np.float64, na_value=np.nan)
    finite = np.isfinite(arr)
    floats = arr.tolist()
    if bool(finite.all()):
        for pid, number in zip(ids, floats, strict=True):
            values[pid][metric] = number
        return
    plain_float = pd.api.types.is_float_dtype(series.dtype) and not isinstance(series.dtype, pd.api.extensions.ExtensionDtype)
    for i, (pid, number) in enumerate(zip(ids, floats, strict=True)):
        if finite[i]:
            values[pid][metric] = number
            continue
        raw = number if plain_float else series.iloc[i]
        kind = "not a finite number" if isinstance(raw, float | np.floating) else "not a number"
        shown = float(raw) if isinstance(raw, float | np.floating) else raw
        failed.setdefault(pid, []).append(f"metric {metric} is {shown!r}, {kind}")


def _read_metric_column(metric: str, series: pd.Series, ids: list[str], values: dict[str, dict[str, float]], failed: dict[str, list[str]]) -> None:
    if pd.api.types.is_bool_dtype(series.dtype):
        for pid, raw in zip(ids, series.tolist(), strict=True):
            failed.setdefault(pid, []).append(f"metric {metric} is {raw!r}, not a number")
        return
    if pd.api.types.is_numeric_dtype(series.dtype):
        _read_numeric_metric_column(metric, series, ids, values, failed)
        return
    for pid, raw in zip(ids, series.tolist(), strict=True):
        if isinstance(raw, bool | np.bool_) or not isinstance(raw, int | float | np.integer | np.floating):
            failed.setdefault(pid, []).append(f"metric {metric} is {raw!r}, not a number")
            continue
        number = float(raw)
        if not math.isfinite(number):
            failed.setdefault(pid, []).append(f"metric {metric} is {number!r}, not a finite number")
        else:
            values[pid][metric] = number


def validate_metrics_frame(data: object, *, allowed: Collection[str]) -> tuple[dict[str, dict[str, float]], dict[str, list[str]]]:
    """A wide frame of metrics, a row per portfolio, `portfolio_id` and a column per metric: each portfolio's metrics,
    and the reasons of each whose row holds a null, bool, string, or a value that is not a finite number. A frame that
    is not one, has duplicate columns, lacks `portfolio_id`, or names a portfolio twice or one not `allowed` raises
    `TypeError` or `ValueError`."""
    if not isinstance(data, pd.DataFrame):
        msg = f"metrics is a {type(data).__name__}, not a pandas DataFrame with {STACKED_BY} and a column per metric"
        raise TypeError(msg)
    _check_unique_columns(data, where="metrics")
    if STACKED_BY not in data.columns:
        msg = f"metrics has no {STACKED_BY} column: it is a row per portfolio, with a column per metric"
        raise ValueError(msg)
    raw = data[STACKED_BY].tolist()
    ids = [found for found in raw if isinstance(found, str)]
    if len(ids) != len(raw):
        msg = f"metrics has a {STACKED_BY} that is null or not a str"
        raise ValueError(msg)
    if repeated := sorted({found for found, count in Counter(ids).items() if count > 1}):
        msg = f"metrics has more than one row for portfolios {repeated[:5]}"
        raise ValueError(msg)
    if unknown := sorted(set(ids) - set(allowed)):
        msg = f"metrics has rows of portfolios {unknown[:5]}, which are not this group's ready portfolios"
        raise ValueError(msg)
    values: dict[str, dict[str, float]] = {pid: {} for pid in ids}
    failed: dict[str, list[str]] = {}
    if not ids:
        return values, failed
    for column in data.columns:
        if column != STACKED_BY:
            _read_metric_column(str(column), data[column], ids, values, failed)
    return values, failed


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
