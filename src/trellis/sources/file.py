"""Parquet or CSV files, by path or URL, through `pyarrow.fs`: the `file` kind, and the source named `file`, which always
exists. A dataset's query is the file's path, relative to the source's `root` where it has one, and `{as_of_date}` in
it is replaced by the run's date, as in `data/{as_of_date}/positions.csv`. Swapping one dataset of a model for a file
with the same row schema covers what-ifs, portfolios that are not in the books, small tables no system holds, and test
data. A file holds every portfolio's rows, and the loader keeps a batch's own.

CSV values are read as text, and validation turns them into the row model's types, so `001234` stays a string where
the model says so. An empty field is null. A file is one moment, so a read-only scope reads the same file.

A file answers with every row whatever a call binds: a need fills `{...}` in its path and filters nothing, and the
loader reads a dataset from a file in one call, never in batches. A dated file that is not there, its path holding
`{as_of_date}`, is `NotReady` (exit 3): a feed that has not landed yet. A missing file at a fixed path fails at once.

A root on Azure Data Lake is named by its account's full host, `abfs://feeds@contoso.dfs.core.windows.net/daily`, and
signs in as `credential_kind` says: `cli` on a desktop, as `az login` did, which on an Azure-hosted desktop, as a
Citrix VDI, keeps pyarrow's default chain from asking the VM's managed identity first; and `workload_identity` in an
AKS pod. A root's own query, as `?credential_kind=cli`, is kept for every file under it."""

import io
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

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
    credential_kind: Literal["cli", "workload_identity"] | None = None
    """How a root on Azure Data Lake signs in: `cli` as `az login` did, on a desktop, or `workload_identity` in an AKS
    pod; without it, as the root's URL says, or by pyarrow's default chain."""


@dataclass(frozen=True)
class FileSource:
    root: str | None = None
    credential_kind: Literal["cli", "workload_identity"] | None = None

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        path = query.format(**binds) if "{" in query else query
        if self.root is not None and "://" not in path and not Path(path).is_absolute():
            base, _, options = self.root.partition("?")
            path = f"{base.rstrip('/')}/{path}" + (f"?{options}" if options else "")
        if self.credential_kind is not None and "://" in path and "credential_kind=" not in path:
            path += f"{'&' if '?' in path else '?'}credential_kind={self.credential_kind}"
        file = Root.at(path)
        try:
            data = io.BytesIO(file.read_bytes())
        except OSError as error:
            if "{as_of_date}" not in query or not _missing(file, error):
                raise
            msg = f"{file.location} has not landed: the file for {binds.get('as_of_date')} is not there yet"
            raise NotReady(msg) from error
        frame = pd.read_csv(data, dtype=str, keep_default_na=False, na_values=[""]) if file.name.endswith(".csv") else pd.read_parquet(data)
        return to_columns(frame)

    def read_only(self) -> nullcontext[FileSource]:
        return nullcontext(self)


def _missing(file: Root, error: OSError) -> bool:
    """Whether a read failed because the file is not there: a filesystem may say so with a plain `OSError`, as Azure's
    does, so one that is not a `FileNotFoundError` is checked by looking for the file."""
    if isinstance(error, FileNotFoundError):
        return True
    try:
        return not file.exists()
    except OSError:
        return False
