"""The kinds of failure a load can end in, each with its own exit code, so a scheduler can wait on data that is not
ready and alert on the rest. Pure: model code raises `NotReady` from a dataset's `check`."""

import pandas as pd


class LoadError(Exception):
    """A load that failed, of one of the kinds below."""

    exit_code = 70


class NotReady(LoadError):  # noqa: N818 -- named for what a scheduler does about it, as the other two are
    """The data is not there yet: a dataset was empty and may not be, or its `check` says it is not ready, as when a
    feed has not landed. Waiting and running again may succeed."""

    exit_code = 3


class Unavailable(LoadError):  # noqa: N818 -- see NotReady
    """A source failed after its retries, or the load passed its deadline."""

    exit_code = 4


class InvalidData(LoadError, ValueError):  # noqa: N818 -- see NotReady
    """Rows failed validation, or a dataset's `check` raised `ValueError`. `failures` holds every failing row, as text,
    with its `reason`, where there are rows to blame."""

    exit_code = 5

    def __init__(self, message: str, failures: pd.DataFrame | None = None) -> None:
        super().__init__(message)
        self.failures = failures if failures is not None else pd.DataFrame(columns=["reason"])
