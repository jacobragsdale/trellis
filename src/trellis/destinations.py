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
  (`as_of_date`) is the run's date, so delivering again replaces what it sent; `"replace_batch"` replaces one blotter
  batch by `batch_column`; `"replace_portfolios"` replaces `(date_column, portfolio_column)` for every accepted
  portfolio in the batch.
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
from collections.abc import Callable, Collection, Generator, Iterable, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Protocol, cast, runtime_checkable

import httpx
import pandas as pd
import pyarrow as pa
from fi_core.auth import KeyVaultEnviron, resolve_environ
from fi_core.data.row import Row, conform, convert_column
from fi_core.data.schema import Precision
from fi_core.data.table import Destination as TableStore
from fi_core.data.table import Within, check_table, check_values, uncovered_rows
from fi_core.environments import Environment, NoopDestination, preflight, substitute
from fi_core.environments import open_destination as open_core
from fi_core.http import HttpPoster
from fi_core.storage import Root
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from trellis.outputs import Kind
from trellis.snapshots import read_frame

log = logging.getLogger(__name__)
TABLE_KEYS = frozenset({"table", "mode", "date_column", "batch_column", "portfolio_column"})
"""What a table destination says of the table an output is written to, not of the database."""
HTTP_KEYS = frozenset({"path", "idempotent", "batch_size"})
"""What an `http` destination says of the endpoint an output is posted to, not of the API."""
SQL_KINDS = frozenset({"mssql", "mssql-table", "oracle", "parquet-table"})
EXTENSIONS: Mapping[Kind, str] = {"frame": "parquet", "workbook": "xlsx", "message": "json", "json": "json"}

type Mode = Literal["append", "replace_as_of", "replace_batch", "replace_portfolios"]


class _TableOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    table: str | None = Field(default=None, min_length=1)
    mode: Mode = "append"
    date_column: str = Field(default="as_of_date", min_length=1)
    batch_column: str = Field(default="batch_id", min_length=1)
    portfolio_column: str = Field(default="portfolio_id", min_length=1)


class _HttpOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str = ""
    idempotent: bool = False
    batch_size: Annotated[int, Field(ge=1)] | None = None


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


@runtime_checkable
class Preparable(Protocol):
    """A destination that separates pre-send validation from sending, so validation errors stay `failed` rather than `delivering`."""

    def prepare(self, artifact: Artifact) -> object: ...

    def send(self, prepared: object) -> None: ...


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


class TableValidationError(ValueError):
    """The destination rejected the schema or values before any write."""


@dataclass(frozen=True)
class _PreparedTable:
    name: str
    output: str
    row: type[Row]
    rows: pa.Table
    within: Within | None
    matching: pa.Table | None


@dataclass(frozen=True)
class TableDestination:
    """A frame's rows written to one table, in one transaction, through `fi_core.data.table`: SQL Server, Oracle, or a
    Parquet stand-in.
    - `append`: inserts rows (not resend-safe).
    - `replace_as_of`: deletes the run's date's rows first.
    - `replace_batch`: deletes rows matching this blotter/run's `batch_column` (safe for incremental intraday batches).
    - `replace_portfolios`: deletes rows matching `(date_column, portfolio_column)` for every accepted portfolio in this batch."""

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

    def prepare(self, artifact: Artifact) -> _PreparedTable:
        """Validate artifact kind, columns, and schema before starting any write transaction."""
        if artifact.kind != "frame":
            msg = f"a table destination writes a frame's rows, and output {artifact.name} is a {artifact.kind}"
            raise TypeError(msg)
        rendered = artifact.table()
        date_columns = (self.date_column,) if self.mode in {"replace_as_of", "replace_portfolios"} else ()
        row = row_of(rendered.schema, name=artifact.name, date_columns=date_columns)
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
        within = None
        if date_columns:
            start: date = artifact.as_of_date
            if pa.types.is_timestamp(rows[self.date_column].type):
                start = datetime.combine(start, time.min, tzinfo=UTC)
            within = Within(self.date_column, start, start + timedelta(days=1))
        matching = None
        if self.mode == "replace_batch":
            blotter = artifact.info.get("blotter")
            batch_id = str(cast("Mapping[str,object]", blotter)["blotter_id"]) if isinstance(blotter, Mapping) and "blotter_id" in blotter else artifact.run_id
            matching = pa.table({self.batch_column: pa.array([batch_id], type=rows[self.batch_column].type)})
        elif self.mode == "replace_portfolios":
            ids = self._target_portfolios(artifact)
            typed = convert_column(row, self.portfolio_column, pa.array(ids, type=pa.string()), name=artifact.name)
            if [str(value) for value in typed.to_pylist()] != ids:
                msg = f"output {artifact.name} would change portfolio IDs converting them to {typed.type}"
                raise ValueError(msg)
            matching = pa.table({self.portfolio_column: typed})
        if self.mode != "append" and (outside := len(uncovered_rows(rows, within=within, matching=matching))):
            msg = f"output {artifact.name} contains {outside} rows outside its {self.mode} delete scope"
            raise ValueError(msg)
        return _PreparedTable(name=self.table or artifact.name, output=artifact.name, row=row, rows=rows, within=within, matching=matching)

    def send(self, prepared: object) -> None:
        if not isinstance(prepared, _PreparedTable):
            msg = f"expected prepared table payload, got {type(prepared).__name__}"
            raise TypeError(msg)
        with self.store.writing() as writer:
            target = writer.table(prepared.name, prepared.row)
            if (spec := target.describe()) is not None:
                problems = check_table(prepared.row, spec) + check_values(prepared.row, spec, prepared.rows)
                if problems:
                    raise TableValidationError(", ".join(problems))
            deleted = target.delete(within=prepared.within, matching=prepared.matching) if prepared.within is not None or prepared.matching is not None else 0
            inserted = target.insert(prepared.rows)
            writer.commit()
        log.info("wrote %d rows to %s", inserted, prepared.name, extra={"output": prepared.output, "mode": self.mode, "deleted": deleted})

    def deliver(self, artifact: Artifact) -> None:
        self.send(self.prepare(artifact))

    @staticmethod
    def _target_portfolios(artifact: Artifact) -> list[str]:
        """The run selects the delete scope, including accepted portfolios with zero rows."""
        portfolios_file = artifact.file.parent.parent / "portfolios.parquet"
        if portfolios_file.exists():
            portfolios = read_frame(portfolios_file)
            accepted = set(portfolios.loc[portfolios["status"] == "accepted", "portfolio_id"].dropna())
            if isinstance(blotter := artifact.info.get("blotter"), Mapping):
                sources = cast("Mapping[str,object]", blotter).get("sources")
                if not isinstance(sources, Mapping):
                    msg = f"output {artifact.name} lacks approved portfolio IDs"
                    raise TypeError(msg)
                accepted.intersection_update(sources)
            return sorted(accepted)
        msg = f"output {artifact.name} requires saved portfolio statuses for replace_portfolios"
        raise ValueError(msg)


