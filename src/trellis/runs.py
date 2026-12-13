"""Running a model, as the command line and a model's `main.py` (`trellis.api`) both do. `run_model` validates the
params, loads the model's data, solves every portfolio and saves the snapshot; `replay_run` solves a saved run again,
with the code you have now and, if given, other params. Both solve through `solve_all`, which calls the model's
hooks: `prepare_run` once in this process, then the model's `plan`, if it has one; then `prepare_portfolio` and each
step of the plan (`solve` for a portfolio alone and `solve_group` for a group), pipelined across worker processes,
whose results are checked against the model's `Results`. `Run` is what either returns."""

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
from fi_core import logs
from fi_core.data.dataset import Dataset
from fi_core.data.layers import FolderLayer, Layer, Patches, SnapshotLayer, answering
from fi_core.data.loader import DatasetRead, Loaded, Loader, Policy, load_all
from fi_core.data.row import frame as arrow_to_frame
from fi_core.errors import Unavailable
from fi_core.files import FileSource
from fi_core.params import apply_overrides
from fi_core.storage import Root

import trellis
from trellis import models
from trellis.contract import LISTING, Datasets, Params, Results, Tables, declared
from trellis.models import LoadedModel
from trellis.plan import Plan
from trellis.publish import OutputStatus, failed, render
from trellis.snapshots import (
    STATE_CONTRACT_VERSION,
    Code,
    ModelInfo,
    ParamsFile,
    Replayed,
    RunInfo,
    checkout,
    group_frames,
    is_snapshot,
    read_info,
    read_inputs,
    result_frames,
    save_loaded,
    save_solved,
)
from trellis.solving import GroupOutcome, Outcome, Planned, Solved, plan_portfolios, solve_all

