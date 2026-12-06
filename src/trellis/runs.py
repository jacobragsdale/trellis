"""Running a model, as the command line and a model's `main.py` (`trellis.api`) both do. `run_model` validates the
params, loads the model's data, decides every portfolio and saves the snapshot; `replay_run` decides a saved run again,
with the code you have now and, if given, other params. Both decide through `decide_all`, which calls the model's
hooks: `prepare_shared` once in this process, then for each portfolio, in worker processes, `prepare_portfolio` and
`decide`, whose results are checked against the model's `Results`. `Run` is what either returns."""

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from zoneinfo import ZoneInfo

import pandas as pd

import trellis
from trellis import logs, models
from trellis.contract import LISTING, Datasets, Params, Results, Tables, declared
from trellis.data.layers import Layer, Patches, SnapshotLayer
from trellis.data.loader import Loaded, Loader, load_data
from trellis.deciding import Outcome, Turns, decide_all
from trellis.models import LoadedModel
from trellis.publish import OutputStatus, failed, render
from trellis.snapshots import Code, ModelInfo, ParamsFile, Replayed, RunInfo, checkout, read_info, read_inputs, read_results, result_frames, save_decided, save_loaded
from trellis.sources.file import FileSource
from trellis.storage import Root

log = logging.getLogger(__name__)
NO_LABELS: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True)
class Run[D: Datasets = Datasets]:
    """A run's result: its record, its data, each portfolio's outcome, and the tables its snapshot holds, to look at in a
    debugger. `tables.NAME` is a result table of the accepted portfolios, and `all.NAME` of every decided one.
    `trellis.Run[Data]`, with the model's `Data`, types `run.data.NAME` as the model's datasets, for an output."""

    run_id: str | None
    """None for portfolios decided in memory and not saved."""
    info: RunInfo | None
    data: D
    """The model's data, as loaded: an instance of its `Data`."""
    results: type[Results]
    """The model's `Results`, which declares the tables."""
    outcomes: list[Outcome]
    outputs: Mapping[str, OutputStatus] = field(default_factory=dict)
    """Each output's state: rendered, or failed to render, and then delivered, failed or skipped where delivered."""

    @property
    def ok(self) -> bool:
        """Every portfolio was accepted."""
        return all(outcome.accepted for outcome in self.outcomes)

    @cached_property
    def _frames(self) -> dict[str, pd.DataFrame]:
        return result_frames(self.results, self.outcomes)

    @property
    def status(self) -> pd.DataFrame:
        """A row per portfolio: `portfolio_id`, `status` (`accepted` or `rejected`) and `seconds`."""
        return self._frames["portfolios"]

    @property
    def reasons(self) -> pd.DataFrame:
        """A row per reason a portfolio was rejected: `portfolio_id` and `reason`."""
        return self._frames["reasons"]

    @property
    def metrics(self) -> pd.DataFrame:
        """A row per portfolio and metric the model reported: `portfolio_id`, `metric` and `value`."""
        return self._frames["metrics"]

    @cached_property
    def all(self) -> Tables:
        """Each result table of every decided portfolio, accepted or not, with `portfolio_id` first."""
        return Tables({name: self._frames[f"results/{name}"] for name in self.results.declared()})

    @cached_property
    def tables(self) -> Tables:
        """Each result table of the accepted portfolios, with `portfolio_id` first."""
        accepted = {outcome.portfolio_id for outcome in self.outcomes if outcome.accepted}
        return Tables({name: frame[frame["portfolio_id"].isin(accepted)].reset_index(drop=True) for name, frame in self.all.tables.items()})

    def summary(self) -> str:
        """What `trellis run` prints: the run's id, a row per portfolio with its status, seconds and metrics, in the
        order they decided for a model that decides in turn, and each reason a portfolio was rejected."""
        rows = self.status
        if len(self.metrics):
            wide = self.metrics.pivot_table(index="portfolio_id", columns="metric", values="value", sort=False).reset_index()
            wide.columns.name = None
            rows = rows.merge(wide, on="portfolio_id", how="left")
        reasons = "".join(f"{outcome.portfolio_id}: {reason}\n" for outcome in self.outcomes for reason in outcome.reasons)
        order = self.info.order if self.info else None
        if order:  # a model that decides in turn: its rows in the order they decided, which is what it is about
            rank = {portfolio_id: i for i, portfolio_id in enumerate(order)}
            rows = rows.sort_values("portfolio_id", key=lambda ids: ids.map(rank), kind="stable").reset_index(drop=True)
        turns = f"decided in turn: {', '.join(order)}\n" if order else ""
        return f"run {self.run_id or '(not saved)'}\n{turns}{rows.to_string(index=False)}\n{reasons}"


