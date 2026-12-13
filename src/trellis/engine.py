"""A run's worker processes: one pool, started on first use and kept for the run, and one process of its own for work
tried again alone after a worker died.

Workers only compute. The parent loads the data, ships the fixed worker context once to each worker process through the
`ProcessPoolExecutor` initializer, submits pieces of work, and writes the outputs. Workers hold no connections and block
socket and subprocess I/O via `auditing_no_io`. `Workers` isolates the `ProcessPoolExecutor` lifecycle (`submit`,
`renew`, `alone`, `close`), while `trellis.solving` schedules what work runs and when.
"""

import logging
import multiprocessing
import os
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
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
        if isinstance(size, bool) or not isinstance(size, int) or size < 1:
            msg = f"Workers size must be an int >= 1, got {size!r}"
            raise ValueError(msg)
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
        """Drop a pool a worker died in, waiting for surviving workers to exit so RAM is released before spawning new
        ones; the next `submit` starts another."""
        if self._pool is not None:
            pool, self._pool = self._pool, None
            pool.shutdown(wait=True, cancel_futures=True)

    def alone(self, item: I) -> R:
        """`work(state, item)` alone, in a process of its own, as for work lost when a worker died beside others. A death
        here raises `BrokenProcessPool`: the work kills its process by itself."""
        if self._solo is None:
            self._solo = self._start(1)
        try:
            return cast("R", self._solo.submit(_in_worker, item).result())
        except BrokenProcessPool:
            solo, self._solo = self._solo, None
            solo.shutdown(wait=True, cancel_futures=True)
            raise

    def close(self, *, stop: bool = False) -> None:
        """End the workers once their work is done, or, with `stop`, at once."""
        pool, solo = self._pool, self._solo
        self._pool = self._solo = None
        had_pool = pool is not None or solo is not None
        start = time.perf_counter()
        try:
            try:
                if pool is not None:
                    if stop:
                        pool.terminate_workers()
                    pool.shutdown(wait=True, cancel_futures=True)
            finally:
                if solo is not None:
                    if stop:
                        solo.terminate_workers()
                    solo.shutdown(wait=True, cancel_futures=True)
        finally:
            if self._unset:
                os.environ.pop(BLAS_THREADS, None)
                self._unset = False
        if had_pool:
            log.info("closed worker pool", extra={"workers": self.size, "stop": stop, "ms": logs.ms_since(start)})

    def _start(self, size: int) -> ProcessPoolExecutor:
        # `ProcessPoolExecutor` ships `self._work` (with the fixed worker context) once per spawned worker via `initializer`.
        start = time.perf_counter()
        spawned_at = time.monotonic()
        if BLAS_THREADS not in os.environ:
            os.environ[BLAS_THREADS] = "1"
            self._unset = True
        pool = ProcessPoolExecutor(size, mp_context=_PROCESSES, initializer=_start_worker, initargs=(self._work, logs.bound(), logs.included(), _parent_log_env(), spawned_at))
        log.info("started worker pool", extra={"workers": size, "ms": logs.ms_since(start)})
        return pool


LOG_PREFIX = "TRELLIS_LOG_"
"""`TRELLIS_LOG_LEVEL` and `TRELLIS_LOG_FORMAT` (`json` or `text`; unset: text at a terminal, JSON otherwise)."""


def setup_logs(*, environ: Mapping[str, str] | None = None) -> None:
    """Logging for this process, the parent's or a worker's: `trellis`'s and `fi_core`'s loggers at the configured level."""
    logs.setup(env_prefix=LOG_PREFIX, packages=("trellis",), environ=environ)


def _parent_log_env() -> dict[str, str] | None:
    """Capture the parent process's active log level and format so spawned workers inherit `.env` log settings."""
    root_handlers = logging.getLogger().handlers
    if not root_handlers:
        return None
    formatter = root_handlers[0].formatter
    if not isinstance(formatter, logs.JsonFormatter | logs.TextFormatter):
        return None
    level_name = logging.getLevelName(logging.getLogger("fi_core").level)
    if level_name not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        return None
    return {f"{LOG_PREFIX}LEVEL": level_name, f"{LOG_PREFIX}FORMAT": "json" if isinstance(formatter, logs.JsonFormatter) else "text"}


_work: Callable[..., object] | None = None  # this worker process's work, with the run's state, set once by the initializer
_WORKER_BLOCKED_EVENTS: frozenset[str] = frozenset(
    {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.bind", "socket.sendmsg", "subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.exec"}
)
_WORKER_AUDIT_ACTIVE: ContextVar[bool] = ContextVar("trellis_worker_audit", default=False)
_WORKER_HOOK_LOCK = threading.Lock()
_WORKER_HOOK_INSTALLED = False


def _worker_audit_hook(event: str, args: tuple[object, ...]) -> None:
    if event in _WORKER_BLOCKED_EVENTS and _WORKER_AUDIT_ACTIVE.get():
        detail = f" ({args[0]!r})" if args else ""
        msg = f"model code attempted blocked I/O event {event}{detail}: model hooks must not open sockets or spawn processes"
        raise ContractError(msg)


@contextmanager
def auditing_no_io(*, active: bool = True) -> Generator[None]:
    """Block network sockets and subprocess creation via `sys.addaudithook` in the current thread for the duration of
    the block, enforcing no-I/O in both worker processes and parent-process model hooks without affecting background
    threads (such as snapshot saving). Pass `active=False` around framework-owned pool operations (`PoolRunner`)."""
    global _WORKER_HOOK_INSTALLED  # noqa: PLW0603 -- CPython audit hooks cannot be uninstalled; register once per process
    if active:
        with _WORKER_HOOK_LOCK:
            if not _WORKER_HOOK_INSTALLED:
                sys.addaudithook(_worker_audit_hook)
                _WORKER_HOOK_INSTALLED = True
    token = _WORKER_AUDIT_ACTIVE.set(active)
    try:
        yield
    finally:
        _WORKER_AUDIT_ACTIVE.reset(token)


def _start_worker(work: Callable[..., object], fields: dict[str, object], packages: list[str], log_env: Mapping[str, str] | None, spawned_at: float) -> None:
    global _work  # noqa: PLW0603 -- the ProcessPoolExecutor initializer pattern: one copy per worker, not per task
    init_start = time.perf_counter()
    _work = work
    setup_logs(environ=log_env)  # a spawned worker starts without the parent's logging; inherit resolved level/format or TRELLIS_LOG_*
    logs.bind(**fields)  # nor its bound fields, such as the run's id
    for package in packages:
        logs.include(package)
    log.debug("worker ready", extra={"pid": os.getpid(), "startup_ms": round((time.monotonic() - spawned_at) * 1000, 1), "init_ms": logs.ms_since(init_start)})


def _in_worker(item: object) -> object:
    if _work is None:
        msg = "worker started without its work"
        raise RuntimeError(msg)
    start = time.perf_counter()
    with auditing_no_io():
        result = _work(item)
    log.debug("finished worker item", extra={"pid": os.getpid(), "item_type": type(item).__name__, "ms": logs.ms_since(start)})
    return result
