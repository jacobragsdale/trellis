"""SQL Server through mssql-python, Microsoft's DB-API driver: the `mssql` kind. Queries bind `%(name)s`. DECIMAL columns
arrive as `Decimal`s, which validation turns into floats.

A source names its database with structured fields, `server`, `database`, `port`, `auth`, `user`, `password`, `encrypt`,
`trust_server_certificate` and `options`, from which `fi_job_contract.connections` builds a connection string that is
secure by default (`Encrypt=yes;TrustServerCertificate=no`), or with a whole `connection_string`; never both. Its `write`
table, which `etl-framework` reads for the login that writes, is accepted and ignored: a source here only reads."""

from collections.abc import Mapping
from functools import partial
from typing import Literal

import mssql_python
from fi_job_contract.connections import MSSQL_STRUCTURED_KEYS, describe_mssql_target, resolve_mssql_connection_string
from pydantic import ConfigDict, SecretStr, model_validator

from trellis.sources import SourceConfig
from trellis.sources.sql import SqlSource

LOGIN_TIMEOUT_S = 30  # the longest a login waits, however long its statements may take
# The driver runs with autocommit off, so the first query begins the transaction, and every query in it reads the row
# versions as of that moment. The database must allow it (`ALTER DATABASE ... SET ALLOW_SNAPSHOT_ISOLATION ON`); where it
# does not, the first read-only transaction fails and says so. Connect to the primary, not an asynchronous readable
# secondary (`ApplicationIntent=ReadOnly`): a read must include what was just written.
BEGIN_READ_ONLY = "SET TRANSACTION ISOLATION LEVEL SNAPSHOT"
BEGIN = {"snapshot": BEGIN_READ_ONLY, "read_committed": "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"}
"""Each `isolation`'s statement that starts a read-only transaction. Read committed needs no snapshot isolation from the
database, but the reads in one transaction may then see different moments."""
PERMANENT = (TypeError, ValueError, LookupError, mssql_python.exceptions.ConnectionStringParseError)  # a connection string the driver cannot parse


class MssqlConfig(SourceConfig):
    model_config = ConfigDict(extra="forbid")

    connection_string: SecretStr
    """The connection string: as written, or built from the structured fields, which validation replaces with it."""
    isolation: Literal["snapshot", "read_committed"] = "snapshot"
    """How a read-only transaction reads: as of one moment, or each statement as of its own."""
    write: Mapping[str, object] | None = None
    """`etl-framework`'s login that writes, ignored here: a source in `trellis` only reads."""

    @model_validator(mode="before")
    @classmethod
    def _resolve_connection(cls, data: object) -> object:
        """The structured fields, or `connection_string`, as one connection string, after `${VAR}` is replaced."""
        if not isinstance(data, Mapping):
            return data
        values = {str(key): value for key, value in data.items()}
        connection = {key: values.pop(key) for key in (*MSSQL_STRUCTURED_KEYS, "connection_string") if key in values}
        if isinstance(raw := connection.get("connection_string"), SecretStr):
            connection["connection_string"] = raw.get_secret_value()
        try:
            values["connection_string"] = resolve_mssql_connection_string(connection)
        except TypeError as error:  # pydantic reports a ValueError as a validation error, and a TypeError not at all
            raise ValueError(str(error)) from error
        return values


def connect(settings: MssqlConfig) -> SqlSource:
    connection_string = settings.connection_string.get_secret_value()
    return SqlSource(partial(connect_to, connection_string), BEGIN[settings.isolation], settings.max_rows, settings.timeout_s, permanent=PERMANENT)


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
    return describe_mssql_target(connection_string)