def today(timezone: str = "America/New_York") -> date:
    """The date a run takes unless it is given one: today in `timezone`, `TRELLIS_TIMEZONE`."""
    return datetime.now(ZoneInfo(timezone)).date()


def fixture_date(directory: Path | None) -> date | None:
    """The date in `directory`'s `fixture.json`, which a run that reads that folder's files takes unless it is given
    one; None where the folder has none."""
    if directory is None or not (file := directory / "fixture.json").exists():
        return None
    return date.fromisoformat(json.loads(file.read_text(encoding="utf-8"))["as_of_date"])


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


def load_model(loader: Loader, model: LoadedModel, *, as_of_date: date, portfolio_ids: Sequence[str] | None = None, layers: Sequence[Layer] = (), patches: Patches | None = None) -> Loaded:
    """The model's datasets for `as_of_date` and the portfolios, each from the first of `layers` that has it, or else
    its source, with `patches` laid over them. Without `portfolio_ids`, the portfolios the model lists. The model's
    package logs at the configured level from here on, so an adapter of its repo logs while it loads."""
    logs.include(model.module.partition(".")[0])
    datasets = declared(model.data)
    if portfolio_ids is None and LISTING not in datasets:
        msg = "give the portfolios to decide: the model does not list its own, in a dataset declared as `portfolios`"
        raise ValueError(msg)
    return load_data(loader, datasets, as_of_date, None if portfolio_ids is None else list(dict.fromkeys(portfolio_ids)), layers=layers, patches=patches)


def data_of(model: LoadedModel, loaded: Loaded, as_of_date: date) -> Datasets:
    """The model's `Data` from what loaded, with the portfolios it loaded."""
    return model.data(loaded.frames, as_of_date=as_of_date, portfolio_ids=loaded.portfolio_ids)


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
    replay: Replayed | None = None,
    order: list[str] | None = None,
) -> RunInfo:
    return RunInfo(
        state="loaded",
        run_id=run_id,
        trellis_version=trellis.__version__,
        model=ModelInfo(name=model.name, module=model.module),
        as_of_date=as_of_date,
        portfolios=loaded.portfolio_ids,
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
        order=order,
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
) -> Run:
    """Load the model's data for `as_of_date` and the portfolios, save it, decide each portfolio, and save the results,
    under `snapshot_root`. Each dataset is read from the first of `layers` that has it, or else its source, with
    `patches` over it. Without `portfolio_ids`, the run decides every portfolio the model lists; a model that lists
    none must be given them. A run that fails while deciding leaves its data saved, as a run that replays.

    The data saves in a thread while the portfolios decide, as compressing and uploading it need not wait for them. The
    save is joined however deciding ends, so `inputs/` and `run.json`, its state `loaded`, have landed before the run
    raises or goes on; and a run whose data did not save saves, renders and delivers nothing it decided."""
    values, params_file = read_params(model, params)
    snapshot_root.make_dir()  # storage that cannot be written fails the run before it loads, not after it decides
    run_id = str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    log.info("starting run", extra={"trellis_version": trellis.__version__, "model_module": model.module, "params": params_file.path if params_file else "given", "as_of_date": as_of_date})
    started_at = clock()
    loaded = load_model(loader, model, as_of_date=as_of_date, portfolio_ids=portfolio_ids, layers=layers, patches=patches)
    info = _info(
        model, run_id, as_of_date=as_of_date, loaded=loaded, params=values, params_file=params_file, labels=labels, workers=workers, started_at=started_at, loaded_at=clock(), environment=environment
    )
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="trellis-save") as saver:
        saving = saver.submit(save_loaded, snapshot_root, info, _unshared(loaded.frames), dropped=loaded.dropped, shadow=loaded.shadow)
        try:
            data = data_of(model, loaded, as_of_date)
            decided = decide_all(model, values, data, loaded.portfolio_ids, workers=workers)
        except BaseException as error:
            if (unsaved := saving.exception()) is not None:
                log.exception("could not save the run's data", exc_info=unsaved)
                error.add_note(f"and the run's data did not save, so it does not replay: {unsaved!r}")
            raise
        finally:
            wait([saving])  # however deciding ended: a run that fails while deciding still replays
    folder = saving.result()  # the save's own error, if deciding raised none
    info = info.model_copy(update={"state": "decided", "finished_at": clock(), "order": decided.order})
    save_decided(folder, info, model.results, decided.outcomes)
    return _rendered(model, Run(run_id, info, data, model.results, decided.outcomes), folder)


