"""The process's connections, opened once per command or call: the CLI opens one, and so does a run from Python.
Every source and the orders table are wired here and nowhere else. A source the environment does not
configure is not opened, and a dataset that reads from it fails when it loads, naming the settings it needs."""

import threading
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

from trellis import orders
from trellis.data.loader import Loader
from trellis.orders import Orders
from trellis.settings import Settings
from trellis.sources import Source, SourceName, mssql, oracle, rest
from trellis.sources.file import FileSource


@dataclass(frozen=True)
class Context:
    loader: Loader
    orders: Orders | None
    """The orders table, where the environment configures one and the caller writes orders."""


@contextmanager
def open_context(settings: Settings, *, orders_table: bool = True) -> Generator[Context]:
    """Everything closes on exit. `orders_table=False` leaves the orders table closed, whatever the environment
    configures, as a run from Python does."""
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
        table = orders.connect(settings.orders) if settings.orders and orders_table else None
        yield Context(Loader(sources, limits), table)
