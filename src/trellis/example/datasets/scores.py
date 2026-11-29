"""Every item's score, one table that every portfolio shares."""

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


SCORES = Dataset("scores", Score, source="warehouse", query=SQL / "scores.sql", key=("item_id",))
