"""Rendering a run's outputs into its snapshot, and delivering them. Every run renders every output into `outputs/`, as
files, and nothing is sent by rendering:

    outputs/NAME.parquet     a frame
    outputs/NAME.xlsx        a workbook
    outputs/NAME.json        JSON, or a message, whose attachments are in outputs/NAME/
    outputs/status.json      per output: its state, kind, file, destination, when, and any error

`trellis run` delivers each output to the destination the environment defines for it, and `trellis publish` delivers
what has not been delivered: what is `rendered` or `failed`, and what it is told to send `again`. A delivered output is
never sent twice otherwise, and one left `delivering`, which began and is not known to have arrived, is never sent again
blind: whether it arrived is for someone to check (`unresolved`). One process delivers a run's outputs at a time, as
`publish.lock` in the run's folder says. An output declared `when="any_accepted"`, the default, stays `rendered`
when the run accepted no portfolio. An environment that does not define an output's destination fails its delivery;
one that defines it as `kind = "noop"` skips it. A run from Python renders and never delivers. One output's failure
stops no other."""

import hashlib
import io
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import date, datetime
from typing import Literal

import pandas as pd
from fi_core import logs
from fi_core.environments import Environment, NoopDestination
from fi_core.storage import Root, held
from pydantic import AwareDatetime, TypeAdapter

from trellis.contract import Datasets, Results
from trellis.deciding import Outcome
from trellis.destinations import Artifact, Destination, open_destination, resend_safe
from trellis.outputs import Excel, Kind, Message, Outputs, When, kind_of
from trellis.schema import Model
from trellis.snapshots import BlotterProvenance, RunInfo, read_frame, save_decided, write_frame

log = logging.getLogger(__name__)
type State = Literal["rendered", "delivering", "delivered", "failed", "skipped"]


class OutputStatus(Model):
    """One output's state, as `outputs/status.json` records it."""

    state: State
    """`rendered`: its file is saved, and it has not been delivered. `delivering`: a delivery began, and is not known to
    have arrived: the process died during it, or it raised part way to a destination that sending it again is not safe
    for, as `error` says. `delivered`: sent to its destination. `failed`: it could not render, or its delivery raised
    before anything was sent or to a destination that may be sent it again, as `error` says. `skipped`: the environment delivers it nowhere, by `kind = "noop"`, or there is no environment."""
    destination: str
    when: When = "any_accepted"
    """Which runs deliver it, as its `Output` says."""
    reviewed: bool = False
    """True when the output requires blotter approval provenance before delivery."""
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
        start = time.perf_counter()
        try:
            value = output.render(run)
            render_ms = logs.ms_since(start)
            kind = kind_of(value)
            write_start = time.perf_counter()
            file = _write(folder / "outputs", name, value)
            write_ms = logs.ms_since(write_start)
            log.debug("rendered output %s", name, extra={"kind": kind, "render_ms": render_ms, "write_ms": write_ms, "ms": logs.ms_since(start)})
            statuses[name] = OutputStatus(state="rendered", destination=output.to, when=output.when, reviewed=output.reviewed, at=clock(), kind=kind, file=file)
        except Exception as error:
            log.exception("could not render output %s", name)
            statuses[name] = OutputStatus(state="failed", destination=output.to, when=output.when, reviewed=output.reviewed, at=clock(), error=f"could not render: {type(error).__name__}: {error}")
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
            write_frame(outputs / f"{name}.parquet", value)  # ty: ignore[invalid-argument-type] -- kind_of checked it is a frame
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


def accepted(folder: Root) -> int:
    """How many portfolios the run accepted."""
    portfolios = read_frame(folder / "portfolios.parquet")
    return int((portfolios["status"] == "accepted").sum())


def deliver(
    folder: Root, environment: Environment | None, *, only: AbstractSet[str] | None = None, again: AbstractSet[str] = frozenset(), clock: Callable[[], datetime] = logs.utc_now
) -> dict[str, OutputStatus]:
    """Deliver the run's outputs that are `rendered` or `failed`, and those `again` names whatever their state, of
    `only` where given, each to its destination as the environment defines it. Without an environment, each is
    `skipped`; an output declared `any_accepted` of a run that accepted no portfolio is left `rendered`. `status.json`
    is written before and after each, so a crash never sends one twice blind, and read while holding the run's
    `publish.lock`, so two processes never send one each: the second raises `FileExistsError` naming the first."""
    with held(folder / "publish.lock"):
        statuses = read_statuses(folder)
        if unknown := sorted((set(only or ()) | set(again)) - set(statuses)):
            msg = f"the run has no outputs {unknown}: it has {sorted(statuses) or 'none'}"
            raise LookupError(msg)
        info = json.loads((folder / "run.json").read_bytes())
        has_blotter = info.get("blotter") is not None
        none_accepted = (folder / "portfolios.parquet").exists() and accepted(folder) == 0
        for name, status in statuses.items():
            if (only is not None and name not in only) or (status.state not in ("rendered", "failed") and name not in again):
                continue
            if status.reviewed and not has_blotter:
                msg = f"output {name!r} is declared reviewed=True and cannot be published from an unapproved run ({info.get('run_id')}): assemble an approved blotter first"
                raise PermissionError(msg)
            if none_accepted and status.when == "any_accepted":
                log.warning("not delivering output %s: the run accepted no portfolio, and it is delivered only when one is", name)
                continue
            statuses[name] = status.model_copy(update={"state": "delivering", "at": clock(), "error": None})
            write_statuses(folder, statuses)
            statuses[name] = _deliver_one(folder, name, status, info, environment, clock=clock)
            write_statuses(folder, statuses)
        return statuses


