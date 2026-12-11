"""A snapshot of every run: what it was asked, the datasets it loaded and every portfolio's results, so any decision can
be explained and replayed. One directory per run under the snapshot root:

    RUN_ID/
      run.json                  RunInfo
      inputs/NAME.parquet       each dataset as loaded
      dropped/NAME.parquet      only for a dataset that dropped rows: the rows as text, plus `reason`
      portfolios.parquet        portfolio_id, status ("accepted" or "rejected"), seconds
      reasons.parquet           portfolio_id, reason
      metrics.parquet           portfolio_id, metric, value
      results/NAME.parquet      portfolio_id and the table's columns, for every decided portfolio
      groups.parquet            group_id, seconds: only for a run whose plan has a group
      group_metrics.parquet     group_id, metric, value: likewise

What a model derived from its datasets is not saved: replay derives it again with the same code. A run is saved in two
phases: once its data has loaded, `inputs/`, `dropped/` and `run.json` with `state: "loaded"`, so a run that fails
while deciding still replays; once it has decided, the rest, and `run.json` again with `state: "decided"`. Each file is
written whole, under a temporary name, up to `WRITERS` at once, and `run.json` last in each phase, once every other file
of it has landed."""

import logging
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self, override

import numpy as np
import pandas as pd
import pyarrow as pa
from fi_core import logs
from fi_core.data.dataset import Dataset
from fi_core.data.layers import Patched
from fi_core.data.loader import DatasetRead
from fi_core.data.row import arrow_schema, schema_with_key
from fi_core.data.row import frame as arrow_to_frame
from fi_core.data.shadow import ShadowReport
from fi_core.storage import Root
from pydantic import AwareDatetime, Field, JsonValue, PlainSerializer, PlainValidator, WithJsonSchema, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from trellis.contract import PORTFOLIO_ID, Results, Tables, stack
from trellis.deciding import GroupOutcome, Outcome
from trellis.frames import stacked_schema, to_arrow, typed
from trellis.labels import ORCHESTRATOR_RUN_ID_LABEL, REQUEST_ID_LABEL, RUN_KIND_LABEL, SCHEDULE_LABEL, STANDARD_LABELS, TRIGGERED_BY_LABEL, RunKind
from trellis.plan import Plan
from trellis.schema import Id, Model, Row

log = logging.getLogger(__name__)

__all__ = ["ORCHESTRATOR_RUN_ID_LABEL", "REQUEST_ID_LABEL", "RUN_KIND_LABEL", "SCHEDULE_LABEL", "STANDARD_LABELS", "TRIGGERED_BY_LABEL", "RunKind"]
"""The standard label keys, from `trellis.labels`, beside `RunInfo.labels`; the module's own names need no listing."""

WRITERS = 4
"""Parquet files a phase writes at once: enough that one file's upload overlaps another's compression, and few enough
to leave the cores to the processes deciding portfolios."""
PER_ROW_GROUP_SIZE = 65_536
"""Row-group size for `per`-partitioned input tables sorted by portfolio id, enabling Parquet row-group pruning on subset reads."""


class _Built(BaseSettings):
    """What an image says about itself: the commit, baked in at build (`--build-arg GIT_SHA`), and the image, which the
    scheduler sets."""

    model_config = SettingsConfigDict(env_prefix="TRELLIS_", extra="ignore", frozen=True)

    git_sha: str | None = None
    image: str | None = None


class Code(Model):
    """The model's code a run ran, as `run.json` records it."""

    git_sha: str | None
    """The commit: `TRELLIS_GIT_SHA`, baked into the image, or else the HEAD of the checkout the model's module is in.
    Null when neither is known."""
    image: str | None
    """The image, from `TRELLIS_IMAGE`. Null outside an image."""
    dirty: bool | None
    """Whether the checkout had changes not yet committed, so `git_sha` is not the whole story. Null in an image."""

    @classmethod
    def of(cls, where: Path) -> Self:
        """The code in the checkout that holds `where`, or the image's."""
        built = _Built()
        if built.git_sha is not None:
            return cls(git_sha=built.git_sha, image=built.image, dirty=None)
        head, dirty = checkout(where)
        return cls(git_sha=head, image=built.image, dirty=dirty)


class ModelInfo(Model):
    name: str
    """As the run named it: an entry point's name, or a module path."""
    module: str


