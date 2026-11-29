"""Any DB-API driver as a `Source`. Queries are SQL files, by path. A connection that fails, and a call that times out,
raise `Transient`, so the loader retries them; every other error fails the load, as does a connection refused for a
reason connecting again cannot fix, such as a malformed connection string.

A tuple param binds as one JSON array string, which the SQL unpacks with JSON_TABLE (Oracle) or OPENJSON (SQL Server):
one bind per batch, no IN-list limits, and no SQL built from strings.

A fetch outside a transaction opens its own connection and closes it. `read_only()` opens one connection for a block of
fetches, starts a read-only transaction on it, and rolls it back at the end; its fetches take turns on the connection,
since a DB-API connection is not safe to use from two threads at once. Rows are fetched in batches of 10,000, and a
query that returns more than `max_rows` fails.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Protocol

from trellis.logs import ms_since
from trellis.sources import Bind, Columns, TooManyRowsError, Transient

log = logging.getLogger(__name__)
_FETCH_ROWS = 10_000  # per round trip


class _Column(Protocol):
    def __getitem__(self, index: int, /) -> object: ...


class Cursor(Protocol):
    arraysize: int

    @property
    def description(self) -> Sequence[_Column] | None: ...
    def execute(self, statement: str, parameters: dict[str, object] = ..., /) -> object: ...
    def fetchmany(self, size: int = ..., /) -> Sequence[Iterable[object]]: ...
    def close(self) -> object: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...
    def rollback(self) -> object: ...
    def close(self) -> object: ...


@dataclass(frozen=True)
class SqlSource:
    connect: Callable[[float], Connection]
    """Opens a connection whose every call is bounded by the seconds it is given."""
    begin_read_only: str  # this database's statement that starts a read-only, consistent transaction
    max_rows: int
    timeout_s: float
    permanent: tuple[type[Exception], ...] = (TypeError, ValueError, LookupError)
    """What connecting again cannot fix, such as a malformed connection string: it fails the load at once, unretried."""

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        start = time.perf_counter()
        with closing(self._connect()) as connection:
            return _query(connection, query, binds, max_rows=self.max_rows, connect_ms=ms_since(start))

    def limited(self, *, timeout_s: float | None, max_rows: int | None) -> SqlSource:
        """This source with a dataset's own limits in place of its defaults."""
        return replace(self, timeout_s=timeout_s or self.timeout_s, max_rows=max_rows or self.max_rows)

    @contextmanager
    def read_only(self) -> Generator[Transaction]:
        start = time.perf_counter()
        with closing(self._connect()) as connection:
            transaction = Transaction(connection, self.max_rows, connect_ms=ms_since(start))
            with closing(connection.cursor()) as cursor:
                cursor.execute(self.begin_read_only)
            try:
                yield transaction
            finally:
                _end(connection)

    def _connect(self) -> Connection:
        try:
            return self.connect(self.timeout_s)
        except self.permanent as error:
            error.add_note("connecting again cannot fix this: check the source's definition in the environments file")
            raise
        except Exception as error:
            msg = f"could not connect: {error}"
            raise Transient(msg) from error


@dataclass(frozen=True)
class Transaction:
    """One connection's read-only transaction, as `SqlSource.read_only` opened it."""

    connection: Connection
    max_rows: int
    connect_ms: float
    _turn: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        with self._turn:
            return _query(self.connection, query, binds, max_rows=self.max_rows, connect_ms=self.connect_ms, transaction=True)

    def read_only(self) -> nullcontext[Transaction]:
        return nullcontext(self)  # already in one


def _end(connection: Connection) -> None:
    """Roll back: the transaction only read, and ending it frees the snapshot the database kept for it. After a timeout
    the connection may be dead and the rollback fail; closing it ends the transaction anyway, and the error that ended
    the block, if any, is the one to raise."""
    try:
        connection.rollback()
    except Exception:  # logged; the connection is closed next, which ends the transaction
        log.warning("could not roll back a read-only transaction; closing its connection", exc_info=True)


def _query(connection: Connection, query: str, binds: Mapping[str, Bind], *, max_rows: int, connect_ms: float, transaction: bool = False) -> Columns:
    values: dict[str, object] = {k: json.dumps(list(v), default=str) if isinstance(v, tuple) else v for k, v in binds.items()}
    start = time.perf_counter()
    with closing(connection.cursor()) as cursor:
        cursor.arraysize = _FETCH_ROWS
        try:
            cursor.execute(read_sql(str(query)), values)
            executed = ms_since(start)
            names = [str(column[0]).lower() for column in cursor.description or ()]
            rows = _fetch_all(cursor, query, max_rows)
        except TooManyRowsError:
            raise
        except Exception as error:
            if timed_out(error):
                msg = f"{query} timed out: {error}"
                raise Transient(msg) from error
            raise
    timings = {"connect_ms": connect_ms, "execute_ms": executed, "fetch_ms": round(ms_since(start) - executed, 1)}
    log.info("query", extra={"query": query, "rows": len(rows), "transaction": transaction} | timings)
    return _columns(names, rows)


def _fetch_all(cursor: Cursor, query: str, max_rows: int) -> list[Iterable[object]]:
    """Every row, `_FETCH_ROWS` at a time; more than `max_rows` fails as soon as it passes the limit."""
    rows: list[Iterable[object]] = []
    while batch := cursor.fetchmany(_FETCH_ROWS):
        rows.extend(batch)
        if len(rows) > max_rows:
            raise TooManyRowsError(query, max_rows)
    return rows


@cache
def read_sql(path: str) -> str:
    """A SQL file's text."""
    return Path(path).read_text(encoding="utf-8")


def _columns(names: Sequence[str], rows: Sequence[Iterable[object]]) -> Columns:
    """Transpose row tuples, as a cursor returns them, into columns."""
    if not rows:
        return {name: [] for name in names}
    return {name: list(values) for name, values in zip(names, zip(*rows, strict=True), strict=True)}


_TIMEOUTS = ("timeout", "timed out", "dpy-4024", "dpy-4011", "hyt00", "hyt01", "08s01")
"""What a driver's error says when a call timed out or its connection dropped: python-oracledb's call timeout and closed
connection, and ODBC's timeout and link failure states."""


def timed_out(error: BaseException) -> bool:
    """Whether a driver's error is a timeout or a dropped connection, which a retry may get past."""
    return isinstance(error, TimeoutError | ConnectionError) or any(marker in str(error).lower() for marker in _TIMEOUTS)
