"""The `Loader`, which fetches datasets (`trellis.data.dataset`) through their sources and validates them. Loading is raw
acquisition: a frame holds what its source returned, validated against its row model and nothing more. Combining
frames into what a decision sees is the model's prep. Every run reads every dataset from its source; work that
reuses data reads a saved run instead.

A `Cache`, given to a `Loader`, may answer a dataset that says `cacheable`, by its `Dataset.cache_key`, after its layers
and before its source; it holds only loads that passed validation and `check`. `trellis` ships no cache: any backend
that meets the protocol is one."""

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
from typing import Any, Protocol, Self, cast

import pandas as pd
import pyarrow as pa
from pydantic import ConfigDict

from trellis.contract import LISTING, load_order
from trellis.data.dataset import Dataset, Provider
from trellis.data.frames import empty_frame, to_arrow
from trellis.data.graph import checked
from trellis.data.layers import Layer, Patched, Patches, answering
from trellis.data.shadow import ShadowReport, ShadowRoute, Tolerance, diff_frames, empty_diffs
from trellis.errors import Unavailable
from trellis.logs import brief, ms_since, timed, to_json, utc_now
from trellis.schema import Model
from trellis.sources import Param, Source, SourceName, TooManyRowsError, Transient, to_columns

log = logging.getLogger(__name__)
_stop: ContextVar[threading.Event | None] = ContextVar("_stop", default=None)  # set when a call in a `TaskGroup` fails

type LoadParam = Param | list[str] | list[int] | list[float] | list[date] | list[datetime]
"""A value passed to `Loader.load` or `Loader.load_arrow`: any `Param`, or a Python `list` of scalars."""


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


class Cache(Protocol):
    """Where a `Loader` keeps frames of cacheable datasets between loads, by `Dataset.cache_key`: in memory, on disk or a
    service. It decides nothing about freshness: a load with `fresh=True` bypasses it."""

    @property
    def name(self) -> str:
        """Names it in a read's `layer`, as `cache:NAME`."""
        ...

    def get(self, key: str, dataset: Dataset) -> pd.DataFrame | None:
        """The frame kept under `key`, or None."""
        ...

    def put(self, key: str, dataset: Dataset, frame: pd.DataFrame) -> None:
        """Keep `frame`, validated and checked, under `key`."""
        ...


