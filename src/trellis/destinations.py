"""Destinations: where outputs are delivered. A destination is named, as a source is, and defined by the environment, in
the environments file's `destinations`, which `fi_core.environments.open_destination` opens:

    [environments.prod.destinations.order_staging]
    kind = "mssql"
    server = "sql.contoso.com"
    database = "orders"
    user = "orders_writer"
    password = "${ORDERS_WRITE_PWD}"
    table = "staging.orders"
    mode = "replace_as_of"

By kind, an output's delivery:

- `mssql` (and `mssql-table`, its old spelling) and `oracle`: a frame's rows written to `table` in one transaction.
  `mode = "append"`, the default, inserts them; `"replace_as_of"` first deletes the rows whose `date_column`
  (`as_of_date`) is the run's date, so delivering again replaces what it sent.
- `parquet-table`: the same, into `root/TABLE.parquet`, a stand-in for a SQL table in `dev`, refused in `prod`.
- `file`: the rendered file written under `root`, as `{as_of_date}/{name}-{run_id}.parquet`; or, as `trellis` 0.4
  wrote it, to `path`, which may hold `{run_id}`, `{as_of_date}` and `{name}`.
- `http`: a frame's rows posted as JSON records to `path` under `url`, `batch_size` at a time, with
  `Idempotency-Key: RUN_ID:NAME`, retried only where `idempotent = true`; any other JSON posted as it is.
- `noop`: nothing; the output is `skipped` on purpose, as an environment that does not deliver it says.
- `package.module:name`: a class whose `open(config)` is a context manager that yields something with
  `deliver(artifact)`, or a function of the repo's, `fn(artifact)`.

A destination is given an `Artifact`, which reads the rendered file, so what is sent is what was saved. A frame's
columns are written as the rendered file holds them: a timestamp without a zone is a date, as a run's frames hold
dates. Used in the parent process alone."""

import importlib
import json
import logging
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Protocol, cast, runtime_checkable

import httpx
import pandas as pd
import pyarrow as pa
from fi_core.data.row import Row, conform
from fi_core.data.schema import Precision
from fi_core.data.table import Destination as TableStore
from fi_core.data.table import Within
from fi_core.environments import Environment, NoopDestination
from fi_core.environments import open_destination as open_core
from fi_core.http import HttpPoster
from fi_core.storage import Root
from fi_job_contract.environments import substitute_env_vars
from pydantic import create_model

from trellis.outputs import Kind
from trellis.snapshots import read_frame

log = logging.getLogger(__name__)
TABLE_KEYS = frozenset({"table", "mode", "date_column", "batch_column", "portfolio_column"})
"""What a table destination says of the table an output is written to, not of the database."""
HTTP_KEYS = frozenset({"path", "idempotent", "batch_size"})
"""What an `http` destination says of the endpoint an output is posted to, not of the API."""
SQL_KINDS = frozenset({"mssql", "mssql-table", "oracle", "parquet-table"})
EXTENSIONS: Mapping[Kind, str] = {"frame": "parquet", "workbook": "xlsx", "message": "json", "json": "json"}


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
        return read_frame(self.file)

    def table(self) -> pa.Table:
        """A frame output's rows, as the rendered Parquet file holds them."""
        if self.kind != "frame":
            msg = f"output {self.name} is a {self.kind}, not a frame"
            raise TypeError(msg)
        return self.file.read_arrow_table()

    def json(self) -> object:
        """A JSON output's value, a message's subject, body and attachments' names, or a frame's rows as records."""
        if self.kind == "frame":
            return json.loads(self.frame().to_json(orient="records", date_format="iso"))
        if self.kind == "workbook":
            msg = f"output {self.name} is a workbook, which has no JSON"
            raise TypeError(msg)
        return json.loads(self.content())


@runtime_checkable
class Destination(Protocol):
    def deliver(self, artifact: Artifact) -> None: ...


def resend_safe(destination: Destination) -> bool:
    """Sending it an output twice leaves what sending it once does, as its `resend_safe` says; an adapter that does not
    say so is not. A delivery that raised part way to one that is not may have arrived, so it is not sent again blind."""
    return getattr(destination, "resend_safe", False) is True


def definition_of(environment: Environment, name: str) -> Mapping[str, object] | None:
    """The definition of destination `name`: under `destinations`, else a SQL source of that name, written with its
    `write` login; None where the environment defines neither."""
    if (found := environment.destinations.get(name)) is not None:
        return found
    source = environment.sources.get(name)
    return source if source is not None and str(source.get("kind")) in SQL_KINDS else None


@dataclass(frozen=True)
class RootDestination:
    """`file` with a `root`: each output under it, as `{as_of_date}/{name}-{run_id}.EXT`."""

    root: Root
    resend_safe = True
    """The same path, the same bytes."""

    def deliver(self, artifact: Artifact) -> None:
        _write(self.root / artifact.as_of_date.isoformat() / f"{artifact.name}-{artifact.run_id}.{EXTENSIONS[artifact.kind]}", artifact)


