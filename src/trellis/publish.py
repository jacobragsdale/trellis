"""Rendering a run's outputs into its snapshot, and delivering them to folders. Every run renders every output into
`outputs/`, as files, and nothing is sent by rendering:

    outputs/NAME.parquet     a frame (NAME.csv with suffix="csv")
    outputs/NAME.json        JSON
    outputs/NAME.txt         text, and NAME.bin bytes
    outputs/status.json      per output: its state, kind, file, destination, when, and any error

`trellis run --publish` delivers each output that rendered to the destination the environment defines for it, in the
environments file's `destinations`:

    [environments.prod.destinations.targets_file]
    kind = "file"
    root = "abfs://outputs@contoso.dfs.core.windows.net/targets"   # each output as {as_of_date}/{name}-{run_id}.EXT

- `file` with `root`: the rendered file written under it, as `{as_of_date}/{name}-{run_id}.EXT`; or with `path`, to
  that path or URL, which may hold `{run_id}`, `{as_of_date}` and `{name}`. Writing a file twice writes the same bytes,
  so an output that failed is simply delivered again.
- `noop`: nothing; the output is `skipped` on purpose, as an environment that does not deliver it says.

An output declared `when="any_accepted"`, the default, is not delivered by a run that accepted no portfolio. An
environment that does not define an output's destination fails its delivery. A run from Python renders and never
delivers. One output's failure stops no other. Used in the parent process alone."""

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import cast

import pandas as pd
from fi_core import logs
from fi_core.environments import Environment, NoopDestination, open_destination, substitute
from fi_core.storage import Root

from trellis.outputs import Outputs, kind_of
from trellis.snapshots import OutputStatus, read_frame, read_info, read_statuses, write_frame, write_statuses

log = logging.getLogger(__name__)

__all__ = ["Artifact", "OutputStatus", "PathDestination", "RootDestination", "deliver", "failed", "read_statuses", "render"]

SUFFIXES: Mapping[str, str] = {"frame": "parquet", "json": "json", "text": "txt", "bytes": "bin"}


def render(outputs: type[Outputs], run: object, folder: Root, *, clock: Callable[[], datetime] = logs.utc_now) -> dict[str, OutputStatus]:
    """Render each of `outputs` from `run`, a `trellis.Run`, into `folder/outputs/`, and write `status.json`. An output that
    fails to render is `failed`, and the rest still render."""
    statuses: dict[str, OutputStatus] = {}
    for name, output in outputs.declared().items():
        start = time.perf_counter()
        try:
            value = output.render(run)
            kind = kind_of(value)
            file = f"{name}.{output.suffix or SUFFIXES[kind]}"
            _write(folder / "outputs" / file, value)
            log.debug("rendered output %s", name, extra={"kind": kind, "ms": logs.ms_since(start)})
            statuses[name] = OutputStatus(state="rendered", destination=output.to, when=output.when, at=clock(), kind=kind, file=file)
        except Exception as error:
            log.exception("could not render output %s", name)
            statuses[name] = OutputStatus(state="failed", destination=output.to, when=output.when, at=clock(), error=f"could not render: {type(error).__name__}: {error}")
    if statuses:
        write_statuses(folder, statuses)
    return statuses


def _write(file: Root, value: object) -> None:
    match value:
        case pd.DataFrame() if file.name.endswith(".csv"):
            file.write_bytes(value.to_csv(index=False).encode())
        case pd.DataFrame():
            write_frame(file, value)
        case dict() | list():
            file.write_bytes(json.dumps(value, indent=2, default=str, allow_nan=False).encode())
        case str():
            file.write_bytes(value.encode())
        case _:
            file.write_bytes(cast("bytes", value))


@dataclass(frozen=True)
class Artifact:
    """One rendered output, as a destination receives it."""

    name: str
    file: Root
    """The rendered file, in the run's `outputs/`."""
    run_id: str
    as_of_date: date


@dataclass(frozen=True)
class RootDestination:
    """`file` with a `root`: each output under it, as `{as_of_date}/{name}-{run_id}.EXT`."""

    root: Root

    def deliver(self, artifact: Artifact) -> None:
        suffix = artifact.file.name.rpartition(".")[2]
        (self.root / artifact.as_of_date.isoformat() / f"{artifact.name}-{artifact.run_id}.{suffix}").write_bytes(artifact.file.read_bytes())


