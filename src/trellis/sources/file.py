"""Parquet or CSV files, by path or URL, through `pyarrow.fs`: the `file` kind, and the source named `file`, which always
exists. A dataset's query is the file's path, relative to the source's `root` where it has one, and `{as_of_date}` in
it is replaced by the run's date, as in `data/{as_of_date}/positions.csv`. Swapping one dataset of a model for a file
with the same row schema covers what-ifs, portfolios that are not in the books, small tables no system holds, and test
data. A file holds every portfolio's rows, and the loader keeps a batch's own.

CSV values are read as text, and validation turns them into the row model's types, so `001234` stays a string where
the model says so. An empty field is null. A file is one moment, so a read-only scope reads the same file.

A file answers with every row whatever a call binds: a need fills `{...}` in its path and filters nothing, and the
loader reads a dataset from a file in one call, never in batches. A dated file that is not there, its path holding
`{as_of_date}`, is `NotReady` (exit 3): a feed that has not landed yet. A missing file at a fixed path fails at once."""

import io
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from pydantic import ConfigDict

from trellis.data.frames import to_columns
from trellis.errors import NotReady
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
        try:
            data = io.BytesIO(file.read_bytes())
        except FileNotFoundError as error:
            if "{as_of_date}" not in query:
                raise
            msg = f"{file.location} has not landed: the file for {binds.get('as_of_date')} is not there yet"
            raise NotReady(msg) from error
        frame = pd.read_csv(data, dtype=str, keep_default_na=False, na_values=[""]) if file.name.endswith(".csv") else pd.read_parquet(data)
        return to_columns(frame)

    def read_only(self) -> nullcontext[FileSource]:
        return nullcontext(self)