@dataclass(frozen=True)
class PathDestination:
    """`file` with a `path`, as `trellis` 0.4 wrote it: a path or URL, which may hold `{run_id}`, `{as_of_date}` and `{name}`."""

    path: str
    resend_safe = True
    """The same path, the same bytes."""

    def deliver(self, artifact: Artifact) -> None:
        _write(Root.at(self.path.format(run_id=artifact.run_id, as_of_date=artifact.as_of_date.isoformat(), name=artifact.name)), artifact)


def _write(target: Root, artifact: Artifact) -> None:
    target.write_bytes(artifact.content())
    folder = target.parent / target.name.rpartition(".")[0] if "." in target.name else target.parent / f"{target.name}.attachments"
    for name, attachment in artifact.attachments.items():  # in a folder named as the message's file, so two runs' never collide
        (folder / name).write_bytes(attachment.read_bytes())


type Mode = Literal["append", "replace_as_of", "replace_batch", "replace_portfolios"]


@dataclass(frozen=True)
class TableDestination:
    """A frame's rows written to one table, in one transaction, through `fi_core.data.table`: SQL Server, Oracle, or a
    Parquet stand-in.
    - `append`: inserts rows (not resend-safe).
    - `replace_as_of`: deletes the run's date's rows first.
    - `replace_batch`: deletes rows matching this blotter/run's `batch_column` (safe for incremental intraday batches).
    - `replace_portfolios`: deletes rows matching `(date_column, portfolio_column)` for the portfolios in this batch."""

    store: TableStore
    table: str | None = None
    """None: the output's name."""
    mode: Mode = "append"
    date_column: str = "as_of_date"
    batch_column: str = "batch_id"
    portfolio_column: str = "portfolio_id"

    @property
    def resend_safe(self) -> bool:
        """`replace_as_of`, `replace_batch`, and `replace_portfolios` replace what they sent; `append` inserts again."""
        return self.mode in {"replace_as_of", "replace_batch", "replace_portfolios"}

    def deliver(self, artifact: Artifact) -> None:
        if artifact.kind != "frame":
            msg = f"a table destination writes a frame's rows, and output {artifact.name} is a {artifact.kind}"
            raise TypeError(msg)
        rendered = artifact.table()
        row = row_of(rendered.schema, name=artifact.name)
        if self.mode in {"replace_as_of", "replace_portfolios"} and self.date_column not in row.model_fields:
            msg = f"output {artifact.name} has no {self.date_column} column, which mode = {self.mode!r} requires: add it, or set date_column"
            raise ValueError(msg)
        if self.mode == "replace_batch" and self.batch_column not in row.model_fields:
            msg = f"output {artifact.name} has no {self.batch_column} column, which mode = 'replace_batch' requires: add it, or set batch_column"
            raise ValueError(msg)
        if self.mode == "replace_portfolios" and self.portfolio_column not in row.model_fields:
            msg = f"output {artifact.name} has no {self.portfolio_column} column, which mode = 'replace_portfolios' requires: add it, or set portfolio_column"
            raise ValueError(msg)
        rows, _ = conform(rendered, row, name=f"output {artifact.name}", naive="in_zone")
        name = self.table or artifact.name
        with self.store.writing() as writer:
            target = writer.table(name, row)
            deleted = self._delete_existing(target, rows, artifact)
            inserted = target.insert(rows)
            writer.commit()
        log.info("wrote %d rows to %s", inserted, name, extra={"output": artifact.name, "mode": self.mode, "deleted": deleted})

    def _delete_existing(self, target: object, rows: pa.Table, artifact: Artifact) -> int:
        from fi_core.data.table import Table as StoreTable  # noqa: PLC0415 -- local type narrow

        tbl = cast("StoreTable", target)
        if self.mode == "replace_as_of":
            return tbl.delete(within=Within(self.date_column, artifact.as_of_date, artifact.as_of_date + timedelta(days=1)))
        if self.mode == "replace_batch":
            blotter = artifact.info.get("blotter")
            batch_id = str(cast("Mapping[str, object]", blotter)["blotter_id"]) if isinstance(blotter, Mapping) and "blotter_id" in blotter else artifact.run_id
            matching = pa.table({self.batch_column: pa.array([batch_id], type=rows.schema.field(self.batch_column).type)})
            return tbl.delete(matching=matching)
        if self.mode == "replace_portfolios":
            col = rows.column(self.portfolio_column)
            unique_ids = list(dict.fromkeys(col.to_pylist()))
            if not unique_ids:
                return 0
            matching = pa.table({self.portfolio_column: pa.array(unique_ids, type=col.type)})
            return tbl.delete(within=Within(self.date_column, artifact.as_of_date, artifact.as_of_date + timedelta(days=1)), matching=matching)
        return 0


def row_of(schema: pa.Schema, *, name: str) -> type[Row]:
    """A row for a rendered frame's columns, by their Arrow types, each nullable: what a table destination writes."""
    fields: dict[str, object] = {}
    for item in schema:
        if not item.name.isidentifier():
            msg = f"output {name} has a column {item.name!r}, which cannot name a table's column"
            raise ValueError(msg)
        fields[item.name] = (_annotation(item.type, column=f"{name}.{item.name}") | None, None)  # ty: ignore[unsupported-operator] -- an annotation, built at runtime
    return cast("type[Row]", create_model(f"Output_{name}", __base__=Row, **fields))  # ty: ignore[no-matching-overload] -- fields built from the schema