def _deliver_one(folder: Root, name: str, status: OutputStatus, info: Mapping[str, object], environment: Environment | None, *, clock: Callable[[], datetime]) -> OutputStatus:
    if status.file is None or status.kind is None:
        return status.model_copy(update={"state": "failed", "at": clock(), "error": f"it did not render: {status.error}; replay the run to render it again"})
    if environment is None:
        log.info("skipped output %s: no environment is set, so it has no destination", name)
        return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
    outputs = folder / "outputs"
    attachments = {file.name: file for file in (outputs / name).children()} if status.kind == "message" else {}
    artifact = Artifact(name, status.kind, outputs / status.file, str(info["run_id"]), _date(info["as_of_date"]), info, attachments)
    opened: Destination | None = None
    try:
        with logs.timed(log, "delivered", output=name, destination=status.destination), open_destination(environment, status.destination) as destination:
            if isinstance(destination, NoopDestination):
                log.info("skipped output %s: %s delivers nothing to %s", name, environment.name, status.destination)
                return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
            opened = destination
            destination.deliver(artifact)
    except Exception as error:
        log.exception("could not deliver output %s to %s", name, status.destination)
        state = "failed" if opened is None or resend_safe(opened) else "delivering"  # it may have arrived: someone checks
        return status.model_copy(update={"state": state, "at": clock(), "error": f"could not deliver: {type(error).__name__}: {error}"})
    return status.model_copy(update={"state": "delivered", "at": clock(), "error": None})


def assemble_blotter(
    root: Root,
    *,
    blotter_id: str,
    base_info: RunInfo,
    approver: str,
    sources: Mapping[str, str],
    outcomes: Sequence[Outcome],
    data: Datasets,
    results: type[Results],
    outputs: type[Outputs],
    run_builder: Callable[[str, RunInfo, Datasets, type[Results], Sequence[Outcome]], object],
    overrides_hash: str | None = None,
    clock: Callable[[], datetime] = logs.utc_now,
) -> tuple[Root, dict[str, OutputStatus]]:
    """Assemble an approved batch as an immutable run-shaped folder (`root/BLOTTER_ID/`) with provenance in `run.json`
    and rendered `outputs/`, ready for standard `trellis publish <blotter_id>` delivery."""
    now = clock()
    accepted_ids = sorted(o.portfolio_id for o in outcomes if o.accepted)
    digest_payload = json.dumps(
        {"blotter_id": blotter_id, "sources": dict(sorted(sources.items())), "overrides_hash": overrides_hash, "portfolios": accepted_ids}, sort_keys=True, separators=(",", ":")
    )
    content_hash = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()
    provenance = BlotterProvenance(blotter_id=blotter_id, approver=approver, approved_at=now, content_hash=content_hash, sources=dict(sorted(sources.items())), overrides_hash=overrides_hash)
    blotter_info = base_info.model_copy(update={"run_id": blotter_id, "state": "decided", "portfolios": [o.portfolio_id for o in outcomes], "finished_at": now, "blotter": provenance})
    folder = root / blotter_id
    save_decided(folder, blotter_info, results, outcomes)
    run_obj = run_builder(blotter_id, blotter_info, data, results, outcomes)
    statuses = render(outputs, run_obj, folder, clock=clock)
    return folder, statuses


def _date(value: object) -> date:
    return date.fromisoformat(str(value))


def failed(statuses: Mapping[str, OutputStatus]) -> list[str]:
    """The outputs that failed to render or deliver."""
    return [name for name, status in statuses.items() if status.state == "failed"]


def unresolved(statuses: Mapping[str, OutputStatus]) -> list[str]:
    """The outputs not known to be delivered that should be: `failed`, and `delivering`, which a process that died left
    so, and which may or may not have arrived."""
    return [name for name, status in statuses.items() if status.state in {"failed", "delivering"}]


def excel_bytes(sheets: Mapping[str, pd.DataFrame]) -> bytes:
    """A workbook of `sheets`, through openpyxl. Excel has no timezones, so a time is written as UTC, without one."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for sheet, frame in sheets.items():
            naive = frame.copy()
            for column in naive.columns:
                if isinstance(naive[column].dtype, pd.DatetimeTZDtype):
                    naive[column] = naive[column].dt.tz_convert("UTC").dt.tz_localize(None)
            naive.to_excel(writer, sheet_name=sheet, index=False)
    return buffer.getvalue()