class ParamsFile(Model):
    """The file a run's params came from."""

    path: str
    """As given."""
    sha256: str
    """Of the file's bytes."""
    git_commit: str | None
    """The HEAD of the checkout the file is in, such as the templates repo's; null outside one."""


class Replayed(Model):
    of: str
    """The run a replay replayed."""
    portfolios: list[str] | None = None
    """The subset a replay saved before 0.4 decided; null for every portfolio of that run, as every replay decides now."""


class BlotterProvenance(Model):
    """Approval provenance for an assembled blotter folder delivered by `trellis publish`."""

    blotter_id: str
    approver: str
    approved_at: AwareDatetime
    content_hash: str
    sources: dict[str, str]
    """Each approved `portfolio_id` mapped to the `run_id` its decision came from."""
    overrides_hash: str | None = None


SavedPlan = Annotated[
    Plan,
    PlainValidator(Plan.from_json),
    PlainSerializer(Plan.to_json, return_type=JsonValue),
    WithJsonSchema({"description": "a portfolio id; {group, portfolios}; or {series: [...]} or {parallel: [...]}, of plans"}),
]
"""A `trellis.Plan` as `run.json` holds it."""


class RunInfo(Model):
    """A snapshot's `run.json`: what the run was asked, with which code and data, and when. It holds nothing the
    snapshot's other files hold. A field added after 0.1.0 has a default, so older snapshots still load."""

    state: Literal["loaded", "decided"] = "decided"
    """`loaded`: its data is saved, and it has not decided, or failed while it did. `decided`: every file is saved."""

    run_id: str
    """A UUIDv7, which names the directory and sorts by when runs started."""
    trellis_version: str
    model: ModelInfo
    as_of_date: date
    portfolios: list[Id]
    """Every portfolio the run loaded and decided, in the order asked; a replay keeps its run's."""
    params: dict[str, JsonValue]
    """Every param the run decided with, defaults included, as JSON."""
    params_file: ParamsFile | None = None
    """Where they came from: for a replay with its run's params, that run's file. Null for params given as a mapping or
    an instance from Python."""
    labels: dict[str, str]
    """Set by whoever started the run (`--label key=value`), such as `purpose=production` or Airflow's DAG run."""
    code: Code
    workers: int
    """Worker processes. A solve that stops at its time limit depends on how many solves shared the machine."""
    started_at: AwareDatetime
    """When the run started, before it loaded anything. Times are UTC."""
    loaded_at: AwareDatetime
    """When every dataset had loaded; for a replay, when its snapshot had been read."""
    finished_at: AwareDatetime | None = None
    """When the last decision was made, just before the results were written; null for a run that has not decided."""
    datasets: dict[str, DatasetRead] | None
    """How each dataset was got: its source or the layer that answered it, its rows, the rows it dropped, its seconds
    and retries. Null for a replay saved before 0.3, whose data was the run's it replayed."""
    environment: str | None = None
    """The environment its sources were defined by, `TRELLIS_ENVIRONMENT`; null for a run on files alone."""
    patches: list[Patched] = Field(default_factory=list)
    """Each patch file that applied, with the rows it changed."""
    layers: list[str] = Field(default_factory=list)
    """The layers the run was given, by name, as `folder:PATH` or `run:RUN_ID`: its fixture and `--data`, never the
    environment's own data folders, which are how that environment reads its sources."""
    plan: SavedPlan | None = None
    """How its portfolios were planned to decide, the model's `plan` normalized: a portfolio's id, a group, or a series
    or parallel of plans. Null for a model that decides each portfolio alone, at once, with no `plan`, for a run that
    has not decided, and for one with no listed portfolio. A run saved by 0.3 with an `order` reads as a series of it."""
    replay: Replayed | None
    """A replay only: the run it replayed."""
    blotter: BlotterProvenance | None = None
    """Set only on an assembled, approved blotter snapshot eligible for reviewed delivery."""

    @model_validator(mode="before")
    @classmethod
    def _read_older(cls, values: object) -> object:
        """A 0.3 run's `order` as a series of its portfolios; and the `groups` of a run saved before 0.4 was released,
        whose groups `groups.parquet` keeps, dropped."""
        if not isinstance(values, dict) or ("order" not in values and "groups" not in values):
            return values
        found = {key: value for key, value in values.items() if key not in ("order", "groups")}
        if isinstance(order := values.get("order"), list) and order and found.get("plan") is None:
            found["plan"] = {"series": order}
        return found

    @property
    def kind(self) -> Literal["replay", "what-if", "run"]:
        """`replay`, a saved run decided again; `what-if`, a run given layers (a fixture or `--data`) or patches; `run`,
        a run of its data as its environment's sources gave it."""
        if self.replay is not None:
            return "replay"
        return "what-if" if self.layers or self.patches else "run"

    @property
    def original(self) -> bool:
        """A run of its data as its environment's sources gave it: not a replay, and given no layers and no patches.
        Only such a run is `latest` or `prev`, or replayed by `regress`."""
        return self.kind == "run"


