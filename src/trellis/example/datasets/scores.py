"""The scores of the items the portfolios hold, one table that every portfolio shares. Its query needs the items' ids,
which the model's `Data` fills from the positions, so only the items held are read."""

from pathlib import Path
from typing import Annotated

from pydantic import Field
from trellis import Dataset, Row
from trellis.schema import Id

SQL = Path(__file__).parent / "sql"


class Score(Row):
    item_id: Id
    score: Annotated[float, Field(gt=0)]
    """How good the item is: higher is better, and a portfolio's budget is split in proportion to it."""


SCORES = Dataset("scores", Score, source="warehouse", query=SQL / "scores.sql", key=("item_id",), needs={"item_ids": list[str]})
