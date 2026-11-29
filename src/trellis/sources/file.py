"""Parquet or CSV files, by path or URL, through `pyarrow.fs`: the `file` kind, and the source named `file`, which always
exists. A dataset's query is the file's path, relative to the source's `root` where it has one, and `{as_of_date}` in
it is replaced by the run's date, as in `data/{as_of_date}/positions.csv`. Swapping one dataset of a model for a file
with the same row schema covers what-ifs, portfolios that are not in the books, small tables no system holds, and test
data. A file holds every portfolio's rows, and the loader keeps a batch's own.

CSV values are read as text, and validation turns them into the row model's types, so `001234` stays a string where
the model says so. An empty field is null. A file is one moment, so a read-only scope reads the same file."""

import io
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from pydantic import ConfigDict

from trellis.data.frames import to_columns
from trellis.sources import Bind, Columns, SourceConfig
from trellis.storage import Root


class FileConfig(SourceConfig):
    model_config = ConfigDict(extra="forbid")

    root: str | None = None
    """A folder or URL that relative queries are under, such as `//share/feeds`; without it, the working directory."""


@dataclass(frozen=True)
class FileSource:
    root: str | None = None

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        path = query.format(**binds) if "{" in query else query
        if self.root is not None and "://" not in path and not Path(path).is_absolute():
            path = f"{self.root.rstrip('/')}/{path}"
        file = Root.at(path)
        data = io.BytesIO(file.read_bytes())
        frame = pd.read_csv(data, dtype=str, keep_default_na=False, na_values=[""]) if file.name.endswith(".csv") else pd.read_parquet(data)
        return to_columns(frame)

    def read_only(self) -> nullcontext[FileSource]:
        return nullcontext(self)
