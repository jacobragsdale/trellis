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
from dataclasses import dataclass
from datetime import date, datetime
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from zoneinfo import ZoneInfo

import pandas as pd

import trellis
from trellis import logs, models
from trellis.contract import Datasets, Params, Results, Tables, declared
from trellis.data.dataset import Dataset
from trellis.data.loader import Loader, load_data
from trellis.decide import Outcome, Turns, decide_all
from trellis.models import LoadedModel
from trellis.snapshots import Code, ModelInfo, ParamsFile, Replayed, RunInfo, checkout, read_info, read_inputs, read_results, result_frames, save
from trellis.storage import Root

log = logging.getLogger(__name__)
NO_LABELS: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True)
class Run:
    """A run's result: its record, its data, each portfolio's outcome, and the tables its snapshot holds, to look at in a
    debugger. `tables.NAME` is a result table of the accepted portfolios, and `all.NAME` of every decided one."""

    run_id: str | None
    """None for portfolios decided in memory and not saved."""
    info: RunInfo | None
    data: Datasets
    """The model's data, as loaded."""
    results: type[Results]
    """The model's `Results`, which declares the tables."""
    outcomes: list[Outcome]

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
        """What `trellis run` prints: the run's id, a row per portfolio with its status, seconds and metrics, and each
        reason a portfolio was rejected."""
        rows = self.status
        if len(self.metrics):
            wide = self.metrics.pivot_table(index="portfolio_id", columns="metric", values="value", sort=False).reset_index()
            wide.columns.name = None
            rows = rows.merge(wide, on="portfolio_id", how="left")
        reasons = "".join(f"{outcome.portfolio_id}: {reason}\n" for outcome in self.outcomes for reason in outcome.reasons)
        return f"run {self.run_id or '(not saved)'}\n{rows.to_string(index=False)}\n{reasons}"


def today(timezone: str = "America/New_York") -> date:
    """The date a run takes unless it is given one: today in `timezone`, `TRELLIS_TIMEZONE`."""
    return datetime.now(ZoneInfo(timezone)).date()


def fixture_date(directory: Path | None) -> date | None:
    """The date in `directory`'s `fixture.json`, which a run that reads that folder's files takes unless it is given
    one; None where the folder has none."""
    if directory is None or not (file := directory / "fixture.json").exists():
        return None
    return date.fromisoformat(json.loads(file.read_text(encoding="utf-8"))["as_of_date"])


def read_params(model: LoadedModel, path: Path) -> tuple[Params, ParamsFile]:
    """Validate a params file against the model's `Params`, before anything loads, and record where it came from."""
    raw = path.read_bytes()
    try:
        params = model.params.model_validate_json(raw)
    except ValueError as error:
        error.add_note(f"while reading {path} as {model.name}'s params")
        raise
    head, _ = checkout(path.resolve().parent)
    return params, ParamsFile(path=str(path), sha256=hashlib.sha256(raw).hexdigest(), git_commit=head)


def datasets_of(model: LoadedModel, data_dir: Path | None) -> dict[str, Dataset]:
    """The datasets a run of the model reads, by attribute: each that has a file in `data_dir`, `<name>.parquet` or
    `<name>.csv`, read from it instead of its source."""
    datasets = declared(model.data)
    return datasets if data_dir is None else {attribute: from_dir(dataset, data_dir) for attribute, dataset in datasets.items()}