@dataclass(frozen=True)
class PathDestination:
    """`file` with a `path`: a path or URL, which may hold `{run_id}`, `{as_of_date}` and `{name}`."""

    path: str

    def deliver(self, artifact: Artifact) -> None:
        Root.at(self.path.format(run_id=artifact.run_id, as_of_date=artifact.as_of_date.isoformat(), name=artifact.name)).write_bytes(artifact.file.read_bytes())


type Destination = RootDestination | PathDestination | NoopDestination


def destination(environment: Environment, name: str, *, environ: Mapping[str, str] | None = None) -> Destination:
    """Destination `name`, as the environment defines it, `${VAR}` replaced."""
    definition = environment.destinations.get(name)
    if definition is None:
        msg = f"destination {name!r} is not defined in {environment.file} [environments.{environment.name}.destinations]: define it, or as kind = 'noop' to deliver nothing there"
        raise LookupError(msg)
    where = environment.where("destinations", name)
    kind = definition.get("kind")
    if kind == "file" and "path" in definition:
        path = cast("dict[str, object]", substitute(dict(definition), where=where, environ=environ))["path"]
        if not isinstance(path, str) or not path.strip():
            msg = f"{where}: path must be a non-empty string"
            raise ValueError(msg)
        return PathDestination(path if "://" in path or Path(path).is_absolute() else str(environment.base / path))
    if kind not in ("file", "noop"):
        msg = f"{where}: kind {kind!r} is not a destination trellis delivers to: file or noop"
        raise ValueError(msg)
    with open_destination(environment, name, environ=environ) as opened:
        return opened if isinstance(opened, NoopDestination) else RootDestination(cast("Root", opened))


def deliver(folder: Root, environment: Environment | None, *, environ: Mapping[str, str] | None = None, clock: Callable[[], datetime] = logs.utc_now) -> dict[str, OutputStatus]:
    """Deliver the run's outputs that are `rendered` or `failed`, each to its destination as the environment defines it.
    Without an environment, each is `skipped`; an output declared `any_accepted` of a run that accepted no portfolio is
    left `rendered`. `status.json` is written after each."""
    statuses = read_statuses(folder)
    info = read_info(folder)
    portfolios = read_frame(folder / "portfolios.parquet")
    none_accepted = not (portfolios["status"] == "accepted").any()
    for name, status in statuses.items():
        if status.state not in ("rendered", "failed"):
            continue
        if status.file is None:
            log.warning("not delivering output %s: it did not render (%s); replay the run to render it again", name, status.error)
            continue
        if none_accepted and status.when == "any_accepted":
            log.warning("not delivering output %s: the run accepted no portfolio, and it is delivered only when one is", name)
            continue
        statuses[name] = _deliver_one(Artifact(name, folder / "outputs" / status.file, info.run_id, info.as_of_date), status, environment, environ=environ, clock=clock)
        write_statuses(folder, statuses)
    return statuses


def _deliver_one(artifact: Artifact, status: OutputStatus, environment: Environment | None, *, environ: Mapping[str, str] | None, clock: Callable[[], datetime]) -> OutputStatus:
    if environment is None:
        log.info("skipped output %s: no environment is set, so it has no destination", artifact.name)
        return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
    try:
        with logs.timed(log, "delivered", output=artifact.name, destination=status.destination):
            found = destination(environment, status.destination, environ=environ)
            if isinstance(found, NoopDestination):
                log.info("skipped output %s: %s delivers nothing to %s", artifact.name, environment.name, status.destination)
                return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
            found.deliver(artifact)
    except Exception as error:
        log.exception("could not deliver output %s to %s", artifact.name, status.destination)
        return status.model_copy(update={"state": "failed", "at": clock(), "error": f"could not deliver: {type(error).__name__}: {error}"})
    return status.model_copy(update={"state": "delivered", "at": clock(), "error": None})


def failed(statuses: Mapping[str, OutputStatus]) -> list[str]:
    """The outputs that failed to render or deliver."""
    return [name for name, status in statuses.items() if status.state == "failed"]