log = logging.getLogger(__name__)
NO_LABELS: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True)
class Run[D: Datasets = Datasets]:
    """A run's result: its record, its data, each portfolio's outcome, and the tables its snapshot holds, to look at in a
    debugger. `tables.NAME` is a result table of the accepted portfolios, and `all.NAME` of every solved one.
    `trellis.Run[Data]`, with the model's `Data`, types `run.data.NAME` as the model's datasets, for an output."""

    run_id: str | None
    """None for portfolios solved in memory and not saved."""
    info: RunInfo | None
    data: D
    """The model's data, as loaded: an instance of its `Data`."""
    results: type[Results]
    """The model's `Results`, which declares the tables."""
    outcomes: list[Outcome]
    outputs: Mapping[str, OutputStatus] = field(default_factory=dict)
    """Each output's state: rendered, or failed to render, and then delivered, failed or skipped where delivered."""
    group_outcomes: list[GroupOutcome] = field(default_factory=list)
    """Each group's outcome, in the plan's order; empty for a run whose plan has no group."""
    plan: Plan | None = None
    """How its ready portfolios solved; None for a model that solves each alone, at once, with no `plan`."""
    _precomputed_frames: dict[str, pd.DataFrame] | None = field(default=None, kw_only=True, repr=False, compare=False)

    @property
    def ok(self) -> bool:
        """Every portfolio was accepted."""
        return all(outcome.accepted for outcome in self.outcomes)

    @cached_property
    def _frames(self) -> dict[str, pd.DataFrame]:
        if self._precomputed_frames is not None:
            return self._precomputed_frames
        return result_frames(self.results, self.outcomes)

    @property
    def status(self) -> pd.DataFrame:
        """A row per portfolio: `portfolio_id`, `status` (`accepted` or `rejected`) and `seconds`."""
        return self._frames["portfolios"].copy(deep=False)

    @property
    def reasons(self) -> pd.DataFrame:
        """A row per reason a portfolio was rejected: `portfolio_id` and `reason`."""
        return self._frames["reasons"].copy(deep=False)

    @property
    def metrics(self) -> pd.DataFrame:
        """A row per portfolio and metric the model reported: `portfolio_id`, `metric` and `value`."""
        return self._frames["metrics"].copy(deep=False)

    @cached_property
    def groups(self) -> pd.DataFrame:
        """A row per group: `group_id`, `portfolios`, how many were `accepted` and `rejected`, and the `seconds` of its
        call; no rows for a run whose plan has no group."""
        accepted = {outcome.portfolio_id for outcome in self.outcomes if outcome.accepted}
        rows = [
            {
                "group_id": group.group_id,
                "portfolios": len(group.portfolio_ids),
                "accepted": sum(portfolio_id in accepted for portfolio_id in group.portfolio_ids),
                "rejected": sum(portfolio_id not in accepted for portfolio_id in group.portfolio_ids),
                "seconds": group.seconds,
            }
            for group in self.group_outcomes
        ]
        columns = {"group_id": "str", "portfolios": "int64", "accepted": "int64", "rejected": "int64", "seconds": "float64"}
        return pd.DataFrame(rows, columns=pd.Index(list(columns))).astype(columns)

    @cached_property
    def group_members(self) -> pd.DataFrame:
        """A row per portfolio solved in a group: `group_id` and `portfolio_id`, to join onto `tables` or `status`."""
        rows = [{"group_id": group.group_id, "portfolio_id": portfolio_id} for group in self.group_outcomes for portfolio_id in group.portfolio_ids]
        return pd.DataFrame(rows, columns=pd.Index(["group_id", "portfolio_id"])).astype("str")

    @cached_property
    def group_metrics(self) -> pd.DataFrame:
        """A row per group and metric the model reported for it: `group_id`, `metric` and `value`."""
        return group_frames(self.group_outcomes)["group_metrics"]

    @cached_property
    def all(self) -> Tables:
        """Each result table of every solved portfolio, accepted or not, with `portfolio_id` first."""
        return Tables({name: self._frames[f"results/{name}"] for name in self.results.declared()})

    @cached_property
    def tables(self) -> Tables:
        """Each result table of the accepted portfolios, with `portfolio_id` first."""
        return self.all._accepted(self.status)  # noqa: SLF001 -- shared result projection

    def summary(self) -> str:
        """What `trellis run` prints: the run's id, its plan, a row per group, a row per portfolio with its status, seconds
        and metrics, in the plan's order, and each reason a portfolio was rejected."""
        rows = self.status
        if len(self.metrics):
            wide = self.metrics.pivot_table(index="portfolio_id", columns="metric", values="value", sort=False).reset_index()
            wide.columns.name = None
            reserved = set(rows.columns)
            wide = wide.rename(columns={col: f"metric.{col}" for col in wide.columns if col != "portfolio_id" and col in reserved})
            rows = rows.merge(wide, on="portfolio_id", how="left", validate="one_to_one")
        reasons = "".join(f"{outcome.portfolio_id}: {reason}\n" for outcome in self.outcomes for reason in outcome.reasons)
        if self.plan is not None:  # its rows in the plan's order, which is what a series is about; those not ready last
            rank = {portfolio_id: i for i, portfolio_id in enumerate(self.plan.portfolios())}
            rows = rows.sort_values("portfolio_id", key=lambda ids: ids.map(lambda found: rank.get(found, len(rank))), kind="stable").reset_index(drop=True)
        return f"run {self.run_id or '(not saved)'}\n{plan_summary(self.plan)}{self._groups_summary()}{rows.to_string(index=False)}\n{reasons}"

    def _groups_summary(self) -> str:
        """A row per group with its counts, seconds and metrics."""
        if not self.group_outcomes:
            return ""
        groups = self.groups
        if len(metrics := self.group_metrics):
            wide = metrics.pivot_table(index="group_id", columns="metric", values="value", sort=False).reset_index()
            wide.columns.name = None
            reserved = set(groups.columns)
            wide = wide.rename(columns={col: f"metric.{col}" for col in wide.columns if col != "group_id" and col in reserved})
            groups = groups.merge(wide, on="group_id", how="left", validate="one_to_one")
        return f"{len(groups)} group{'s' if len(groups) != 1 else ''}:\n{groups.to_string(index=False)}\n"


def plan_summary(plan: Plan | None) -> str:
    """A plan as a run's summary and `trellis plan` print it: on one line if it fits, else a line per step."""
    if plan is None:
        return ""
    lines = plan.summary().splitlines()
    return f"plan: {lines[0]}\n" if len(lines) == 1 else "plan:\n" + "".join(f"  {line}\n" for line in lines)


def today(timezone: str = "America/New_York") -> date:
    """The date a run takes unless it is given one: today in `timezone`, `TRELLIS_TIMEZONE`."""
    return datetime.now(ZoneInfo(timezone)).date()


def resolve_workers(workers: int | None, default: int) -> int:
    """Validate an explicit worker count (must be >= 1); return `default` when `workers is None`."""
    if workers is None:
        return default
    if isinstance(workers, bool) or workers < 1:
        msg = f"workers must be >= 1, got {workers!r}"
        raise ValueError(msg)
    return workers


def _nullable_dtype(dtype: pd.api.extensions.ExtensionDtype | np.dtype[np.generic]) -> pd.api.extensions.ExtensionDtype | np.dtype[np.generic] | Literal["str"]:
    if isinstance(dtype, pd.CategoricalDtype):
        return "str"
    if isinstance(dtype, np.dtype) and dtype.kind in "biu":
        return {"b": pd.BooleanDtype(), "i": pd.Int64Dtype(), "u": pd.UInt64Dtype()}[dtype.kind]
    return dtype


