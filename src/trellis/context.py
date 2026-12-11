"""The process's sources, opened once per command or call: the CLI opens one context, and so does a run from Python.
Every source is opened here and nowhere else, through `fi_core.environments`: each the environments file defines, on
first use, and `file`. A dataset that reads from a source the environment does not define fails when it loads, saying
how to define it. Where runs are saved is resolved here too."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from fi_core import environments
from fi_core.data.loader import Loader
from fi_core.environments import Environment
from fi_core.storage import Root

from trellis.settings import Settings, refuse_gone

LOCAL_SNAPSHOTS = "snapshots"
"""Where a run that delivers nothing saves when no snapshot root is set: `./snapshots`."""


@dataclass(frozen=True)
class Context:
    loader: Loader
    environment: Environment | None
    """The section of the environments file in use; None for a run on files alone."""


def read_environment(settings: Settings, *, relative_to: Path | None = None, environ: Mapping[str, str] | None = None) -> Environment | None:
    """The section `FI_ENVIRONMENT` (or `TRELLIS_ENVIRONMENT`) names of the file `FI_ENVIRONMENTS` (or
    `TRELLIS_ENVIRONMENTS`, or a bundled `fi_core.environments` entry point) names, a relative path being
    `relative_to`'s; None when neither is set. One set without the other fails, saying which to set."""
    refuse_gone(environ)
    location = settings.environments
    if location is None and settings.environment is not None:
        location = environments.discover_default_location()
    if location is None and settings.environment is None:
        return None
    if location is None or settings.environment is None:
        missing = "FI_ENVIRONMENTS, the environments file" if location is None else "FI_ENVIRONMENT, the section of it to use"
        msg = f"set {missing}: the one needs the other (see .env.example)"
        raise ValueError(msg)
    return environments.read(location, settings.environment, relative_to=relative_to, environ=environ)


def snapshot_root(settings: Settings, environment: Environment | None, *, explicit: str | None = None, fallback: str | None = None, environ: Mapping[str, str] | None = None) -> Root:
    """Where runs are saved and found by id: `explicit`, else `TRELLIS_SNAPSHOT_ROOT`, else the environment's
    `snapshot_root`, its `${VAR}`s replaced, else `fallback` (`fi_core.environments.Environment.resolved_snapshot_root`)."""
    if environment is not None:
        found = environment.resolved_snapshot_root(explicit=explicit, env_var_value=settings.snapshot_root, fallback=fallback, environ=environ)
    else:
        found = next((value.strip() for value in (explicit, settings.snapshot_root, fallback) if value is not None and value.strip()), None)
    if found is None:
        msg = "set TRELLIS_SNAPSHOT_ROOT, or snapshot_root in the environment's section of the environments file: where runs are saved, and where a replay finds a run by its id"
        raise ValueError(msg)
    return Root.at(found)


@contextmanager
def open_context(settings: Settings, *, relative_to: Path | None = None, environ: Mapping[str, str] | None = None) -> Generator[Context]:
    """The environment's sources, each opened on first use, with their limits; everything closes on exit."""
    environment = read_environment(settings, relative_to=relative_to, environ=environ)

    def missing(name: str, reader: str) -> str:
        if environment is None:
            return f"{reader} reads from {name}, and no environment is set: set FI_ENVIRONMENTS and FI_ENVIRONMENT (see .env.example)"
        return f"{reader} reads from {name}, which {environment.file} does not define in [environments.{environment.name}.sources]: add [environments.{environment.name}.sources.{name}]"

    with environments.open_loader(environment, environ=environ, deadline_s=settings.load_deadline_s) as loader:
        yield Context(replace(loader, missing=missing), environment)
