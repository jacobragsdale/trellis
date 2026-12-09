"""Any DB-API driver as a `Source`. Queries are SQL files, by path. A connection that fails, and a call that times out,
raise `Transient`, so the loader retries them; every other error fails the load, as does a connection refused for a
reason connecting again cannot fix, such as a malformed connection string.

A tuple param binds as one JSON array string, which the SQL unpacks with JSON_TABLE (Oracle) or OPENJSON (SQL Server):
one bind per batch, no IN-list limits, and no SQL built from strings.

A fetch outside a transaction opens its own connection and closes it. `read_only()` opens one connection for a block of
fetches, starts a read-only transaction on it with the database's statements, and ends it at the end, with the
database's statement or a rollback, a failure of which is logged and never hides the error that ended the block; its
fetches take turns on the connection, since a DB-API connection is not safe to use from two threads at once. A
database that has no transactions to read in, as Azure Synapse's serverless pool, begins none and ends none.
A source's `prepare` sees each statement's binds before it runs, to type the ones its database needs typed, as
Oracle binds a long JSON array as a CLOB. Rows are fetched in batches of 10,000, and a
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
    begin_read_only: tuple[str, ...]
    """This database's statements that start a read-only, consistent transaction, in order: none where it has none."""
    max_rows: int
    timeout_s: float
    permanent: tuple[type[Exception], ...] = (TypeError, ValueError, LookupError)
    """What connecting again cannot fix, such as a malformed connection string: it fails the load at once, unretried."""
    end_read_only: str | None = None
    """The statement that ends the transaction, as SQL Server's `IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION` ends one that
    began explicitly; None to roll back through the connection. Nothing ends a transaction that no statement began."""
    prepare: Callable[[Cursor, Mapping[str, object]], None] | None = None
    """Types a statement's binds on its cursor before it runs, as Oracle binds a long string as a CLOB."""

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        start = time.perf_counter()
        with closing(self._connect()) as connection:
            return _query(connection, query, binds, max_rows=self.max_rows, connect_ms=ms_since(start), prepare=self.prepare)

    def limited(self, *, timeout_s: float | None, max_rows: int | None) -> SqlSource:
        """This source with a dataset's own limits in place of its defaults."""
        return replace(self, timeout_s=timeout_s or self.timeout_s, max_rows=max_rows or self.max_rows)

    @contextmanager
    def read_only(self) -> Generator[Transaction]:
        start = time.perf_counter()
        with closing(self._connect()) as connection:
            transaction = Transaction(connection, self.max_rows, connect_ms=ms_since(start), prepare=self.prepare)
            if not self.begin_read_only:  # a database with no transactions to read in: each query reads its own moment
                yield transaction
                return
            with closing(connection.cursor()) as cursor:
                for statement in self.begin_read_only:
                    cursor.execute(statement)
            try:
                yield transaction
            finally:
                _end(connection, self.end_read_only)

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
    prepare: Callable[[Cursor, Mapping[str, object]], None] | None = None
    _turn: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        with self._turn:
            return _query(self.connection, query, binds, max_rows=self.max_rows, connect_ms=self.connect_ms, transaction=True, prepare=self.prepare)

    def read_only(self) -> nullcontext[Transaction]:
        return nullcontext(self)  # already in one


def _end(connection: Connection, statement: str | None) -> None:
    """Roll back, with `statement` or through the connection: the transaction only read, and ending it frees the
    snapshot the database kept for it. After a timeout the connection may be dead and the rollback fail; closing it
    ends the transaction anyway, and the error that ended the block, if any, is the one to raise."""
    try:
        if statement is None:
            connection.rollback()
        else:
            with closing(connection.cursor()) as cursor:
                cursor.execute(statement)
    except Exception:  # logged; the connection is closed next, which ends the transaction
        log.warning("could not roll back a read-only transaction; closing its connection", exc_info=True)


def _query(
    connection: Connection, query: str, binds: Mapping[str, Bind], *, max_rows: int, connect_ms: float, transaction: bool = False, prepare: Callable[[Cursor, Mapping[str, object]], None] | None = None
) -> Columns:
    values: dict[str, object] = {k: json.dumps(list(v), default=str) if isinstance(v, tuple) else v for k, v in binds.items()}
    start = time.perf_counter()
    with closing(connection.cursor()) as cursor:
        cursor.arraysize = _FETCH_ROWS
        try:
            if prepare is not None:
                prepare(cursor, values)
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
            if "ora-01466" in str(error).lower():
                error.add_note(
                    'a table this query reads changed its definition (a TRUNCATE counts) just before the read-only transaction began: run again, or set the source\'s isolation = "read_committed"'
                )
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


_TIMEOUTS = (
    "timeout",
    "timed out",
    # python-oracledb: thin mode's call timeout and closed connection, and every DPY-6xxx, a connection it could not make
    "dpy-4024",
    "dpy-4011",
    "dpy-6",
    # Oracle's own: a call cancelled or timed out (thick mode), and a connection lost, refused, or not answered
    "ora-01013",
    "ora-03156",
    "ora-03113",
    "ora-03114",
    "ora-03135",
    "ora-12170",
    "ora-12541",
    "ora-12514",
    # ODBC's SQLSTATEs, and the phrases mssql-python gives them, since its errors keep the phrase and not the state
    "hyt00",
    "hyt01",
    "hy008",
    "08s01",
    "08001",
    "08003",
    "08004",
    "08007",
    "operation canceled",
    "communication link failure",
    "client unable to establish connection",
    "connection not open",
    "server rejected the connection",
    "connection failure during transaction",
)
"""What a driver's error says when a call timed out or was cancelled, or its connection failed or dropped."""


def timed_out(error: BaseException) -> bool:
    """Whether a driver's error is a timeout or a dropped connection, which a retry may get past."""
    return isinstance(error, TimeoutError | ConnectionError) or any(marker in str(error).lower() for marker in _TIMEOUTS)
