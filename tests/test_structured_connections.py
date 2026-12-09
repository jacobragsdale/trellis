"""Structured SQL Server connections, and source tables written for `etl-framework` (`isolation`, `write`) read as is."""

from collections.abc import Mapping
from functools import partial
from pathlib import Path

import pytest

from trellis import manifest, models
from trellis.sources import environments, mssql, oracle
from trellis.sources.sql import SqlSource

CANONICAL_SQL_LOGIN = "Server=sql.contoso.com,1433;Database=warehouse;UID=reader;PWD=s3cret;Encrypt=yes;TrustServerCertificate=no"

ETL_FRAMEWORK_FILE = """
[environments.prod.sources.mssql]
kind = "mssql"
server = "sql.contoso.com"
database = "warehouse"
user = "${WAREHOUSE_RO_USER}"
password = "${WAREHOUSE_RO_PWD}"
isolation = "snapshot"
max_concurrent = 2

[environments.prod.sources.mssql.write]
user = "${WAREHOUSE_RW_USER}"
password = "${WAREHOUSE_RW_PWD}"
ledger = "etl.publishes"

[environments.prod.sources.oracle]
kind = "oracle"
dsn = "oracle.contoso.com/items"
user = "${ITEMS_RO_USER}"
password = "${ITEMS_RO_PWD}"
isolation = "read_committed"

[environments.prod.sources.oracle.write]
user = "${ITEMS_RW_USER}"
password = "${ITEMS_RW_PWD}"
"""


def _source(values: Mapping[str, object]) -> mssql.MssqlConfig:
    return mssql.MssqlConfig.model_validate({"kind": "mssql", **values})


def _connection_string(source: SqlSource) -> str:
    connect = source.connect
    assert isinstance(connect, partial)
    connection_string = connect.args[0]
    assert isinstance(connection_string, str)
    return connection_string


@pytest.fixture
def etl_framework_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, value in {"WAREHOUSE_RO_USER": "reader", "WAREHOUSE_RO_PWD": "s3cret", "ITEMS_RO_USER": "items_reader", "ITEMS_RO_PWD": "pw"}.items():
        monkeypatch.setenv(name, value)
    for name in ("WAREHOUSE_RW_USER", "WAREHOUSE_RW_PWD", "ITEMS_RW_USER", "ITEMS_RW_PWD"):
        monkeypatch.delenv(name, raising=False)  # a read-only run never needs the login that writes
    path = tmp_path / "environments.toml"
    path.write_text(ETL_FRAMEWORK_FILE, encoding="utf-8")
    return path


def test_structured_fields_build_the_canonical_secure_connection_string() -> None:
    config = _source({"server": "sql.contoso.com", "port": 1433, "database": "warehouse", "auth": "sql", "user": "reader", "password": "s3cret", "encrypt": "yes", "trust_server_certificate": False})

    assert config.connection_string.get_secret_value() == CANONICAL_SQL_LOGIN
    assert "s3cret" not in repr(config)


def test_structured_fields_without_credentials_default_to_entra() -> None:
    config = _source({"server": "sql.contoso.com", "database": "warehouse"})

    assert config.connection_string.get_secret_value() == "Server=sql.contoso.com;Database=warehouse;Authentication=ActiveDirectoryDefault;Encrypt=yes;TrustServerCertificate=no"


def test_structured_fields_take_driver_options_and_substituted_strings() -> None:
    config = _source({"server": "sql.contoso.com", "database": "warehouse", "port": "1444", "trust_server_certificate": "true", "options": {"ApplicationName": "trellis"}})

    assert config.connection_string.get_secret_value() == (
        "Server=sql.contoso.com,1444;Database=warehouse;Authentication=ActiveDirectoryDefault;Encrypt=yes;TrustServerCertificate=yes;ApplicationName=trellis"
    )


