"""The `Loader`, which fetches datasets (`trellis.data.dataset`) through their sources and validates them. Loading is raw
acquisition: a frame holds what its source returned, validated against its row model and nothing more. Combining
frames into what a decision sees is the model's prep. Every run reads every dataset from its source; work that
reuses data reads a saved run instead."""

import logging
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from itertools import batched
from typing import Any, Self, cast

import pandas as pd
from pydantic import ConfigDict

from trellis.contract import LISTING, load_order
from trellis.data.dataset import Dataset
from trellis.data.frames import empty_frame
from trellis.data.graph import checked
from trellis.data.layers import Layer, Patched, Patches, answering
from trellis.errors import Unavailable
from trellis.logs import brief, ms_since, timed, to_json, utc_now
from trellis.schema import Model
from trellis.sources import Param, Source, SourceName, TooManyRowsError, Transient, to_columns

log = logging.getLogger(__name__)
_stop: ContextVar[threading.Event | None] = ContextVar("_stop", default=None)  # set when a call in a `TaskGroup` fails


class Skipped(Exception):  # noqa: N818 -- not an error: the call was not made
    """A load that never reached its source, because another load in the same `TaskGroup` had already failed."""


class TaskGroup:
    """Runs each submitted call in a thread and waits for them all on exit, like asyncio's TaskGroup. The first failure
    stops the rest: loads still waiting for a source slot are skipped, and those already running end at their source's
    timeout. Then the failure raises. Nested groups share the stop, so a failed batch also stops the loads beside it.

    Given `end`, a `time.monotonic()` reading, the group stops waiting then, stops the rest, and raises `Unavailable`:
    the load's deadline. A call already inside a source ends at its own timeout, after the group has given up on it."""

    def __init__(self, *, end: float | None = None, deadline_s: float | None = None) -> None:
        self._stop = _stop.get() or threading.Event()
        self._errors: list[BaseException] = []
        self._futures: list[Future[Any]] = []
        self._end, self._deadline_s = end, deadline_s
        # a thread per call, mostly waiting on a source's slot; fine to thousands of batches, a queue beyond
        self._pool = ThreadPoolExecutor(max_workers=sys.maxsize)

    def submit[**P, T](self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        def run() -> T:
            _stop.set(self._stop)  # the pool is this group's alone, so its threads never carry another group's stop
            try:
                return fn(*args, **kwargs)
            except BaseException as error:
                self._errors.append(error)
                self._stop.set()
                raise

        future = self._pool.submit(run)
        self._futures.append(future)
        return future

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        if self._end is not None:
            pending = wait(self._futures, timeout=max(0.0, self._end - time.monotonic())).not_done
            if pending and not self._errors:
                self._stop.set()
                self._pool.shutdown(wait=False, cancel_futures=True)
                msg = f"the load passed its deadline of {self._deadline_s:g} seconds, TRELLIS_LOAD_DEADLINE_S, with {len(pending)} loads unfinished"
                raise Unavailable(msg)
        self._pool.shutdown()
        if self._errors:
            raise next((e for e in self._errors if not isinstance(e, Skipped)), self._errors[0])  # the cause, not the loads it skipped


class DatasetRead(Model):
    """How a run got one dataset, as its snapshot's `run.json` records it."""

    model_config = ConfigDict(extra="ignore")  # 0.2 recorded `read`, its cache's outcome

    source: str | None = None
    """The source it was read from, or for a file, `file:` and its path; None where a layer answered it."""
    layer: str = "source"
    """What answered it: `source`, or a layer, `folder:PATH` or `run:RUN_ID`."""
    rows: int | None = None
    """Rows it loaded, after drops and patches."""
    dropped: int = 0
    """Rows it dropped, which the run saves in `dropped/`."""
    seconds: float | None = None
    """From when what it needs had loaded to when it landed."""
    retries: int = 0
    """How many of its calls failed transiently and were tried again."""
    fetched_at: datetime | None = None
    """When its source was first asked for it, in the oldest batch; None where a layer answered it."""


class Reads:
    """Each dataset's source calls, as they finish: concurrently, so thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_dataset: dict[str, DatasetRead] = {}

    def add(self, dataset: str, read: DatasetRead) -> None:
        """A dataset loaded in several calls keeps its oldest call's time, and the retries of all of them."""
        with self._lock:
            if (seen := self._by_dataset.get(dataset)) is None:
                self._by_dataset[dataset] = read
            else:
                oldest = read if (read.fetched_at or datetime.max.replace(tzinfo=UTC)) < (seen.fetched_at or datetime.max.replace(tzinfo=UTC)) else seen
                self._by_dataset[dataset] = oldest.model_copy(update={"retries": seen.retries + read.retries})

    def get(self, dataset: str) -> DatasetRead | None:
        with self._lock:
            return self._by_dataset.get(dataset)


Part = tuple[pd.DataFrame, pd.DataFrame]
"""One fetch's rows, validated: the frame of those that passed, and those it dropped, as text with their reasons."""


@dataclass(frozen=True)
class Policy:
    """How the loader treats one source: how often a transient failure is retried, how many values a batch sends, and
    whether it answers every call with its whole table, as a file does."""

    retries: int = 0
    batch_size: int = 1000
    whole: bool = False
    """The source ignores a call's lists and returns every row, as the `file` kind does: a dataset from it is read in
    one call, never in batches, and cut to the run's portfolios where it has `per`."""


def backoff(attempt: int) -> float:
    """Seconds to wait before retry `attempt`, from 0: 1, 2, 4 and so on, to 30 at most."""
    return float(min(2**attempt, 30))


@dataclass(frozen=True)
class Loader:
    """Fetches datasets through their sources, which it finds by name, opening each on first use. Thread-safe."""

    sources: Mapping[SourceName, Source]
    limits: Mapping[SourceName, threading.Semaphore] = field(default_factory=dict)  # calls each source may serve at once; none: unbounded
    policies: Mapping[SourceName, Policy] = field(default_factory=dict)  # retries and batch size per source; none: no retries, batches of 1000
    reads: Reads | None = None  # set for a run: where each load got its data, for the run's snapshot
    clock: Callable[[], datetime] = utc_now  # stamps each source read
    deadline_s: float | None = None  # the most a whole load may take
    end: float | None = None  # set for a run's load: when its deadline passes, as a `time.monotonic()` reading
    wait: Callable[[int], float] = backoff  # seconds before each retry
    scoped: Mapping[SourceName, Source] = field(default_factory=dict)  # sources in a read-only transaction, by name
    missing: Callable[[SourceName, str], str] = lambda name, reader: f"{reader} reads from {name}, which is not defined: define it in the environments file"
    layers: Sequence[Layer] = ()  # the environment's data folders, which answer a dataset after a load's own layers, before its source

    def load(self, dataset: Dataset, **params: Param) -> pd.DataFrame:
        """A dataset read in one fetch, held to all its rules, `check` included, with `as_of_date` from `params`."""
        frame, _ = dataset.finish([self.fetch(dataset, **params)], _as_of(params))
        return frame

    def fetch(self, dataset: Dataset, **params: Param) -> Part:
        """One fetch of a dataset, its rows validated: what passed, and what was dropped. Rules across the fetches of one
        load are `Dataset.finish`'s."""
        try:
            with timed(log, "loaded", dataset=dataset.name, params=brief(params)) as fields:
                (frame, dropped), read = self._fetch(dataset, params, fields)
                fields["rows"], fields["dropped"], fields["retries"] = len(frame), len(dropped), read.retries
        except Exception as error:
            error.add_note(f"while loading dataset {dataset.name!r} ({dataset.query}) from {dataset.source} with {to_json(brief(params))}")
            raise
        if self.reads is not None:
            self.reads.add(dataset.name, read)
        return frame, dropped

    def batch_size(self, dataset: Dataset) -> int | None:
        """How many portfolios, or other values, one call of the dataset sends: its own, or its source's; None, all of
        them in one call, for a source that returns its whole table, since each batch would read the same rows."""
        if self.whole(dataset.source):
            return None
        return dataset.batch_size or self.policies.get(dataset.source, Policy()).batch_size

    def batches[T](self, dataset: Dataset, values: tuple[T, ...]) -> list[tuple[T, ...]]:
        """`values` in the batches one call of the dataset sends each."""
        size = self.batch_size(dataset)
        return [values] if size is None else list(batched(values, size, strict=False))

    def whole(self, source: SourceName) -> bool:
        """Whether `source` returns its whole table whatever a call binds: `file`, and every source of its kind."""
        return source == "file" or self.policies.get(source, Policy()).whole

    @contextmanager
    def read_only(self, source: SourceName) -> Generator[Loader]:
        """A loader whose loads from `source` share one read-only transaction, until the block ends, so reads that
        depend on each other, such as a portfolio's positions and its cash flows, see the source at one moment. The
        transaction holds one of the source's slots throughout, so open connections never exceed its limit; its loads
        take turns on the connection, from whichever threads call them."""
        start = time.perf_counter()
        with self.limits.get(source) or nullcontext():
            _skip_if_stopped()
            with self._source(source, "a dataset read per portfolio").read_only() as transaction:
                log.info("began read-only transaction", extra={"source": source, "wait_ms": ms_since(start)})
                yield replace(self, scoped={**self.scoped, source: transaction}, limits={k: v for k, v in self.limits.items() if k != source})

    def _source(self, name: SourceName, reader: str) -> Source:
        """The source, or an error that says how to define it."""
        if (found := self.scoped.get(name)) is not None:
            return found
        if name not in self.sources:
            raise LookupError(self.missing(name, reader))
        return self.sources[name]

    def _fetch(self, dataset: Dataset, params: Mapping[str, Param], fields: dict[str, object]) -> tuple[Part, DatasetRead]:
        """The validated rows, and how they were read, once a slot was free, retrying a transient failure as the source's
        policy says. Adds `wait_ms` to `fields`: the time spent waiting for a slot. A file holds every portfolio's rows,
        so a call keeps the portfolios it was given."""
        retries, attempt = self.policies.get(dataset.source, Policy()).retries, 0
        while True:
            start = time.perf_counter()
            with self.limits.get(dataset.source) or nullcontext():
                fields["wait_ms"] = ms_since(start)
                _skip_if_stopped()
                fetched_at = self.clock()
                source = self._source(dataset.source, f"dataset {dataset.name}")
                if dataset.timeout is not None or dataset.max_rows is not None:
                    limited = getattr(source, "limited", None)
                    source = limited(timeout_s=dataset.timeout, max_rows=dataset.max_rows) if callable(limited) else source
                try:
                    columns = to_columns(source.fetch(str(dataset.query), params))
                    break
                except Transient as error:
                    if attempt >= retries:
                        msg = f"{dataset.source} failed {attempt + 1} times, its retries spent, loading {dataset.name}: {error}"
                        raise Unavailable(msg) from error
                    log.warning("%s failed transiently; retrying", dataset.source, extra={"dataset": dataset.name, "attempt": attempt + 1, "error": str(error)})
            self._pause(self.wait(attempt))
            attempt += 1
        if dataset.max_rows is not None and columns and len(next(iter(columns.values()))) > dataset.max_rows:
            raise TooManyRowsError(str(dataset.query), dataset.max_rows)
        if self.whole(dataset.source) and dataset.per is not None and isinstance(batch := params.get("portfolios"), tuple) and columns:
            wanted = set(batch)
            kept = [i for i, portfolio_id in enumerate(columns[dataset.per]) if portfolio_id in wanted]
            columns = {column: [values[i] for i in kept] for column, values in columns.items()}
        source_name = f"file:{dataset.query}" if dataset.source == "file" else dataset.source
        with timed(log, "validated", dataset=dataset.name):
            return dataset.validate(columns), DatasetRead(source=source_name, fetched_at=fetched_at, retries=attempt)

    def _pause(self, seconds: float) -> None:
        """Wait before a retry, unless the load's deadline would pass first, or another load has failed."""
        if self.end is not None and time.monotonic() + seconds > self.end:
            msg = f"the load would pass its deadline of {self.deadline_s:g} seconds, TRELLIS_LOAD_DEADLINE_S, before its next retry"
            raise Unavailable(msg)
        if (stop := _stop.get()) is not None:
            if stop.wait(seconds):
                raise Skipped
        elif seconds:
            time.sleep(seconds)


def _as_of(params: Mapping[str, Param]) -> date:
    found = params.get("as_of_date")
    return found if isinstance(found, date) else date.fromisoformat(str(found)) if found is not None else date.min


def _skip_if_stopped() -> None:
    if (stop := _stop.get()) and stop.is_set():
        raise Skipped


@dataclass(frozen=True)
class Loaded:
    """Every dataset of one run's load."""

    frames: dict[str, pd.DataFrame]
    """Each dataset's frame, by its name."""
    reads: dict[str, DatasetRead]
    """How each dataset was got, by its name."""
    portfolio_ids: list[str]
    """The portfolios loaded."""
    dropped: dict[str, pd.DataFrame]
    """The rows each dataset dropped, as text with their reasons, for a dataset that dropped any."""
    patches: list[Patched] = field(default_factory=list)
    """Each patch file that applied."""


def load_data(loader: Loader, datasets: Mapping[str, Dataset], as_of_date: date, portfolio_ids: Sequence[str] | None, *, layers: Sequence[Layer] = (), patches: Patches | None = None) -> Loaded:
    """Every dataset a model reads, by name, each starting as soon as the datasets its needs read have landed, and
    independent ones at once, within each source's limit. A dataset a layer has is read from the first layer that has
    it, whole, its needs not computed; every other from its source. `patches` apply to each dataset as it lands, so
    what reads it sees it patched. The model's `portfolios` dataset, by its attribute in `datasets`, lists the
    portfolios: without `portfolio_ids`, it loads first, and the portfolios it lists are the ones loaded; with them, it
    is cut to them as it lands, before anything reads it.

    A dataset with `per` and no needs is read from its source in batches of portfolios, of its source's batch size or
    its own, and a batch's such datasets from one source, of one size, share one read-only transaction, so a
    portfolio's rows of each are from one moment. Every other dataset is its own calls: its needs' values filled from
    what it reads, and its `batch_on` list sent in batches; an empty list makes no call and an empty frame. The whole
    load is bounded by the loader's `deadline_s`."""
    listing = datasets.get(LISTING)
    by_name = {dataset.name: dataset for dataset in datasets.values()}
    order = load_order(datasets)
    if patches is not None:
        patches.check(list(by_name))
    layered = answering([*layers, *loader.layers], datasets)
    end = time.monotonic() + loader.deadline_s if loader.deadline_s is not None else None
    loader = replace(loader, reads=Reads(), end=end)  # this run's loads alone
    land = _Landing(loader, patches, layered)
    done: dict[str, Part] = {}
    cut = portfolio_ids is not None
    if portfolio_ids is None:
        if listing is None:
            msg = "give the portfolios to decide: the model does not list its own, in a dataset declared as `portfolios`"
            raise ValueError(msg)
        with TaskGroup(end=end, deadline_s=loader.deadline_s) as group:  # in a thread, as every load is: the main thread waits in Python, where a stop signal reaches it
            first = group.submit(land.whole, listing, as_of_date, ())
        done[listing.name] = first.result()
        portfolio_ids = list(dict.fromkeys(done[listing.name][0]["portfolio_id"]))
    ids = tuple(dict.fromkeys(portfolio_ids))
    shared = [d for a, d in datasets.items() if a != LISTING and d.per is not None and not d.needs and d.name not in layered]
    groups: dict[tuple[str, int | None], list[Dataset]] = {}
    for dataset in shared:
        groups.setdefault((dataset.source, loader.batch_size(dataset)), []).append(dataset)
    with timed(log, "loaded data", as_of_date=as_of_date, portfolios=len(ids)), TaskGroup(end=end, deadline_s=loader.deadline_s) as group:
        futures: dict[str, Future[Part]] = {name: _done(part) for name, part in done.items()}
        batches = [(members, group.submit(_load_batch, loader, members, batch, as_of_date)) for members in groups.values() for batch in loader.batches(members[0], ids)]
        for dataset in shared:
            futures[dataset.name] = group.submit(land.assembled, dataset, [future for members, future in batches if dataset in members], as_of_date)
        for name in order:
            if name not in futures:
                dataset = by_name[name]
                needed = {} if name in layered else {dependency: futures[dependency] for dependency in dataset.depends_on()}
                futures[name] = group.submit(land.needing, dataset, needed, ids, as_of_date, cut=cut and dataset is listing)
    finished = {name: future.result() for name, future in futures.items()}
    frames = {name: frame for name, (frame, _) in finished.items()}
    dropped = {name: rows for name, (_, rows) in finished.items() if len(rows)}
    for name, rows in dropped.items():
        log.warning("%s dropped %d rows that fail validation; the run saves them in dropped/%s.parquet", name, len(rows), name, extra={"examples": rows["reason"].head(5).tolist()})
    return Loaded(frames, dict(sorted(land.records.items())), list(ids), dropped, list(patches.applied) if patches else [])


@dataclass
class _Landing:
    """Each dataset as it lands: read from its layer or its source, patched, and recorded."""

    loader: Loader
    patches: Patches | None
    layered: Mapping[str, Layer]
    records: dict[str, DatasetRead] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def whole(self, dataset: Dataset, as_of_date: date, portfolios: tuple[str, ...]) -> Part:
        start = time.perf_counter()
        if dataset.name in self.layered:
            return self._landed(dataset, self._from_layer(dataset, portfolios, as_of_date, cut=False), start)
        return self._landed(dataset, dataset.finish([self.loader.fetch(dataset, as_of_date=as_of_date)], as_of_date), start)

    def assembled(self, dataset: Dataset, batches: Sequence[Future[dict[str, Part]]], as_of_date: date) -> Part:
        start = time.perf_counter()
        return self._landed(dataset, dataset.finish([batch.result()[dataset.name] for batch in batches], as_of_date), start)

    def needing(self, dataset: Dataset, needed: Mapping[str, Future[Part]], portfolios: tuple[str, ...], as_of_date: date, *, cut: bool) -> Part:
        frames = {name: future.result()[0] for name, future in needed.items()}
        start = time.perf_counter()
        if dataset.name in self.layered:
            return self._landed(dataset, self._from_layer(dataset, portfolios, as_of_date, cut=cut), start)
        return self._landed(dataset, _load_needing(self.loader, dataset, frames, portfolios, as_of_date, cut=cut), start)

    def _from_layer(self, dataset: Dataset, portfolios: tuple[str, ...], as_of_date: date, *, cut: bool) -> Part:
        """The dataset whole from its layer, cut to the run's portfolios where it has `per`, and the listing where the
        run was given them."""
        frame, dropped = self.layered[dataset.name].read(dataset, lambda filed: filed.finish([self.loader.fetch(filed, as_of_date=as_of_date)], as_of_date))
        column = dataset.per or ("portfolio_id" if cut else None)
        if column is not None and portfolios:
            frame = frame[frame[column].isin(set(portfolios))].reset_index(drop=True)
        return frame, dropped

    def _landed(self, dataset: Dataset, part: Part, start: float) -> Part:
        frame, dropped = part
        if self.patches is not None:
            frame = self.patches.apply(dataset, frame)
        layer = self.layered.get(dataset.name)
        called = self.loader.reads.get(dataset.name) if self.loader.reads else None
        record = (called or DatasetRead()).model_copy(update={"rows": len(frame), "dropped": len(dropped), "seconds": round(time.perf_counter() - start, 3)})
        if layer is not None:
            record = record.model_copy(update={"layer": layer.name, "source": record.source if record.source and record.source.startswith("file:") else None})
        with self._lock:
            self.records[dataset.name] = record
        return frame, dropped


def _done(part: Part) -> Future[Part]:
    future: Future[Part] = Future()
    future.set_result(part)
    return future


def _load_batch(loader: Loader, datasets: Sequence[Dataset], portfolios: tuple[str, ...], as_of_date: date) -> dict[str, Part]:
    """One batch of portfolios of datasets from one source, in one read-only transaction."""
    with loader.read_only(datasets[0].source) as scoped:
        return {dataset.name: scoped.fetch(dataset, as_of_date=as_of_date, portfolios=portfolios) for dataset in datasets}


def _load_needing(loader: Loader, dataset: Dataset, frames: Mapping[str, pd.DataFrame], portfolios: tuple[str, ...], as_of_date: date, *, cut: bool) -> Part:
    """A dataset that is its own calls: its needs' values from the frames it reads, then its calls, its `batch_on`
    list in batches. `cut` keeps the portfolios given alone, for the listing of a run given them."""
    binds: dict[str, Param] = {"as_of_date": as_of_date}
    for need, fill in dataset.fills.items():
        try:
            binds[need] = cast("Param", checked(need, dataset.needs[need], fill.value(frames, as_of_date), dataset=dataset.name))
        except Exception as error:
            error.add_note(f"while filling need {need} of dataset {dataset.name} from {fill!r}")
            raise
    listed = portfolios if dataset.batch_on == "portfolios" else binds.get(dataset.batch_on) if dataset.batch_on else None
    if listed is None:
        parts = [loader.fetch(dataset, **binds)]
    elif not isinstance(listed, tuple) or not listed:
        log.info("%s needs no rows: its %s is empty", dataset.name, dataset.batch_on)
        return empty_frame(dataset.row), pd.DataFrame(columns=[*dataset.row.model_fields, "reason"])
    else:
        with TaskGroup(end=loader.end, deadline_s=loader.deadline_s) as group:
            calls = [group.submit(loader.fetch, dataset, **(binds | {str(dataset.batch_on): cast("Param", batch)})) for batch in loader.batches(dataset, listed)]
        parts = [call.result() for call in calls]
    frame, dropped = dataset.finish(parts, as_of_date)
    if cut:
        frame = frame[frame["portfolio_id"].isin(set(portfolios))].reset_index(drop=True)
    return frame, dropped
