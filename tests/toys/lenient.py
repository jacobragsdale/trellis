"""A toy model for the core's tests of a dataset's rules: `toys.strict`, whose `items` drops an invalid row, up to a
quarter of them, rather than failing."""

from dataclasses import replace

from toys.strict import ITEMS, Params, Results, decide

import trellis

__all__ = ["Data", "Params", "Results", "decide"]


class Data(trellis.Datasets):
    items = replace(ITEMS, on_invalid="drop", max_invalid=0.25)
