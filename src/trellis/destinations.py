"""Destinations: where outputs are delivered. A destination is named, as a source is, and defined by the environment, in
the environments file's `destinations`:

    [environments.prod.destinations.order_staging]
    kind = "mssql-table"
    server = "sql.contoso.com"
    database = "orders"
    user = "orders_writer"
    password = "${ORDERS_WRITE_PWD}"
    table = "staging.orders"

An `mssql-table` destination names its login as an `mssql` source does, with the structured fields `server`,
`database`, `port`, `auth`, `user`, `password`, `encrypt`, `trust_server_certificate` and `options`, secure by default,
or with a whole `connection_string`; never both.

`trellis` ships the kinds `mssql-table`, a frame appended to a table in one transaction; `file`, any output written to
a path that may hold `{run_id}`, `{as_of_date}` and `{name}`; and `http`, JSON, or a frame as records, posted. Any other
kind is named by its import path, `package.module:name`: a class whose `open(config)` is a context manager that yields
something with `deliver(artifact)`, or a function of the repo's, `fn(artifact)`, kept in a module `model.py` does not
import. A destination is given an `Artifact`, which reads the rendered file, so what is sent is what was saved. Used in
the parent process alone."""

import importlib
import io
import json
import logging
import re
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Protocol, cast

import httpx
import numpy as np
import pandas as pd
from pydantic import ConfigDict, Field, HttpUrl, SecretStr, StringConstraints, ValidationError, model_validator

from trellis.outputs import Kind
from trellis.schema import Model
from trellis.sources import mssql
from trellis.sources.environments import substitute
from trellis.storage import Root

log = logging.getLogger(__name__)
_KINDS = {"mssql-table", "file", "http"}


@dataclass(frozen=True)
class Artifact:
    """One rendered output, as a destination receives it: what it is, its file, and readers of it."""

    name: str
    kind: Kind
    file: Root
    """The rendered file, in the run's `outputs/`."""
    run_id: str
    as_of_date: date
    info: Mapping[str, object]
    """The run's `run.json`, as JSON."""
    attachments: Mapping[str, Root] = field(default_factory=dict)
    """A message's attachments, by file name."""

    def content(self) -> bytes:
        """The rendered file's bytes."""
        return self.file.read_bytes()

    def frame(self) -> pd.DataFrame:
        if self.kind != "frame":
            msg = f"output {self.name} is a {self.kind}, not a frame"
            raise TypeError(msg)
        return self.file.read_frame()[0]

    def json(self) -> object:
        """A JSON output's value, a message's subject, body and attachments' names, or a frame's rows as records."""
        if self.kind == "frame":
            return json.loads(self.frame().to_json(orient="records", date_format="iso"))
        if self.kind == "workbook":
            msg = f"output {self.name} is a workbook, which has no JSON"
            raise TypeError(msg)
        return json.loads(self.content())


class Destination(Protocol):
    def deliver(self, artifact: Artifact) -> None: ...


