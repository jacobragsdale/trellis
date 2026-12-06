"""The environments file: every source and destination, named, with a section per environment, so that a model repo holds
no address or limit, only credentials and which environment to use. `TRELLIS_ENVIRONMENTS` names the file, as a path or
as `package:file.toml`, a file a package ships; `TRELLIS_ENVIRONMENT` names the section.

    [environments.prod.sources.positions_db]
    kind = "mssql"
    connection_string = "${POSITIONS_DB_CONNECTION_STRING}"
    max_concurrent = 4

`${VAR}` is replaced from the process's environment when a source is first used, so an unused source's credentials need
not be set. `Sources` opens each source on first use, in the parent process alone, and closes them all at the end.
A run on files alone needs neither variable: the source named `file` always exists."""

import importlib
import importlib.resources
import os
import re
import threading
import tomllib
from collections.abc import Generator, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast, override

from pydantic import ValidationError

from trellis.data.shadow import ShadowRoute
from trellis.sources import Source, SourceConfig, mssql, oracle, rest
from trellis.sources.file import FileConfig, FileSource

FILE = "file"
"""The source that always exists: files by path or URL."""
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_KINDS = {"oracle", "mssql", "file", "http"}
_DESTINATIONS = {"mssql-table", "file", "http"}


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
    directory, or `package:file.toml`."""
    text, where = _text(location, relative_to)
    try:
        environments = tomllib.loads(text).get("environments", {})
    except tomllib.TOMLDecodeError as error:
        msg = f"{where} is not valid TOML: {error}"
        raise ValueError(msg) from error
    if environment not in environments:
        msg = f"{where} has no environment {environment!r}: it has {sorted(environments) or 'none'}; set TRELLIS_ENVIRONMENT to one of them"
        raise LookupError(msg)
    section = environments[environment]
    sources = {}
    for name, definition in section.get("sources", {}).items():
        if name == FILE:
            msg = f"{where} [environments.{environment}.sources.{FILE}]: the source named {FILE} always exists, as files by path; name this one otherwise"
            raise ValueError(msg)
        try:
            sources[name] = SourceConfig.model_validate(definition)
        except ValidationError as error:
            msg = f"{where} [environments.{environment}.sources.{name}]: {error}"
            raise ValueError(msg) from None
        if (kind := sources[name].kind) not in _KINDS and ":" not in kind:
            msg = f"{where} [environments.{environment}.sources.{name}]: kind {kind!r} is none of {sorted(_KINDS)}, nor an adapter class as package.module:ClassName"
            raise ValueError(msg)
    destinations = dict(section.get("destinations", {}))
    for name, definition in destinations.items():
        if not isinstance(definition, dict) or not isinstance(definition.get("kind"), str):
            msg = f"{where} [environments.{environment}.destinations.{name}]: a destination is a table with a kind"
            raise TypeError(msg)
        if (kind := definition["kind"]) not in _DESTINATIONS and ":" not in kind:
            msg = f"{where} [environments.{environment}.destinations.{name}]: kind {kind!r} is none of {sorted(_DESTINATIONS)}, nor an import path, package.module:name"
            raise ValueError(msg)
    folders = section.get("data", [])
    if not isinstance(folders, list) or not all(isinstance(folder, str) for folder in folders):
        msg = f'{where} [environments.{environment}] data: a list of folders, such as data = ["mock/warehouse"]'
        raise TypeError(msg)
    data = [_folder(folder, where) for folder in folders]
    provider = _default_provider(section.get("provider"), where=where, environment=environment)
    providers = _parse_providers(section.get("providers", {}), where=where, environment=environment)
    return Environment(environment, where, sources, destinations, data, provider, providers)


def _default_provider(value: object, *, where: str, environment: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        msg = f'{where} [environments.{environment}] provider: a non-empty provider name, such as provider = "project_one"'
        raise TypeError(msg)
    return value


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


def _text(location: str, relative_to: Path | None) -> tuple[str, str]:
    """The file's text, and how to name it in messages."""
    package, colon, resource = location.partition(":")
    if colon and resource and not Path(location).drive and "/" not in package and "\\" not in package:
        try:
            return importlib.resources.files(package).joinpath(resource).read_text(encoding="utf-8"), location
        except (ModuleNotFoundError, FileNotFoundError) as error:
            msg = f"TRELLIS_ENVIRONMENTS={location}: there is no {resource} in the package {package}: is the package installed?"
            raise FileNotFoundError(msg) from error
    path = Path(location)
    if not path.is_absolute() and relative_to is not None:
        path = relative_to / path
    if not path.exists():
        msg = f"TRELLIS_ENVIRONMENTS={location}: there is no {path}: copy environments.example.toml, or name the firm's package file"
        raise FileNotFoundError(msg)
    return path.read_text(encoding="utf-8"), str(path)


def substitute(value: object, *, where: str) -> object:
    """`value` with every `${VAR}` in its strings replaced from the process's environment; a variable that is not set
    fails, naming it."""
    if isinstance(value, str):

        def variable(found: re.Match[str]) -> str:
            if (name := found.group(1)) not in os.environ:
                msg = f"{where} needs ${{{name}}}, which is not set: set {name} in the settings file, such as .env"
                raise LookupError(msg)
            return os.environ[name]

        return _VARIABLE.sub(variable, value)
    if isinstance(value, Mapping):
        return {key: substitute(item, where=where) for key, item in value.items()}
    if isinstance(value, list):
        return [substitute(item, where=where) for item in value]
    return value


def open_source(config: SourceConfig, *, where: str) -> AbstractContextManager[Source]:
    """A source from its definition, with `${VAR}` replaced, as a context manager that closes it."""
    values = cast("dict[str, object]", substitute(config.model_dump(), where=where))
    kind = config.kind
    try:
        match kind:
            case "oracle":
                return nullcontext(oracle.connect(oracle.OracleConfig.model_validate(values)))
            case "mssql":
                return nullcontext(mssql.connect(mssql.MssqlConfig.model_validate(values)))
            case "file":
                return nullcontext(FileSource(FileConfig.model_validate(values).root))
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