class DatasetRead(Model):
    """How a run got one dataset, as its snapshot's `run.json` records it."""

    model_config = ConfigDict(extra="ignore")  # 0.2 recorded `read`, its cache's outcome

    source: str | None = None
    """The source it was read from, or for a file, `file:` and its path; None where a layer or a cache answered it."""
    provider: str | None = None
    """The named provider that answered it, for a multi-provider dataset; None for a single-source dataset or a layer."""
    layer: str = "source"
    """What answered it: `source`, a layer, `folder:PATH` or `run:RUN_ID`, or a cache, `cache:NAME`."""
    rows: int | None = None
    """Rows it loaded, after drops and patches."""
    dropped: int = 0
    """Rows it dropped, which the run saves in `dropped/`."""
    seconds: float | None = None
    """From when what it needs had loaded to when it landed."""
    retries: int = 0
    """How many of its calls failed transiently and were tried again."""
    fetched_at: datetime | None = None
    """When its source was first asked for it, in the oldest batch; None where a layer or a cache answered it."""
    shadow_diffs: int | None = None
    """Differences recorded when shadow reconciliation ran; None when shadow did not run or failed."""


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
    default_provider: str | None = None  # environment-wide default provider name for multi-provider datasets
    providers: Mapping[str, str | ShadowRoute] = field(default_factory=dict)  # per-dataset provider overrides or shadow routes
    on_shadow: Callable[[ShadowReport], None] | None = None  # optional callback receiving each shadow reconciliation report
    cache: Cache | None = None  # answers a cacheable dataset before its source, and keeps each load of it that passes; none: no cache

    def resolve(self, dataset: Dataset, provider: str | None = None) -> tuple[str | None, Provider]:
        """The active `(provider_name, Provider)` for `dataset`: an explicit `provider`, a per-dataset override in
        `self.providers`, the environment's `default_provider` where `dataset` declares it, or the dataset's default."""
        if provider is not None:
            return provider, dataset.provider(provider)
        if (route := self.providers.get(dataset.name)) is not None:
            if isinstance(route, ShadowRoute):
                dataset.provider(route.shadow)  # fail fast if the configured shadow provider is missing
                return route.primary, dataset.provider(route.primary)
            return route, dataset.provider(route)
        if self.default_provider is not None and dataset.providers and self.default_provider in dataset.providers:
            return self.default_provider, dataset.providers[self.default_provider]
        if dataset.providers:
            return dataset.default_provider, dataset.provider()
        return None, dataset.provider()

    def shadow_route(self, dataset: Dataset) -> ShadowRoute | None:
        """The `ShadowRoute` configured for `dataset`, or None."""
        route = self.providers.get(dataset.name)
        return route if isinstance(route, ShadowRoute) else None

    def load(self, dataset: Dataset, /, *, fresh: bool = False, **params: LoadParam) -> pd.DataFrame:
        """Load one dataset, held to all its rules (`needs`, batching, validation and `check`). `as_of_date` and
        `portfolios` are optional when the dataset does not use them. If a layer in `self.layers` answers `dataset`, it
        is read from that layer; otherwise from the cache, where `cached` says, and else from its resolved provider
        (running shadow comparison if configured). `fresh` reads past the cache, and keeps nothing in it."""
        as_of_date = _as_of(params)
        if (layer := next((entry for entry in self.layers if entry.answers(dataset)), None)) is not None:
            layer_binds: dict[str, Param] = {"as_of_date": as_of_date} if as_of_date is not None else {}
            frame, _ = layer.read(dataset, lambda filed: filed.finish([self.fetch(filed, **layer_binds)], as_of_date))
            if dataset.per is not None and (given_portfolios := params.get("portfolios")) is not None:
                wanted = set(given_portfolios) if isinstance(given_portfolios, list | tuple) else {given_portfolios}
                frame = frame[frame[dataset.per].isin(wanted)].reset_index(drop=True)
            return frame
        binds = _normalize_binds(dataset, params)
        frame, _ = self.cached(dataset, binds, lambda: self._load_resolved(dataset, binds, provider=None, record=True), fresh=fresh)
        if (route := self.shadow_route(dataset)) is not None:
            report = self._reconcile(dataset, frame, binds, route)
            if self.on_shadow is not None:
                self.on_shadow(report)
        return frame

    def load_arrow(self, dataset: Dataset, /, *, fresh: bool = False, **params: LoadParam) -> pa.Table:
        """Load one dataset as a PyArrow Table conforming to `dataset.arrow_schema()`."""
        return to_arrow(dataset.row, self.load(dataset, fresh=fresh, **params))

    def caches(self, dataset: Dataset, *, fresh: bool = False) -> bool:
        """Whether a load of `dataset` goes through the cache: one is set, the dataset is `cacheable`, and the load is
        not `fresh`."""
        return self.cache is not None and dataset.cacheable and not fresh

    def cached(self, dataset: Dataset, binds: Mapping[str, Param], load: Callable[[], Part], *, fresh: bool = False) -> Part:
        """`load()`, the dataset's whole load from its source, through the cache where `caches` says: a hit skips the
        source and records the cache as what answered it, its rows and none dropped; a miss keeps the frame once `load`
        returns, after validation and `check` passed, so a load that is not ready or is invalid is never kept."""
        if self.cache is None or not self.caches(dataset, fresh=fresh):
            return load()
        provider, _ = self.resolve(dataset)
        key = dataset.cache_key(provider, binds)
        if (frame := self.cache.get(key, dataset)) is not None:
            log.info("answered from cache", extra={"dataset": dataset.name, "cache": self.cache.name, "provider": provider, "rows": len(frame)})
            if self.reads is not None:
                self.reads.add(dataset.name, DatasetRead(provider=provider, layer=f"cache:{self.cache.name}", rows=len(frame)))
            return frame, pd.DataFrame(columns=[*dataset.row.model_fields, "reason"])
        part = load()
        self.cache.put(key, dataset, part[0])
        return part

    def compare(self, dataset: Dataset, primary: str, shadow: str, *, tolerance: Tolerance = 0.0, **params: LoadParam) -> ShadowReport:
        """Fetch two named providers of `dataset` with the same parameters and return their key-aligned diff report."""
        binds = _normalize_binds(dataset, params)
        primary_frame, _ = self._load_resolved(dataset, binds, provider=primary, record=False)
        shadow_frame, _ = self._load_resolved(dataset, binds, provider=shadow, record=False)
        return diff_frames(primary_frame, shadow_frame, dataset=dataset.name, primary=primary, shadow=shadow, key=dataset.key, as_of_date=_as_of(binds), tolerance=tolerance)

    def fetch(self, dataset: Dataset, **params: Param) -> Part:
        """One fetch of a dataset, its rows validated: what passed, and what was dropped. Rules across the fetches of one
        load are `Dataset.finish`'s."""
        return self.fetch_provider(dataset, None, params, record=True)

    def fetch_provider(self, dataset: Dataset, provider: str | None, params: Mapping[str, Param], *, record: bool = True) -> Part:
        """One fetch of `dataset` through its resolved or explicit `provider`."""
        provider_name, spec = self.resolve(dataset, provider)
        try:
            with timed(log, "loaded", dataset=dataset.name, provider=provider_name, params=brief(params)) as fields:
                (frame, dropped), read = self._fetch(dataset, provider_name, spec, params, fields)
                fields["rows"], fields["dropped"], fields["retries"] = len(frame), len(dropped), read.retries
        except Exception as error:
            tag = f" [provider={provider_name}]" if provider_name is not None else ""
            error.add_note(f"while loading dataset {dataset.name!r}{tag} ({spec.query}) from {spec.source} with {to_json(brief(params))}")
            raise
        if record and self.reads is not None:
            self.reads.add(dataset.name, read)
        return frame, dropped

    def batch_size(self, dataset: Dataset, *, provider: str | None = None) -> int | None:
        """How many portfolios, or other values, one call of the dataset sends: its provider's, its own, or its source's;
        None, all of them in one call, for a source that returns its whole table, since each batch would read the same
        rows."""
        _, spec = self.resolve(dataset, provider)
        if self.whole(spec.source):
            return None
        return spec.batch_size or dataset.batch_size or self.policies.get(spec.source, Policy()).batch_size

    def batches[T](self, dataset: Dataset, values: tuple[T, ...], *, provider: str | None = None) -> list[tuple[T, ...]]:
        """`values` in the batches one call of the dataset sends each."""
        size = self.batch_size(dataset, provider=provider)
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

    def _load_resolved(self, dataset: Dataset, binds: Mapping[str, Param], *, provider: str | None, record: bool) -> Part:
        """Fetch all batches of `dataset` for `binds` through `provider` (or resolved default) and run `dataset.finish`."""
        batch_key = dataset.batch_on
        listed = binds.get(batch_key) if batch_key else None
        if isinstance(listed, tuple):
            if not listed:
                log.info("%s needs no rows: its %s is empty", dataset.name, batch_key)
                return empty_frame(dataset.row), pd.DataFrame(columns=[*dataset.row.model_fields, "reason"])
            chunks = self.batches(dataset, listed, provider=provider)
            if len(chunks) == 1:
                parts = [self.fetch_provider(dataset, provider, dict(binds) | {str(batch_key): cast("Param", chunks[0])}, record=record)]
            else:
                with TaskGroup(end=self.end, deadline_s=self.deadline_s) as group:
                    calls = [group.submit(self.fetch_provider, dataset, provider, dict(binds) | {str(batch_key): cast("Param", chunk)}, record=record) for chunk in chunks]
                parts = [call.result() for call in calls]
        else:
            parts = [self.fetch_provider(dataset, provider, binds, record=record)]
        return dataset.finish(parts, _as_of(binds))

    def _reconcile(self, dataset: Dataset, primary_frame: pd.DataFrame, binds: Mapping[str, Param], route: ShadowRoute, *, cut_portfolios: tuple[str, ...] | None = None) -> ShadowReport:
        """Fetch `route.shadow` and compare it with `primary_frame`. A shadow failure is logged and recorded in
        `ShadowReport.error` so shadow mode never breaks a primary load."""
        as_of_date = _as_of(binds)
        try:
            shadow_frame, _ = self._load_resolved(dataset, binds, provider=route.shadow, record=False)
            if cut_portfolios is not None:
                shadow_frame = shadow_frame[shadow_frame["portfolio_id"].isin(set(cut_portfolios))].reset_index(drop=True)
            report = diff_frames(primary_frame, shadow_frame, dataset=dataset.name, primary=route.primary, shadow=route.shadow, key=dataset.key, as_of_date=as_of_date, tolerance=route.tolerance)
        except Exception as error:  # noqa: BLE001 -- shadow failures are isolated from the primary load
            log.warning("shadow provider %s failed for %s: %s", route.shadow, dataset.name, error, extra={"dataset": dataset.name, "primary": route.primary, "shadow": route.shadow})
            return ShadowReport(
                dataset=dataset.name,
                primary=route.primary,
                shadow=route.shadow,
                as_of_date=as_of_date,
                primary_rows=len(primary_frame),
                shadow_rows=0,
                matched_rows=0,
                only_in_primary=len(primary_frame),
                only_in_shadow=0,
                value_diffs=0,
                diffs=empty_diffs(),
                error=f"{type(error).__name__}: {error}",
            )
        if report.ok:
            log.info("shadow matched", extra={"dataset": dataset.name, "primary": route.primary, "shadow": route.shadow, "rows": report.primary_rows})
        else:
            log.warning(
                "shadow found %d differences for %s (%s vs %s)",
                len(report.diffs),
                dataset.name,
                route.primary,
                route.shadow,
                extra={"only_in_primary": report.only_in_primary, "only_in_shadow": report.only_in_shadow, "value_diffs": report.value_diffs},
            )
        return report

    def _source(self, name: SourceName, reader: str) -> Source:
        """The source, or an error that says how to define it."""
        if (found := self.scoped.get(name)) is not None:
            return found
        if name not in self.sources:
            raise LookupError(self.missing(name, reader))
        return self.sources[name]

    def _fetch(self, dataset: Dataset, provider_name: str | None, spec: Provider, params: Mapping[str, Param], fields: dict[str, object]) -> tuple[Part, DatasetRead]:
        """The validated rows, and how they were read, once a slot was free, retrying a transient failure as the source's
        policy says. Adds `wait_ms` to `fields`: the time spent waiting for a slot. A file holds every portfolio's rows,
        so a call keeps the portfolios it was given."""
        timeout = spec.timeout if spec.timeout is not None else dataset.timeout
        max_rows = spec.max_rows if spec.max_rows is not None else dataset.max_rows
        retries, attempt = self.policies.get(spec.source, Policy()).retries, 0
        while True:
            start = time.perf_counter()
            with self.limits.get(spec.source) or nullcontext():
                fields["wait_ms"] = ms_since(start)
                _skip_if_stopped()
                fetched_at = self.clock()
                source = self._source(spec.source, f"dataset {dataset.name}")
                if timeout is not None or max_rows is not None:
                    limited = getattr(source, "limited", None)
                    source = limited(timeout_s=timeout, max_rows=max_rows) if callable(limited) else source
                try:
                    columns = to_columns(source.fetch(str(spec.query), params))
                    break
                except Transient as error:
                    if attempt >= retries:
                        msg = f"{spec.source} failed {attempt + 1} times, its retries spent, loading {dataset.name}: {error}"
                        raise Unavailable(msg) from error
                    log.warning("%s failed transiently; retrying", spec.source, extra={"dataset": dataset.name, "provider": provider_name, "attempt": attempt + 1, "error": str(error)})
            self._pause(self.wait(attempt))
            attempt += 1
        if max_rows is not None and columns and len(next(iter(columns.values()))) > max_rows:
            raise TooManyRowsError(str(spec.query), max_rows)
        columns = spec.prepare(columns, name=dataset.name)
        if self.whole(spec.source) and dataset.per is not None and isinstance(batch := params.get("portfolios"), tuple) and columns:
            wanted = set(batch)
            kept = [i for i, portfolio_id in enumerate(columns[dataset.per]) if portfolio_id in wanted]
            columns = {column: [values[i] for i in kept] for column, values in columns.items()}
        source_name = f"file:{spec.query}" if spec.source == "file" else spec.source
        with timed(log, "validated", dataset=dataset.name):
            return dataset.validate(columns), DatasetRead(source=source_name, provider=provider_name, fetched_at=fetched_at, retries=attempt)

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


