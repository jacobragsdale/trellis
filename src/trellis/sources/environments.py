"""The environments file: every source and destination, named, with a section per environment, so that a model repo holds
no address or limit, only credentials and which environment to use. `TRELLIS_ENVIRONMENTS` names the file, as a path or
as `package:file.toml`, a file a package ships; `TRELLIS_ENVIRONMENT` names the section. The firm-wide `FI_ENVIRONMENTS`
wins over `TRELLIS_ENVIRONMENTS`, and `FI_ENVIRONMENT` is read when `TRELLIS_ENVIRONMENT` is not set, so one file and one
ConfigMap serve `etl-framework` and `trellis` alike: the file's dialect is `fi_job_contract.environments`'.

    [environments.prod.sources.positions_db]
    kind = "mssql"
    server = "sql.contoso.com"
    database = "positions"
    user = "${POSITIONS_DB_USER}"
    password = "${POSITIONS_DB_PASSWORD}"
    max_concurrent = 4

`${VAR}` is replaced from the process's environment when a source is first used, so an unused source's credentials need
not be set. `Sources` opens each source on first use, in the parent process alone, and closes them all at the end.
A run on files alone needs neither variable: the source named `file` always exists."""

import importlib
import threading
from collections.abc import Generator, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast, override

from fi_job_contract.environments import read_environment_section, substitute_env_vars
from pydantic import ValidationError

from trellis.data.shadow import ShadowRoute
from trellis.sources import Source, SourceConfig, mssql, oracle, rest
from trellis.sources.file import FileConfig, FileSource

FILE = "file"
"""The source that always exists: files by path or URL."""
WRITE = "write"
"""A source's table that `etl-framework` reads for the login that writes, and `trellis`, which only reads, ignores."""
ENVIRONMENTS_VARIABLE = "TRELLIS_ENVIRONMENTS"
"""Names the environments file; `FI_ENVIRONMENTS`, the firm-wide variable, wins over it."""
ENVIRONMENT_VARIABLE = "TRELLIS_ENVIRONMENT"
"""Names the section; `FI_ENVIRONMENT` is read when it is not set."""


@dataclass(frozen=True)
class Environment:
    """One section of the environments file."""

    name: str
    file: str
    """Where it was read from, for messages."""
    sources: dict[str, SourceConfig]
    """Each source, by name, with `${VAR}` not yet replaced."""
    destinations: dict[str, dict[str, object]] = field(default_factory=dict)
    """Each destination, by name, as written."""
    data: list[str] = field(default_factory=list)
    """Folders of files, one per dataset, that answer a dataset before its source does, as `--data` folders do after
    those given: how a laptop's environment serves a SQL dataset from files. A relative path is the environments
    file's folder's."""
    provider: str | None = None
    """Default provider name for multi-provider datasets in this environment; None uses each dataset's own default."""
    providers: dict[str, str | ShadowRoute] = field(default_factory=dict)
    """Per-dataset provider overrides, by dataset name: a provider name, or a `ShadowRoute` comparing two providers."""


def read(location: str, environment: str, *, relative_to: Path | None = None) -> Environment:
    """The section `environment` of the environments file at `location`: a path, relative to `relative_to` or the working
    directory, or `package:file.toml`. The file is the firm-wide dialect `fi_job_contract.environments` reads, which
    `etl-framework` reads too: a key the section may not hold, such as a misspelled `providers`, fails."""
    try:
        raw = read_environment_section(location, environment, relative_to=relative_to, label=ENVIRONMENTS_VARIABLE, env_var_hint=ENVIRONMENT_VARIABLE)
    except FileNotFoundError as error:
        msg = f"{error}: copy environments.example.toml, or name the firm's package file"
        raise FileNotFoundError(msg) from error
    where = raw.file
    sources = {}
    for name, definition in raw.sources.items():
        if name == FILE:
            msg = f"{where} [environments.{environment}.sources.{FILE}]: the source named {FILE} always exists, as files by path; name this one otherwise"
            raise ValueError(msg)
        try:
            sources[name] = SourceConfig.model_validate(dict(definition))
        except ValidationError as error:
            msg = f"{where} [environments.{environment}.sources.{name}]: {error}"
            raise ValueError(msg) from None
    destinations = {name: dict(definition) for name, definition in raw.destinations.items()}
    data = [_folder(folder, where) for folder in raw.data]
    providers = _parse_providers(dict(raw.providers), where=where, environment=environment)
    return Environment(environment, where, sources, destinations, data, raw.provider, providers)


def _parse_providers(raw: object, *, where: str, environment: str) -> dict[str, str | ShadowRoute]:
    if not isinstance(raw, dict):
        msg = f"{where} [environments.{environment}.providers]: a table mapping dataset names to a provider name or shadow config"
        raise TypeError(msg)
    parsed: dict[str, str | ShadowRoute] = {}
    for dataset, spec in raw.items():
        location = f"{where} [environments.{environment}.providers.{dataset}]"
        if isinstance(spec, str):
            if not spec:
                msg = f"{location}: provider name must not be empty"
                raise ValueError(msg)
            parsed[str(dataset)] = spec
        elif isinstance(spec, dict):
            parsed[str(dataset)] = _parse_shadow({str(k): v for k, v in spec.items()}, where=location)
        else:
            msg = f"{location}: expected a provider name string or a shadow table {{ primary = ..., shadow = ... }}"
            raise TypeError(msg)
    return parsed


