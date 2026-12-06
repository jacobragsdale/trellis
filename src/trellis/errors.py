"""Unified failure classes and exit codes shared via `fi_job_contract`.

Pure: model code raises `NotReady` or `InvalidData` from a dataset's `check` without importing any I/O."""

import pandas as pd
from fi_job_contract.exit_codes import EXIT_ERROR, EXIT_INVALID_DATA, EXIT_NOT_READY, EXIT_OK, EXIT_PARTIAL_PUBLISH, EXIT_PARTIAL_REJECTED, EXIT_UNAVAILABLE, EXIT_USAGE


class LoadError(Exception):
    """A load that failed, of one of the kinds below."""

    exit_code: int = EXIT_ERROR


class NotReady(LoadError):  # noqa: N818 -- named for what a scheduler does about it, as the other two are
    """The data is not there yet: a dataset was empty and may not be, or its `check` says it is not ready, as when a
    feed has not landed. Waiting and running again may succeed."""

    exit_code: int = EXIT_NOT_READY


class Unavailable(LoadError):  # noqa: N818 -- see NotReady
    """A source failed after its retries, or the load passed its deadline."""

    exit_code: int = EXIT_UNAVAILABLE


class InvalidData(LoadError, ValueError):  # noqa: N818 -- see NotReady
    """Rows failed validation, or a dataset's `check` raised `ValueError`. `failures` holds every failing row, as text,
    with its `reason`, where there are rows to blame."""

    exit_code: int = EXIT_INVALID_DATA

    def __init__(self, message: str, failures: pd.DataFrame | None = None) -> None:
        super().__init__(message)
        self.failures = failures if failures is not None else pd.DataFrame(columns=["reason"])


class WorkerDiedError(RuntimeError):
    """A worker process died repeatedly (for example OOM-killed) and could not decide its portfolios."""

    exit_code: int = EXIT_ERROR


__all__ = [
    "EXIT_ERROR",
    "EXIT_INVALID_DATA",
    "EXIT_NOT_READY",
    "EXIT_OK",
    "EXIT_PARTIAL_PUBLISH",
    "EXIT_PARTIAL_REJECTED",
    "EXIT_UNAVAILABLE",
    "EXIT_USAGE",
    "InvalidData",
    "LoadError",
    "NotReady",
    "Unavailable",
    "WorkerDiedError",
]
