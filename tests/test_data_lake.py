"""A snapshot root, a file source and an `mssql-table` destination on Azure: a Data Lake URL names its account's full
host and never shows its query, a write that cannot rename into place leaves no temporary file and says why, a
container's root is never created, a dated file that has not landed is not ready, and a table's rows bind by position."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import cast

import pandas as pd
import pyarrow as pa
import pyarrow.fs as pafs
import pytest

from trellis import storage
from trellis.destinations import Artifact, TableConfig, TableDestination
from trellis.errors import NotReady
from trellis.sources import file as file_source
from trellis.storage import Root


@pytest.mark.parametrize("url", ["abfs://runs@contoso/trellis", "abfss://runs@contoso/trellis", "abfs://runs/trellis"])
def test_a_data_lake_url_without_the_accounts_full_host_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match=r"dfs\.core\.windows\.net"):
        Root.at(url)


def test_a_data_lake_urls_query_never_appears_in_its_location() -> None:
    root = Root.at("abfs://runs@contoso.dfs.core.windows.net/trellis?credential_kind=cli")

    assert root.path == "runs/trellis"
    assert root.location == "abfs://runs@contoso.dfs.core.windows.net/trellis"
    assert (root / "run.json").location == "abfs://runs@contoso.dfs.core.windows.net/trellis/run.json"


@pytest.fixture
def no_rename(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_self: Root, _other: Root) -> None:
        msg = "FileSystem::Move() is not implemented for Azure Storage accounts without Hierarchical Namespace support"
        raise pa.ArrowNotImplementedError(msg)

    monkeypatch.setattr(Root, "move_to", refuse)


@pytest.mark.usefixtures("no_rename")
def test_a_write_that_cannot_rename_into_place_says_so_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="hierarchical namespace"):
        Root.at(tmp_path / "run.json").write_bytes(b"{}")

    assert list(tmp_path.iterdir()) == []


def test_a_write_whose_rename_fails_otherwise_still_deletes_its_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_self: Root, _other: Root) -> None:
        msg = "403 This request is not authorized"
        raise OSError(msg)

    monkeypatch.setattr(Root, "move_to", fail)

    with pytest.raises(OSError, match="403"):
        Root.at(tmp_path / "frame.parquet").write_frame(pd.DataFrame({"x": [1.0]}))

    assert list(tmp_path.iterdir()) == []


@dataclass
class Container:
    """A filesystem that holds one container, recording each directory it is asked to create."""

    there: bool
    created: list[str] = field(default_factory=list)

    def get_file_info(self, path: str) -> pafs.FileInfo:
        return pafs.FileInfo(path, pafs.FileType.Directory if self.there else pafs.FileType.NotFound)

    def create_dir(self, path: str, *, recursive: bool = True) -> None:  # noqa: ARG002 -- pyarrow's signature
        self.created.append(path)


@pytest.fixture
def azure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage, "_is_azure", lambda _fs: True)


@pytest.mark.usefixtures("azure")
def test_a_containers_root_is_never_created_only_checked() -> None:
    there = Container(there=True)
    Root(cast("pafs.FileSystem", there), "runs", "abfs://runs@contoso.dfs.core.windows.net").make_dir()
    assert there.created == []

    missing = Container(there=False)
    with pytest.raises(FileNotFoundError, match="never creates one"):
        Root(cast("pafs.FileSystem", missing), "runs", "abfs://runs@contoso.dfs.core.windows.net").make_dir()
    assert missing.created == []

    Root(cast("pafs.FileSystem", there), "runs/trellis/2026", "abfs://runs@contoso.dfs.core.windows.net/trellis/2026").make_dir()
    assert there.created == ["runs/trellis/2026"]


@dataclass
class Absent:
    """A file on a filesystem that says it is missing with a plain `OSError`, as Azure's may."""

    location: str
    name: str = "positions.csv"

    def read_bytes(self) -> bytes:
        msg = f"{self.location}: GetProperties failed: 404 The specified blob does not exist"
        raise OSError(msg)

    def exists(self) -> bool:
        return False


def test_a_dated_file_that_has_not_landed_on_the_data_lake_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    class Paths:
        @staticmethod
        def at(path: str) -> Absent:
            opened.append(path)
            return Absent(path.split("?", 1)[0])

    monkeypatch.setattr(file_source, "Root", Paths)
    source = file_source.FileSource("abfs://feeds@contoso.dfs.core.windows.net/daily?credential_kind=cli")

    with pytest.raises(NotReady, match="has not landed"):
        source.fetch("{as_of_date}/positions.csv", {"as_of_date": date(2026, 10, 16)})
    assert opened == ["abfs://feeds@contoso.dfs.core.windows.net/daily/2026-10-16/positions.csv?credential_kind=cli"]

    with pytest.raises(OSError, match="404"):  # at a fixed path, a missing file fails at once
        source.fetch("positions.csv", {})