class PortfolioRow(Row):
    """One per portfolio the run decided."""

    portfolio_id: Id
    status: Literal["accepted", "rejected"]
    """`accepted`: its hooks raised nothing and its results carry no reasons. `rejected`: `reasons.parquet` says why."""
    seconds: float
    """To prepare and decide the portfolio; for a portfolio decided in a group, to prepare it, and its equal share of its
    group's call, so the portfolios' seconds sum to the run's."""


class GroupRow(Row):
    """One per group of portfolios decided together; which portfolios are in it, `run.json`'s `plan` says."""

    group_id: Id
    seconds: float
    """The wall time of the group's `decide_group` call."""


class GroupMetricRow(Row):
    """A number a model reported for a group, one row per group and metric."""

    group_id: Id
    metric: str
    value: float


class ReasonRow(Row):
    """Why a portfolio was rejected, one row per reason."""

    portfolio_id: Id
    reason: str


class MetricRow(Row):
    """A number a model reported, one row per portfolio and metric."""

    portfolio_id: Id
    metric: str
    value: float


def result_frames(results: type[Results], outcomes: Sequence[Outcome]) -> dict[str, pd.DataFrame]:
    """The outcomes as a snapshot saves them, by file name without `.parquet`: a row per portfolio, reason and metric,
    and each result table, `results/NAME`, of every decided portfolio, accepted or not."""
    start = time.perf_counter()
    portfolios = [{"portfolio_id": o.portfolio_id, "status": "accepted" if o.accepted else "rejected", "seconds": o.seconds} for o in outcomes]
    reasons = [{"portfolio_id": o.portfolio_id, "reason": reason} for o in outcomes for reason in o.reasons]
    metrics = [{"portfolio_id": o.portfolio_id, "metric": name, "value": value} for o in outcomes if o.stacked is not None for name, value in o.metrics.items()]
    meta = {
        "portfolios": typed(PortfolioRow, [pd.DataFrame(portfolios)], name="portfolios"),
        "reasons": typed(ReasonRow, [pd.DataFrame(reasons)], name="reasons"),
        "metrics": typed(MetricRow, [pd.DataFrame(metrics)], name="metrics"),
    }
    meta_ms = logs.ms_since(start)
    stack_start = time.perf_counter()
    tables = {f"results/{name}": frame for name, frame in stacked_tables(results, outcomes).tables.items()}
    stack_ms = logs.ms_since(stack_start)
    log.debug("built result frames", extra={"portfolios": len(outcomes), "meta_ms": meta_ms, "stack_ms": stack_ms, "ms": logs.ms_since(start)})
    return meta | tables


def stacked_tables(results: type[Results], outcomes: Sequence[Outcome]) -> Tables:
    """Each result table of every decided portfolio, accepted or not, as its step stacked it, with `portfolio_id` first,
    in the order of `outcomes`: each step's frames joined once, not each portfolio's stacked again."""
    steps = list({id(o.stacked): o.stacked for o in outcomes if o.stacked is not None}.values())
    kept = {o.portfolio_id for o in outcomes if o.stacked is not None}
    rank = {o.portfolio_id: i for i, o in enumerate(outcomes)}
    empty = stack(results, ()).tables
    tables = {}
    for name, frame in empty.items():
        found = [step.frames[name] for step in steps if len(step.frames[name])]
        if not found:
            tables[name] = frame
            continue
        joined = pd.concat(found, ignore_index=True) if len(found) > 1 else found[0].reset_index(drop=True)
        joined = joined[joined[PORTFOLIO_ID].isin(kept)]
        order = np.argsort(joined[PORTFOLIO_ID].map(rank).to_numpy(), kind="stable")
        tables[name] = joined.take(order).reset_index(drop=True)
    return Tables(tables)


