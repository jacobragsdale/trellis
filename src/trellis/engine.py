"""A run's worker processes: one pool, started on first use and kept for the run, and one process of its own for work
tried again alone after a worker died.

Workers only compute. The parent loads the data, ships the run's state once to each worker process through the pool
initializer, sends each a piece of work, and writes the outputs. Workers hold no connections, and moving from one
machine to a cluster (Ray, Dask) changes only this module. `trellis.deciding` says what work there is, and when.
"""

import logging
import multiprocessing
import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextvars import ContextVar
from functools import partial
from types import TracebackType
from typing import Self, cast

from fi_core import logs

from trellis.errors import ContractError

log = logging.getLogger(__name__)

# `spawn` on every platform: Windows has no other start method, and one start method means a laptop behaves as production
# does. Each worker imports numpy, pandas and the model itself, which adds a second or two to a run that starts a pool.
_PROCESSES = multiprocessing.get_context("spawn")
BLAS_THREADS = "OPENBLAS_NUM_THREADS"
"""Workers share the cores, so each gets a one-thread BLAS: 11% more portfolios a minute at 8 workers on 8 cores. It is
set, unless already set, while a pool runs, which its spawned workers inherit; work in this process keeps its own. A
solver's own threads (`OMP_NUM_THREADS`, its options) are the model's or the environment's to set."""


class Workers[S, I, R]:
    """`work(state, item)` in worker processes: a pool of `size`, started on the first `submit` and kept until `close`,
    so a run spawns its workers once, and a pool of one for `alone`. Use it as a context manager: a block that raises,
    as a run stopped by SIGTERM does, terminates the workers rather than waiting for the work they are doing."""

    def __init__(self, work: Callable[[S, I], R], state: S, size: int) -> None:
        self.size = size
        self._work = partial(work, state)
        self._pool: ProcessPoolExecutor | None = None
        self._solo: ProcessPoolExecutor | None = None
        self._unset = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None) -> None:
        self.close(stop=error is not None)

    def submit(self, item: I) -> Future[R]:
        """`work(state, item)` in the pool; its future raises `BrokenProcessPool` if a worker died while it was in flight."""
        if self._pool is None:
            self._pool = self._start(self.size)
        return cast("Future[R]", self._pool.submit(_in_worker, item))

    def renew(self) -> None:
        """Drop a pool a worker died in; the next `submit` starts another."""
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def alone(self, item: I) -> R:
        """`work(state, item)` alone, in a process of its own, as for work lost when a worker died beside others. A death
        here raises `BrokenProcessPool`: the work kills its process by itself."""
        if self._solo is None:
            self._solo = self._start(1)
        try:
            return cast("R", self._solo.submit(_in_worker, item).result())
        except BrokenProcessPool:
            self._solo.shutdown(wait=False, cancel_futures=True)
            self._solo = None
            raise

    def close(self, *, stop: bool = False) -> None:
        """End the workers once their work is done, or, with `stop`, at once."""
        had_pool = self._pool is not None or self._solo is not None
        start = time.perf_counter()
        for pool in (self._pool, self._solo):
            if pool is not None:
                if stop:
                    pool.terminate_workers()
                pool.shutdown(wait=True, cancel_futures=True)
        self._pool = self._solo = None
        if self._unset:
            os.environ.pop(BLAS_THREADS, None)
            self._unset = False
        if had_pool:
            log.info("closed worker pool", extra={"workers": self.size, "stop": stop, "ms": logs.ms_since(start)})

    def _start(self, size: int) -> ProcessPoolExecutor:
        # one machine; for a cluster, ship `state` once (ray.put / client.scatter) and submit the same items, each carrying
        # `logs.bound()`, since a cluster's workers outlive a run
        start = time.perf_counter()
        spawned_at = time.monotonic()
        if BLAS_THREADS not in os.environ:
            os.environ[BLAS_THREADS] = "1"
            self._unset = True
        pool = ProcessPoolExecutor(size, mp_context=_PROCESSES, initializer=_start_worker, initargs=(self._work, logs.bound(), logs.included(), spawned_at))
        log.info("started worker pool", extra={"workers": size, "ms": logs.ms_since(start)})
        return pool


LOG_PREFIX = "TRELLIS_LOG_"
"""`TRELLIS_LOG_LEVEL` and `TRELLIS_LOG_FORMAT` (`json` or `text`; unset: text at a terminal, JSON otherwise)."""


def setup_logs() -> None:
    """Logging for this process, the parent's or a worker's: `trellis`'s and `fi_core`'s loggers at the configured level."""
    logs.setup(env_prefix=LOG_PREFIX, packages=("trellis",))


_work: Callable[..., object] | None = None  # this worker process's work, with the run's state, set once by the initializer
_WORKER_BLOCKED_EVENTS: frozenset[str] = frozenset({"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"})
_WORKER_AUDIT_ACTIVE: ContextVar[bool] = ContextVar("trellis_worker_audit", default=False)
_WORKER_HOOK_INSTALLED = False


def _worker_audit_hook(event: str, args: tuple[object, ...]) -> None:
    if event in _WORKER_BLOCKED_EVENTS and _WORKER_AUDIT_ACTIVE.get():
        detail = f" ({args[0]!r})" if args else ""
        msg = f"worker code attempted blocked I/O event {event}{detail}: model hooks must not open sockets or spawn processes"
        raise ContractError(msg)


def _start_worker(work: Callable[..., object], fields: dict[str, object], packages: list[str], spawned_at: float) -> None:
    global _work, _WORKER_HOOK_INSTALLED  # noqa: PLW0603 -- the ProcessPoolExecutor initializer pattern: one copy per worker, not per task
    init_start = time.perf_counter()
    _work = work
    setup_logs()  # a spawned worker starts without the parent's logging; it reads the same TRELLIS_LOG_* variables
    logs.bind(**fields)  # nor its bound fields, such as the run's id
    for package in packages:
        logs.include(package)
    if not _WORKER_HOOK_INSTALLED:
        sys.addaudithook(_worker_audit_hook)
        _WORKER_HOOK_INSTALLED = True
    log.debug("worker ready", extra={"pid": os.getpid(), "startup_ms": round((time.monotonic() - spawned_at) * 1000, 1), "init_ms": logs.ms_since(init_start)})


def _in_worker(item: object) -> object:
    if _work is None:
        msg = "worker started without its work"
        raise RuntimeError(msg)
    start = time.perf_counter()
    token = _WORKER_AUDIT_ACTIVE.set(True)
    try:
        result = _work(item)
    finally:
        _WORKER_AUDIT_ACTIVE.reset(token)
    log.debug("finished worker item", extra={"pid": os.getpid(), "item_type": type(item).__name__, "ms": logs.ms_since(start)})
    return result