def run_model(
    loader: Loader,
    snapshot_root: Root,
    model: LoadedModel,
    params_file: Path,
    *,
    as_of_date: date,
    portfolio_ids: Sequence[str] | None = None,
    data_dir: Path | None = None,
    workers: int = 1,
    labels: Mapping[str, str] = NO_LABELS,
    clock: Callable[[], datetime] = logs.utc_now,
) -> Run:
    """Load the model's data for `as_of_date` and the portfolios, decide each one, and save the snapshot under
    `snapshot_root`. `data_dir` reads each dataset that has a file there instead of its source. Without
    `portfolio_ids`, the run decides every portfolio the model lists; a model that lists none must be given them."""
    params, params_file_info = read_params(model, params_file)
    snapshot_root.make_dir()  # storage that cannot be written fails the run before it loads, not after it decides
    run_id = str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    log.info("starting run", extra={"trellis_version": trellis.__version__, "model_module": model.module, "params": str(params_file), "as_of_date": as_of_date})
    started_at = clock()
    datasets = datasets_of(model, data_dir)
    loaded = load_data(loader, datasets, as_of_date, None if portfolio_ids is None else list(dict.fromkeys(portfolio_ids)))
    frames, portfolio_ids = loaded.frames, loaded.portfolio_ids
    loaded_at = clock()
    data = model.data(frames, as_of_date=as_of_date)
    decided = decide_all(model, params, data, portfolio_ids, workers=workers)
    info = RunInfo(
        run_id=run_id,
        trellis_version=trellis.__version__,
        model=ModelInfo(name=model.name, module=model.module),
        as_of_date=as_of_date,
        portfolios=portfolio_ids,
        params=params.model_dump(mode="json"),
        params_file=params_file_info,
        labels=dict(labels),
        code=Code.of(model.directory),
        workers=workers,
        started_at=started_at,
        loaded_at=loaded_at,
        finished_at=clock(),
        datasets=loaded.reads,
        order=decided.order,
        replay=None,
    )
    save(snapshot_root, info, frames, model.results, decided.outcomes, dropped=loaded.dropped)
    return Run(run_id, info, data, model.results, decided.outcomes)


@dataclass(frozen=True)
class Snapshot:
    """A saved run, opened with the code you have now: its record, its model, the params it ran with, and its data."""

    root: Root
    info: RunInfo
    model: LoadedModel
    params: Params
    """The run's params, validated by the model's `Params` as it is now."""
    data: Datasets
    """Each dataset as the run loaded it, validated by the model's datasets as they are now."""

    def turns(self) -> Turns:
        """For a model that decides in turn, what each portfolio saw: the run's order, and its accepted portfolios'
        results, typed by the model's row models as they are now."""
        if self.info.order is None:
            msg = f"{self.root.location} did not decide in turn: it was saved before {self.model.name} exported order"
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
    return Snapshot(root, info, model, params, model.data(read_inputs(root, declared(model.data)), as_of_date=info.as_of_date))


def replay_run(
    snapshot: Root,
    snapshot_root: Root,
    *,
    params_file: Path | None = None,
    portfolio_ids: Sequence[str] | None = None,
    workers: int = 1,
    labels: Mapping[str, str] = NO_LABELS,
    clock: Callable[[], datetime] = logs.utc_now,
) -> Run:
    """Decide a saved run again on the datasets its snapshot holds, with the code you have now and, if given, other
    params, and save it as a new run under `snapshot_root`. A replay of a subset of portfolios replays that subset; for a
    model that decides in turn, each of them decides alone, given the saved results of the portfolios before it in the
    saved order, so it sees exactly what it saw."""
    started_at = clock()
    saved = open_snapshot(snapshot)
    model, run_id = saved.model, str(uuid.uuid7())
    logs.bind(run_id=run_id, model=model.name)
    log.info("starting replay", extra={"trellis_version": trellis.__version__, "of": saved.info.run_id, "params": str(params_file) if params_file else "as saved"})
    params, params_file_info = read_params(model, params_file) if params_file else (saved.params, saved.info.params_file)
    only = saved.portfolios(portfolio_ids)
    loaded_at = clock()
    turns = saved.turns() if model.order is not None and only is not None else None
    decided = decide_all(model, params, saved.data, saved.info.portfolios, workers=workers, only=only, turns=turns)
    info = RunInfo(
        run_id=run_id,
        trellis_version=trellis.__version__,
        model=ModelInfo(name=model.name, module=model.module),
        as_of_date=saved.info.as_of_date,
        portfolios=saved.info.portfolios,
        params=params.model_dump(mode="json"),
        params_file=params_file_info,
        labels=dict(labels),
        code=Code.of(model.directory),
        workers=workers,
        started_at=started_at,
        loaded_at=loaded_at,
        finished_at=clock(),
        datasets=None,
        order=decided.order,
        replay=Replayed(of=saved.info.run_id, portfolios=only),
    )
    save(snapshot_root, info, saved.data.frames, model.results, decided.outcomes)
    return Run(run_id, info, saved.data, model.results, decided.outcomes)


def from_dir(dataset: Dataset, directory: Path) -> Dataset:
    """The dataset read from `directory`, as `<name>.parquet` or `<name>.csv`, where it has a file there."""
    for suffix in (".parquet", ".csv"):
        if (file := directory / f"{dataset.name}{suffix}").exists():
            return dataset.file(file)
    return dataset
