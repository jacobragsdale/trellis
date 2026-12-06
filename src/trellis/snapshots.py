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

What a model derived from its datasets is not saved: replay derives it again with the same code. A run is saved in two
phases: once its data has loaded, `inputs/`, `dropped/` and `run.json` with `state: "loaded"`, so a run that fails
while deciding still replays; once it has decided, the rest, and `run.json` again with `state: "decided"`. Each file is
written whole, under a temporary name, up to `WRITERS` at once, and `run.json` last in each phase, once every other file
of it has landed."""

import logging
import subprocess
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, Self

import pandas as pd
from pydantic import AwareDatetime, Field, JsonValue
from pydantic_settings import BaseSettings, SettingsConfigDict

from trellis.contract import Results, Tables, stack
from trellis.data.dataset import Dataset
from trellis.data.frames import conform, to_columns
from trellis.data.layers import Patched
from trellis.data.loader import DatasetRead
from trellis.data.shadow import ShadowReport
from trellis.deciding import Outcome
from trellis.labels import ORCHESTRATOR_RUN_ID_LABEL, REQUEST_ID_LABEL, RUN_KIND_LABEL, SCHEDULE_LABEL, STANDARD_LABELS, TRIGGERED_BY_LABEL, RunKind
from trellis.schema import Id, Model, Row
from trellis.storage import Root

log = logging.getLogger(__name__)

__all__ = ["ORCHESTRATOR_RUN_ID_LABEL", "REQUEST_ID_LABEL", "RUN_KIND_LABEL", "SCHEDULE_LABEL", "STANDARD_LABELS", "TRIGGERED_BY_LABEL", "RunKind"]
"""The standard label keys, from `trellis.labels`, beside `RunInfo.labels`; the module's own names need no listing."""

WRITERS = 4
"""Parquet files a phase writes at once: enough that one file's upload overlaps another's compression, and few enough
to leave the cores to the processes deciding portfolios."""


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
    portfolios: list[str] | None
    """The subset it decided; null for every portfolio of that run."""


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
    order: list[Id] | None = None
    """For a model that decides in turn, the order its portfolios decided in, one at a time; null when they decided at
    once. A replay of some portfolios keeps its run's."""
    replay: Replayed | None
    """A replay only: the run it replayed, and the portfolios it decided."""

    @property
    def original(self) -> bool:
        """A run of its data as its sources and layers gave it: not a replay, and with no patch applied. Only such a
        run is `latest`, replayed by `regress`, or delivered by `trellis run`: a what-if never is."""
        return self.replay is None and not self.patches


class PortfolioRow(Row):
    """One per portfolio the run decided."""

    portfolio_id: Id
    status: Literal["accepted", "rejected"]
    """`accepted`: its hooks raised nothing and its results carry no reasons. `rejected`: `reasons.parquet` says why."""
    seconds: float
    """To prepare and decide the portfolio."""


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
    portfolios = [{"portfolio_id": o.portfolio_id, "status": "accepted" if o.accepted else "rejected", "seconds": o.seconds} for o in outcomes]
    reasons = [{"portfolio_id": o.portfolio_id, "reason": reason} for o in outcomes for reason in o.reasons]
    metrics = [{"portfolio_id": o.portfolio_id, "metric": name, "value": value} for o in outcomes if o.results for name, value in o.results.metrics.items()]
    tables = stack(results, ((o.portfolio_id, o.results) for o in outcomes if o.results is not None))
    return {
        "portfolios": conform(PortfolioRow, [pd.DataFrame(portfolios)], name="portfolios"),
        "reasons": conform(ReasonRow, [pd.DataFrame(reasons)], name="reasons"),
        "metrics": conform(MetricRow, [pd.DataFrame(metrics)], name="metrics"),
    } | {f"results/{name}": frame for name, frame in tables.tables.items()}


def save_loaded(root: Root, info: RunInfo, inputs: Mapping[str, pd.DataFrame], *, dropped: Mapping[str, pd.DataFrame] | None = None, shadow: Mapping[str, ShadowReport] | None = None) -> Root:
    """The first phase: `root/RUN_ID/inputs/`, the datasets the run loaded, by name, `dropped/`, the rows each dropped,
    if any, `shadow/`, any shadow reconciliation diffs, and then `run.json`, as `info` says, its state `loaded`.
    Returns the run's folder."""
    path = root / info.run_id
    _write_frames(
        [(path / "inputs" / f"{name}.parquet", frame) for name, frame in inputs.items()]
        + [(path / "dropped" / f"{name}.parquet", rows) for name, rows in (dropped or {}).items() if len(rows)]
        + [(path / "shadow" / f"{name}.parquet", report.diffs) for name, report in (shadow or {}).items() if len(report.diffs)]
    )
    (path / "run.json").write_bytes(info.model_dump_json(indent=2).encode())
    log.info("saved the run's data in %s", path.location)
    return path


def save_decided(path: Root, info: RunInfo, results: type[Results], outcomes: Sequence[Outcome]) -> Root:
    """The second phase, in the run's folder: each portfolio's status, reasons and metrics, each result table, and then
    `run.json` again, as `info` says, its state `decided`."""
    _write_frames([(path / f"{name}.parquet", frame) for name, frame in result_frames(results, outcomes).items()])
    (path / "run.json").write_bytes(info.model_dump_json(indent=2).encode())
    log.info("saved snapshot %s", path.location)
    return path


def save(
    root: Root,
    info: RunInfo,
    inputs: Mapping[str, pd.DataFrame],
    results: type[Results],
    outcomes: Sequence[Outcome],
    *,
    dropped: Mapping[str, pd.DataFrame] | None = None,
    shadow: Mapping[str, ShadowReport] | None = None,
) -> Root:
    """Both phases at once, for a run whose data and results are both in hand."""
    path = save_loaded(root, info.model_copy(update={"state": "loaded"}), inputs, dropped=dropped, shadow=shadow)
    return save_decided(path, info.model_copy(update={"state": "decided"}), results, outcomes)


def _write_frames(files: Sequence[tuple[Root, pd.DataFrame]]) -> None:
    """Each frame to its file, up to `WRITERS` at once. Every write has finished, or failed, when this returns, and the
    first to fail raises, so the `run.json` written after never stands for a phase whose files did not all land."""
    for folder in {file.parent.path: file.parent for file, _ in files}.values():
        folder.make_dir()  # each once, before the writes race to make it
    with ThreadPoolExecutor(max_workers=WRITERS, thread_name_prefix="trellis-write") as pool:
        for written in [pool.submit(file.write_frame, frame) for file, frame in files]:
            written.result()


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
            frames[dataset.name] = dataset.to_frame(to_columns(file.read_frame()[0]), saved=True)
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


def read_results(snapshot: Root) -> Saved:
    """A snapshot's portfolios, reasons, metrics and result tables."""
    tables = {file.name.removesuffix(".parquet"): file.read_frame()[0] for file in (snapshot / "results").children() if file.name.endswith(".parquet")}
    portfolios, reasons, metrics = ((snapshot / f"{name}.parquet").read_frame()[0] for name in ("portfolios", "reasons", "metrics"))
    return Saved(portfolios, reasons, metrics, Tables(tables))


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