def _fill_missing(target: pd.DataFrame, source: pd.DataFrame, col: str) -> None:
    dtype = _nullable_dtype(source[col].dtype)
    if dtype == "str":
        target[col] = pd.Series(None, index=target.index, dtype="str")
        if source[col].dtype != "str":
            source[col] = source[col].astype("str")
    else:
        target[col] = pd.Series(None, index=target.index, dtype=dtype)
        if source[col].dtype != dtype:
            source[col] = source[col].astype(dtype)


def align_columns(before: pd.DataFrame, after: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Align `before` and `after` to the union of their columns (with nulls for added/removed columns) so
    `fi_core.diff.diff_frames` handles schema evolution across runs gracefully."""
    if list(before.columns) == list(after.columns):
        return before, after
    cols = list(dict.fromkeys([*after.columns, *before.columns]))
    left, right = before.copy(), after.copy()
    for col in cols:
        if col not in left.columns:
            _fill_missing(left, right, col)
        elif col not in right.columns:
            _fill_missing(right, left, col)
    return left[cols], right[cols]


type GivenParams = str | Path | Mapping[str, object] | Params
"""Params as a run is given them: a params file's path, a mapping of the whole params, or an instance of the model's
`Params`."""


def read_params(model: LoadedModel, given: GivenParams) -> tuple[Params, ParamsFile | None]:
    """Validate params against the model's `Params`, before anything loads, and record where a file came from. A mapping
    is the whole params, validated as a file is; an instance must be of the model's own `Params`."""
    if isinstance(given, Params):
        if not isinstance(given, model.params):
            msg = f"params are a {type(given).__qualname__}, not {model.name}'s Params"
            raise TypeError(msg)
        return given, None
    if isinstance(given, str | Path) and not model.takes_params and not Path(given).exists():
        return Params(), None
    if isinstance(given, Mapping):
        try:
            return model.params.model_validate_json(json.dumps(dict(given), default=str)), None
        except ValueError as error:
            error.add_note(f"while reading {dict(given)!r:.200} as {model.name}'s params")
            raise
    path = Path(given)
    raw = path.read_bytes()
    try:
        params = model.params.model_validate_json(raw)
    except ValueError as error:
        error.add_note(f"while reading {path} as {model.name}'s params")
        raise
    head, _ = checkout(path.resolve().parent)
    return params, ParamsFile(path=str(path), sha256=hashlib.sha256(raw).hexdigest(), git_commit=head)


def with_overrides(model: LoadedModel, given: GivenParams, overrides: Mapping[str, object]) -> GivenParams:
    """`given` with each of `overrides` set, by field or a nested group's path, as `limits.cap`: what `--param` sets.
    Uses `fi_core.params.apply_overrides` so string fields keep numeric-looking strings and decimals keep precision."""
    if not overrides:
        return given
    values, _ = read_params(model, given)
    return apply_overrides(model.params, values.model_dump(mode="json"), overrides, name=f"{model.name}'s params")


def _load_listing(
    loader: Loader, listing: Dataset, scope: Mapping[str, date], portfolio_ids: Sequence[str] | None, *, as_of_date: date | None, layers: Sequence[Layer], patches: Patches | None, fresh: bool
) -> tuple[Loaded, pd.DataFrame, pa.Table | None, dict[str, DatasetRead], list[str]]:
    listing_start = time.perf_counter()
    first = load_all(loader, {listing.name: listing}, scope, layers=layers, fresh=fresh)
    listing_table = first.tables.get(listing.name)
    if patches is not None:
        if listing_table is not None:
            listing_table = patches.apply_table(listing, listing_table, as_of_date=as_of_date)
            rows = arrow_to_frame(listing_table)
        else:
            rows = patches.apply(listing, first.frames[listing.name], as_of_date=as_of_date)
    else:
        rows = first.frames[listing.name]
    if portfolio_ids is not None:
        mask = rows["portfolio_id"].isin(list(portfolio_ids))
        rows = rows[mask].reset_index(drop=True)
        if listing_table is not None:
            listing_table = listing_table.filter(pa.array(mask.to_numpy(dtype=bool)))
    first_reads = {listing.name: read.model_copy(update={"rows": len(rows)})} if (read := first.reads.get(listing.name)) is not None else {}
    chosen = [str(found) for found in dict.fromkeys(rows["portfolio_id"])] if portfolio_ids is None else list(portfolio_ids)
    log.debug("loaded portfolio listing", extra={"portfolios": len(chosen), "ms": logs.ms_since(listing_start)})
    return first, rows, listing_table, first_reads, chosen


def load_data(
    loader: Loader,
    datasets: Mapping[str, Dataset],
    as_of_date: date | None = None,
    portfolio_ids: Sequence[str] | None = None,
    *,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    fresh: bool = False,
) -> Loaded:
    """Every dataset of a model's `Data`, by name, through `fi_core.data.loader.load_all`, with the run's portfolios. The
    `portfolios` dataset, if declared, lists them: it loads first, is patched, then cut to `portfolio_ids` where given,
    and without them, the portfolios it lists are the ones loaded. A model that lists none must be given them where a
    dataset has `per`."""
    by_name = {dataset.name: dataset for dataset in datasets.values()}
    scope = {"as_of_date": as_of_date} if as_of_date is not None else {}
    if patches is not None:
        patches.check(list(by_name))
    overall_end = loader.end if loader.end is not None else (time.monotonic() + loader.deadline_s if loader.deadline_s is not None else None)
    listing = datasets.get(LISTING)
    first: Loaded | None = None
    first_reads: dict[str, DatasetRead] = {}
    listing_table: pa.Table | None = None
    done: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
    if listing is not None:
        first, rows, listing_table, first_reads, chosen_portfolios = _load_listing(loader, listing, scope, portfolio_ids, as_of_date=as_of_date, layers=layers, patches=patches, fresh=fresh)
        done[listing.name] = (rows, first.dropped.get(listing.name, pd.DataFrame({"reason": pd.Series([], dtype="str")})))
    elif portfolio_ids is None:
        if any(dataset.per is not None for dataset in datasets.values()):
            msg = "give the portfolios to solve: the model does not list its own, in a dataset declared as `portfolios`"
            raise ValueError(msg)
        chosen_portfolios = []
    else:
        chosen_portfolios = list(portfolio_ids)
    rest_loader = loader
    if listing is not None and overall_end is not None:
        remaining = overall_end - time.monotonic()
        if remaining <= 0:
            msg = f"the load passed its deadline of {loader.deadline_s:g} seconds" if loader.deadline_s is not None else "the load passed its deadline"
            raise Unavailable(msg)
        rest_loader = replace(loader, deadline_s=remaining, end=None) if loader.deadline_s is not None else replace(loader, end=overall_end)
    rest_start = time.perf_counter()
    rest = load_all(rest_loader, by_name, scope, portfolios=list(dict.fromkeys(chosen_portfolios)), loaded=done, layers=layers, patches=patches, fresh=fresh)
    log.debug("loaded remaining datasets", extra={"datasets": len(datasets) - len(done), "portfolios": len(rest.portfolios), "ms": logs.ms_since(rest_start)})
    if first is None or listing is None:
        return rest
    frames = {**rest.frames, listing.name: done[listing.name][0]}
    tables = {**rest.tables, listing.name: listing_table} if listing_table is not None else rest.tables
    merged_reads = {**first.reads, **first_reads, **rest.reads}
    return replace(
        rest, frames=frames, tables=tables, reads=dict(sorted(merged_reads.items())), dropped={**first.dropped, **rest.dropped}, shadow=dict(sorted({**first.shadow, **rest.shadow}.items()))
    )


def load_model(loader: Loader, model: LoadedModel, *, as_of_date: date, portfolio_ids: Sequence[str] | None = None, layers: Sequence[Layer] = (), patches: Patches | None = None) -> Loaded:
    """The model's datasets for `as_of_date` and the portfolios, each from the first of `layers` that has it, or else
    its source, with `patches` laid over them. Without `portfolio_ids`, the portfolios the model lists. The model's
    package logs at the configured level from here on, so an adapter of its repo logs while it loads."""
    logs.include(model.module.partition(".")[0])
    datasets = declared(model.data)
    if portfolio_ids is None and LISTING not in datasets:
        msg = "give the portfolios to solve: the model does not list its own, in a dataset declared as `portfolios`"
        raise ValueError(msg)
    return load_data(loader, datasets, as_of_date, None if portfolio_ids is None else list(dict.fromkeys(portfolio_ids)), layers=layers, patches=patches)


def data_of(model: LoadedModel, loaded: Loaded, as_of_date: date) -> Datasets:
    """The model's `Data` from what loaded, with the portfolios it loaded."""
    return model.data(loaded.frames, as_of_date=as_of_date, portfolio_ids=loaded.portfolios)


def _info(
    model: LoadedModel,
    run_id: str,
    *,
    as_of_date: date,
    loaded: Loaded,
    params: Params | None,
    params_file: ParamsFile | None,
    labels: Mapping[str, str],
    workers: int,
    started_at: datetime,
    loaded_at: datetime,
    environment: str | None,
    layers: Sequence[Layer] = (),
    replay: Replayed | None = None,
) -> RunInfo:
    return RunInfo(
        state="loaded",
        run_id=run_id,
        trellis_version=trellis.__version__,
        model=ModelInfo(name=model.name, module=model.module),
        as_of_date=as_of_date,
        portfolios=loaded.portfolios,
        params=params.model_dump(mode="json") if params is not None else {},
        params_file=params_file,
        labels=dict(labels),
        code=Code.of(model.directory),
        workers=workers,
        started_at=started_at,
        loaded_at=loaded_at,
        datasets=loaded.reads,
        environment=environment,
        patches=loaded.patches,
        layers=[layer.name for layer in layers],
        replay=replay,
    )


def run_model(
    loader: Loader,
    snapshot_root: Root,
    model: LoadedModel,
    params: GivenParams,
    *,
    as_of_date: date,
    portfolio_ids: Sequence[str] | None = None,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    workers: int = 1,
    labels: Mapping[str, str] = NO_LABELS,
    environment: str | None = None,
    clock: Callable[[], datetime] = logs.utc_now,
    on_loaded: Callable[[str], object] | None = None,
) -> Run:
    """Load the model's data for `as_of_date` and the portfolios, save it, solve each portfolio, and save the results,
    under `snapshot_root`. Each dataset is read from the first of `layers` that has it, or else its source, with
    `patches` over it. Without `portfolio_ids`, the run solves every portfolio the model lists; a model that lists
    none must be given them. A run that fails while solving leaves its data saved, as a run that replays.

    The data saves in a thread while the portfolios solve in worker processes, as compressing and uploading it need not
    wait for them; anything that solves in this process waits for it first, failing fast if the save failed. The save
    is joined however solving ends, so `inputs/` and `run.json`, its state `loaded`, have landed before the run raises
    or goes on; and a failed input save prevents saving, rendering and delivering results. `on_loaded` is called
    with the run's id once its data has loaded, before anything solves, as `trellis run` reports the phase to its
    scheduler."""
    run_start = time.perf_counter()
    values, params_file = read_params(model, params)
    params_ms = logs.ms_since(run_start)
    snapshot_root.make_dir()  # storage that cannot be written fails the run before it loads, not after it solves
    run_id = str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    log.info(
        "starting run",
        extra={"trellis_version": trellis.__version__, "model_module": model.module, "params": params_file.path if params_file else "given", "as_of_date": as_of_date, "params_ms": params_ms},
    )
    started_at = clock()
    load_start = time.perf_counter()
    loaded = load_model(loader, model, as_of_date=as_of_date, portfolio_ids=portfolio_ids, layers=layers, patches=patches)
    load_ms = logs.ms_since(load_start)
    info_start = time.perf_counter()
    info = _info(
        model,
        run_id,
        as_of_date=as_of_date,
        loaded=loaded,
        params=values,
        params_file=params_file,
        labels=labels,
        workers=workers,
        started_at=started_at,
        loaded_at=clock(),
        environment=environment,
        layers=layers,
    )
    info_ms = logs.ms_since(info_start)
    log.debug("built run info", extra={"ms": info_ms})
    if on_loaded is not None:
        on_loaded(run_id)
    save_waits = {"guard_ms": 0.0, "after_ms": 0.0}
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="trellis-save") as saver:
        unshared_start = time.perf_counter()
        copied = _unshared(loaded.frames)
        unshared_ms = logs.ms_since(unshared_start)
        saving = saver.submit(save_loaded, snapshot_root, info, copied, datasets=declared(model.data), tables=loaded.tables, dropped=loaded.dropped, shadow=loaded.shadow)
        try:
            data_start = time.perf_counter()
            data = data_of(model, loaded, as_of_date)
            data_of_ms = logs.ms_since(data_start)
            solve_start = time.perf_counter()
            solved = solve_all(model, values, data, loaded.portfolios, workers=workers, guard=lambda: _joined(saving, save_waits))
            solve_ms = logs.ms_since(solve_start)
        except BaseException as error:
            wait_start = time.perf_counter()
            wait([saving])  # however solving ended: a run that fails while solving still replays
            save_waits["after_ms"] = logs.ms_since(wait_start)
            log.info("waited for background data save", extra={"where": "after_solve", "ms": save_waits["after_ms"]})
            if (unsaved := saving.exception()) is not None and unsaved is not error:
                log.exception("could not save the run's data", exc_info=unsaved)
                error.add_note(f"and the run's data did not save, so it does not replay: {unsaved!r}")
            raise
        else:
            wait_start = time.perf_counter()
            wait([saving])
            save_waits["after_ms"] = logs.ms_since(wait_start)
            log.info("waited for background data save", extra={"where": "after_solve", "ms": save_waits["after_ms"]})
    folder = saving.result()  # the save's own error, if solving raised none
    ran, save_solved_ms, render_ms = _finished_timed(model, folder, info, data, solved, clock=clock)
    accepted = sum(outcome.accepted for outcome in ran.outcomes)
    log.info(
        "finished run",
        extra={
            "ms": logs.ms_since(run_start),
            "params_ms": params_ms,
            "load_ms": load_ms,
            "info_ms": info_ms,
            "unshared_ms": unshared_ms,
            "data_of_ms": data_of_ms,
            "solve_ms": solve_ms,
            "guard_wait_ms": save_waits["guard_ms"],
            "save_wait_ms": save_waits["after_ms"],
            "save_solved_ms": save_solved_ms,
            "render_ms": render_ms,
            "portfolios": len(ran.outcomes),
            "accepted": accepted,
            "rejected": len(ran.outcomes) - accepted,
            "workers": workers,
        },
    )
    return ran