def _unshared(frames: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Each frame for the thread that saves it while the model decides: pandas copies on write, so a copy costs nothing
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
    """Load the model's data and save it as a run that has not decided, as `trellis load` does: a check of the data, or
    data to replay later. Its params, if given, are recorded, and none otherwise."""
    values, params_file = read_params(model, params) if params is not None else (None, None)
    snapshot_root.make_dir()
    run_id = str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    started_at = clock()
    loaded = load_model(loader, model, as_of_date=as_of_date, portfolio_ids=portfolio_ids, layers=layers, patches=patches)
    info = _info(
        model, run_id, as_of_date=as_of_date, loaded=loaded, params=values, params_file=params_file, labels=labels, workers=1, started_at=started_at, loaded_at=clock(), environment=environment
    )
    save_loaded(snapshot_root, info, loaded.frames, dropped=loaded.dropped, shadow=loaded.shadow)
    return info


@dataclass(frozen=True)
class Snapshot:
    """A saved run, opened with the code you have now: its record, its model, the params it ran with, and its data."""

    root: Root
    info: RunInfo
    model: LoadedModel
    params: Params
    """The run's params, validated by the model's `Params` as it is now."""

    @cached_property
    def data(self) -> Datasets:
        """Each dataset as the run loaded it, validated by the model's datasets as they are now."""
        return self.model.data(read_inputs(self.root, declared(self.model.data)), as_of_date=self.info.as_of_date, portfolio_ids=self.info.portfolios)

    def turns(self) -> Turns:
        """For a model that decides in turn, what each portfolio saw: the run's order, and its accepted portfolios'
        results, typed by the model's row models as they are now."""
        if self.info.order is None:
            msg = f"{self.root.location} did not decide in turn: it was saved before {self.model.name} exported order, or before it decided"
            raise ValueError(msg)
        if self.info.replay is not None and self.info.replay.portfolios is not None:
            msg = f"{self.root.location} is a replay of some portfolios, which lacks the results of the others: replay the run it replayed, {self.info.replay.of}"
            raise ValueError(msg)
        saved = read_results(self.root)
        accepted = set(saved.portfolios.loc[saved.portfolios["status"] == "accepted", "portfolio_id"])
        tables = {}
        for name, table in self.model.results.declared().items():
            frame = saved.tables.tables.get(name)
            frame = table.empty().assign(portfolio_id=pd.Series(dtype="str")) if frame is None else frame[frame["portfolio_id"].isin(accepted)]
            tables[name] = table.read_saved(frame)
        return Turns(list(self.info.order), Tables(tables))

    def portfolios(self, only: Sequence[str] | None = None) -> list[str] | None:
        """`only`, checked against the run's portfolios; without it, those a replay of a subset decided, or None for
        every portfolio of the run."""
        chosen = list(only) if only else self.info.replay.portfolios if self.info.replay else None
        if missing := sorted(set(chosen or ()) - set(self.info.portfolios)):
            msg = f"{len(missing)} portfolios are not in {self.root.location}, e.g. {missing[:5]}"
            raise LookupError(msg)
        return chosen


def open_snapshot(root: Root) -> Snapshot:
    """A snapshot, read alone: its model by the name the run used if it is installed, else by its module path."""
    info = read_info(root)
    model = models.load(info.model.name if info.model.name in models.installed() else info.model.module)
    params = model.params.model_validate_json(json.dumps(info.params))
    return Snapshot(root, info, model, params)


def replay_run(
    snapshot: Root,
    snapshot_root: Root,
    loader: Loader | None = None,
    *,
    params: GivenParams | None = None,
    portfolio_ids: Sequence[str] | None = None,
    layers: Sequence[Layer] = (),
    patches: Patches | None = None,
    workers: int = 1,
    labels: Mapping[str, str] = NO_LABELS,
    environment: str | None = None,
    clock: Callable[[], datetime] = logs.utc_now,
) -> Run:
    """Decide a saved run again, with the code you have now and, if given, other params, and save it as a new run under
    `snapshot_root`. Its data is the saved run's, under `layers` and with `patches`, and a dataset the saved run lacks,
    as when the model has gained one since, is read from its source through `loader`. A replay of a subset of
    portfolios replays that subset; for a model that decides in turn, each of them decides alone, given the saved
    results of the portfolios before it in the saved order, so it sees exactly what it saw."""
    started_at = clock()
    saved = open_snapshot(snapshot)
    model, run_id = saved.model, str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    values, params_file = read_params(model, params) if params is not None else (saved.params, saved.info.params_file)
    log.info("starting replay", extra={"trellis_version": trellis.__version__, "of": saved.info.run_id, "params": params_file.path if params_file else "given"})
    only = saved.portfolios(portfolio_ids)
    loaded = load_model(
        loader or Loader({"file": FileSource()}), model, as_of_date=saved.info.as_of_date, portfolio_ids=saved.info.portfolios, layers=[*layers, SnapshotLayer(snapshot)], patches=patches
    )
    replayed = Replayed(of=saved.info.run_id, portfolios=only)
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
        replay=replayed,
    )
    folder = save_loaded(snapshot_root, info, loaded.frames, dropped=loaded.dropped, shadow=loaded.shadow)
    data = data_of(model, loaded, saved.info.as_of_date)
    turns = saved.turns() if model.order is not None and only is not None else None
    decided = decide_all(model, values, data, saved.info.portfolios, workers=workers, only=only, turns=turns)
    info = info.model_copy(update={"state": "decided", "finished_at": clock(), "order": decided.order})
    save_decided(folder, info, model.results, decided.outcomes)
    return _rendered(model, Run(run_id, info, data, model.results, decided.outcomes), folder)


def saved_runs(root: Root, model: LoadedModel | None = None, *, decided: bool = True) -> list[tuple[Root, RunInfo]]:
    """The runs under `root`, newest first, of `model` if given, and only those that decided unless told otherwise: run
    ids are UUIDv7s, which sort by when their runs started. A folder without `run.json` is skipped: it is not a
    snapshot, or one whose data is still being written."""
    found = []
    for folder in reversed(root.children()):
        if not (folder / "run.json").exists():
            continue
        info = read_info(folder)
        if decided and info.state != "decided":
            continue
        if model is not None and model.module != info.model.module and model.name != info.model.name:
            continue
        found.append((folder, info))
    return found


def latest(roots: Sequence[Root], model: LoadedModel) -> Root:
    """The newest run of `model` that decided, replays and what-ifs (runs with patches) aside, under the first of `roots` that has one."""
    for root in roots:
        for folder, info in saved_runs(root, model):
            if info.original:
                return folder
    msg = f"no run of {model.name} has decided under {' or '.join(root.location for root in roots)}"
    raise LookupError(msg)