def row_of(schema: pa.Schema, *, name: str, date_columns: Collection[str] = ()) -> type[Row]:
    """A row for a rendered frame's columns, by their Arrow types, each nullable: what a table destination writes.
    Empty `pa.null()` columns named in `date_columns` map to `date` so date-partitioned deletes stay typed."""
    fields: dict[str, object] = {}
    for item in schema:
        if not item.name.isidentifier():
            msg = f"output {name} has a column {item.name!r}, which cannot name a table's column"
            raise ValueError(msg)
        annotation = date if pa.types.is_null(item.type) and item.name in date_columns else _annotation(item.type, column=f"{name}.{item.name}")
        fields[item.name] = (annotation | None, None)  # ty: ignore[unsupported-operator] -- an annotation, built at runtime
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
class _PreparedHttp:
    artifact_name: str
    key: str
    payload: pa.Table | object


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

    def prepare(self, artifact: Artifact) -> _PreparedHttp:
        key = f"{artifact.run_id}:{artifact.name}"
        payload: pa.Table | object = artifact.table() if artifact.kind == "frame" else artifact.json()
        return _PreparedHttp(artifact_name=artifact.name, key=key, payload=payload)

    def send(self, prepared: object) -> None:
        if not isinstance(prepared, _PreparedHttp):
            msg = f"expected prepared HTTP payload, got {type(prepared).__name__}"
            raise TypeError(msg)
        if isinstance(prepared.payload, pa.Table):
            sent = HttpPoster(self.client, self.path, idempotent=self.idempotent, batch_size=self.batch_size).send(prepared.payload, idempotency_key=prepared.key)
        else:
            value = prepared.payload
            sent = HttpPoster(self.client, self.path, idempotent=self.idempotent, format_body=lambda _: value).send([{}], idempotency_key=prepared.key)
        log.info("posted output %s in %d requests", prepared.artifact_name, sent, extra={"output": prepared.artifact_name})

    def deliver(self, artifact: Artifact) -> None:
        self.send(self.prepare(artifact))


@dataclass(frozen=True)
class _Function:
    fn: Callable[[Artifact], object]

    @property
    def resend_safe(self) -> bool:
        return getattr(self.fn, "resend_safe", False) is True

    def deliver(self, artifact: Artifact) -> None:
        self.fn(artifact)


def _effective_environ(environment: Environment, environ: Mapping[str, str] | None) -> Mapping[str, str] | None:
    if environment.keyvault is None or isinstance(environ, KeyVaultEnviron):
        return environ
    return resolve_environ(environment.keyvault.url, secret_map=environment.keyvault.secrets, base=environ)


