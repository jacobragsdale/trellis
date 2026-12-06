"""Rendering a run's outputs into its snapshot, and delivering them. Every run renders every output into `outputs/`, as
files, and nothing is sent by rendering:

    outputs/NAME.parquet     a frame
    outputs/NAME.xlsx        a workbook
    outputs/NAME.json        JSON, or a message, whose attachments are in outputs/NAME/
    outputs/status.json      per output: its state, kind, file, destination, when, and any error

`trellis run` delivers each output whose destination the environment defines, and `trellis publish` delivers what has
not been delivered: what is `rendered` or `failed`, and what it is told to send `again`. A delivered output is never
sent twice otherwise. A run from Python renders and never delivers. One output's failure stops no other."""

import io
import json
import logging
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from datetime import date, datetime
from typing import Literal

import pandas as pd
from pydantic import AwareDatetime, TypeAdapter

from trellis import logs
from trellis.destinations import Artifact, excel_bytes, open_destination
from trellis.outputs import Excel, Kind, Message, Outputs, kind_of
from trellis.schema import Model
from trellis.sources.environments import Environment
from trellis.storage import Root

log = logging.getLogger(__name__)
type State = Literal["rendered", "delivering", "delivered", "failed", "skipped"]


class OutputStatus(Model):
    """One output's state, as `outputs/status.json` records it."""

    state: State
    """`rendered`: its file is saved, and it has not been delivered. `delivered`: sent to its destination. `failed`: it
    could not render or deliver, as `error` says. `skipped`: the environment defines no such destination."""
    destination: str
    at: AwareDatetime
    """When it reached this state."""
    kind: Kind | None = None
    """What it rendered; null when it could not render."""
    file: str | None = None
    """Its rendered file, in `outputs/`; null when it could not render."""
    error: str | None = None


_STATUSES = TypeAdapter(dict[str, OutputStatus])


def render(outputs: type[Outputs], run: object, folder: Root, *, clock: Callable[[], datetime] = logs.utc_now) -> dict[str, OutputStatus]:
    """Render each of `outputs` from `run`, a `trellis.Run`, into `folder/outputs/`, and write `status.json`. An output that
    fails to render is `failed`, and the rest still render."""
    statuses: dict[str, OutputStatus] = {}
    for name, output in outputs.declared().items():
        try:
            value = output.render(run)
            kind = kind_of(value)
            file = _write(folder / "outputs", name, value)
            statuses[name] = OutputStatus(state="rendered", destination=output.to, at=clock(), kind=kind, file=file)
        except Exception as error:
            log.exception("could not render output %s", name)
            statuses[name] = OutputStatus(state="failed", destination=output.to, at=clock(), error=f"could not render: {type(error).__name__}: {error}")
    if statuses:
        write_statuses(folder, statuses)
    return statuses


def _write(outputs: Root, name: str, value: object) -> str:
    """The value's file, as its kind says, and a message's attachments beside it; returns the file's name."""
    match value:
        case Excel(sheets=sheets):
            (outputs / f"{name}.xlsx").write_bytes(excel_bytes(sheets))
            return f"{name}.xlsx"
        case Message(subject=subject, body=body, attachments=attachments):
            for file, attachment in attachments.items():
                (outputs / name / file).write_bytes(_attachment(file, attachment))
            (outputs / f"{name}.json").write_bytes(json.dumps({"subject": subject, "body": body, "attachments": list(attachments)}, indent=2).encode())
            return f"{name}.json"
        case dict() | list():
            (outputs / f"{name}.json").write_bytes(json.dumps(value, indent=2, default=str).encode())
            return f"{name}.json"
        case _:
            (outputs / f"{name}.parquet").write_frame(value)  # ty: ignore[invalid-argument-type] -- kind_of checked it is a frame
            return f"{name}.parquet"