def _finished(model: LoadedModel, folder: Root, info: RunInfo, data: Datasets, solved: Solved, *, clock: Callable[[], datetime]) -> Run:
    """The run once it has solved: its results saved, and its outputs rendered."""
    ran, _, _ = _finished_timed(model, folder, info, data, solved, clock=clock)
    return ran


def _finished_timed(model: LoadedModel, folder: Root, info: RunInfo, data: Datasets, solved: Solved, *, clock: Callable[[], datetime]) -> tuple[Run, float, float]:
    """The run once it has solved, with milliseconds spent saving results and rendering outputs."""
    info = info.model_copy(update={"state": "solved", "finished_at": clock(), "plan": solved.plan, "state_contract_version": STATE_CONTRACT_VERSION if model.uses_state else None})
    save_start = time.perf_counter()
    built_frames = result_frames(model.results, solved.outcomes)
    save_solved(folder, info, model.results, solved.outcomes, solved.group_outcomes, precomputed=built_frames)
    save_solved_ms = logs.ms_since(save_start)
    render_start = time.perf_counter()
    ran = _rendered(model, Run(info.run_id, info, data, model.results, solved.outcomes, group_outcomes=solved.group_outcomes, plan=solved.plan, _precomputed_frames=built_frames), folder)
    render_ms = logs.ms_since(render_start)
    return ran, save_solved_ms, render_ms


