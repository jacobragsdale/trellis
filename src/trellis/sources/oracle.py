"""Oracle through python-oracledb: the `oracle` kind. Queries bind `:name`. NUMBER columns arrive as floats, or ints where
whole.

Thin mode, the default, needs no client libraries. Thick mode loads Oracle Client libraries, which some databases need,
such as for native network encryption or an older server: install Oracle Instant Client in the image and set
`mode = "thick"` in the source's definition, with `client_lib_dir` where it is not on the library path. Its `write`
table, which `etl-framework` reads for the login that writes, is accepted and ignored: a source here only reads."""

import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future, wait
from functools import partial
from pathlib import Path
from typing import Literal

import oracledb
from pydantic import ConfigDict, SecretStr

from trellis.sources import SourceConfig
from trellis.sources.sql import SqlSource

CONNECT_TIMEOUT_S = 30  # the longest a login waits, however long its round trips may take
# Statement-level consistency becomes transaction-level: every query in the transaction sees the database as it began.
BEGIN_READ_ONLY = "SET TRANSACTION READ ONLY"
BEGIN = {"read_only": BEGIN_READ_ONLY, "read_committed": "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"}
"""Each `isolation`'s statement that starts a transaction: read committed lets each statement see its own moment."""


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
        # once per process, before the first connection; a second call with the same arguments does nothing
        oracledb.init_oracle_client(lib_dir=str(settings.client_lib_dir) if settings.client_lib_dir else None)
    return SqlSource(partial(_connect, settings), BEGIN[settings.isolation], settings.max_rows, settings.timeout_s)


def _connect(settings: OracleConfig, timeout_s: float) -> oracledb.Connection:
    """A connection with a deadline on its login, `timeout_s` and at most `CONNECT_TIMEOUT_S`, and on every round trip.
    Thin mode bounds only the TCP connect: a database that accepts TCP but never answers the login would hang the run,
    so the login runs in a thread that the run stops waiting for."""
    login = partial(oracledb.connect, user=settings.user, password=settings.password.get_secret_value(), dsn=settings.dsn)
    connected: Future[oracledb.Connection] = Future()
    threading.Thread(target=_resolve, args=(connected, login), daemon=True).start()
    if not wait([connected], timeout=(deadline := min(CONNECT_TIMEOUT_S, timeout_s))).done:
        msg = f"Oracle at {settings.dsn} accepted a connection but did not log in within {deadline}s: the listener or the database is hung"
        raise TimeoutError(msg)
    connection = connected.result()
    connection.call_timeout = int(timeout_s * 1000)  # milliseconds, per round trip
    return connection


def _resolve[T](future: Future[T], call: Callable[[], T]) -> None:
    try:
        future.set_result(call())
    except Exception as error:  # noqa: BLE001 -- handed to the waiting caller, which raises it
        future.set_exception(error)
