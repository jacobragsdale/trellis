"""The process's connections, opened once per command or call: the CLI opens one, and so does a run from Python.
Every source is wired here and nowhere else. A source the environment does not configure is not opened, and a dataset
that reads from it fails when it loads, naming the settings it needs."""

import threading
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

from trellis.data.loader import Loader
from trellis.settings import Settings
from trellis.sources import Source, SourceName, mssql, oracle, rest
from trellis.sources.file import FileSource


@dataclass(frozen=True)
class Context:
    loader: Loader


@contextmanager
def open_context(settings: Settings) -> Generator[Context]:
    """Every source the settings configure, and files; everything closes on exit."""
    with ExitStack() as stack:
        sources: dict[SourceName, Source] = {"file": FileSource()}
        limits: dict[SourceName, threading.Semaphore] = {}
        if settings.oracle:
            sources["oracle"], limits["oracle"] = oracle.connect(settings.oracle), threading.Semaphore(settings.oracle.max_concurrent)
        if settings.mssql:
            sources["mssql"], limits["mssql"] = mssql.connect(settings.mssql), threading.Semaphore(settings.mssql.max_concurrent)
        if settings.rest:
            sources["rest"] = rest.RestSource(stack.enter_context(rest.client(settings.rest)), settings.rest.max_rows)
            limits["rest"] = threading.Semaphore(settings.rest.max_concurrent)
        yield Context(Loader(sources, limits))