def _joined(saving: Future[Root], waits: dict[str, float]) -> None:
    """Wait for the run's data to save before anything solves in this process, failing fast if the save failed."""
    start = time.perf_counter()
    wait([saving])
    waited = logs.ms_since(start)
    waits["guard_ms"] = round(waits["guard_ms"] + waited, 1)
    log.info("waited for background data save", extra={"where": "guard", "ms": waited})
    saving.result()


def _unshared(frames: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Each frame for the thread that saves it while the model solves: pandas copies on write, so a copy costs nothing
    here, and a hook that changes its data in place copies it then, leaving the snapshot each dataset as loaded."""
    return {name: frame.copy(deep=False) for name, frame in frames.items()}


def _rendered(model: LoadedModel, ran: Run, folder: Root) -> Run:
    """The run, with each of the model's outputs rendered into its snapshot; delivering is the command line's."""
    if model.outputs is None:
        return ran
    with logs.timed(log, "rendered outputs", outputs=len(model.outputs.declared())) as fields:
        statuses = render(model.outputs, ran, folder)
        fields["failed"] = failed(statuses)
    return replace(ran, outputs=statuses)


def load_run(
    loader: Loader,
    snapshot_root: Root,
    model: LoadedModel,
    *,
    as_of_date: date,
    portfolio_ids: Sequence[str] | None = None,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    params: GivenParams | None = None,
    labels: Mapping[str, str] = NO_LABELS,
    environment: str | None = None,
    clock: Callable[[], datetime] = logs.utc_now,
) -> RunInfo:
    """Load the model's data and save it as a run that has not solved, as `trellis load` does: a check of the data, or
    data to replay later. Its params, if given, are recorded, and none otherwise."""
    values, params_file = read_params(model, params) if params is not None else (None, None)
    snapshot_root.make_dir()
    run_id = str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    started_at = clock()
    loaded = load_model(loader, model, as_of_date=as_of_date, portfolio_ids=portfolio_ids, layers=layers, patches=patches)
    info = _info(
        model,
        run_id,
        as_of_date=as_of_date,
        loaded=loaded,
        params=values,
        params_file=params_file,
        labels=labels,
        workers=1,
        started_at=started_at,
        loaded_at=clock(),
        environment=environment,
        layers=layers,
    )
    save_loaded(snapshot_root, info, loaded.frames, datasets=declared(model.data), tables=loaded.tables, dropped=loaded.dropped, shadow=loaded.shadow)
    return info


@dataclass(frozen=True)
class Snapshot:
    """A saved run, opened with the code you have now: its record, its model, lazy validated params, and lazy data."""

    root: Root
    info: RunInfo
    model: LoadedModel

    @cached_property
    def params(self) -> Params:
        """The run's params, validated by the model's `Params` as it is now."""
        return self.model.params.model_validate_json(json.dumps(self.info.params))

    @cached_property
    def data(self) -> Datasets:
        """Each dataset as the run loaded it, validated by the model's datasets as they are now."""
        return self.model.data(read_inputs(self.root, declared(self.model.data)), as_of_date=self.info.as_of_date, portfolio_ids=self.info.portfolios)

    def portfolios(self) -> list[str]:
        """The portfolios the run solved: every one it loaded, or for a replay of a subset, which a trellis before 0.4
        saved, that subset."""
        return list(self.info.replay.portfolios) if self.info.replay is not None and bool(self.info.replay.portfolios) else list(self.info.portfolios)


def open_snapshot(root: Root) -> Snapshot:
    """A snapshot, read alone: its model by the name the run used if it is installed, else by its module path."""
    info = read_info(root)
    model = models.load(info.model.name if info.model.name in models.installed() else info.model.module)
    return Snapshot(root, info, model)


def replay_run(
    snapshot: Root | Snapshot,
    snapshot_root: Root,
    *,
    deadline_s: float | None = None,
    params: GivenParams | None = None,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    workers: int = 1,
    labels: Mapping[str, str] = NO_LABELS,
    environment: str | None = None,
    clock: Callable[[], datetime] = logs.utc_now,
    on_loaded: Callable[[str], object] | None = None,
) -> Run:
    """Solve a saved run again, whole, with the code you have now and, if given, other params, and save it as a new run
    under `snapshot_root`. Only explicit layers and the snapshot may supply inputs. Patches apply to those
    inputs. Use a new run for live reads. The model's `plan` plans
    the portfolios afresh, so a portfolio that failed to prepare in the run, and prepares now, solves. To solve a few
    portfolios of it, run them on its data instead: `trellis.run(model, data=RUN_ID, portfolios=[...], workers=1)`."""
    started_at = clock()
    saved = snapshot if isinstance(snapshot, Snapshot) else open_snapshot(snapshot)
    model, run_id = saved.model, str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    inputs = [*layers, SnapshotLayer(saved.root)]
    datasets = declared(model.data)
    supplied = answering(inputs, datasets)
    if missing := sorted(dataset.name for dataset in datasets.values() if dataset.name not in supplied):
        msg = f"replay lacks saved inputs {missing}. Supply them with data or start a new run for fresh reads."
        raise ValueError(msg)
    values, params_file = read_params(model, params) if params is not None else (saved.params, saved.info.params_file)
    snapshot_root.make_dir()
    log.info("starting replay", extra={"trellis_version": trellis.__version__, "of": saved.info.run_id, "params": params_file.path if params_file else "given"})
    loaded = load_model(
        Loader({"file": FileSource()}, policies={"file": Policy(whole=True)}, deadline_s=deadline_s),
        model,
        as_of_date=saved.info.as_of_date,
        portfolio_ids=saved.info.portfolios,
        layers=inputs,
        patches=patches,
    )
    info = _info(
        model,
        run_id,
        as_of_date=saved.info.as_of_date,
        loaded=loaded,
        params=values,
        params_file=params_file,
        labels=labels,
        workers=workers,
        started_at=started_at,
        loaded_at=clock(),
        environment=environment,
        layers=layers,
        replay=Replayed(of=saved.info.run_id),
    )
    if on_loaded is not None:
        on_loaded(run_id)
    folder = save_loaded(snapshot_root, info, loaded.frames, datasets=declared(model.data), tables=loaded.tables, dropped=loaded.dropped, shadow=loaded.shadow)
    data = data_of(model, loaded, saved.info.as_of_date)
    solved = solve_all(model, values, data, saved.portfolios(), workers=workers)
    return _finished(model, folder, info, data, solved, clock=clock)


def plan_run(
    loader: Loader,
    model: LoadedModel,
    params: GivenParams,
    *,
    as_of_date: date,
    portfolio_ids: Sequence[str] | None = None,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    workers: int = 1,
) -> Planned:
    """Load the model's data, saving nothing, run `prepare_run` and call its `plan`, preparing and solving nothing:
    what `trellis plan` prints."""
    del workers  # planning runs in this process before `prepare_portfolio`
    values, _ = read_params(model, params)
    loaded = load_model(loader, model, as_of_date=as_of_date, portfolio_ids=portfolio_ids, layers=layers, patches=patches)
    return plan_portfolios(model, values, data_of(model, loaded, as_of_date), loaded.portfolios)


def iter_saved_runs(root: Root, model: LoadedModel | None = None, *, solved: bool = True) -> Iterator[tuple[Root, RunInfo]]:
    """Yield runs under `root`, newest first, of `model` if given, and only those that solved unless told otherwise:
    run ids are UUIDv7s, which sort by when their runs started. Reads `run.json` directly (1 RPC per folder), skipping
    non-snapshot folders silently and logging a warning for corrupt or unreadable snapshots."""
    for folder in reversed(root.children()):
        try:
            raw = (folder / "run.json").read_bytes()
        except FileNotFoundError, IsADirectoryError, NotADirectoryError:
            continue
        except OSError as error:
            log.warning("skipping unreadable snapshot %s: %s", folder.location, error)
            continue
        try:
            info = RunInfo.model_validate_json(raw)
        except ValueError as error:
            log.warning("skipping corrupt snapshot %s: %s", folder.location, error)
            continue
        if solved and info.state != "solved":
            continue
        if model is not None and model.module != info.model.module and model.name != info.model.name:
            continue
        yield folder, info


def saved_runs(root: Root, model: LoadedModel | None = None, *, solved: bool = True) -> list[tuple[Root, RunInfo]]:
    """The runs under `root`, newest first, of `model` if given, and only those that solved unless told otherwise."""
    return list(iter_saved_runs(root, model, solved=solved))


ALIASES = {"latest": 0, "prev": 1}
"""Names for a model's runs by recency: `latest`, its newest that solved, and `prev`, the one before it."""


def latest(roots: Sequence[Root], model: LoadedModel | None = None, *, back: int = 0) -> Root:
    """The newest run that solved, of `model` if given, replays, blotters and what-ifs aside, under the first of
    `roots` that has one; `back=1` the one before it (`prev`)."""
    for root in roots:
        seen = 0
        for folder, info in iter_saved_runs(root, model):
            if not info.original:
                continue
            if seen == back:
                return folder
            seen += 1
    which = "no run" if back == 0 else f"fewer than {back + 1} runs"
    msg = f"{which}{f' of {model.name}' if model else ''} solved under {' or '.join(root.location for root in roots)}"
    raise LookupError(msg)


def resolve_layers(model: LoadedModel, entries: Sequence[str | Path], roots: Sequence[Root], *, base_dir: Path | None = None, param_name: str = "data") -> list[Layer]:
    """Each layer entry as a `Layer`: a folder (relative to `base_dir` if given), a saved run's path or URL, a run's id
    in `roots`, or `latest`/`prev`."""
    layers: list[Layer] = []
    for entry in entries:
        text = str(entry)
        if text in ALIASES:
            layers.append(SnapshotLayer(latest(roots, model, back=ALIASES[text])))
            continue
        if "://" in text:
            root = Root.at(text)
        elif base_dir is not None and not Path(text).is_absolute():
            root = Root.at(base_dir / text)
        else:
            root = Root.at(text)
        if root.exists():
            layers.append(SnapshotLayer(root) if is_snapshot(root) else FolderLayer(root))
            continue
        if "/" not in text and "\\" not in text and (found := next((r / text for r in roots if is_snapshot(r / text)), None)) is not None:
            layers.append(SnapshotLayer(found))
            continue
        where = " or ".join(r.location for r in roots) if roots else "the snapshot root"
        msg = f"{param_name}={text!r} is neither a folder, a saved run nor a run's id in {where}"
        raise FileNotFoundError(msg)
    return layers


def resolve_snapshot(run: str, roots: Sequence[Root], *, model: LoadedModel | None = None, base_dir: Path | None = None) -> Root:
    """Resolve `run`: `latest`/`prev`, a path or URL, or a run id in `roots`."""
    if run in ALIASES:
        return latest(roots, model, back=ALIASES[run])
    if "/" in run or "\\" in run or "://" in run:
        if "://" in run or base_dir is None or Path(run).is_absolute():
            return Root.at(run)
        return Root.at(base_dir / run)
    if (found := next((root / run for root in roots if is_snapshot(root / run)), None)) is not None:
        return found
    if len(roots) == 1:
        return roots[0] / run
    msg = f"no run {run} in {' or '.join(root.location for root in roots)}: is TRELLIS_SNAPSHOT_ROOT set in the settings file?"
    raise LookupError(msg)
