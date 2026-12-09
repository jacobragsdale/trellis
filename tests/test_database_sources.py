"""How a SQL source begins and ends a read-only transaction on each database, binds what its database needs typed, and
tells a failure a retry may get past from one it cannot. SQL Server begins its transaction explicitly, with autocommit
on, Synapse's serverless pool begins none, and Oracle binds a long JSON array as a CLOB."""

import threading
import time
from collections.abc import Mapping
from concurrent.futures import Future
from datetime import date
from pathlib import Path
from typing import cast

import mssql_python
import oracledb
import pytest

from trellis.data.dataset import Dataset
from trellis.data.loader import Loader
from trellis.schema import Row
from trellis.sources import mssql, oracle
from trellis.sources.sql import Cursor, SqlSource, timed_out

SQL = Path(__file__).parent / "sql"


class Item(Row):
    item_id: str


ITEMS = Dataset("items", Item, source="db", query=SQL / "items.sql", key=("item_id",))


class Connection:
    """A DB-API connection that records each statement, with its binds, and each rollback and close."""

    def __init__(self, *, fails: str | None = None, dead: bool = False) -> None:
        self.statements: list[str] = []
        self.binds: list[Mapping[str, object]] = []
        self.rolled_back = self.closed = False
        self.fails, self.dead = fails, dead

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


class FakeCursor:
    arraysize = 1
    description = (("ITEM_ID",),)

    def __init__(self, connection: Connection) -> None:
        self.connection, self.left = connection, [("i1",)]

    def execute(self, statement: str, parameters: Mapping[str, object] | None = None, /) -> None:
        self.connection.statements.append(statement)
        self.connection.binds.append(dict(parameters or {}))
        if self.connection.dead and "ROLLBACK" in statement:
            msg = "Driver Error: Communication link failure"
            raise ConnectionError(msg)
        if self.connection.fails is not None and statement not in mssql.BEGIN_READ_ONLY and "ROLLBACK" not in statement:
            raise RuntimeError(self.connection.fails)

    def fetchmany(self, size: int = 1, /) -> list[tuple[str]]:
        batch, self.left = self.left[:size], self.left[size:]
        return batch

    def close(self) -> None:
        pass


def _source(connection: Connection, begin: tuple[str, ...], end: str | None = None) -> SqlSource:
    return SqlSource(lambda _timeout_s: connection, begin, max_rows=10, timeout_s=1, end_read_only=end)


def test_sql_server_sets_its_isolation_then_begins_and_ends_with_a_rollback_statement() -> None:
    connection = Connection()

    with Loader({"db": _source(connection, mssql.BEGIN["snapshot"], mssql.END_READ_ONLY)}).read_only("db") as source:
        source.load(ITEMS)

    assert connection.statements[:2] == ["SET TRANSACTION ISOLATION LEVEL SNAPSHOT", "BEGIN TRANSACTION"]
    assert connection.statements[-1] == "IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION"
    assert not connection.rolled_back  # ended by the statement, not the driver's rollback
    assert connection.closed


def test_synapse_serverless_begins_no_transaction_and_rolls_nothing_back() -> None:
    connection = Connection()

    with Loader({"db": _source(connection, mssql.BEGIN["none"], mssql.END_READ_ONLY)}).read_only("db") as source:
        source.load(ITEMS)

    assert len(connection.statements) == 1  # the query alone
    assert not any("TRANSACTION" in statement for statement in connection.statements)
    assert not connection.rolled_back
    assert connection.closed


def test_a_rollback_statement_on_a_dead_connection_never_hides_the_error_that_ended_the_transaction() -> None:
    connection = Connection(fails="the query's own error", dead=True)

    with pytest.raises(RuntimeError, match="the query's own error"), Loader({"db": _source(connection, mssql.BEGIN_READ_ONLY, mssql.END_READ_ONLY)}).read_only("db") as source:
        source.load(ITEMS)

    assert connection.statements[-1] == mssql.END_READ_ONLY
    assert connection.closed


def test_a_sources_prepare_sees_each_statements_binds_as_they_are_sent() -> None:
    connection = Connection()
    seen: list[dict[str, object]] = []
    source = SqlSource(lambda _timeout_s: connection, (), max_rows=10, timeout_s=1, prepare=lambda _cursor, binds: seen.append(dict(binds)))

    source.fetch(str(SQL / "items.sql"), {"ids": ("a", "b"), "as_of_date": date(2026, 10, 16)})

    assert seen == [{"ids": '["a", "b"]', "as_of_date": date(2026, 10, 16)}]
    assert connection.binds == seen


class SizedCursor:
    def __init__(self) -> None:
        self.sizes: dict[str, object] = {}

    def setinputsizes(self, **sizes: object) -> None:
        self.sizes.update(sizes)


def test_oracle_binds_a_json_array_longer_than_4000_bytes_as_a_clob() -> None:
    cursor = SizedCursor()
    short = "[" + ", ".join(f'"{n:05}"' for n in range(10)) + "]"
    long = "[" + ", ".join(f'"{n:05}"' for n in range(1000)) + "]"  # a default batch: some 9 KB
    multibyte = '["' + "é" * 2_001 + '"]'  # 2,005 characters, 4,006 bytes

    oracle.bind_long_strings_as_clobs(cast("Cursor", cursor), {"few": short, "many": long, "accented": multibyte, "as_of_date": date(2026, 10, 16)})

    assert cursor.sizes == {"many": oracledb.DB_TYPE_CLOB, "accented": oracledb.DB_TYPE_CLOB}
    assert oracle.connect(oracle.OracleConfig.model_validate({"kind": "oracle", "dsn": "db/X", "user": "u", "password": "p"})).prepare is oracle.bind_long_strings_as_clobs


