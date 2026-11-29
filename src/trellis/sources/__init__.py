"""Where rows come from. A source is named, and a dataset refers to it by name; its kind, address, credentials and limits
belong to the environment, in the environments file (`trellis.sources.environments`), never to a model repo.

Every source answers `fetch(query, binds)` with an Arrow table or raw columns, and `trellis.data` validates them, so all
sources are held to the same schemas. `read_only()` scopes several fetches to one read-only transaction, so reads that
depend on each other see one moment of the source. A source raises `Transient` for a failure worth retrying, such as a
connection that failed or a call that timed out, and the loader retries only those. `trellis` ships the kinds `oracle`,
`mssql`, `file` and `http`; any other is an adapter class, named by its import path."""

from collections.abc import Mapping
from contextlib import AbstractContextManager
from datetime import date, datetime
from typing import Annotated, Protocol, cast

import pyarrow as pa
from pydantic import ConfigDict, Field

from trellis.schema import Model

type Bind = str | int | float | date | datetime | tuple[str, ...] | tuple[int, ...] | tuple[float, ...] | tuple[date, ...] | tuple[datetime, ...]
"""A value a query takes: the as-of date, a need, or a batch of ids."""
type Param = Bind
type Columns = dict[str, list[object]]
type SourceName = str
"""The name of a source the environment defines; `file` always exists."""


class Source(Protocol):
    def fetch(self, query: str, binds: Mapping[str, Bind], /) -> pa.Table | Columns: ...

    def read_only(self) -> AbstractContextManager[Source]:
        """A source whose fetches share one read-only transaction until the block ends. Its fetches may come from several
        threads: it takes them one at a time."""
        ...


class Limited(Protocol):
    """A source that can take a dataset's own limits, which override its defaults: the built-in kinds can."""

    def limited(self, *, timeout_s: float | None, max_rows: int | None) -> Source: ...


class Transient(Exception):  # noqa: N818 -- what the loader does about it: retry
    """A failure worth retrying, such as a connection that failed or a call that timed out. An adapter raises it, from
    the error it wraps; every other error fails the load at once."""


class SourceConfig(Model):
    """What every source's definition carries, besides its kind's own fields: how hard a run may press it, how long a
    call may take, how much it may return, how many portfolios a batch sends, and how often a transient failure is
    retried."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)  # a kind's own fields; an error would otherwise print a password

    kind: str
    """`oracle`, `mssql`, `file`, `http`, or an adapter class's import path, `package.module:ClassName`."""
    max_concurrent: Annotated[int, Field(ge=1)] = 4
    """Calls this process has open to the source at once; the loader holds the rest."""
    timeout_s: Annotated[float, Field(gt=0)] = 120.0
    """The deadline on every call that crosses the network, a login included."""
    max_rows: Annotated[int, Field(ge=1)] = 1_000_000
    """A call that returns more fails, rather than filling the run's memory."""
    batch_size: Annotated[int, Field(ge=1)] = 1000
    """How many values of a list a call sends at once, such as portfolio ids: 1 for an API that takes one per call."""
    retries: Annotated[int, Field(ge=0)] = 2
    """How many times a transient failure is retried, waiting 1, 2, 4 seconds and so on, to 30 at most."""


class TooManyRowsError(ValueError):
    def __init__(self, query: str, max_rows: int) -> None:
        super().__init__(f"{query} returned more than {max_rows} rows, the most it may return: is a filter missing, or does the limit need raising?")


def to_columns(result: pa.Table | Columns) -> Columns:
    """What a source returned, as raw columns: an Arrow table's values as Python values."""
    if isinstance(result, pa.Table):
        return cast("Columns", result.to_pydict())
    return cast("Columns", result)