def group_frames(groups: Sequence[GroupOutcome]) -> dict[str, pd.DataFrame]:
    """Each group's seconds and metrics, as a snapshot saves them, by file name without `.parquet`."""
    rows = [{"group_id": group.group_id, "seconds": group.seconds} for group in groups]
    metrics = [{"group_id": group.group_id, "metric": name, "value": value} for group in groups for name, value in group.metrics.items()]
    return {"groups": typed(GroupRow, [pd.DataFrame(rows)], name="groups"), "group_metrics": typed(GroupMetricRow, [pd.DataFrame(metrics)], name="group_metrics")}


def save_loaded(
    root: Root,
    info: RunInfo,
    inputs: Mapping[str, pd.DataFrame],
    *,
    datasets: Mapping[str, Dataset] | None = None,
    dropped: Mapping[str, pd.DataFrame] | None = None,
    shadow: Mapping[str, ShadowReport] | None = None,
) -> Root:
    """The first phase: `root/RUN_ID/inputs/`, the datasets the run loaded, by name, `dropped/`, the rows each dropped,
    if any, `shadow/`, any shadow reconciliation diffs, and then `run.json`, as `info` says, its state `loaded`.
    When `datasets` is given, each input is written in its canonical Arrow schema with field and `fi.key` metadata, and
    `per`-partitioned inputs are sorted by `per` with bounded row groups so subset reads prune row groups."""
    start = time.perf_counter()
    path = root / info.run_id
    by_name = {ds.name: ds for ds in (datasets or {}).values()}
    files: list[tuple[Root, pd.DataFrame, pa.Schema | None, int | None]] = []
    for name, frame in inputs.items():
        ds = by_name.get(name)
        schema = schema_with_key(arrow_schema(ds.row), ds.key) if ds is not None else None
        out_frame = frame
        rg_size: int | None = None
        if ds is not None and ds.per is not None and len(frame):
            out_frame = frame.sort_values(ds.per, kind="mergesort").reset_index(drop=True)
            rg_size = PER_ROW_GROUP_SIZE
        files.append((path / "inputs" / f"{name}.parquet", out_frame, schema, rg_size))
    files.extend((path / "dropped" / f"{name}.parquet", rows, None, None) for name, rows in (dropped or {}).items() if len(rows))
    files.extend((path / "shadow" / f"{name}.parquet", report.diffs, None, None) for name, report in (shadow or {}).items() if len(report.diffs))
    frames_start = time.perf_counter()
    _write_frames(files)
    frames_ms = logs.ms_since(frames_start)
    json_start = time.perf_counter()
    (path / "run.json").write_bytes(info.model_dump_json(indent=2).encode())
    run_json_ms = logs.ms_since(json_start)
    log.info("saved the run's data in %s", path.location, extra={"files": len(files), "frames_ms": frames_ms, "run_json_ms": run_json_ms, "ms": logs.ms_since(start)})
    return path


def save_decided(path: Root, info: RunInfo, results: type[Results], outcomes: Sequence[Outcome], groups: Sequence[GroupOutcome] = ()) -> Root:
    """The second phase, in the run's folder: each portfolio's status, reasons and metrics, each result table (in its
    canonical stacked Arrow schema with field and `fi.key` metadata), for a model that decides together each group's
    seconds and metrics, and then `run.json` again, as `info` says, its state `decided`."""
    start = time.perf_counter()
    frames_build_start = time.perf_counter()
    frames = result_frames(results, outcomes)
    result_frames_ms = logs.ms_since(frames_build_start)
    group_build_start = time.perf_counter()
    if groups:
        frames = frames | group_frames(groups)
    group_frames_ms = logs.ms_since(group_build_start)
    schemas: dict[str, pa.Schema] = {
        "portfolios": schema_with_key(arrow_schema(PortfolioRow), (PORTFOLIO_ID,)),
        "reasons": arrow_schema(ReasonRow),
        "metrics": schema_with_key(arrow_schema(MetricRow), (PORTFOLIO_ID, "metric")),
        "groups": schema_with_key(arrow_schema(GroupRow), ("group_id",)),
        "group_metrics": schema_with_key(arrow_schema(GroupMetricRow), ("group_id", "metric")),
    }
    for name, table in results.declared().items():
        key = (PORTFOLIO_ID, *table.key) if table.key else ()
        schemas[f"results/{name}"] = schema_with_key(stacked_schema(table.row), key)
    write_start = time.perf_counter()
    files = [(path / f"{name}.parquet", frame, schemas.get(name), None) for name, frame in frames.items()]
    _write_frames(files)
    write_ms = logs.ms_since(write_start)
    json_start = time.perf_counter()
    (path / "run.json").write_bytes(info.model_dump_json(indent=2).encode())
    run_json_ms = logs.ms_since(json_start)
    log.info(
        "saved snapshot %s",
        path.location,
        extra={"files": len(files), "result_frames_ms": result_frames_ms, "group_frames_ms": group_frames_ms, "write_ms": write_ms, "run_json_ms": run_json_ms, "ms": logs.ms_since(start)},
    )
    return path