@pytest.mark.parametrize(
    "message",
    [
        "ORA-01013: user requested cancel of current operation",
        "ORA-03156: OCI call timed out",
        "ORA-03113: end-of-file on communication channel",
        "ORA-03114: not connected to ORACLE",
        "ORA-03135: connection lost contact",
        "ORA-12170: TNS:Connect timeout occurred",
        "ORA-12541: TNS:no listener",
        "ORA-12514: TNS:listener does not currently know of service requested",
        "DPY-6005: cannot connect to database",
        "DPY-4011: the database or network closed the connection",
        "Driver Error: Operation canceled; DDBC Error: [Microsoft]...",
        "Driver Error: Client unable to establish connection; DDBC Error: ...",
        "Driver Error: Connection failure during transaction; DDBC Error: ...",
        "[08001] [Microsoft][ODBC Driver 18 for SQL Server]TCP Provider",
        "[HY008] Operation canceled",
    ],
)
def test_a_dropped_connection_or_cancelled_call_is_one_a_retry_may_get_past(message: str) -> None:
    assert timed_out(RuntimeError(message))


@pytest.mark.parametrize("message", ["ORA-00942: table or view does not exist", "Driver Error: Syntax error or access violation", "ORA-01466: unable to read data - table definition has changed"])
def test_an_error_a_retry_cannot_fix_is_not_transient(message: str) -> None:
    assert not timed_out(RuntimeError(message))


def test_ora_01466_says_to_run_again_or_read_committed() -> None:
    connection = Connection(fails="ORA-01466: unable to read data - table definition has changed")

    with pytest.raises(RuntimeError, match="ORA-01466") as failed:
        _source(connection, ()).fetch(str(SQL / "items.sql"), {})

    assert 'isolation = "read_committed"' in "\n".join(failed.value.__notes__)


@pytest.mark.parametrize(
    ("platform", "encoding", "expected"),
    [("linux", "UTF-8", True), ("linux", "utf8", True), ("linux", "ANSI_X3.4-1968", True), ("linux", "ISO-8859-1", False), ("win32", "UTF-8", False), ("darwin", "UTF-8", False)],
)
def test_sql_server_fetches_char_as_utf8_only_where_that_is_exact(platform: str, encoding: str, expected: bool) -> None:  # noqa: FBT001 -- a parameter of the case
    assert mssql.fetches_char_as_utf8(platform, encoding) is expected


class Driver:
    """mssql-python's `connect`, recording how it was called and what was set on the connection."""

    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}
        self.decoding: tuple[object, ...] | None = None
        self.timeout = 0

    def connect(self, connection_string: str, **kwargs: object) -> Driver:  # noqa: ARG002 -- the driver's signature
        self.kwargs = kwargs
        return self

    def setdecoding(self, *args: object, **kwargs: object) -> None:
        self.decoding = (*args, *kwargs.values())

    def close(self) -> None:
        pass


@pytest.mark.parametrize("utf8", [True, False])
def test_a_read_connects_with_autocommit_on_and_a_write_with_it_off(monkeypatch: pytest.MonkeyPatch, utf8: bool) -> None:  # noqa: FBT001 -- a parameter of the case
    driver = Driver()
    monkeypatch.setattr(mssql_python, "connect", driver.connect)
    monkeypatch.setattr(mssql, "fetches_char_as_utf8", lambda _platform, _encoding: utf8)

    mssql.connect_to("Server=sql.contoso.com;Database=warehouse", 60)
    assert driver.kwargs["autocommit"] is True
    assert driver.timeout == 60
    assert driver.decoding == ((mssql_python.SQL_CHAR, "utf-8", mssql_python.SQL_CHAR) if utf8 else None)

    mssql.connect_to("Server=sql.contoso.com;Database=warehouse", 60, autocommit=False)
    assert driver.kwargs["autocommit"] is False


def test_oracles_client_loads_once_however_many_threads_open_sources_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[str | None] = []

    def init_oracle_client(lib_dir: str | None = None) -> None:
        time.sleep(0.01)
        calls.append(lib_dir)

    monkeypatch.setattr(oracledb, "init_oracle_client", init_oracle_client)
    monkeypatch.setattr(oracle, "_client_ready", False)
    settings = oracle.OracleConfig.model_validate({"kind": "oracle", "dsn": "db/X", "user": "u", "password": "p", "mode": "thick", "client_lib_dir": tmp_path})
    threads = [threading.Thread(target=oracle.connect, args=(settings,)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == [str(tmp_path)]


class Late:
    def __init__(self) -> None:
        self.closed = threading.Event()

    def close(self) -> None:
        self.closed.set()


def test_a_login_that_answers_after_its_deadline_is_closed_not_leaked(monkeypatch: pytest.MonkeyPatch) -> None:
    answer, late = threading.Event(), Late()

    def connect(**_login: object) -> Late:
        answer.wait(5)
        return late

    monkeypatch.setattr(oracledb, "connect", connect)
    settings = oracle.OracleConfig.model_validate({"kind": "oracle", "dsn": "db/X", "user": "u", "password": "p", "timeout_s": 0.1})

    with pytest.raises(TimeoutError, match="did not log in"):
        oracle.connect(settings).connect(0.1)
    answer.set()

    assert late.closed.wait(5)


def test_a_late_login_that_failed_has_nothing_to_close() -> None:
    failed: Future[oracledb.Connection] = Future()
    failed.set_exception(ConnectionError("refused"))

    oracle._close_late(failed)  # noqa: SLF001 -- the callback itself
