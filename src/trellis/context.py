"""The process's sources, opened once per command or call: the CLI opens one context, and so does a run from Python.
Every source is wired here and nowhere else: each the environments file defines, opened on first use, and `file`. A
dataset that reads from a source the environment does not define fails when it loads, saying how to define it."""

import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from trellis.data.layers import FolderLayer
from trellis.data.loader import Loader, Policy
from trellis.settings import Settings, refuse_gone
from trellis.sources import environments
from trellis.sources.environments import Environment, Sources
from trellis.storage import Root


@dataclass(frozen=True)
class Context:
    loader: Loader
    environment: Environment | None
    """The section of the environments file in use; None for a run on files alone."""


def read_environment(settings: Settings, *, relative_to: Path | None = None) -> Environment | None:
    """The section `TRELLIS_ENVIRONMENT` names of the file `TRELLIS_ENVIRONMENTS` names, a relative path being
    `relative_to`'s; None when neither is set. One set without the other fails, saying which to set."""
    refuse_gone()
    if settings.environments is None and settings.environment is None:
        return None
    if settings.environments is None or settings.environment is None:
        missing = "TRELLIS_ENVIRONMENTS, the environments file" if settings.environments is None else "TRELLIS_ENVIRONMENT, the section of it to use"
        msg = f"set {missing}: the one needs the other (see .env.example)"
        raise ValueError(msg)
    return environments.read(settings.environments, settings.environment, relative_to=relative_to)


@contextmanager
def open_context(settings: Settings, *, relative_to: Path | None = None) -> Generator[Context]:
    """The environment's sources, each opened on first use, with their limits; everything closes on exit."""
    environment = read_environment(settings, relative_to=relative_to)
    sources = Sources(environment)
    defined = environment.sources if environment else {}
    limits = {name: threading.Semaphore(config.max_concurrent) for name, config in defined.items()}
    policies = {name: Policy(retries=config.retries, batch_size=config.batch_size, whole=config.kind == "file") for name, config in defined.items()}

    def missing(name: str, reader: str) -> str:
        if environment is None:
            return f"{reader} reads from {name}, and no environment is set: set TRELLIS_ENVIRONMENTS and TRELLIS_ENVIRONMENT (see .env.example)"
        return f"{reader} reads from {name}, which {environment.file} does not define in [environments.{environment.name}.sources]: add [environments.{environment.name}.sources.{name}]"

    try:
        folders = [FolderLayer(Root.at(folder)) for folder in environment.data] if environment else []
        yield Context(
            Loader(
                sources,
                limits,
                policies,
                deadline_s=settings.load_deadline_s,
                missing=missing,
                layers=folders,
                default_provider=environment.provider if environment else None,
                providers=environment.providers if environment else {},
            ),
            environment,
        )
    finally:
        sources.close()