def _normalize_binds(dataset: Dataset, params: Mapping[str, LoadParam]) -> dict[str, Param]:
    """Validate declared `needs` and normalize Python lists to tuples for `Loader.load` and `Loader.compare`."""
    binds: dict[str, Param] = {}
    for need, annotation in dataset.needs.items():
        if need not in params:
            msg = f"dataset {dataset.name}: missing required need {need!r} ({annotation!r})"
            raise TypeError(msg)
        binds[need] = cast("Param", checked(need, annotation, params[need], dataset=dataset.name))
    for key, value in params.items():
        if key in binds:
            continue
        binds[key] = tuple(value) if isinstance(value, list) else value
    return binds


def _as_of(params: Mapping[str, LoadParam]) -> date | None:
    found = params.get("as_of_date")
    if found is None:
        return None
    if isinstance(found, datetime):
        return found.date()
    return found if isinstance(found, date) else date.fromisoformat(str(found))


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
    shadow: dict[str, ShadowReport] = field(default_factory=dict)
    """Shadow reconciliation reports, by dataset name, for datasets routed in shadow mode."""


def load_data(
    loader: Loader,
    datasets: Mapping[str, Dataset],
    as_of_date: date | None = None,
    portfolio_ids: Sequence[str] | None = None,
    *,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    fresh: bool = False,
) -> Loaded:
    """Every dataset a model or job reads, by name, each starting as soon as the datasets its needs read have landed,
    and independent ones at once, within each source's limit. A dataset a layer has is read from the first layer that
    has it, whole, its needs not computed; every other from its resolved provider. `patches` apply to each dataset as
    it lands, so what reads it sees it patched. The `portfolios` dataset, if declared, lists the portfolios: without
    `portfolio_ids`, it loads first, and the portfolios it lists are the ones loaded; with them, it is cut to them as
    it lands, before anything reads it. When no dataset declares `per` and there is no `portfolios` listing,
    `portfolio_ids` and `as_of_date` may both be omitted.

    A dataset with `per` and no needs is read from its source in batches of portfolios, of its provider's, its own, or
    its source's batch size, and a batch's such datasets from one source, of one size, share one read-only transaction,
    so a portfolio's rows of each are from one moment. Every other dataset is its own calls: its needs' values filled
    from what it reads, and its `batch_on` list sent in batches; an empty list makes no call and an empty frame. The
    whole load is bounded by the loader's `deadline_s`.

    With a loader's cache, a `cacheable` dataset no layer has is answered by the cache where it holds the dataset's
    whole load for its binds, and else read and kept there. Such a dataset with `per` is its own calls, outside the
    batch's transaction, since what a cache answers is from another moment anyway. `fresh` reads past the cache."""
    listing = datasets.get(LISTING)
    by_name = {dataset.name: dataset for dataset in datasets.values()}
    order = load_order(datasets)
    if patches is not None:
        patches.check(list(by_name))
    layered = answering([*layers, *loader.layers], datasets)
    end = time.monotonic() + loader.deadline_s if loader.deadline_s is not None else None
    loader = replace(loader, reads=Reads(), end=end)  # this run's loads alone
    land = _Landing(loader, patches, layered, fresh=fresh)
    done: dict[str, Part] = {}
    cut = portfolio_ids is not None
    if portfolio_ids is None:
        if listing is not None:
            with TaskGroup(end=end, deadline_s=loader.deadline_s) as group:  # in a thread, as every load is: the main thread waits in Python, where a stop signal reaches it
                first = group.submit(land.whole, listing, as_of_date, ())
            done[listing.name] = first.result()
            portfolio_ids = list(dict.fromkeys(done[listing.name][0]["portfolio_id"]))
        elif any(dataset.per is not None for dataset in datasets.values()):
            msg = "give the portfolios to decide: the model does not list its own, in a dataset declared as `portfolios`"
            raise ValueError(msg)
        else:
            portfolio_ids = []
    ids = tuple(dict.fromkeys(portfolio_ids))
    shared = [d for a, d in datasets.items() if a != LISTING and d.per is not None and not d.needs and d.name not in layered and not loader.caches(d, fresh=fresh)]
    groups: dict[tuple[str, int | None], list[Dataset]] = {}
    for dataset in shared:
        groups.setdefault((loader.resolve(dataset)[1].source, loader.batch_size(dataset)), []).append(dataset)
    with timed(log, "loaded data", as_of_date=as_of_date, portfolios=len(ids)), TaskGroup(end=end, deadline_s=loader.deadline_s) as group:
        futures: dict[str, Future[Part]] = {name: _done(part) for name, part in done.items()}
        batches = [(members, group.submit(_load_batch, loader, members, batch, as_of_date)) for members in groups.values() for batch in loader.batches(members[0], ids)]
        for dataset in shared:
            futures[dataset.name] = group.submit(land.assembled, dataset, [future for members, future in batches if dataset in members], ids, as_of_date)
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
    return Loaded(frames, dict(sorted(land.records.items())), list(ids), dropped, list(patches.applied) if patches else [], dict(sorted(land.shadow.items())))


