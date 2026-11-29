"""A toy model for the core's tests of a dataset's rules: it reads `items`, whole, which fails on any invalid row, and
returns one row of `seen` per item it was given."""

from datetime import datetime

import pandas as pd

import trellis
from trellis.schema import Id


class Item(trellis.Row):
    item_id: Id
    score: float
    seen_at: datetime | None = None
    """When the item was last seen, with its timezone."""


ITEMS = trellis.Dataset("items", Item, source="mssql", query="items.sql", key=("item_id",))


class Params(trellis.Params):
    pass


class Data(trellis.Datasets):
    items = ITEMS


class Seen(trellis.Row):
    item_id: Id


class Results(trellis.Results):
    seen = trellis.Table(Seen, key=("item_id",))


def decide(portfolio: Data, shared: Data, params: Params) -> Results:  # noqa: ARG001
    return Results(seen=pd.DataFrame({"item_id": portfolio.items["item_id"]}))
