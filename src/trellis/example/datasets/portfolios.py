"""The portfolios this model manages, one row each, with what each has to allocate. Declared as `Data`'s `portfolios`,
it lists the portfolios a run decides when it is given none, and each portfolio's hooks see its own row."""

from pathlib import Path
from typing import Annotated

from pydantic import Field
from trellis import Dataset, Row
from trellis.schema import Id

SQL = Path(__file__).parent / "sql"


class Managed(Row):
    """A portfolio the model manages on the as-of date."""

    portfolio_id: Id
    budget: Annotated[float, Field(ge=0)]
    """What the portfolio has to allocate across its items, in its own units."""


PORTFOLIOS = Dataset("portfolios", Managed, source="warehouse", query=SQL / "portfolios.sql", key=("portfolio_id",))
