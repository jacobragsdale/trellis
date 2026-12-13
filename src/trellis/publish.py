"""Rendering a run's outputs into its snapshot, and delivering them. Every run renders every output into `outputs/`, as
files, and nothing is sent by rendering:

    outputs/NAME.parquet     a frame
    outputs/NAME.xlsx        a workbook
    outputs/NAME.json        JSON, or a message, whose attachments are in outputs/NAME/
    outputs/status.json      per output: its state, kind, file, destination, when, and any error

`trellis run --publish` delivers non-`reviewed` outputs to the destinations the environment defines for them, and
`trellis publish` delivers what has not been delivered: what is `rendered` or `failed`, and what it is told to send
`again`. A delivered output is never sent twice otherwise, and one left `delivering`, which began and is not known to
have arrived, is never sent again blind: whether it arrived is for someone to check (`unresolved`). One process delivers
a run's outputs at a time, as `publish.lock` in the run's folder says. An output declared `when="any_accepted"`, the
default, stays `rendered` when the run accepted no portfolio unless explicitly forced via `again`. An environment that
does not define an output's destination fails its delivery; one that defines it as `kind = "noop"` skips it. A run from
Python renders and never delivers. One output's failure stops no other."""

import hashlib
import io
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import date, datetime

import pandas as pd
import pyarrow as pa
from fi_core import logs
from fi_core.environments import Environment, NoopDestination
from fi_core.storage import Root, held

from trellis.contract import Datasets, Results
from trellis.destinations import Artifact, Destination, Preparable, TableValidationError, open_destination, resend_safe
from trellis.outputs import Excel, Message, Outputs, kind_of
from trellis.snapshots import BlotterProvenance, OutputStatus, RunInfo, State, read_frame, read_info, read_statuses, save_solved, write_frame, write_statuses
from trellis.solving import Outcome

log = logging.getLogger(__name__)

__all__ = ["OutputStatus", "State", "accepted", "assemble_blotter", "deliver", "excel_bytes", "failed", "read_statuses", "render", "unresolved", "write_statuses"]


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
            (outputs / f"{name}.json").write_bytes(json.dumps({"subject": subject, "body": body, "attachments": list(attachments)}, indent=2, allow_nan=False).encode())
            return f"{name}.json"
        case dict() | list():
            (outputs / f"{name}.json").write_bytes(json.dumps(value, indent=2, default=str, allow_nan=False).encode())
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


def accepted(folder: Root) -> int:
    """How many portfolios the run accepted."""
    portfolios = read_frame(folder / "portfolios.parquet")
    return int((portfolios["status"] == "accepted").sum())


def deliver(
    folder: Root,
    environment: Environment | None,
    *,
    only: AbstractSet[str] | None = None,
    again: AbstractSet[str] = frozenset(),
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] = logs.utc_now,
) -> dict[str, OutputStatus]:
    """Deliver the run's outputs that are `rendered` or `failed`, and those `again` names whatever their state, of
    `only` where given, each to its destination as the environment defines it. Without an environment, each is
    `skipped`; an output declared `any_accepted` of a run that accepted no portfolio is left `rendered` unless named in
    `again`. `status.json` is written before and after each, so a crash never sends one twice blind, and read while
    holding the run's `publish.lock`, so two processes never send one each: the second raises `FileExistsError` naming
    the first."""
    with held(folder / "publish.lock"):
        statuses = read_statuses(folder)
        if unknown := sorted((set(only or ()) | set(again)) - set(statuses)):
            msg = f"the run has no outputs {unknown}: it has {sorted(statuses) or 'none'}"
            raise LookupError(msg)
        run_info = read_info(folder)
        candidates = [name for name, status in statuses.items() if (only is None or name in only) and (status.state in ("rendered", "failed") or name in again)]
        if reviewed_candidates := [name for name in candidates if statuses[name].reviewed]:
            _verify_blotter(folder, run_info, statuses, reviewed_candidates)
        raw_info = run_info.model_dump(mode="json")
        info: dict[str, object] = {str(key): value for key, value in raw_info.items()}
        none_accepted = (folder / "portfolios.parquet").exists() and accepted(folder) == 0
        for name in candidates:
            status = statuses[name]
            if status.file is None or status.kind is None:
                log.warning("not delivering output %s: it did not render (%s); replay the run to render it again", name, status.error)
                continue
            if none_accepted and status.when == "any_accepted" and name not in again:
                log.warning("not delivering output %s: the run accepted no portfolio, and it is delivered only when one is", name)
                continue
            status = status.model_copy(update={"failed_before_send": False})
            statuses[name] = status.model_copy(update={"state": "delivering", "at": clock(), "error": None})
            write_statuses(folder, statuses)
            statuses[name] = _deliver_one(folder, name, status, info, environment, environ=environ, clock=clock)
            write_statuses(folder, statuses)
        return statuses


