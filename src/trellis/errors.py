"""Failure classes and exit codes, from `fi_core.errors` and `fi_job_contract.exit_codes`, which `trellis` shares with
`job-framework`. Pure: model code raises `NotReady` or `InvalidData` from a dataset's `check` without importing any I/O."""

from fi_core.errors import ContractError, InvalidData, NotReady, PartialPublishError, RunError, SchemaError, Unavailable
from fi_job_contract.exit_codes import EXIT_ERROR, EXIT_INVALID_DATA, EXIT_NOT_READY, EXIT_OK, EXIT_PARTIAL_PUBLISH, EXIT_PARTIAL_REJECTED, EXIT_UNAVAILABLE, EXIT_USAGE

LoadError = RunError
"""The name `trellis` 0.4 gave `RunError`, the base of every failure with an exit code."""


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
    "ContractError",
    "InvalidData",
    "LoadError",
    "NotReady",
    "PartialPublishError",
    "RunError",
    "SchemaError",
    "Unavailable",
    "WorkerDiedError",
]