@dataclass
class _Landing:
    """Each dataset as it lands: read from its layer or its source, patched, reconciled if shadowed, and recorded."""

    loader: Loader
    patches: Patches | None
    layered: Mapping[str, Layer]
    fresh: bool = False
    records: dict[str, DatasetRead] = field(default_factory=dict)
    shadow: dict[str, ShadowReport] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def whole(self, dataset: Dataset, as_of_date: date | None, portfolios: tuple[str, ...]) -> Part:
        start = time.perf_counter()
        if dataset.name in self.layered:
            return self._landed(dataset, self._from_layer(dataset, portfolios, as_of_date, cut=False), start)
        binds: dict[str, Param] = {"as_of_date": as_of_date} if as_of_date is not None else {}
        part = self.loader.cached(dataset, binds, lambda: dataset.finish([self.loader.fetch(dataset, **binds)], as_of_date), fresh=self.fresh)
        report = self._maybe_shadow(dataset, part[0], binds)
        return self._landed(dataset, part, start, shadow=report)

    def assembled(self, dataset: Dataset, batches: Sequence[Future[dict[str, Part]]], portfolios: tuple[str, ...], as_of_date: date | None) -> Part:
        start = time.perf_counter()
        part = dataset.finish([batch.result()[dataset.name] for batch in batches], as_of_date)
        binds: dict[str, Param] = {"portfolios": portfolios} | ({"as_of_date": as_of_date} if as_of_date is not None else {})
        report = self._maybe_shadow(dataset, part[0], binds)
        return self._landed(dataset, part, start, shadow=report)

    def needing(self, dataset: Dataset, needed: Mapping[str, Future[Part]], portfolios: tuple[str, ...], as_of_date: date | None, *, cut: bool) -> Part:
        frames = {name: future.result()[0] for name, future in needed.items()}
        start = time.perf_counter()
        if dataset.name in self.layered:
            return self._landed(dataset, self._from_layer(dataset, portfolios, as_of_date, cut=cut), start)
        part, binds = _load_needing(self.loader, dataset, frames, portfolios, as_of_date, cut=cut, fresh=self.fresh)
        report = self._maybe_shadow(dataset, part[0], binds, cut_portfolios=portfolios if cut else None)
        return self._landed(dataset, part, start, shadow=report)

    def _maybe_shadow(self, dataset: Dataset, primary_frame: pd.DataFrame, binds: Mapping[str, Param], *, cut_portfolios: tuple[str, ...] | None = None) -> ShadowReport | None:
        if (route := self.loader.shadow_route(dataset)) is None:
            return None
        report = self.loader._reconcile(dataset, primary_frame, binds, route, cut_portfolios=cut_portfolios)  # noqa: SLF001 -- internal landing helper of Loader
        if self.loader.on_shadow is not None:
            self.loader.on_shadow(report)
        return report

    def _from_layer(self, dataset: Dataset, portfolios: tuple[str, ...], as_of_date: date | None, *, cut: bool) -> Part:
        """The dataset whole from its layer, cut to the run's portfolios where it has `per`, and the listing where the
        run was given them."""
        binds: dict[str, Param] = {"as_of_date": as_of_date} if as_of_date is not None else {}
        frame, dropped = self.layered[dataset.name].read(dataset, lambda filed: filed.finish([self.loader.fetch(filed, **binds)], as_of_date))
        column = dataset.per or ("portfolio_id" if cut else None)
        if column is not None and portfolios:
            frame = frame[frame[column].isin(set(portfolios))].reset_index(drop=True)
        return frame, dropped

    def _landed(self, dataset: Dataset, part: Part, start: float, *, shadow: ShadowReport | None = None) -> Part:
        frame, dropped = part
        if self.patches is not None:
            frame = self.patches.apply(dataset, frame)
        layer = self.layered.get(dataset.name)
        called = self.loader.reads.get(dataset.name) if self.loader.reads else None
        shadow_diffs = len(shadow.diffs) if shadow is not None and shadow.error is None else None
        record = (called or DatasetRead()).model_copy(update={"rows": len(frame), "dropped": len(dropped), "seconds": round(time.perf_counter() - start, 3), "shadow_diffs": shadow_diffs})
        if layer is not None:
            record = record.model_copy(update={"layer": layer.name, "provider": None, "source": record.source if record.source and record.source.startswith("file:") else None})
        with self._lock:
            self.records[dataset.name] = record
            if shadow is not None:
                self.shadow[dataset.name] = shadow
        return frame, dropped