def _deliver_one(
    folder: Root, name: str, status: OutputStatus, info: Mapping[str, object], environment: Environment | None, *, environ: Mapping[str, str] | None = None, clock: Callable[[], datetime]
) -> OutputStatus:
    if status.file is None or status.kind is None:
        return status
    if environment is None:
        log.info("skipped output %s: no environment is set, so it has no destination", name)
        return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
    outputs = folder / "outputs"
    attachments = {file.name: file for file in (outputs / name).children()} if status.kind == "message" else {}
    artifact = Artifact(name, status.kind, outputs / status.file, str(info["run_id"]), _date(info["as_of_date"]), info, attachments)
    opened: Destination | None = None
    send_started = False
    try:
        with logs.timed(log, "delivered", output=name, destination=status.destination), open_destination(environment, status.destination, environ=environ) as destination:
            if isinstance(destination, NoopDestination):
                log.info("skipped output %s: %s delivers nothing to %s", name, environment.name, status.destination)
                return status.model_copy(update={"state": "skipped", "at": clock(), "error": None})
            opened = destination
            if isinstance(destination, Preparable):
                prepared = destination.prepare(artifact)
                send_started = True
                destination.send(prepared)
            else:
                send_started = True
                destination.deliver(artifact)
    except Exception as error:
        log.exception("could not deliver output %s to %s", name, status.destination)
        before_send = not send_started or isinstance(error, TableValidationError)
        state: State = "failed" if before_send or opened is None or resend_safe(opened) else "delivering"  # it may have arrived: someone checks
        if status.state == "delivering" and before_send:
            return status  # a failed attempt to resend does not resolve the original uncertainty
        return status.model_copy(update={"state": state, "failed_before_send": before_send, "at": clock(), "error": f"could not deliver: {type(error).__name__}: {error}"})
    return status.model_copy(update={"state": "delivered", "at": clock(), "error": None})


def _verify_blotter(folder: Root, run_info: RunInfo, statuses: Mapping[str, OutputStatus], reviewed_candidates: Sequence[str]) -> None:
    """Verify blotter provenance fields and recompute the SHA-256 content hash over persisted artifacts."""
    blotter = run_info.blotter
    if blotter is None:
        names = ", ".join(repr(name) for name in reviewed_candidates)
        msg = f"output(s) {names} are declared reviewed=True and cannot be published from an unapproved run ({run_info.run_id}): assemble an approved blotter first"
        raise PermissionError(msg)
    if blotter.blotter_id != run_info.run_id:
        msg = f"invalid blotter provenance for run {run_info.run_id!r}: blotter_id {blotter.blotter_id!r} does not match run_id"
        raise PermissionError(msg)
    if not blotter.approver.strip():
        msg = f"invalid blotter provenance for run {run_info.run_id!r}: approver must be non-empty"
        raise PermissionError(msg)
    if not blotter.sources:
        msg = f"invalid blotter provenance for run {run_info.run_id!r}: sources must be non-empty"
        raise PermissionError(msg)
    if not blotter.content_hash.strip():
        msg = f"invalid blotter provenance for run {run_info.run_id!r}: content_hash must be non-empty"
        raise PermissionError(msg)
    portfolios_file = folder / "portfolios.parquet"
    if not portfolios_file.exists():
        msg = f"invalid blotter snapshot for run {run_info.run_id!r}: missing portfolios.parquet"
        raise PermissionError(msg)
    portfolios = read_frame(portfolios_file)
    accepted_ids = sorted(str(pid) for pid in portfolios.loc[portfolios["status"] == "accepted", "portfolio_id"])
    if not set(accepted_ids).issubset(blotter.sources):
        msg = f"invalid blotter provenance for run {run_info.run_id!r}: missing sources for accepted portfolios"
        raise PermissionError(msg)
    try:
        expected_hash = _blotter_content_hash(folder, blotter_id=blotter.blotter_id, sources=blotter.sources, overrides_hash=blotter.overrides_hash, accepted_ids=accepted_ids, statuses=statuses)
    except OSError as error:
        msg = f"blotter {run_info.run_id!r} failed content_hash verification: could not read persisted artifact ({error})"
        raise PermissionError(msg) from error
    if blotter.content_hash != expected_hash:
        msg = f"blotter {run_info.run_id!r} failed content_hash verification: artifacts do not match approved provenance"
        raise PermissionError(msg)