def save(
    root: Root,
    info: RunInfo,
    inputs: Mapping[str, pd.DataFrame],
    results: type[Results],
    outcomes: Sequence[Outcome],
    *,
    datasets: Mapping[str, Dataset] | None = None,
    dropped: Mapping[str, pd.DataFrame] | None = None,
    shadow: Mapping[str, ShadowReport] | None = None,
    groups: Sequence[GroupOutcome] = (),
) -> Root:
    """Both phases at once, for a run whose data and results are both in hand."""
    path = save_loaded(root, info.model_copy(update={"state": "loaded"}), inputs, datasets=datasets, dropped=dropped, shadow=shadow)
    return save_decided(path, info.model_copy(update={"state": "decided"}), results, outcomes, groups)


def _write_frames(files: Sequence[tuple[Root, pd.DataFrame, pa.Schema | None, int | None]]) -> None:
    """Each frame to its file, up to `WRITERS` at once. Every write has finished, or failed, when this returns, and the
    first to fail raises, so the `run.json` written after never stands for a phase whose files did not all land."""
    for folder in {file.parent.path: file.parent for file, _, _, _ in files}.values():
        folder.make_dir()  # each once, before the writes race to make it
    with ThreadPoolExecutor(max_workers=WRITERS, thread_name_prefix="trellis-write") as pool:
        for written in [pool.submit(write_frame, file, frame, schema=schema, row_group_size=rg) for file, frame, schema, rg in files]:
            written.result()


def write_frame(file: Root, frame: pd.DataFrame, *, schema: pa.Schema | None = None, row_group_size: int | None = None) -> None:
    """`frame` as Parquet, in its canonical Arrow `schema` when given (preserving field/schema metadata, nullability and
    types), compressed with zstd."""
    start = time.perf_counter()
    table = to_arrow(frame, schema) if schema is not None else pa.Table.from_pandas(frame, preserve_index=False)
    arrow_ms = logs.ms_since(start)
    io_start = time.perf_counter()
    file.write_arrow_table(table, row_group_size=row_group_size)
    io_ms = logs.ms_since(io_start)
    log.debug("wrote parquet frame", extra={"file": file.name, "rows": len(frame), "cols": len(frame.columns), "arrow_ms": arrow_ms, "io_ms": io_ms, "ms": logs.ms_since(start)})


def read_frame(file: Root) -> pd.DataFrame:
    """A frame `write_frame` wrote, read through `fi_core.data.frame` so dtypes match the canonical Arrow schema."""
    return arrow_to_frame(file.read_arrow_table())


class _LazyFrames(Mapping[str, pd.DataFrame]):
    """Lazy mapping of Parquet files in a snapshot directory (`inputs/` or `results/`), loaded on first access."""

    def __init__(self, folder: Root) -> None:
        self._files = {file.name.removesuffix(".parquet"): file for file in folder.children() if file.name.endswith(".parquet")} if folder.is_dir() else {}
        self._cache: dict[str, pd.DataFrame] = {}

    @override
    def __getitem__(self, name: str) -> pd.DataFrame:
        if name not in self._files:
            raise KeyError(name)
        if name not in self._cache:
            self._cache[name] = read_frame(self._files[name])
        return self._cache[name]

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(self._files)

    @override
    def __len__(self) -> int:
        return len(self._files)