def _attachment(file: str, value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode()
    if isinstance(value, Excel):
        return excel_bytes(value.sheets)
    if isinstance(value, pd.DataFrame):
        if file.endswith(".xlsx"):
            return excel_bytes({"Sheet1": value})
        buffer = io.BytesIO()
        if file.endswith(".parquet"):
            value.to_parquet(buffer, index=False)
        elif file.endswith(".csv"):
            value.to_csv(buffer, index=False)
        else:
            msg = f"attachment {file}: a frame is attached as .csv, .parquet or .xlsx"
            raise ValueError(msg)
        return buffer.getvalue()
    msg = f"attachment {file} is a {type(value).__name__}: a message attaches a frame, a trellis.Excel, bytes or text"
    raise TypeError(msg)


def read_statuses(folder: Root) -> dict[str, OutputStatus]:
    """A run's outputs' states; none for a run that rendered none."""
    file = folder / "outputs" / "status.json"
    return _STATUSES.validate_json(file.read_bytes()) if file.exists() else {}


def write_statuses(folder: Root, statuses: Mapping[str, OutputStatus]) -> None:
    (folder / "outputs" / "status.json").write_bytes(_STATUSES.dump_json(dict(statuses), indent=2))


def deliver(
    folder: Root, environment: Environment | None, *, only: AbstractSet[str] | None = None, again: AbstractSet[str] = frozenset(), clock: Callable[[], datetime] = logs.utc_now
) -> dict[str, OutputStatus]:
    """Deliver the run's outputs that are `rendered` or `failed`, and those `again` names whatever their state, of
    `only` where given, each to its destination as the environment defines it; one the environment does not define is
    `skipped`. `status.json` is written after each, so a crash never sends one twice."""
    statuses = read_statuses(folder)
    if unknown := sorted((set(only or ()) | set(again)) - set(statuses)):
        msg = f"the run has no outputs {unknown}: it has {sorted(statuses) or 'none'}"
        raise LookupError(msg)
    info = json.loads((folder / "run.json").read_bytes())
    for name, status in statuses.items():
        if (only is not None and name not in only) or (status.state not in ("rendered", "failed") and name not in again):
            continue
        statuses[name] = status.model_copy(update={"state": "delivering", "at": clock(), "error": None})
        write_statuses(folder, statuses)
        statuses[name] = _deliver_one(folder, name, status, info, environment, clock=clock)
        write_statuses(folder, statuses)
    return statuses


def _deliver_one(folder: Root, name: str, status: OutputStatus, info: Mapping[str, object], environment: Environment | None, *, clock: Callable[[], datetime]) -> OutputStatus:
    if status.file is None or status.kind is None:
        return status.model_copy(update={"state": "failed", "at": clock(), "error": f"it did not render: {status.error}; replay the run to render it again"})
    definition = environment.destinations.get(status.destination) if environment else None
    if definition is None:
        where = f"environment {environment.name}" if environment else "no environment"
        log.info("skipped output %s: %s defines no destination %s", name, where, status.destination)
        return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
    outputs = folder / "outputs"
    attachments = {file.name: file for file in (outputs / name).children()} if status.kind == "message" else {}
    artifact = Artifact(name, status.kind, outputs / status.file, str(info["run_id"]), _date(info["as_of_date"]), info, attachments)
    where = f"{environment.file} [environments.{environment.name}.destinations.{status.destination}]" if environment else status.destination
    try:
        with logs.timed(log, "delivered", output=name, destination=status.destination), open_destination(definition, where=where) as destination:
            destination.deliver(artifact)
    except Exception as error:
        log.exception("could not deliver output %s to %s", name, status.destination)
        return status.model_copy(update={"state": "failed", "at": clock(), "error": f"could not deliver: {type(error).__name__}: {error}"})
    return status.model_copy(update={"state": "delivered", "at": clock(), "error": None})


def _date(value: object) -> date:
    return date.fromisoformat(str(value))


def failed(statuses: Mapping[str, OutputStatus]) -> list[str]:
    """The outputs that failed to render or deliver."""
    return [name for name, status in statuses.items() if status.state == "failed"]
