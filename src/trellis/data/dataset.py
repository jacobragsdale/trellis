"""`trellis.Dataset`: `fi_core.data.Dataset`, which declares one table, its source and the rules its rows meet, and
which a model's `Data` reads, with one thing more for models written for `trellis` 0.4: `allow_empty`, the old
spelling of `empty`. A dataset declared with `fi_core.data.Dataset` itself, such as one a firm-wide library shares,
serves a model just as well. Pure: a declaration opens nothing."""

from dataclasses import InitVar, dataclass, field

import pandas as pd
import pyarrow as pa
from fi_core.data.dataset import Check, Cursor, Empty, FetchContext, FetchFn, Http, NextLink, Part, Provider, Query
from fi_core.data.dataset import Dataset as CoreDataset
from fi_core.data.row import conform, frame
from fi_core.data.source import Columns


@dataclass(frozen=True, eq=False)
class Dataset(CoreDataset):
    """A dataset a model reads, as `fi_core.data.Dataset` declares one. `allow_empty=True` is `empty="allow"`, and
    `allow_empty=False` is `empty="not_ready"`; give one or the other."""

    allow_empty: InitVar[bool | None] = field(default=None, kw_only=True)

    def __post_init__(self, allow_empty: bool | None) -> None:
        if allow_empty is not None:
            if self.empty is not None:
                msg = f"dataset {self.name}: give empty or allow_empty, not both; allow_empty is the old spelling of empty"
                raise TypeError(msg)
            object.__setattr__(self, "empty", "allow" if allow_empty else "not_ready")
        super().__post_init__()

    def to_frame(self, columns: Columns | pd.DataFrame, *, saved: bool = False) -> pd.DataFrame:
        """Raw columns as this dataset's typed frame, every row required to pass: a test's rows, or a saved frame's,
        which may lack a field the row has gained since, with a default."""
        data = pd.DataFrame(columns) if isinstance(columns, dict) else columns
        if saved:
            return self.saved(data)
        return frame(conform(data, self.row, name=self.name, key=self.key, extra=self.extra_columns)[0])

    def to_arrow(self, columns: Columns | pd.DataFrame, *, saved: bool = False) -> pa.Table:
        """Raw columns as a table in `arrow_schema()`, every row required to pass."""
        return pa.Table.from_pandas(self.to_frame(columns, saved=saved), schema=self.arrow_schema(), preserve_index=False)


__all__ = ["Check", "CoreDataset", "Cursor", "Dataset", "Empty", "FetchContext", "FetchFn", "Http", "NextLink", "Part", "Provider", "Query"]