@dataclass
class OpenedRun:
    """A saved snapshot opened without importing its model: `info`, lazy `inputs` and `tables`, plus status/metrics."""

    folder: Root
    info: RunInfo

    def __post_init__(self) -> None:
        self._inputs = _LazyFrames(self.folder / "inputs")
        self._tables = _LazyFrames(self.folder / "results")

    @property
    def inputs(self) -> Mapping[str, pd.DataFrame]:
        return self._inputs

    @property
    def tables(self) -> Mapping[str, pd.DataFrame]:
        return self._tables

    @property
    def portfolios(self) -> pd.DataFrame:
        return read_frame(self.folder / "portfolios.parquet")

    @property
    def reasons(self) -> pd.DataFrame:
        return read_frame(self.folder / "reasons.parquet")

    @property
    def metrics(self) -> pd.DataFrame:
        return read_frame(self.folder / "metrics.parquet")

    @property
    def groups(self) -> pd.DataFrame | None:
        file = self.folder / "groups.parquet"
        return read_frame(file) if file.exists() else None

    @property
    def group_metrics(self) -> pd.DataFrame | None:
        file = self.folder / "group_metrics.parquet"
        return read_frame(file) if file.exists() else None


def open_run_folder(folder: Root) -> OpenedRun:
    """Open a snapshot folder lazily without importing its model."""
    return OpenedRun(folder=folder, info=read_info(folder))


def is_snapshot(root: Root) -> bool:
    """Whether `root` is a saved run: it has a `run.json`."""
    return (root / "run.json").exists()


def read_info(snapshot: Root) -> RunInfo:
    if not (snapshot / "run.json").exists():
        msg = f"{snapshot.location} has no run.json: it is not a snapshot"
        raise FileNotFoundError(msg)
    try:
        return RunInfo.model_validate_json((snapshot / "run.json").read_bytes())
    except ValueError as error:
        error.add_note(f"while reading {snapshot.location}/run.json, which an older trellis may have written")
        raise


def read_inputs(snapshot: Root, datasets: Mapping[str, Dataset]) -> dict[str, pd.DataFrame]:
    """The datasets a run loaded, by name, each validated as a load validates it. A snapshot saved before a row model
    gained a field with a default reads it as that default, and a column the row model dropped is ignored; any other
    change to a row model since the run fails here, naming the dataset and the column."""
    frames = {}
    for dataset in datasets.values():
        file = snapshot / "inputs" / f"{dataset.name}.parquet"
        if not file.exists():
            msg = f"{snapshot.location} has no {dataset.name} dataset: the run was saved before the model read it"
            raise FileNotFoundError(msg)
        try:
            frames[dataset.name] = dataset.saved(file.read_arrow_table())
        except ValueError as error:
            error.add_note(f"while reading {file.location}")
            raise
    return frames


@dataclass(frozen=True)
class Saved:
    """A snapshot's results, as `read_results` reads them."""

    portfolios: pd.DataFrame
    """A row per portfolio: `portfolio_id`, `status` and `seconds`."""
    reasons: pd.DataFrame
    metrics: pd.DataFrame
    tables: Tables
    """Each result table, by name, of every decided portfolio, accepted or not."""
    groups: pd.DataFrame | None = None
    """For a model that decides together, a row per group: `group_id` and `seconds`; None for one that does not, or a
    snapshot saved before 0.4."""
    group_metrics: pd.DataFrame | None = None
    """For a model that decides together, a row per group and metric: `group_id`, `metric` and `value`."""


def read_results(snapshot: Root) -> Saved:
    """A snapshot's portfolios, reasons, metrics and result tables, and its groups' seconds and metrics if it has them."""
    tables = {file.name.removesuffix(".parquet"): read_frame(file) for file in (snapshot / "results").children() if file.name.endswith(".parquet")}
    portfolios, reasons, metrics = (read_frame(snapshot / f"{name}.parquet") for name in ("portfolios", "reasons", "metrics"))
    groups, group_metrics = ((read_frame(file) if (file := snapshot / f"{name}.parquet").exists() else None) for name in ("groups", "group_metrics"))
    return Saved(portfolios, reasons, metrics, Tables(tables), groups, group_metrics)


def checkout(where: Path) -> tuple[str | None, bool | None]:
    """The git checkout that holds `where`: its HEAD, and whether it has changes not yet committed. Neither outside
    one, as for an installed package."""
    try:
        head = _git(where, "rev-parse", "HEAD")
        status = _git(where, "status", "--porcelain")
    except OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired:  # no git, or not a checkout
        return None, None
    return head, bool(status)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=10).stdout.strip()  # noqa: S603, S607 -- fixed arguments; git from PATH, as a developer runs it
