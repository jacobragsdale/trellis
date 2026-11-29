"""SQL Server through mssql-python, Microsoft's DB-API driver: the `mssql` kind. Queries bind `%(name)s`. DECIMAL columns
arrive as `Decimal`s, which validation turns into floats."""

from functools import partial

import mssql_python
from pydantic import ConfigDict, SecretStr

from trellis.sources import SourceConfig
from trellis.sources.sql import SqlSource

LOGIN_TIMEOUT_S = 30  # the longest a login waits, however long its statements may take
# The driver runs with autocommit off, so the first query begins the transaction, and every query in it reads the row
# versions as of that moment. The database must allow it (`ALTER DATABASE ... SET ALLOW_SNAPSHOT_ISOLATION ON`); where it
# does not, the first read-only transaction fails and says so. Connect to the primary, not an asynchronous readable
# secondary (`ApplicationIntent=ReadOnly`): a read must include what was just written.
BEGIN_READ_ONLY = "SET TRANSACTION ISOLATION LEVEL SNAPSHOT"
PERMANENT = (TypeError, ValueError, LookupError, mssql_python.exceptions.ConnectionStringParseError)  # a connection string the driver cannot parse


class MssqlConfig(SourceConfig):
    model_config = ConfigDict(extra="forbid")

    connection_string: SecretStr


def connect(settings: MssqlConfig) -> SqlSource:
    return SqlSource(partial(connect_to, settings.connection_string.get_secret_value()), BEGIN_READ_ONLY, settings.max_rows, settings.timeout_s, permanent=PERMANENT)


def connect_to(connection_string: str, timeout_s: float) -> mssql_python.Connection:
    """A connection with a deadline on its login, `timeout_s` and at most `LOGIN_TIMEOUT_S`, and on every statement."""
    try:
        connection = mssql_python.connect(connection_string, timeout=int(min(LOGIN_TIMEOUT_S, timeout_s)))
    except mssql_python.Error as error:
        # The driver names neither the server nor the database, and reports a missing database as a failed login.
        error.add_note(f"while connecting to SQL Server {target(connection_string)}")
        raise
    connection.timeout = int(timeout_s)  # seconds, per statement
    return connection


def target(connection_string: str) -> str:
    """The server and database a connection string names, for errors: never its credentials."""
    parts = {key.strip().lower(): value.strip() for key, _, value in (part.partition("=") for part in connection_string.split(";"))}
    return f"{parts.get('server', '?')}, database {parts.get('database', '?')}"