def _done(part: Part) -> Future[Part]:
    future: Future[Part] = Future()
    future.set_result(part)
    return future


def _load_batch(loader: Loader, datasets: Sequence[Dataset], portfolios: tuple[str, ...], as_of_date: date | None) -> dict[str, Part]:
    """One batch of portfolios of datasets from one source, in one read-only transaction."""
    binds: dict[str, Param] = {"portfolios": portfolios} | ({"as_of_date": as_of_date} if as_of_date is not None else {})
    with loader.read_only(loader.resolve(datasets[0])[1].source) as scoped:
        return {dataset.name: scoped.fetch(dataset, **binds) for dataset in datasets}


def _load_needing(
    loader: Loader, dataset: Dataset, frames: Mapping[str, pd.DataFrame], portfolios: tuple[str, ...], as_of_date: date | None, *, cut: bool, fresh: bool = False
) -> tuple[Part, dict[str, Param]]:
    """A dataset that is its own calls: its needs' values from the frames it reads, then its calls, its `batch_on`
    list in batches, through the loader's cache where it `caches` the dataset. `cut` keeps the portfolios given alone,
    for the listing of a run given them, after the cache, which keeps the whole load."""
    binds: dict[str, Param] = {"as_of_date": as_of_date} if as_of_date is not None else {}
    for need, fill in dataset.fills.items():
        try:
            binds[need] = cast("Param", checked(need, dataset.needs[need], fill.value(frames, as_of_date), dataset=dataset.name))
        except Exception as error:
            error.add_note(f"while filling need {need} of dataset {dataset.name} from {fill!r}")
            raise
    if dataset.batch_on == "portfolios":
        binds["portfolios"] = portfolios
    listed = portfolios if dataset.batch_on == "portfolios" else binds.get(dataset.batch_on) if dataset.batch_on else None
    if listed is not None and not (isinstance(listed, tuple) and listed):
        log.info("%s needs no rows: its %s is empty", dataset.name, dataset.batch_on)
        return (empty_frame(dataset.row), pd.DataFrame(columns=[*dataset.row.model_fields, "reason"])), binds
    batches = loader.batches(dataset, listed) if isinstance(listed, tuple) else None

    def calls() -> Part:
        if batches is None:
            return dataset.finish([loader.fetch(dataset, **binds)], as_of_date)
        with TaskGroup(end=loader.end, deadline_s=loader.deadline_s) as group:
            futures = [group.submit(loader.fetch, dataset, **(binds | {str(dataset.batch_on): cast("Param", batch)})) for batch in batches]
        return dataset.finish([future.result() for future in futures], as_of_date)

    frame, dropped = loader.cached(dataset, binds, calls, fresh=fresh)
    if cut:
        frame = frame[frame["portfolio_id"].isin(set(portfolios))].reset_index(drop=True)
    return (frame, dropped), binds
