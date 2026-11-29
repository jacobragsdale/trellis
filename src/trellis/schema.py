"""Pydantic building blocks for every boundary: the base models, and the field types rows, params and settings share."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class Model(BaseModel):
    """Base for every model that crosses a boundary: settings, job requests, database rows. Lax, so exact
    conversions pass (a driver's `Decimal` for a float, Oracle's midnight `datetime` for a date, an ISO string, `1000.0`
    for an int) and lossy ones fail (`1000.5` for an int, `5` for a str). Document a field with a docstring under it, not a comment:
    it becomes the field's description in the model's JSON schema, which `trellis describe` prints for params."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True, revalidate_instances="always", allow_inf_nan=False, use_attribute_docstrings=True)


class Row(Model):
    """Schema of one dataset row. Field names are column names; annotations pick the pandas dtype (`trellis.data.frames`).
    Field docstrings describe the columns."""


Id = Annotated[str, StringConstraints(min_length=1, max_length=64)]  # a key from a source system, such as a portfolio's id
RunId = Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z][0-9A-Za-z._-]{0,127}$")]  # names a snapshot directory
