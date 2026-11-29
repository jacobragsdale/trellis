"""A toy model for the core's tests of a model that has gained a dataset since a run: `toys.basic`, which also reads
`notes`, the notes on the items its portfolios hold."""

from toys.basic import ITEMS, POSITIONS, Metrics, Params, Results, decide

import trellis
from trellis.schema import Id

__all__ = ["Data", "Metrics", "Params", "Results", "decide"]


class Note(trellis.Row):
    item_id: Id
    note: str


NOTES = trellis.Dataset("notes", Note, source="oracle", query="notes.sql", key=("item_id",), needs={"item_ids": list[str]})


class Data(trellis.Datasets):
    positions = POSITIONS
    items = ITEMS
    notes = NOTES.given(item_ids=positions["item_id"])