def _parse_shadow(spec: dict[str, object], *, where: str) -> ShadowRoute:
    if unknown := sorted(str(k) for k in spec if k not in {"primary", "shadow", "tolerance"}):
        msg = f"{where}: unknown keys {unknown}; allowed keys are primary, shadow and tolerance"
        raise ValueError(msg)
    primary, shadow = spec.get("primary"), spec.get("shadow")
    if not isinstance(primary, str) or not isinstance(shadow, str):
        msg = f"{where}: a shadow route requires string primary and shadow provider names"
        raise TypeError(msg)
    tolerance = spec.get("tolerance", 0.0)
    checked_tol: float | dict[str, float]
    if isinstance(tolerance, dict):
        checked_tol = {}
        for col, val in tolerance.items():
            if not isinstance(col, str) or isinstance(val, bool) or not isinstance(val, int | float):
                msg = f"{where}: tolerance table must map column names to numbers"
                raise TypeError(msg)
            checked_tol[col] = float(val)
    elif not isinstance(tolerance, bool) and isinstance(tolerance, int | float):
        checked_tol = float(tolerance)
    else:
        msg = f"{where}: tolerance must be a non-negative number or a table of column tolerances"
        raise TypeError(msg)
    try:
        return ShadowRoute(primary=primary, shadow=shadow, tolerance=checked_tol)
    except ValueError as error:
        msg = f"{where}: {error}"
        raise ValueError(msg) from None


def _folder(folder: str, where: str) -> str:
    """A `data` folder's location: a URL as it is, and a path the environments file's folder's when relative."""
    if "://" in folder or folder.startswith("//"):
        return folder
    path = Path(folder)
    if not path.is_absolute() and Path(where).exists():
        path = Path(where).parent / path
    if not path.is_dir():
        msg = f"{where}: data folder {folder} is not a folder; there is no {path}"
        raise FileNotFoundError(msg)
    return str(path)


def substitute(value: object, *, where: str) -> object:
    """`value` with every `${VAR}` in its strings replaced from the process's environment; a variable that is not set
    fails, naming it."""
    try:
        return substitute_env_vars(value, where=where)
    except LookupError as error:
        msg = f"{error}: set it in the settings file, such as .env"
        raise LookupError(msg) from None


def open_source(config: SourceConfig, *, where: str) -> AbstractContextManager[Source]:
    """A source from its definition, with `${VAR}` replaced, as a context manager that closes it. Its `write` table,
    `etl-framework`'s login that writes, stays as written: a source here only reads, so its variables need not be set."""
    definition = config.model_dump()
    values = cast("dict[str, object]", substitute({k: v for k, v in definition.items() if k != WRITE}, where=where))
    if WRITE in definition:
        values[WRITE] = definition[WRITE]
    kind = config.kind
    try:
        match kind:
            case "oracle":
                return nullcontext(oracle.connect(oracle.OracleConfig.model_validate(values)))
            case "mssql":
                return nullcontext(mssql.connect(mssql.MssqlConfig.model_validate(values)))
            case "file":
                files = FileConfig.model_validate(values)
                return nullcontext(FileSource(files.root, files.credential_kind))
            case "http":
                return _http(rest.HttpConfig.model_validate(values))
            case _:
                return _adapter(kind, values, where=where)
    except ValidationError as error:
        msg = f"{where}: {error}"
        raise ValueError(msg) from None


@contextmanager
def _http(config: rest.HttpConfig) -> Generator[Source]:
    with rest.client(config) as client:
        yield rest.RestSource(client, config.max_rows, config.timeout_s)


def _adapter(kind: str, values: dict[str, object], *, where: str) -> AbstractContextManager[Source]:
    """An adapter class's source: `ClassName.open(config)`, a context manager that yields it."""
    module, _, name = kind.partition(":")
    try:
        found = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as error:
        msg = f"{where}: kind {kind!r} names no class: {error}"
        raise LookupError(msg) from error
    if not callable(getattr(found, "open", None)):
        msg = f"{where}: {kind} has no open(config), the context manager that yields its source"
        raise TypeError(msg)
    return found.open(values)


class Sources(Mapping[str, Source]):
    """Every source the environment defines, and `file`, each opened on first use, by one thread at a time, and closed
    by `close`. Iterating gives the names without opening any."""

    def __init__(self, environment: Environment | None) -> None:
        self.environment = environment
        self._open: dict[str, Source] = {FILE: FileSource()}
        self._stack = ExitStack()
        self._lock = threading.Lock()

    def config(self, name: str) -> SourceConfig | None:
        """A source's definition, `${VAR}` not replaced; None for `file` and an undefined one."""
        return self.environment.sources.get(name) if self.environment else None

    @override
    def __getitem__(self, name: str) -> Source:
        with self._lock:
            if name in self._open:
                return self._open[name]
            environment = self.environment
            if environment is None or (config := environment.sources.get(name)) is None:
                raise KeyError(name)
            where = f"{environment.file} [environments.{environment.name}.sources.{name}]"
            self._open[name] = self._stack.enter_context(open_source(config, where=where))
            return self._open[name]

    @override
    def __contains__(self, name: object) -> bool:  # without opening it
        return name == FILE or (self.environment is not None and name in self.environment.sources)

    @override
    def __iter__(self) -> Iterator[str]:
        return iter([FILE, *(self.environment.sources if self.environment else ())])

    @override
    def __len__(self) -> int:
        return 1 + len(self.environment.sources if self.environment else ())

    def close(self) -> None:
        self._stack.close()
