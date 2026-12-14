"""Helpers for the core's tests: a source serving rows from memory, which records what it was asked, and a clock that
moves a second at each reading, so a test can run a model end to end, snapshot included, with no database, and a
snapshot root on local disk that records each file as it lands, and can hold one back."""

import os
import shutil
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.fs as pafs
from fi_core.data.dataset import Dataset, FileQuery
from fi_core.data.loader import Loader
from fi_core.data.source import Bind
from fi_core.files import FileSource
from fi_core.storage import Root

EXAMPLE = Path(__file__).parent.parent / "src" / "trellis" / "example"


class Rows:
    """A source that answers each dataset's query with its frame, and a batch of portfolios with their rows alone. It
    records each fetch's params, and how many read-only transactions were opened."""

    def __init__(self, frames: Mapping[Dataset, pd.DataFrame]) -> None:
        self.frames = {str(dataset.query): frame for dataset, frame in frames.items()}
        self.fetches: list[tuple[str, Mapping[str, Bind]]] = []
        self.transactions = 0

    def fetch(self, query: str | FileQuery, params: Mapping[str, Bind], /) -> pa.Table:
        self.fetches.append((str(query), params))
        frame = self.frames[str(query)]
        if isinstance(ids := params.get("portfolios"), tuple):
            frame = frame[frame["portfolio_id"].isin(ids)]
        return pa.Table.from_pandas(frame, preserve_index=False)

    @contextmanager
    def read_only(self) -> Generator[Rows]:
        self.transactions += 1
        yield self


def loader(source: Rows, *, clock: Clock | None = None) -> Loader:
    """A loader whose databases and API are `source`, and which reads files as a run does."""
    return Loader({"oracle": source, "mssql": source, "rest": source, "file": FileSource()}, clock=clock or Clock())


class Clock:
    """A clock a second later at each reading, from the business date's 9 am in New York."""

    def __init__(self) -> None:
        self._ticks: Iterator[int] = iter(range(10**6))

    def __call__(self) -> datetime:
        return datetime(2026, 10, 16, 13, tzinfo=UTC) + timedelta(seconds=next(self._ticks))


class Landing(pafs.FileSystemHandler):
    """Local disk, through `pyarrow.fs`, as a snapshot root's storage. Each file lands as `Root` writes every file, by
    a rename onto its name: before it does, `hold` is called with the file's path under `base`, and may wait there; once
    it has, the path is appended to `landed`."""

    def __init__(self, base: Path, hold: Callable[[str], None] = lambda _: None) -> None:
        self.base = base.resolve().as_posix()
        self.hold = hold
        self.landed: list[str] = []
        self._local = pafs.LocalFileSystem()

    def root(self) -> Root:
        return Root(pafs.PyFileSystem(self), self.base, self.base)

    def move(self, src: str, dest: str) -> None:
        name = dest.removeprefix(f"{self.base}/")
        self.hold(name)
        self._local.move(src, dest)
        self.landed.append(name)

    def get_type_name(self) -> str:
        return "landing"

    def normalize_path(self, path: str) -> str:
        return path

    def get_file_info(self, paths: list[str]) -> list[pafs.FileInfo]:
        infos: list[pafs.FileInfo] = self._local.get_file_info(paths)
        return infos

    def get_file_info_selector(self, selector: pafs.FileSelector) -> list[pafs.FileInfo]:
        infos: list[pafs.FileInfo] = self._local.get_file_info(selector)
        return infos

    def create_dir(self, path: str, recursive: bool) -> None:  # noqa: FBT001 -- pyarrow's signature
        self._local.create_dir(path, recursive=recursive)

    def delete_dir(self, path: str) -> None:
        self._local.delete_dir(path)

    def delete_dir_contents(self, path: str, missing_dir_ok: bool = False) -> None:  # noqa: FBT001, FBT002 -- pyarrow's signature
        self._local.delete_dir_contents(path, missing_dir_ok=missing_dir_ok)

    def delete_root_dir_contents(self) -> None:
        self._local.delete_dir_contents(self.base)

    def delete_file(self, path: str) -> None:
        self._local.delete_file(path)

    def copy_file(self, src: str, dest: str) -> None:
        self._local.copy_file(src, dest)

    def open_input_stream(self, path: str) -> pa.NativeFile:
        stream: pa.NativeFile = self._local.open_input_stream(path)
        return stream

    def open_input_file(self, path: str) -> pa.NativeFile:
        file: pa.NativeFile = self._local.open_input_file(path)
        return file

    def open_output_stream(self, path: str, metadata: dict[str, str] | None) -> pa.NativeFile:
        stream: pa.NativeFile = self._local.open_output_stream(path, metadata=metadata)
        return stream

    def open_append_stream(self, path: str, metadata: dict[str, str] | None) -> pa.NativeFile:
        stream: pa.NativeFile = self._local.open_append_stream(path, metadata=metadata)
        return stream


def blas_threads(state: None, portfolio_id: str) -> str | None:  # noqa: ARG001
    """A worker's one-thread BLAS setting, as the pool set it: work for `engine.Workers`."""
    return os.environ.get("OPENBLAS_NUM_THREADS")


def model_repo(directory: Path, name: str = "sma", models: Sequence[str] = ("income",)) -> Path:
    """A model repo under `directory`, as a quant lays one out: each model a copy of the skeleton in `models/`, with a
    `pyproject.toml` that lists them, and an `.env.example` naming an environments file at the repo's root."""
    repo = directory / name
    (repo / "models").mkdir(parents=True)
    (repo / "models" / "__init__.py").write_text("")
    skeleton = EXAMPLE
    for model in models:
        shutil.copytree(skeleton, repo / "models" / model, ignore=shutil.ignore_patterns("__pycache__", "ruff.toml"))
        for file in (repo / "models" / model).rglob("*.py"):
            file.write_text(file.read_text().replace("trellis.example", f"models.{model}"))
    entries = "".join(f'{model} = "models.{model}.model"\n' for model in models)
    (repo / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n\n[project.entry-points."trellis.models"]\n{entries}')
    (repo / ".env.example").write_text("FI_ENVIRONMENTS=environments.example.toml\nFI_ENVIRONMENT=dev\n")
    (repo / "environments.example.toml").write_text("[environments.dev]\n")
    return repo
