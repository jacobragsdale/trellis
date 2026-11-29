"""Each portfolio's positions: the items it holds, read per portfolio, by its `portfolio_id`."""

from pathlib import Path

from trellis import Dataset, Row
from trellis.schema import Id

SQL = Path(__file__).parent / "sql"


class Position(Row):
    """One item a portfolio holds."""

    portfolio_id: Id
    item_id: Id
    amount: float
    """How much of the item the portfolio holds, in its own units."""


POSITIONS = Dataset("positions", Position, source="warehouse", query=SQL / "positions.sql", key=("portfolio_id", "item_id"), per="portfolio_id")