class DestinationConfig(Model):
    """What every destination's definition carries, besides its kind's own fields."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    kind: str
    """`mssql-table`, `file`, `http`, or an import path, `package.module:name`."""
    timeout_s: Annotated[float, Field(gt=0)] = 120.0


class FileConfig(DestinationConfig):
    model_config = ConfigDict(extra="forbid")

    path: str
    """Where to write it: a path or URL, which may hold `{run_id}`, `{as_of_date}` and `{name}`."""


class TableConfig(DestinationConfig):
    model_config = ConfigDict(extra="forbid")

    connection_string: SecretStr
    """A login that may insert into the table, apart from the read-only one that loads data: as written, or built from
    the structured fields, which validation replaces with it."""
    table: Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][\w]*(\.[A-Za-z_][\w]*){0,2}$")]
    """The table, as `schema.table`: a name, since it is written into the statement."""

    @model_validator(mode="before")
    @classmethod
    def _resolve_connection(cls, data: object) -> object:
        return mssql.resolve_connection(data)


class HttpConfig(DestinationConfig):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    headers: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class FileDestination:
    path: str

    def deliver(self, artifact: Artifact) -> None:
        target = Root.at(self.path.format(run_id=artifact.run_id, as_of_date=artifact.as_of_date.isoformat(), name=artifact.name))
        target.write_bytes(artifact.content())
        folder = target.parent / target.name.rpartition(".")[0] if "." in target.name else target.parent / f"{target.name}.attachments"
        for name, attachment in artifact.attachments.items():  # in a folder named as the message's file, so two runs' never collide
            (folder / name).write_bytes(attachment.read_bytes())


class _Cursor(Protocol):
    def executemany(self, statement: str, parameters: list[tuple[object, ...]], /) -> object: ...
    def close(self) -> object: ...


class _Connection(Protocol):
    def cursor(self) -> _Cursor: ...
    def commit(self) -> object: ...
    def rollback(self) -> object: ...
    def close(self) -> object: ...


@dataclass(frozen=True)
class TableDestination:
    connect: Callable[[], _Connection]
    table: str

    def deliver(self, artifact: Artifact) -> None:
        if artifact.kind != "frame":
            msg = f"an mssql-table destination appends a frame's rows, and output {artifact.name} is a {artifact.kind}"
            raise TypeError(msg)
        frame = artifact.frame()
        columns = [str(column) for column in frame.columns]
        if bad := [column for column in columns if not re.fullmatch(r"[A-Za-z_]\w*", column)]:
            msg = f"output {artifact.name} has columns {bad}, which cannot name a table's columns"
            raise ValueError(msg)
        statement = f"INSERT INTO {self.table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})"  # noqa: S608 -- names checked above; values bound
        rows: list[tuple[object, ...]] = [tuple(_plain(value) for value in record) for record in frame.astype(object).where(frame.notna(), None).itertuples(index=False, name=None)]
        if rows:
            with closing(self.connect()) as connection:
                try:
                    with closing(connection.cursor()) as cursor:
                        cursor.executemany(statement, rows)
                    connection.commit()
                except BaseException:
                    _roll_back(connection)
                    raise
        log.info("appended %d rows to %s", len(rows), self.table, extra={"output": artifact.name})


@dataclass(frozen=True)
class HttpDestination:
    client: httpx.Client
    url: str

    def deliver(self, artifact: Artifact) -> None:
        response = self.client.post(self.url, json=artifact.json())
        response.raise_for_status()


def _roll_back(connection: _Connection) -> None:
    """Roll back a delivery that failed. A connection that is gone may not roll back; closing it, next, ends the
    transaction anyway, and the error that failed the delivery is the one to raise."""
    try:
        connection.rollback()
    except Exception:  # logged; the delivery's own error is raised
        log.warning("could not roll back a failed delivery; closing its connection", exc_info=True)


def _plain(value: object) -> object:
    """A numpy or pandas scalar as the Python value a driver binds."""
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    return value.item() if isinstance(value, np.generic) else value


def open_destination(definition: Mapping[str, object], *, where: str) -> AbstractContextManager[Destination]:
    """A destination from its definition, with `${VAR}` replaced, as a context manager that closes it."""
    values = cast("dict[str, object]", substitute(dict(definition), where=where))
    try:
        kind = DestinationConfig.model_validate(values).kind
        match kind:
            case "file":
                return nullcontext(FileDestination(FileConfig.model_validate(values).path))
            case "mssql-table":
                table = TableConfig.model_validate(values)
                connect = cast("Callable[[], _Connection]", lambda: mssql.connect_to(table.connection_string.get_secret_value(), table.timeout_s, autocommit=False))
                return nullcontext(TableDestination(connect, table.table))
            case "http":
                return _http(HttpConfig.model_validate(values))
            case _ if ":" in kind:
                return _adapter(kind, values, where=where)
            case _:
                msg = f"{where}: kind {kind!r} is none of {sorted(_KINDS)}, nor an import path, package.module:name"
                raise ValueError(msg)
    except ValidationError as error:
        msg = f"{where}: {error}"
        raise ValueError(msg) from None


@contextmanager
def _http(config: HttpConfig) -> Generator[Destination]:
    with httpx.Client(headers=config.headers, timeout=config.timeout_s) as client:
        yield HttpDestination(client, str(config.url))


@dataclass(frozen=True)
class _Function:
    fn: Callable[[Artifact], object]

    def deliver(self, artifact: Artifact) -> None:
        self.fn(artifact)


def _adapter(kind: str, values: Mapping[str, object], *, where: str) -> AbstractContextManager[Destination]:
    module, _, name = kind.partition(":")
    try:
        found = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as error:
        msg = f"{where}: kind {kind!r} names nothing: {error}"
        raise LookupError(msg) from error
    if isinstance(found, type):
        if not callable(getattr(found, "open", None)):
            msg = f"{where}: {kind} has no open(config), the context manager that yields its destination"
            raise TypeError(msg)
        return cast("AbstractContextManager[Destination]", found.open(values))
    if callable(found):
        return nullcontext(_Function(found))
    msg = f"{where}: {kind} is neither a class nor a function"
    raise TypeError(msg)


def excel_bytes(sheets: Mapping[str, pd.DataFrame]) -> bytes:
    """A workbook of `sheets`, through openpyxl. Excel has no timezones, so a time is written as UTC, without one."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for sheet, frame in sheets.items():
            naive = frame.copy()
            for column in naive.columns:
                if isinstance(naive[column].dtype, pd.DatetimeTZDtype):
                    naive[column] = naive[column].dt.tz_convert("UTC").dt.tz_localize(None)
            naive.to_excel(writer, sheet_name=sheet, index=False)
    return buffer.getvalue()