def _annotation(kind: pa.DataType, *, column: str) -> object:  # noqa: PLR0911 -- one return per type family
    if pa.types.is_dictionary(kind):
        kind = kind.value_type
    if pa.types.is_boolean(kind):
        return bool
    if pa.types.is_integer(kind):
        return int
    if pa.types.is_floating(kind):
        return float
    if pa.types.is_decimal(kind):
        return Annotated[Decimal, Precision(kind.precision, kind.scale)]
    if pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_null(kind):
        return str
    if pa.types.is_date(kind) or (pa.types.is_timestamp(kind) and kind.tz is None):
        return date
    if pa.types.is_timestamp(kind):
        return datetime
    msg = f"{column} is {kind}, which no table column holds: a frame's columns are numbers, text, booleans, dates and datetimes"
    raise TypeError(msg)


@dataclass(frozen=True)
class HttpDestination:
    """A frame's rows posted as JSON records, or another output's JSON posted as it is, through `fi_core.http.HttpPoster`,
    with `Idempotency-Key: RUN_ID:NAME`."""

    client: httpx.Client
    path: str = ""
    idempotent: bool = False
    """The endpoint applies a request sent twice once: only then is a failure retried."""
    batch_size: int | None = None

    @property
    def resend_safe(self) -> bool:
        """An idempotent endpoint applies a request sent twice once."""
        return self.idempotent

    def deliver(self, artifact: Artifact) -> None:
        key = f"{artifact.run_id}:{artifact.name}"
        if artifact.kind == "frame":
            sent = HttpPoster(self.client, self.path, idempotent=self.idempotent, batch_size=self.batch_size).send(artifact.table(), idempotency_key=key)
        else:
            value = artifact.json()
            sent = HttpPoster(self.client, self.path, idempotent=self.idempotent, format_body=lambda _: value).send([{}], idempotency_key=key)
        log.info("posted output %s in %d requests", artifact.name, sent, extra={"output": artifact.name})


@dataclass(frozen=True)
class _Function:
    fn: Callable[[Artifact], object]

    def deliver(self, artifact: Artifact) -> None:
        self.fn(artifact)


@contextmanager
def open_destination(environment: Environment, name: str, *, environ: Mapping[str, str] | None = None) -> Generator[Destination | NoopDestination]:
    """Destination `name`, as the environment defines it, `${VAR}` replaced, closed when the block ends."""
    definition = definition_of(environment, name)
    if definition is None:
        msg = f"destination {name!r} is not defined in {environment.file} [environments.{environment.name}.destinations]: define it, or as kind = 'noop' to deliver nothing there"
        raise LookupError(msg)
    where = environment.where("destinations" if name in environment.destinations else "sources", name)
    kind = str(definition.get("kind"))
    if ":" in kind:
        with _adapter(kind, cast("dict[str, object]", substitute_env_vars(dict(definition), where=where, environ=environ)), where=where) as found:
            yield found
        return
    if kind == "file" and "path" in definition:
        values = cast("dict[str, object]", substitute_env_vars(dict(definition), where=where, environ=environ))
        yield PathDestination(str(values["path"]))
        return
    own = {key: value for key, value in definition.items() if key in (TABLE_KEYS if kind in SQL_KINDS else HTTP_KEYS if kind == "http" else ())}
    if own and name in environment.destinations:
        environment = replace(environment, destinations={**environment.destinations, name: {key: value for key, value in definition.items() if key not in own}})
    with open_core(environment, name, environ=environ) as opened:
        yield _wrap(opened, own, where=where)


def _wrap(opened: object, own: Mapping[str, object], *, where: str) -> Destination | NoopDestination:
    match opened:
        case NoopDestination():
            return opened
        case Root():
            return RootDestination(opened)
        case httpx.Client():
            batch = own.get("batch_size")
            return HttpDestination(opened, str(own.get("path", "")), idempotent=bool(own.get("idempotent", False)), batch_size=int(cast("int", batch)) if batch is not None else None)
        case _ if callable(getattr(opened, "writing", None)):
            mode = str(own.get("mode", "append"))
            if mode not in {"append", "replace_as_of", "replace_batch", "replace_portfolios"}:
                msg = f"{where}: mode {mode!r} is append, replace_as_of, replace_batch, or replace_portfolios"
                raise ValueError(msg)
            table = own.get("table")
            return TableDestination(
                cast("TableStore", opened),
                str(table) if table is not None else None,
                mode,
                str(own.get("date_column", "as_of_date")),
                str(own.get("batch_column", "batch_id")),
                str(own.get("portfolio_column", "portfolio_id")),
            )
        case Destination():
            return opened
        case _:
            msg = f"{where}: it opens a {type(opened).__name__}, which has no deliver(artifact)"
            raise TypeError(msg)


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
