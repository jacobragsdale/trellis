"""Adapter sources for the core's tests, named in an environments file by their import path, as `toys.adapter:Echo`:
`Echo` answers every query with the rows its definition gives, as an Arrow table, and `Down` fails every call
transiently, as a source that is down does."""

from collections.abc import Generator, Mapping
from contextlib import contextmanager, nullcontext
from typing import cast

import pyarrow as pa
from fi_core.data.source import Bind, Transient


class Echo:
    def __init__(self, rows: Mapping[str, object]) -> None:
        self.rows = rows

    @classmethod
    @contextmanager
    def open(cls, config: Mapping[str, object]) -> Generator[Echo]:
        yield cls(cast("Mapping[str, object]", config["rows"]))

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> pa.Table:  # noqa: ARG002
        return pa.table(dict(self.rows))

    def read_only(self) -> nullcontext[Echo]:
        return nullcontext(self)


class Down:
    @classmethod
    @contextmanager
    def open(cls, config: Mapping[str, object]) -> Generator[Down]:  # noqa: ARG003
        yield cls()

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> pa.Table:  # noqa: ARG002
        msg = f"{query}: connection refused"
        raise Transient(msg)

    def read_only(self) -> nullcontext[Down]:
        return nullcontext(self)