def test_a_legacy_connection_string_is_used_as_written() -> None:
    raw = "Server=sql.contoso.com;Database=warehouse;Authentication=ActiveDirectoryDefault;Encrypt=yes"

    assert _source({"connection_string": raw}).connection_string.get_secret_value() == raw


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"connection_string": "Server=sql.contoso.com", "server": "sql.contoso.com"}, "both connection_string and"),
        ({"server": "sql.contoso.com"}, "needs either connection_string, or server and database"),
        ({}, "needs either connection_string, or server and database"),
        ({"server": "sql.contoso.com", "database": "warehouse", "auth": "entra", "user": "reader"}, "does not take a user or password"),
        ({"server": "sql.contoso.com", "database": "warehouse", "options": {"Encrypt": "no"}}, "would override"),
        ({"server": "sql.contoso.com", "database": 7}, "must be a string"),
        ({"server": "sql.contoso.com", "database": "warehouse", "sever": "typo"}, "Extra inputs are not permitted"),
    ],
)
def test_an_invalid_definition_fails_validation(values: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _source(values)


def test_a_password_never_appears_in_a_validation_error() -> None:
    with pytest.raises(ValueError, match="both connection_string") as raised:
        _source({"connection_string": "Server=x;PWD=hunter2", "password": "hunter2"})

    assert "hunter2" not in str(raised.value)


def test_isolation_chooses_the_statement_that_begins_a_read_only_transaction() -> None:
    structured = {"server": "sql.contoso.com", "database": "warehouse"}

    assert mssql.connect(_source(structured)).begin_read_only == ("SET TRANSACTION ISOLATION LEVEL SNAPSHOT", "BEGIN TRANSACTION")
    assert mssql.connect(_source({**structured, "isolation": "read_committed"})).begin_read_only == ("SET TRANSACTION ISOLATION LEVEL READ COMMITTED", "BEGIN TRANSACTION")
    assert mssql.connect(_source({**structured, "isolation": "none"})).begin_read_only == ()  # Synapse's serverless pool
    assert mssql.connect(_source(structured)).end_read_only == "IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION"
    with pytest.raises(ValueError, match="isolation"):
        _source({**structured, "isolation": "serializable"})

    login = {"kind": "oracle", "dsn": "oracle.contoso.com/items", "user": "u", "password": "p"}
    assert oracle.connect(oracle.OracleConfig.model_validate(login)).begin_read_only == ("SET TRANSACTION READ ONLY",)
    assert oracle.connect(oracle.OracleConfig.model_validate({**login, "isolation": "read_committed"})).begin_read_only == ("SET TRANSACTION ISOLATION LEVEL READ COMMITTED",)
    with pytest.raises(ValueError, match="isolation"):
        oracle.OracleConfig.model_validate({**login, "isolation": "snapshot"})


def test_target_names_server_and_database_but_no_credentials() -> None:
    assert mssql.target(CANONICAL_SQL_LOGIN) == "sql.contoso.com,1433, database warehouse"
    assert mssql.target("PWD=s3cret") == "<unknown>, database <unknown>"


def test_an_etl_framework_environments_file_loads_and_opens_in_trellis(etl_framework_file: Path) -> None:
    env = environments.read(str(etl_framework_file), "prod")

    warehouse = env.sources["mssql"].model_dump()
    assert warehouse["isolation"] == "snapshot"
    assert warehouse["server"] == "sql.contoso.com"
    assert warehouse["write"] == {"user": "${WAREHOUSE_RW_USER}", "password": "${WAREHOUSE_RW_PWD}", "ledger": "etl.publishes"}
    assert env.sources["oracle"].model_dump()["write"] == {"user": "${ITEMS_RW_USER}", "password": "${ITEMS_RW_PWD}"}

    sources = environments.Sources(env)
    try:
        opened = sources["mssql"]
        assert isinstance(opened, SqlSource)
        assert _connection_string(opened) == "Server=sql.contoso.com;Database=warehouse;UID=reader;PWD=s3cret;Encrypt=yes;TrustServerCertificate=no"
        assert opened.begin_read_only == ("SET TRANSACTION ISOLATION LEVEL SNAPSHOT", "BEGIN TRANSACTION")
        items = sources["oracle"]
        assert isinstance(items, SqlSource)
        assert items.begin_read_only == ("SET TRANSACTION ISOLATION LEVEL READ COMMITTED",)
    finally:
        sources.close()


def test_a_write_table_stays_as_written_so_its_variables_need_not_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WAREHOUSE_RW_PWD", raising=False)
    definition = environments.SourceConfig.model_validate({"kind": "mssql", "server": "sql.contoso.com", "database": "warehouse", "write": {"password": "${WAREHOUSE_RW_PWD}"}})

    with environments.open_source(definition, where="test") as source:
        assert isinstance(source, SqlSource)
        assert "WAREHOUSE_RW_PWD" not in _connection_string(source)


def test_the_manifest_asks_for_the_login_that_reads_and_never_the_one_that_writes(etl_framework_file: Path) -> None:
    env = environments.read(str(etl_framework_file), "prod")

    entry = manifest.build_repo_manifest([models.load("toys.basic")], env=env, repo="contoso-sma").jobs[0]

    assert entry.sources == ("mssql", "oracle")
    assert {"WAREHOUSE_RO_USER", "WAREHOUSE_RO_PWD", "ITEMS_RO_USER", "ITEMS_RO_PWD"} <= set(entry.required_secrets)
    requested = set(entry.required_secrets) | set(entry.required_env_vars)
    assert not {"WAREHOUSE_RW_USER", "WAREHOUSE_RW_PWD", "ITEMS_RW_USER", "ITEMS_RW_PWD"} & requested
