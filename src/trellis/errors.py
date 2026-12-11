"""Failure classes, from `fi_core.errors`, which `trellis` shares with `job-framework`; each carries the
`fi_core.errors.ExitCode` a run that raised it exits with. Pure: model code raises `NotReady` or `InvalidData` from a
dataset's `check` without importing any I/O."""

from fi_core.errors import ContractError, ExitCode, InvalidData, NotReady, PartialPublishError, RunError, SchemaError, Unavailable


class WorkerDiedError(RunError, RuntimeError):
    """A worker process died repeatedly (for example OOM-killed) and could not decide its portfolios."""

    exit_code: ExitCode = ExitCode.ERROR


__all__ = ["ContractError", "InvalidData", "NotReady", "PartialPublishError", "RunError", "SchemaError", "Unavailable", "WorkerDiedError"]