def _resolved_file_path(definition: Mapping[str, object], *, base: Path, where: str, environ: Mapping[str, str] | None) -> str:
    values = cast("dict[str, object]", substitute(dict(definition), where=where, environ=environ))
    raw_path = values["path"]
    if not isinstance(raw_path, str) or not raw_path.strip():
        msg = f"{where}: path must be a non-empty string"
        raise ValueError(msg)
    return raw_path if "://" in raw_path or Path(raw_path).is_absolute() else str(base / raw_path)


def preflight_destinations(environment: Environment, names: Iterable[str], *, environ: Mapping[str, str] | None = None) -> list[str]:
    """Validate `trellis` destinations without opening any connection: checks trellis wrapper keys (`TABLE_KEYS`,
    `HTTP_KEYS`, and legacy `file` `path` templates) and delegates core destination validation (defined, `${VAR}`s,
    driver config, `parquet-table` in `prod`) to `fi_core.environments.preflight`."""
    effective_environ = _effective_environ(environment, environ)
    reasons: list[str] = []
    for name in names:
        definition = definition_of(environment, name)
        if definition is None:
            reasons.extend(preflight(environment, destinations=(name,), environ=effective_environ))
            continue
        where = environment.where("destinations" if name in environment.destinations else "sources", name)
        kind = str(definition.get("kind"))
        if kind == "file" and "path" in definition:
            try:
                _resolved_file_path(definition, base=environment.base, where=where, environ=effective_environ)
            except (LookupError, ValueError) as error:
                reasons.append(str(error))
            continue
        own_keys = TABLE_KEYS if kind in SQL_KINDS else HTTP_KEYS if kind == "http" else frozenset()
        own = {key: value for key, value in definition.items() if key in own_keys}
        if own:
            try:
                resolved_own = cast("dict[str, object]", substitute(own, where=where, environ=effective_environ))
                if kind in SQL_KINDS:
                    _validated_options(_TableOptions, resolved_own, where=where)
                elif kind == "http":
                    _validated_options(_HttpOptions, resolved_own, where=where)
            except (LookupError, ValueError) as error:
                reasons.append(str(error))
                continue
        stripped = (
            replace(environment, destinations={**environment.destinations, name: {key: value for key, value in definition.items() if key not in own}})
            if own and name in environment.destinations
            else environment
        )
        reasons.extend(preflight(stripped, destinations=(name,), environ=effective_environ))
    return reasons


@contextmanager
def open_destination(environment: Environment, name: str, *, environ: Mapping[str, str] | None = None) -> Generator[Destination | NoopDestination]:
    """Destination `name`, as the environment defines it, `${VAR}` replaced, closed when the block ends."""
    definition = definition_of(environment, name)
    if definition is None:
        msg = f"destination {name!r} is not defined in {environment.file} [environments.{environment.name}.destinations]: define it, or as kind = 'noop' to deliver nothing there"
        raise LookupError(msg)
    where = environment.where("destinations" if name in environment.destinations else "sources", name)
    effective_environ = _effective_environ(environment, environ)
    kind = str(definition.get("kind"))
    if ":" in kind:
        with _adapter(kind, cast("dict[str, object]", substitute(dict(definition), where=where, environ=effective_environ)), where=where) as found:
            yield found
        return
    if kind == "file" and "path" in definition:
        yield PathDestination(_resolved_file_path(definition, base=environment.base, where=where, environ=effective_environ))
        return
    own_keys = TABLE_KEYS if kind in SQL_KINDS else HTTP_KEYS if kind == "http" else frozenset()
    own = {key: value for key, value in definition.items() if key in own_keys}
    resolved_own = cast("dict[str, object]", substitute(own, where=where, environ=effective_environ)) if own else {}
    if own and name in environment.destinations:
        environment = replace(environment, destinations={**environment.destinations, name: {key: value for key, value in definition.items() if key not in own}})
    with open_core(environment, name, environ=effective_environ) as opened:
        yield _wrap(opened, resolved_own, where=where)


def _validated_options[M: BaseModel](model: type[M], values: Mapping[str, object], *, where: str) -> M:
    try:
        return model.model_validate(dict(values))
    except ValidationError as error:
        msg = f"{where}: {error}"
        raise ValueError(msg) from None


def _wrap(opened: object, own: Mapping[str, object], *, where: str) -> Destination | NoopDestination:
    match opened:
        case NoopDestination():
            return opened
        case Root():
            return RootDestination(opened)
        case httpx.Client():
            http_opts = _validated_options(_HttpOptions, own, where=where)
            return HttpDestination(opened, http_opts.path, idempotent=http_opts.idempotent, batch_size=http_opts.batch_size)
        case _ if callable(getattr(opened, "writing", None)):
            table_opts = _validated_options(_TableOptions, own, where=where)
            return TableDestination(cast("TableStore", opened), table_opts.table, table_opts.mode, table_opts.date_column, table_opts.batch_column, table_opts.portfolio_column)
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
