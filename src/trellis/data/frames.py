"""Row schemas to typed DataFrames and canonical PyArrow tables.

Columns are validated one at a time, with a pydantic `TypeAdapter(list[T])` per field. That is about 5x faster than a
model per row (100k bonds: ~85ms vs ~460ms), at one cost: field rules must live in the annotation
(`Annotated[float, Field(gt=0)]`, `AfterValidator`). A row model with `@field_validator` or `@model_validator` is
refused rather than silently half-validated.
"""

import functools
import math
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from types import NoneType
from typing import Annotated, Literal, TypeAliasType, get_args, get_origin

import pandas as pd
import pyarrow as pa
from pydantic import AwareDatetime, TypeAdapter, ValidationError, create_model
from pydantic.fields import FieldInfo

from trellis.errors import InvalidData
from trellis.schema import Id, Row
from trellis.sources import Columns

type Dtype = str | pd.CategoricalDtype


FAILURES_SHOWN = 20
"""How many failing rows a validation error lists; `InvalidData.failures` holds them all."""
type OnInvalid = Literal["fail", "drop"]


def validate_columns(row: type[Row], columns: Columns, *, name: str, key: Sequence[str] = (), on_invalid: OnInvalid = "fail", saved: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Validate raw columns against `row`, and return the typed frame of the rows that pass and the rows that do not, as
    text with their `reason`. A row fails when any of its values breaks its field's type or rules, a key column is null,
    or another row shares its key. Under `"fail"`, any failure raises `InvalidData`, listing the first rows with the
    count, and carrying all of them; under `"drop"`, failing rows are left out. Errors name `name`, the column, and
    the row by its `key` columns, since a query's row numbers mean nothing to whoever must fix the data.

    A column `row` lacks is ignored, and one it has that `columns` lacks raises `InvalidData`, whatever `on_invalid`
    says. A `saved` frame, which a snapshot wrote before `row` changed, may lack a field that has a default, which fills
    it."""
    schema = _schema(row)
    if not columns:  # an empty JSON response carries no column names
        return empty_frame(row), _failed(row, {}, [])
    if saved:
        columns = _as_saved(row, columns, name=name)
    if missing := sorted(set(schema) - set(columns)):
        msg = f"{name}: expected columns {sorted(schema)}, got {sorted(columns)}: {missing} missing, which {row.__name__} needs"
        raise InvalidData(msg)
    columns = {column: list(columns[column]) for column in schema}
    rows = len(next(iter(columns.values())))

    def which(i: int) -> str:
        return ", ".join(f"{k} {columns[k][i]!r}" for k in key) or f"row {i}"

    null_keys = {(i, k) for i in range(rows) for k in key if columns[k][i] is None}
    reasons: dict[int, list[str]] = {}
    for i, k in sorted(null_keys):
        reasons.setdefault(i, []).append(f"{name} at {which(i)}: {k} is null, and the key may have no null")
    for i, column, message in _type_errors(schema, columns):
        if (i, column) not in null_keys:  # a null key is its row's reason already
            reasons.setdefault(i, []).append(f"{name}.{column} at {which(i)}: {message}")
    good = [i for i in range(rows) if i not in reasons]
    typed = {column: adapter.validate_python([columns[column][i] for i in good]) for column, (adapter, _) in schema.items()}
    frame = pd.DataFrame({column: pd.Series(typed[column], dtype=dtype) for column, (_, dtype) in schema.items()})
    if key:
        keys = list(zip(*(typed[k] for k in key), strict=True))
        counts = Counter(keys)
        if shared := [position for position, found in enumerate(keys) if counts[found] > 1]:
            for position in shared:
                reasons.setdefault(good[position], []).append(f"{name} at {which(good[position])}: {counts[keys[position]]} rows share its key ({', '.join(key)})")
            frame = frame.drop(index=shared).reset_index(drop=True)
    failures = _failed(row, columns, sorted(reasons), reasons)
    if reasons and on_invalid == "fail":
        shown = ["; ".join(reasons[i]) for i in sorted(reasons)[:FAILURES_SHOWN]]
        more = f"\nand {len(reasons) - len(shown)} more rows: InvalidData.failures holds them all" if len(reasons) > len(shown) else ""
        msg = f"{name}: {len(reasons)} of {rows} rows fail validation\n" + "\n".join(shown) + more
        raise InvalidData(msg, failures)
    return frame, failures


def column_values(row: type[Row], column: str, values: list[object], *, name: str) -> list[object]:
    """One column's values, typed by `row`'s field, as a key to match on; a value that breaks its type raises
    `InvalidData`."""
    try:
        return _schema(row)[column][0].validate_python(values)
    except ValidationError as error:
        first = error.errors()[0]
        msg = f"{name}.{column}: {first['msg']} (got {first['input']!r})"
        raise InvalidData(msg) from None


def _type_errors(schema: Mapping[str, tuple[TypeAdapter[list[object]], Dtype]], columns: Columns) -> list[tuple[int, str, str]]:
    """Every value that breaks its field's type or rules: its row, its column, and why."""
    found: list[tuple[int, str, str]] = []
    for column, (adapter, _) in schema.items():
        try:
            adapter.validate_python(columns[column])
        except ValidationError as error:
            found += [(int(e["loc"][0]), column, f"{e['msg']} (got {e['input']!r})") for e in error.errors()]
    return found


def _failed(row: type[Row], columns: Columns, rows: Sequence[int], reasons: Mapping[int, list[str]] | None = None) -> pd.DataFrame:
    """The failing rows, each value as text, null as null, with their `reason`, all of a row's joined by `; `."""
    names = list(columns) if columns else list(row.model_fields)
    text = {column: [None if columns[column][i] is None else str(columns[column][i]) for i in rows] if columns else [] for column in names}
    reason = ["; ".join((reasons or {})[i]) for i in rows]
    return pd.DataFrame({**{column: pd.Series(values, dtype=object) for column, values in text.items()}, "reason": pd.Series(reason, dtype=object)})  # object: a null stays None


def empty_frame(row: type[Row]) -> pd.DataFrame:
    return pd.DataFrame({name: pd.Series(dtype=dtype) for name, (_, dtype) in _schema(row).items()})


@functools.cache
def arrow_schema(row: type[Row]) -> pa.Schema:
    """Canonical PyArrow schema for `row`: exact Arrow types, nullability from `| None`, and column descriptions from
    field docstrings, so Arrow IPC, APIs and Parquet stay aligned with the row model."""
    _schema(row)  # enforce the same row-model rules (no field/model validators, supported types only)
    fields: list[pa.Field] = []
    for name, info in row.model_fields.items():
        pa_type, nullable = _arrow_field_type(info.annotation)
        metadata = {"description": info.description} if info.description else None
        fields.append(pa.field(name, pa_type, nullable=nullable, metadata=metadata))
    return pa.schema(fields)


def to_arrow(row: type[Row], frame: pd.DataFrame) -> pa.Table:
    """A validated DataFrame of `row` as a PyArrow Table conforming to `arrow_schema(row)`."""
    return pa.Table.from_pandas(frame, schema=arrow_schema(row), preserve_index=False)


def empty_arrow(row: type[Row]) -> pa.Table:
    """An empty PyArrow Table conforming to `arrow_schema(row)`."""
    return to_arrow(row, empty_frame(row))


def conform(row: type[Row], frames: Sequence[pd.DataFrame], *, name: str) -> pd.DataFrame:
    """Frames this code built, as one frame validated against `row` and typed by it, as a dataset's frame is, for what
    others read, such as a snapshot's results. A field no frame has, such as `gap` when no solve was an integer one, is
    null; a column `row` has no field for is an error, so the schema cannot fall behind the code."""
    frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if extra := sorted(set(frame.columns) - set(row.model_fields)):
        msg = f"{name}: {row.__name__} has no field for {extra}"
        raise ValueError(msg)
    return validate_columns(row, to_columns(frame.reindex(columns=list(row.model_fields))), name=name)[0]


def validate_result(row: type[Row], frame: object, *, name: str, key: Sequence[str] = ()) -> pd.DataFrame:
    """A table a model's `decide` returned, as `row`'s typed frame: exactly `row`'s columns, a field with a default
    filled where its column is missing, and `key` unique. A failure raises `ValueError`, naming the table and the
    column."""
    if not isinstance(frame, pd.DataFrame):
        msg = f"table {name} is a {type(frame).__name__}, not a pandas DataFrame"
        raise TypeError(msg)
    if extra := sorted(str(column) for column in frame.columns if column not in row.model_fields):
        msg = f"table {name} has columns {extra}, which {row.__name__} has no fields for: return exactly its columns"
        raise ValueError(msg)
    columns = to_columns(frame.reset_index(drop=True))
    for column, info in row.model_fields.items():
        if column not in columns:
            if info.is_required():
                msg = f"table {name} has no {column} column, and {row.__name__}.{column} has no default"
                raise ValueError(msg)
            columns[column] = [info.get_default(call_default_factory=True) for _ in range(len(frame))]
    return validate_columns(row, columns, name=f"table {name}", key=key)[0] if len(frame) else empty_frame(row)


STACKED_BY = "portfolio_id"
"""The column a stacked result table, metrics frame or reasons mapping names each row's portfolio by."""


@functools.cache
def _stacked_row(row: type[Row]) -> type[Row]:
    """`row` with a required `portfolio_id`, to validate a table stacked across portfolios with the code that validates
    one portfolio's: one model per row model, made once."""
    stacked: type[Row] = create_model(f"Stacked{row.__name__}", __base__=row, **{STACKED_BY: (Id, ...)})  # ty: ignore[no-matching-overload] -- the field's name is a constant
    return stacked


def validate_stacked_result(row: type[Row], frame: object, *, name: str, key: Sequence[str], allowed: Collection[str]) -> tuple[pd.DataFrame, dict[str, list[str]]]:
    """A table stacked across portfolios, as `decide_group` returns it through `Results.stacked`: its typed frame,
    `portfolio_id` first, of the rows of every portfolio whose rows all pass, and each failing portfolio's reasons.
    What is wrong with the frame as a whole, as a missing column, a null or unknown `portfolio_id`, raises `TypeError`
    or `ValueError`; a row that breaks its type, or shares its key with another of its portfolio's rows, fails its
    portfolio alone."""
    if not isinstance(frame, pd.DataFrame):
        msg = f"table {name} is a {type(frame).__name__}, not a pandas DataFrame"
        raise TypeError(msg)
    if STACKED_BY not in frame.columns:
        msg = f"table {name} has no {STACKED_BY} column: a stacked table names each row's portfolio"
        raise ValueError(msg)
    if extra := sorted(str(column) for column in frame.columns if column != STACKED_BY and column not in row.model_fields):
        msg = f"table {name} has columns {extra}, which {row.__name__} has no fields for: return {STACKED_BY} and its columns"
        raise ValueError(msg)
    columns = to_columns(frame.reset_index(drop=True))
    if any(not isinstance(found, str) for found in columns[STACKED_BY]):
        msg = f"table {name} has a {STACKED_BY} that is null or not a str"
        raise ValueError(msg)
    if unknown := sorted({str(found) for found in columns[STACKED_BY]} - set(allowed)):
        msg = f"table {name} has rows of portfolios {unknown[:5]}, which are not this group's ready portfolios"
        raise ValueError(msg)
    for column, info in row.model_fields.items():
        if column not in columns:
            if info.is_required():
                msg = f"table {name} has no {column} column, and {row.__name__}.{column} has no default"
                raise ValueError(msg)
            columns[column] = [info.get_default(call_default_factory=True) for _ in range(len(frame))]
    order = [STACKED_BY, *row.model_fields]
    if not len(frame):
        return empty_frame(_stacked_row(row))[order], {}
    good, failures = validate_columns(_stacked_row(row), columns, name=f"table {name}", key=(STACKED_BY, *key) if key else (), on_invalid="drop")
    failed: dict[str, list[str]] = {}
    for portfolio_id, reason in zip(failures[STACKED_BY], failures["reason"], strict=True):
        found = failed.setdefault(str(portfolio_id), [])
        if reason not in found:
            found.append(str(reason))
    if failed:
        good = good[~good[STACKED_BY].isin(list(failed))].reset_index(drop=True)
    return good[order], failed


def nonfinite(metrics: Mapping[str, float]) -> list[str]:
    """Why each metric that is not a finite number may not be saved: a snapshot's metrics are finite floats."""
    return [f"metric {name} is {value!r}, not a finite number" for name, value in metrics.items() if not (isinstance(value, float | int) and math.isfinite(value))]


def validate_metrics_frame(frame: object, *, allowed: Collection[str]) -> tuple[dict[str, dict[str, float]], dict[str, list[str]]]:
    """A wide frame of metrics, a row per portfolio, `portfolio_id` and a column per metric: each portfolio's metrics,
    and the reasons of each whose row holds a null or a value that is not a finite number. A frame that is not one,
    lacks `portfolio_id`, or names a portfolio twice or one not `allowed` raises `TypeError` or `ValueError`."""
    if not isinstance(frame, pd.DataFrame):
        msg = f"metrics is a {type(frame).__name__}, not a pandas DataFrame with {STACKED_BY} and a column per metric"
        raise TypeError(msg)
    if STACKED_BY not in frame.columns:
        msg = f"metrics has no {STACKED_BY} column: it is a row per portfolio, with a column per metric"
        raise ValueError(msg)
    raw = frame[STACKED_BY].tolist()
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
    names = [str(column) for column in frame.columns if column != STACKED_BY]
    values: dict[str, dict[str, float]] = {}
    failed: dict[str, list[str]] = {}
    for record in frame.astype(object).to_dict("records"):
        portfolio_id = str(record[STACKED_BY])
        row: dict[str, float] = {}
        for metric in names:
            value = record[metric]
            try:
                row[metric] = float(value)
            except TypeError, ValueError:
                failed.setdefault(portfolio_id, []).append(f"metric {metric} is {value!r}, not a number")
        if reasons := nonfinite(row):
            failed.setdefault(portfolio_id, []).extend(reasons)
        values[portfolio_id] = row
    return values, failed


def to_columns(frame: pd.DataFrame) -> Columns:
    """A frame's values as raw columns, nulls as None, as a source returns them: to validate a frame read from a file."""
    return {str(column): frame[column].astype(object).where(frame[column].notna(), None).tolist() for column in frame.columns}


def to_models[R: Row](row: type[R], frame: pd.DataFrame) -> list[R]:
    """A validated frame's rows as models, for small frames you want typed attributes on (one per portfolio)."""
    records = frame.astype(object).where(frame.notna(), None).to_dict("records")
    return [row.model_validate(record) for record in records]


def _as_saved(row: type[Row], columns: Columns, *, name: str) -> Columns:
    """A saved frame's columns as `row` has them now: those it dropped left out, and those it gained since filled with
    their defaults."""
    rows = len(next(iter(columns.values())))
    kept = {column: values for column, values in columns.items() if column in row.model_fields}
    for column, field in row.model_fields.items():
        if column in kept:
            continue
        if field.is_required():
            msg = f"{name}: the saved frame has no {column} column, and {row.__name__}.{column} has no default: give the field a default, or run the date again"
            raise ValueError(msg)
        kept[column] = [field.get_default(call_default_factory=True) for _ in range(rows)]
    return kept


@functools.cache
def _schema(row: type[Row]) -> dict[str, tuple[TypeAdapter[list[object]], Dtype]]:
    validators = row.__pydantic_decorators__
    if validators.field_validators or validators.model_validators:
        msg = f"{row.__name__}: rows are validated column-wise; put validators in Annotated[...] metadata"
        raise TypeError(msg)
    schema = {}
    for name, field in row.model_fields.items():
        try:
            schema[name] = (_column_adapter(field), _dtype(field.annotation))
        except TypeError as error:
            msg = f"{row.__name__}.{name}: {error}"
            raise TypeError(msg) from None
    return schema


def check_row(row: type[Row]) -> None:
    """Refuse a row model whose fields a frame cannot hold, when its dataset is defined rather than when it loads."""
    _schema(row)


def _column_adapter(field: FieldInfo) -> TypeAdapter[list[object]]:
    """Validates a whole column: the field's type and constraints, applied to every element. A `datetime` must carry
    its timezone: a naive one is refused, since the moment it names is a guess."""
    annotation = _aware(field.annotation)
    return TypeAdapter(list[Annotated[annotation, field]], config=Row.model_config)  # ty: ignore[invalid-type-form] -- built from the row schema at runtime


def _aware(annotation: object) -> object:
    """`annotation` with `datetime` as pydantic's `AwareDatetime`, inside an optional too."""
    if annotation is datetime:
        return AwareDatetime
    if NoneType in (args := get_args(annotation)) and datetime in args:
        return AwareDatetime | None
    return annotation


def _unwrap(annotation: object) -> tuple[object, bool]:
    """Unwrap an optional, `Annotated`, or `TypeAliasType` field annotation into `(base_type, nullable)`."""
    optional = NoneType in get_args(annotation)
    base = next(arg for arg in get_args(annotation) if arg is not NoneType) if optional else annotation
    if get_origin(base) is Annotated:  # `Price | None`: constraints sit inside the union
        base = get_args(base)[0]
    if isinstance(base, TypeAliasType):  # `type Action = Literal[...]`
        base = base.__value__
    return base, optional


def _dtype(annotation: object) -> Dtype:
    """str -> str, float -> float64, int -> int64 (Int64 if optional), bool, date -> datetime64[ms], datetime ->
    datetime64[ms, UTC], Literal -> ordered
    category in declared order (so `grade <= "B"` means "B or better"). Dates are in ms, not s, because Parquet, which snapshots write, has no seconds
    unit: a frame read back would differ from the one loaded."""
    base, optional = _unwrap(annotation)
    if get_origin(base) is Literal:
        return pd.CategoricalDtype(list(get_args(base)), ordered=True)
    dtypes: dict[object, Dtype] = {
        str: "str",
        float: "float64",
        int: "Int64" if optional else "int64",
        bool: "boolean" if optional else "bool",
        date: "datetime64[ms]",
        datetime: "datetime64[ms, UTC]",
    }
    if base not in dtypes:
        hint = ": use datetime, which trellis already requires to carry its timezone" if getattr(base, "__module__", "").startswith("pydantic") and "Datetime" in getattr(base, "__name__", "") else ""
        msg = f"a row's field is str, float, int, bool, date, datetime (with its timezone), a Literal, or one of them | None, not {annotation!r}{hint}"
        raise TypeError(msg)
    return dtypes[base]


def _arrow_field_type(annotation: object) -> tuple[pa.DataType, bool]:
    """Map a `Row` field annotation to `(pyarrow_type, nullable)`."""
    base, optional = _unwrap(annotation)
    if get_origin(base) is Literal:
        values = get_args(base)
        if all(type(v) is bool for v in values):
            value_type = pa.bool_()
        elif all(type(v) is int for v in values):
            value_type = pa.int64()
        else:
            value_type = pa.string()
        return pa.dictionary(pa.int32(), value_type, ordered=True), optional
    arrow_types: dict[object, pa.DataType] = {str: pa.string(), float: pa.float64(), int: pa.int64(), bool: pa.bool_(), date: pa.date32(), datetime: pa.timestamp("ms", tz="UTC")}
    return arrow_types[base], optional
