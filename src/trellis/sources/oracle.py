"""Oracle through python-oracledb: the `oracle` kind. Queries bind `:name`. NUMBER columns arrive as floats, or ints where
whole.

Thin mode, the default, needs no client libraries. Thick mode loads Oracle Client libraries, which some databases need,
such as for native network encryption or an older server: install Oracle Instant Client in the image and set
`mode = "thick"` in the source's definition, with `client_lib_dir` where it is not on the library path. Its `write`
table, which `etl-framework` reads for the login that writes, is accepted and ignored: a source here only reads.

A tuple param's JSON array longer than 4,000 bytes, as a batch of a thousand ids makes, binds as a CLOB, which
`JSON_TABLE` reads: a `VARCHAR2` bind longer than that fails with ORA-01460 where `MAX_STRING_SIZE` is `STANDARD`.

A read-only transaction that a table's TRUNCATE, or other DDL, just preceded fails with ORA-01466: run again, or set
`isolation = "read_committed"`."""

import logging
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future, wait
from functools import partial
from pathlib import Path
from typing import Literal, cast

import oracledb
from pydantic import ConfigDict, SecretStr

from trellis.sources import SourceConfig
from trellis.sources.sql import Cursor, SqlSource

log = logging.getLogger(__name__)
CONNECT_TIMEOUT_S = 30  # the longest a login waits, however long its round trips may take
# Statement-level consistency becomes transaction-level: every query in the transaction sees the database as it began.
BEGIN_READ_ONLY = "SET TRANSACTION READ ONLY"
BEGIN = {"read_only": BEGIN_READ_ONLY, "read_committed": "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"}
"""Each `isolation`'s statement that starts a transaction: read committed lets each statement see its own moment."""
VARCHAR2_BYTES = 4_000
"""The longest string a SQL statement binds as `VARCHAR2` where `MAX_STRING_SIZE` is `STANDARD`; a longer one binds as a CLOB."""
_client = threading.Lock()
_client_ready = False


class OracleConfig(SourceConfig):
    model_config = ConfigDict(extra="forbid")

    dsn: str
    user: str
    password: SecretStr
    mode: Literal["thin", "thick"] = "thin"
    client_lib_dir: Path | None = None
    """Thick mode: where Oracle Client is, if not on the library path."""
    isolation: Literal["read_only", "read_committed"] = "read_only"
    """How a transaction reads: as of the moment it began, or each statement as of its own."""
    write: Mapping[str, object] | None = None
    """`etl-framework`'s login that writes, ignored here: a source in `trellis` only reads."""


def connect(settings: OracleConfig) -> SqlSource:
    """A connection per query, or per read-only transaction, as for SQL Server: a run makes a handful. Not a pool: its
    background thread joins a connection attempt that never ends, so a hung database would keep the process from
    exiting."""
    if settings.mode == "thick":
        _init_client(settings.client_lib_dir)
    return SqlSource(partial(_connect, settings), (BEGIN[settings.isolation],), settings.max_rows, settings.timeout_s, prepare=bind_long_strings_as_clobs)


def _init_client(client_lib_dir: Path | None) -> None:
    """Load Oracle Client once per process, before the first connection, however many threads open sources at once."""
    global _client_ready  # noqa: PLW0603 -- the process's one client, which the driver loads once
    with _client:
        if not _client_ready:
            oracledb.init_oracle_client(lib_dir=str(client_lib_dir) if client_lib_dir else None)
            _client_ready = True


def bind_long_strings_as_clobs(cursor: Cursor, binds: Mapping[str, object]) -> None:
    """Bind each string longer than `VARCHAR2_BYTES` in UTF-8 as a CLOB, which a `VARCHAR2` bind cannot hold."""
    if long := {name: oracledb.DB_TYPE_CLOB for name, value in binds.items() if isinstance(value, str) and len(value.encode()) > VARCHAR2_BYTES}:
        cast("oracledb.Cursor", cursor).setinputsizes(**long)


def _connect(settings: OracleConfig, timeout_s: float) -> oracledb.Connection:
    """A connection with a deadline on its login, `timeout_s` and at most `CONNECT_TIMEOUT_S`, and on every round trip.
    Thin mode bounds only the TCP connect: a database that accepts TCP but never answers the login would hang the run,
    so the login runs in a thread that the run stops waiting for."""
    login = partial(oracledb.connect, user=settings.user, password=settings.password.get_secret_value(), dsn=settings.dsn)
    connected: Future[oracledb.Connection] = Future()
    threading.Thread(target=_resolve, args=(connected, login), daemon=True).start()
    if not wait([connected], timeout=(deadline := min(CONNECT_TIMEOUT_S, timeout_s))).done:
        connected.add_done_callback(_close_late)  # a login that answers after all is no one's: close its session
        msg = f"Oracle at {settings.dsn} accepted a connection but did not log in within {deadline}s: the listener or the database is hung"
        raise TimeoutError(msg)
    connection = connected.result()
    connection.call_timeout = int(timeout_s * 1000)  # milliseconds, per round trip
    return connection


def _close_late(connected: Future[oracledb.Connection]) -> None:
    """Close a connection whose login finished after its caller stopped waiting, so its session does not stay open."""
    if connected.exception() is not None:
        return
    try:
        connected.result().close()
    except Exception:  # logged: the session ends when the process does
        log.warning("could not close a connection whose login finished after its deadline", exc_info=True)


def _resolve[T](future: Future[T], call: Callable[[], T]) -> None:
    try:
        future.set_result(call())
    except Exception as error:  # noqa: BLE001 -- handed to the waiting caller, which raises it
        future.set_exception(error)