def test_a_file_sources_credential_kind_signs_in_every_file_under_its_root(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    class Paths:
        @staticmethod
        def at(path: str) -> Absent:
            opened.append(path)
            return Absent(path)

    monkeypatch.setattr(file_source, "Root", Paths)
    config = file_source.FileConfig.model_validate({"kind": "file", "root": "abfs://feeds@contoso.dfs.core.windows.net/daily", "credential_kind": "workload_identity"})

    with pytest.raises(NotReady):
        file_source.FileSource(config.root, config.credential_kind).fetch("{as_of_date}.csv", {"as_of_date": date(2026, 10, 16)})

    assert opened == ["abfs://feeds@contoso.dfs.core.windows.net/daily/2026-10-16.csv?credential_kind=workload_identity"]
    with pytest.raises(ValueError, match="credential_kind"):
        file_source.FileConfig.model_validate({"kind": "file", "credential_kind": "default"})


def test_an_mssql_table_destination_takes_the_structured_fields_of_an_mssql_source() -> None:
    config = TableConfig.model_validate({"kind": "mssql-table", "server": "sql.contoso.com", "database": "orders", "user": "writer", "password": "s3cret", "table": "staging.orders"})

    assert config.connection_string.get_secret_value() == "Server=sql.contoso.com;Database=orders;UID=writer;PWD=s3cret;Encrypt=yes;TrustServerCertificate=no"
    legacy = TableConfig.model_validate({"kind": "mssql-table", "connection_string": "Server=sql.contoso.com;Database=orders", "table": "staging.orders"})
    assert legacy.connection_string.get_secret_value() == "Server=sql.contoso.com;Database=orders"
    with pytest.raises(ValueError, match="both connection_string"):
        TableConfig.model_validate({"kind": "mssql-table", "connection_string": "Server=x", "server": "x", "database": "y", "table": "t"})


@dataclass
class Table:
    """A connection to a table, recording what it was sent, and failing where told to."""

    fails: bool = False
    rollback_fails: bool = False
    sent: list[tuple[str, list[tuple[object, ...]]]] = field(default_factory=list)
    committed: bool = False
    rolled_back: bool = False
    closed: bool = False

    def cursor(self) -> Table:
        return self

    def executemany(self, statement: str, rows: list[tuple[object, ...]], /) -> None:
        self.sent.append((statement, rows))
        if self.fails:
            msg = "Driver Error: Integrity constraint violation"
            raise RuntimeError(msg)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True
        if self.rollback_fails:
            msg = "Driver Error: Communication link failure"
            raise ConnectionError(msg)

    def close(self) -> None:
        self.closed = True


def _orders(tmp_path: Path) -> Artifact:
    file = Root.at(tmp_path / "orders.parquet")
    file.write_frame(pd.DataFrame({"order_id": ["O1", "O2"], "quantity": [3.0, None], "on": pd.to_datetime(["2026-10-16", "2026-10-17"])}))
    return Artifact("orders", "frame", file, "run", date(2026, 10, 16), {})


def test_a_tables_rows_bind_by_position_and_commit(tmp_path: Path) -> None:
    table = Table()

    TableDestination(lambda: table, "staging.orders").deliver(_orders(tmp_path))

    [(statement, rows)] = table.sent
    assert statement == "INSERT INTO staging.orders (order_id, quantity, on) VALUES (?, ?, ?)"
    assert rows == [("O1", 3.0, pd.Timestamp("2026-10-16").to_pydatetime()), ("O2", None, pd.Timestamp("2026-10-17").to_pydatetime())]
    assert table.committed
    assert table.closed


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_a_delivery_that_fails_rolls_back_and_raises_its_own_error(tmp_path: Path, rollback_fails: bool) -> None:  # noqa: FBT001 -- a parameter of the case
    table = Table(fails=True, rollback_fails=rollback_fails)

    with pytest.raises(RuntimeError, match="Integrity constraint"):
        TableDestination(lambda: table, "staging.orders").deliver(_orders(tmp_path))

    assert table.rolled_back
    assert not table.committed
    assert table.closed
