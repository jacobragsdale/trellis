"""Pydantic building blocks for every boundary: `Model`, the base of params, settings and records, and the row types,
from `fi_core.data`, which every table a model reads or returns is declared with."""

from fi_core.data.graph import ScopeBind, scope
from fi_core.data.row import Row, decimal, empty
from fi_core.data.schema import Agg, Aggregate, Format, FormatKind, Id, MaxLength, Precision, RunId, Step, UtcDatetime, Zone
from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    """Base for every model that crosses a boundary: params, settings, records. Lax, so exact conversions pass (an ISO
    string for a date, `1000.0` for an int) and lossy ones fail (`1000.5` for an int, `5` for a str). Document a field
    with a docstring under it, not a comment: it becomes the field's description in the model's JSON schema, which
    `trellis describe` prints for params."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True, revalidate_instances="always", allow_inf_nan=False, use_attribute_docstrings=True)


__all__ = ["Agg", "Aggregate", "Format", "FormatKind", "Id", "MaxLength", "Model", "Precision", "Row", "RunId", "ScopeBind", "Step", "UtcDatetime", "Zone", "decimal", "empty", "scope"]