def _blotter_content_hash(folder: Root, *, blotter_id: str, sources: Mapping[str, str], overrides_hash: str | None, accepted_ids: Sequence[str], statuses: Mapping[str, OutputStatus]) -> str:
    """SHA-256 over blotter metadata plus every rendered result table and output artifact byte."""
    digest = hashlib.sha256()
    header = json.dumps({"blotter_id": blotter_id, "sources": dict(sorted(sources.items())), "overrides_hash": overrides_hash, "portfolios": list(accepted_ids)}, sort_keys=True, separators=(",", ":"))
    digest.update(header.encode("utf-8"))
    results_dir = folder / "results"
    if results_dir.is_dir():
        for file in sorted(results_dir.children(), key=lambda item: item.name):
            if file.name.endswith(".parquet"):
                digest.update(f"\0results/{file.name}\0".encode())
                digest.update(file.read_bytes())
    outputs_dir = folder / "outputs"
    for name in sorted(statuses):
        status = statuses[name]
        if status.file is None:
            continue
        artifact_file = outputs_dir / status.file
        digest.update(f"\0outputs/{status.file}\0".encode())
        digest.update(artifact_file.read_bytes())
        if status.kind == "message" and (attach_dir := outputs_dir / name).is_dir():
            for attachment in sorted(attach_dir.children(), key=lambda item: item.name):
                digest.update(f"\0outputs/{name}/{attachment.name}\0".encode())
                digest.update(attachment.read_bytes())
    return digest.hexdigest()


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
    if not blotter_id.strip():
        msg = "blotter_id must be non-empty"
        raise ValueError(msg)
    if not approver.strip():
        msg = "approver must be non-empty"
        raise ValueError(msg)
    if not sources:
        msg = "sources must be non-empty"
        raise ValueError(msg)
    folder = root / blotter_id
    if (folder / "run.json").exists():
        msg = f"blotter {blotter_id!r} already exists at {folder.location}: blotters are immutable"
        raise FileExistsError(msg)
    now = clock()
    accepted_ids = sorted(o.portfolio_id for o in outcomes if o.accepted)
    if not set(accepted_ids).issubset(sources):
        msg = "missing sources for accepted portfolios"
        raise ValueError(msg)
    sorted_sources = dict(sorted(sources.items()))
    provisional_provenance = BlotterProvenance(blotter_id=blotter_id, approver=approver, approved_at=now, content_hash="", sources=sorted_sources, overrides_hash=overrides_hash)
    provisional_info = base_info.model_copy(
        update={"run_id": blotter_id, "state": "solved", "state_contract_version": None, "portfolios": [o.portfolio_id for o in outcomes], "finished_at": now, "blotter": provisional_provenance}
    )
    save_solved(folder, provisional_info, results, outcomes, write_info=False)
    run_obj = run_builder(blotter_id, provisional_info, data, results, outcomes)
    statuses = render(outputs, run_obj, folder, clock=clock)
    content_hash = _blotter_content_hash(folder, blotter_id=blotter_id, sources=sorted_sources, overrides_hash=overrides_hash, accepted_ids=accepted_ids, statuses=statuses)
    provenance = provisional_provenance.model_copy(update={"content_hash": content_hash})
    blotter_info = provisional_info.model_copy(update={"blotter": provenance})
    (folder / "run.json").write_bytes(blotter_info.model_dump_json(indent=2).encode())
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


def _has_tz(dtype: object) -> bool:
    if isinstance(dtype, pd.DatetimeTZDtype):
        return True
    return isinstance(dtype, pd.ArrowDtype) and bool(pa.types.is_timestamp(dtype.pyarrow_dtype)) and getattr(dtype.pyarrow_dtype, "tz", None) is not None


def excel_bytes(sheets: Mapping[str, pd.DataFrame]) -> bytes:
    """A workbook of `sheets`, through openpyxl. Excel has no timezones, so a time is written as UTC, without one."""
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for sheet, frame in sheets.items():
            tz_cols = [column for column in frame.columns if _has_tz(frame[column].dtype)]
            if tz_cols:
                naive = frame.copy()
                for column in tz_cols:
                    naive[column] = naive[column].dt.tz_convert("UTC").dt.tz_localize(None)
                naive.to_excel(writer, sheet_name=sheet, index=False)
            else:
                frame.to_excel(writer, sheet_name=sheet, index=False)
    return buffer.getvalue()
