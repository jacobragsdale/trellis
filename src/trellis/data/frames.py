"""Row schemas to typed DataFrames.

Columns are validated one at a time, with a pydantic `TypeAdapter(list[T])` per field. That is about 5x faster than a
model per row (100k bonds: ~85ms vs ~460ms), at one cost: field rules must live in the annotation
(`Annotated[float, Field(gt=0)]`, `AfterValidator`). A row model with `@field_validator` or `@model_validator` is
refused rather than silently half-validated.
"""

import functools
from collections.abc import Callable, Sequence
from datetime import date
from types import NoneType
from typing import Annotated, Literal, TypeAliasType, get_args, get_origin

import pandas as pd
from pydantic import TypeAdapter, ValidationError
from pydantic.fields import FieldInfo

from trellis.schema import Row
from trellis.sources import Columns

type Dtype = str | pd.CategoricalDtype


def validate_columns(row: type[Row], columns: Columns, *, name: str, key: Sequence[str] = (), saved: bool = False) -> pd.DataFrame:
    """Validate raw columns against `row` and build a typed frame. Errors name `name`, the column, and the bad row by its
    `key` columns, since a query's row numbers mean nothing to whoever must fix the data.

    A source must return exactly `row`'s columns. A `saved` frame, which a snapshot wrote before `row` changed, may lack
    a field that has a default, which fills it, and may have a column `row` no longer has, which is dropped."""
    if not columns:  # an empty JSON response carries no column names
        return empty_frame(row)
    schema = _schema(row)
    if saved:
        columns = _as_saved(row, columns, name=name)
    if columns.keys() != schema.keys():
        msg = f"{name}: expected columns {sorted(schema)}, got {sorted(columns)}"
        raise ValueError(msg)

    def which(i: int) -> str:
        return ", ".join(f"{k} {columns[k][i]!r}" for k in key) or f"row {i}"

    return pd.DataFrame({column: _column(f"{name}.{column}", columns[column], *schema[column], which) for column in schema})


def empty_frame(row: type[Row]) -> pd.DataFrame:
    return pd.DataFrame({name: pd.Series(dtype=dtype) for name, (_, dtype) in _schema(row).items()})


def conform(row: type[Row], frames: Sequence[pd.DataFrame], *, name: str) -> pd.DataFrame:
    """Frames this code built, as one frame validated against `row` and typed by it, as a dataset's frame is, for what
    others read, such as a snapshot's results. A field no frame has, such as `gap` when no solve was an integer one, is
    null; a column `row` has no field for is an error, so the schema cannot fall behind the code."""
    frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if extra := sorted(set(frame.columns) - set(row.model_fields)):
        msg = f"{name}: {row.__name__} has no field for {extra}"
        raise ValueError(msg)
    return validate_columns(row, to_columns(frame.reindex(columns=list(row.model_fields))), name=name)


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
    typed = validate_columns(row, columns, name=f"table {name}", key=key) if len(frame) else empty_frame(row)
    if key and (duplicated := typed.duplicated(list(key))).any():
        examples = typed.loc[duplicated, list(key)].head(3).to_dict("records")
        msg = f"table {name} has more than one row with the same {tuple(key)}, e.g. {examples}: its key must be unique"
        raise ValueError(msg)
    return typed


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


def _column(label: str, values: list[object], adapter: TypeAdapter[list[object]], dtype: Dtype, which: Callable[[int], str]) -> pd.Series:
    try:
        return pd.Series(adapter.validate_python(values), dtype=dtype)
    except ValidationError as error:
        first = error.errors()[0]
        msg = f"{label} at {which(int(first['loc'][0]))}: {first['msg']} (got {first['input']!r}); {error.error_count()} bad values"
        raise ValueError(msg) from None  # the first error and the count; chaining all of them can flood a log


@functools.cache
def _schema(row: type[Row]) -> dict[str, tuple[TypeAdapter[list[object]], Dtype]]:
    validators = row.__pydantic_decorators__
    if validators.field_validators or validators.model_validators:
        msg = f"{row.__name__}: rows are validated column-wise; put validators in Annotated[...] metadata"
        raise TypeError(msg)
    return {name: (_column_adapter(field), _dtype(field.annotation)) for name, field in row.model_fields.items()}


def _column_adapter(field: FieldInfo) -> TypeAdapter[list[object]]:
    """Validates a whole column: the field's type and constraints, applied to every element."""
    return TypeAdapter(list[Annotated[field.annotation, field]], config=Row.model_config)  # ty: ignore[invalid-type-form] -- built from the row schema at runtime


def _dtype(annotation: object) -> Dtype:
    """str -> str, float -> float64, int -> int64 (Int64 if optional), bool, date -> datetime64[ms], Literal -> ordered
    category in declared order (so `grade <= "B"` means "B or better"). Dates are in ms, not s, because Parquet, which snapshots write, has no seconds
    unit: a frame read back would differ from the one loaded."""
    optional = NoneType in get_args(annotation)
    base = next(arg for arg in get_args(annotation) if arg is not NoneType) if optional else annotation
    if get_origin(base) is Annotated:  # `Price | None`: constraints sit inside the union
        base = get_args(base)[0]
    if isinstance(base, TypeAliasType):  # `type Action = Literal[...]`
        base = base.__value__
    if get_origin(base) is Literal:
        return pd.CategoricalDtype(list(get_args(base)), ordered=True)
    dtypes: dict[object, Dtype] = {str: "str", float: "float64", int: "Int64" if optional else "int64", bool: "boolean" if optional else "bool", date: "datetime64[ms]"}
    if base not in dtypes:
        msg = f"no pandas dtype for {annotation!r}; add one in trellis.data.frames._dtype"
        raise TypeError(msg)
    return dtypes[base]
