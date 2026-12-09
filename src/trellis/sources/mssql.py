"""SQL Server through mssql-python, Microsoft's DB-API driver: the `mssql` kind. Queries bind `%(name)s`. DECIMAL columns
arrive as `Decimal`s, which validation turns into floats.

A source names its database with structured fields, `server`, `database`, `port`, `auth`, `user`, `password`, `encrypt`,
`trust_server_certificate` and `options`, from which `fi_job_contract.connections` builds a connection string that is
secure by default (`Encrypt=yes;TrustServerCertificate=no`), or with a whole `connection_string`; never both. Its `write`
table, which `etl-framework` reads for the login that writes, is accepted and ignored: a source here only reads.

Every read connects with autocommit on, so a query outside a transaction begins none. A read-only transaction sets its
isolation level and then begins explicitly, and ends with `IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION`: with autocommit
off, the driver's implicit transaction would begin at the `SET` itself, under the default level, and SQL Server refuses
to switch a begun transaction to snapshot.

Azure Synapse Analytics:

- A serverless SQL pool has no transactions to read in: set `isolation = "none"`, which begins none, sets no level, and
  rolls nothing back, so each query reads its own moment.
- A dedicated SQL pool has no snapshot isolation, and no `OPENJSON`, which a tuple param needs: set
  `isolation = "read_committed"` or `"none"`, and give its datasets no tuple params.

Char data (`char`, `varchar`, `text`, and `json`, which the driver gets as `varchar(max)`) is fetched as UTF-8 where
that is exact (`fetches_char_as_utf8`): under the driver's default, UTF-16, it drops some characters outside Unicode's
Basic Multilingual Plane, emoji among them, from `varchar(max)` values, with no error."""

import locale
import sys
from collections.abc import Mapping
from functools import partial
from typing import Literal

import mssql_python
from fi_job_contract.connections import MSSQL_STRUCTURED_KEYS, describe_mssql_target, resolve_mssql_connection_string
from pydantic import ConfigDict, SecretStr, model_validator

from trellis.sources import SourceConfig
from trellis.sources.sql import SqlSource

LOGIN_TIMEOUT_S = 30  # the longest a login waits, however long its statements may take
# Every query in a snapshot transaction reads the row versions as of its first. The database must allow it
# (`ALTER DATABASE ... SET ALLOW_SNAPSHOT_ISOLATION ON`); where it does not, the first read-only transaction fails and
# says so. Connect to the primary, not an asynchronous readable secondary (`ApplicationIntent=ReadOnly`): a read must
# include what was just written.
BEGIN_READ_ONLY = ("SET TRANSACTION ISOLATION LEVEL SNAPSHOT", "BEGIN TRANSACTION")
BEGIN: dict[str, tuple[str, ...]] = {"snapshot": BEGIN_READ_ONLY, "read_committed": ("SET TRANSACTION ISOLATION LEVEL READ COMMITTED", "BEGIN TRANSACTION"), "none": ()}
"""Each `isolation`'s statements that start a read-only transaction. Read committed needs no snapshot isolation from the
database, but the reads in one transaction may then see different moments; none, for Synapse's serverless pool, starts
no transaction at all."""
END_READ_ONLY = "IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION"
PERMANENT = (TypeError, ValueError, LookupError, mssql_python.exceptions.ConnectionStringParseError)  # a connection string the driver cannot parse


class MssqlConfig(SourceConfig):
    model_config = ConfigDict(extra="forbid")

    connection_string: SecretStr
    """The connection string: as written, or built from the structured fields, which validation replaces with it."""
    isolation: Literal["snapshot", "read_committed", "none"] = "snapshot"
    """How a read-only transaction reads: as of one moment, each statement as of its own, or in no transaction at all,
    as Azure Synapse's serverless pool needs (its dedicated pool needs `read_committed` or `none`)."""
    write: Mapping[str, object] | None = None
    """`etl-framework`'s login that writes, ignored here: a source in `trellis` only reads."""

    @model_validator(mode="before")
    @classmethod
    def _resolve_connection(cls, data: object) -> object:
        return resolve_connection(data)


def resolve_connection(data: object) -> object:
    """A definition's structured fields, or `connection_string`, as one `connection_string`, after `${VAR}` is replaced:
    the `mode="before"` validator of every model that names a SQL Server login, a source's or a destination's."""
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
    return SqlSource(partial(connect_to, connection_string), BEGIN[settings.isolation], settings.max_rows, settings.timeout_s, permanent=PERMANENT, end_read_only=END_READ_ONLY)


def connect_to(connection_string: str, timeout_s: float, *, autocommit: bool = True) -> mssql_python.Connection:
    """A connection with a deadline on its login, `timeout_s` and at most `LOGIN_TIMEOUT_S`, and on every statement.
    A read's has autocommit on, so it begins no transaction it does not ask for; a write's has it off, and commits."""
    try:
        connection = mssql_python.connect(connection_string, autocommit=autocommit, timeout=int(min(LOGIN_TIMEOUT_S, timeout_s)))
    except mssql_python.Error as error:
        # The driver names neither the server nor the database, and reports a missing database as a failed login.
        error.add_note(f"while connecting to SQL Server {target(connection_string)}")
        raise
    try:
        connection.timeout = int(timeout_s)  # seconds, per statement
        if fetches_char_as_utf8(sys.platform, locale.getencoding()):
            connection.setdecoding(mssql_python.SQL_CHAR, encoding="utf-8", ctype=mssql_python.SQL_CHAR)
    except BaseException:
        connection.close()
        raise
    return connection


def fetches_char_as_utf8(platform: str, encoding: str) -> bool:
    """Whether a connection fetches char data as UTF-8, rather than the driver's default, UTF-16, under which
    mssql-python drops some characters outside the Basic Multilingual Plane from `varchar(max)` values, with no error.

    Fetched as char, the data comes in the charset of the process's locale, and in UTF-8 for a charset the driver does
    not convert to, as glibc's C and POSIX locales' `ANSI_X3.4-1968`: so on Linux it is exact under a UTF-8 locale and
    under the C locale. Any other charset, and Windows and macOS, where it is unverified, keep the default. It is
    decided as each connection opens, from the locale then."""
    return platform == "linux" and (encoding.replace("-", "").lower() == "utf8" or encoding == "ANSI_X3.4-1968")


def target(connection_string: str) -> str:
    """The server and database a connection string names, for errors: never its credentials."""
    return describe_mssql_target(connection_string)
