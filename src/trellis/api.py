"""Running a model from Python, as a model's `main.py` or a notebook does: `load`, `decide`, `run`, `replay` and `sweep`,
which `trellis` exports. Each takes the model's module first, `from models.income import model`, and runs as the
command line does, through `trellis.runs`, with three differences that suit an analyst's machine:

- A relative path is the model's folder's, wherever the IDE runs the file from, and `env` is found in the model's folder
  or a folder above it, up to the repo's root.
- The settings file's variables are set for the call alone and restored after it, so calls with different settings
  files do not mix, and logs are text unless the settings say otherwise.
- The snapshot is saved in the repo's `snapshots/`, unless `snapshots` says elsewhere; delete the folder whenever you
  like.

`run` is `load`, a save of what loaded, `decide`, and a save of what decided. `data=` lays folders and saved runs over
the sources, and `patches=` changes rows by key as each dataset lands. An error raises, with its traceback, so a
debugger stops where it surfaced; a hook's error rejects its portfolio alone, and its reason names the line of model
code that raised."""

import copy
import itertools
import os
import sys
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import cast, overload

import pandas as pd
import pyarrow as pa
from dotenv import dotenv_values
from fi_core import io as core_io
from fi_core.data.dataset import Dataset
from fi_core.data.layers import FolderLayer, Layer, Patches, SnapshotLayer, first_date
from fi_core.data.loader import LoadBind as LoadParam
from fi_core.storage import Root

from trellis import engine, models, research
from trellis.context import Context, open_context, read_environment, snapshot_root
from trellis.contract import LISTING, Datasets, declared
from trellis.deciding import decide_all
from trellis.models import LoadedModel
from trellis.runs import ALIASES, NO_LABELS, GivenParams, Run, data_of, latest, load_model, open_snapshot, read_params, replay_run, run_model, today
from trellis.settings import Settings
from trellis.snapshots import OpenedRun, is_snapshot, open_run_folder, read_info

type Model = ModuleType | LoadedModel
type Entries = str | Path | Sequence[str | Path] | None


@overload
def load(
    model: Model,
    *,
    portfolios: Sequence[str] | None = None,
    as_of: date | str | None = None,
    env_file: str | Path | None = ".env",
    data: Entries = None,
    patches: Entries = None,
    snapshots: str | Path | None = None,
) -> Datasets: ...


@overload
def load(
    model: Dataset,
    *,
    portfolios: Sequence[str] | None = None,
    as_of: date | str | None = None,
    environment: str | None = None,
    env_file: str | Path | None = ".env",
    data: Entries = None,
    patches: Entries = None,
    provider: str | None = None,
    **params: LoadParam,
) -> pd.DataFrame: ...


def load(
    model: Model | Dataset,
    *,
    portfolios: Sequence[str] | None = None,
    as_of: date | str | None = None,
    environment: str | None = None,
    env_file: str | Path | None = ".env",
    data: Entries = None,
    patches: Entries = None,
    snapshots: str | Path | LoadParam | None = None,
    provider: str | None = None,
    **params: LoadParam,
) -> Datasets | pd.DataFrame:
    """Load a model's `Data` or a single standalone `Dataset`, saved nowhere, for a notebook, job, API, or data check.

    Given a model module, returns an instance of its `Data` (which you can hand to `decide`). Given a `Dataset`,
    delegates to `fi_core.io.load` and returns its validated `DataFrame` directly."""
    if "env" in params:
        msg = "pass env_file= instead of env= (or environment= for an environments.toml section name)"
        raise TypeError(msg)
    if isinstance(model, Dataset):
        if snapshots is not None:
            msg = "snapshots is not accepted when loading a single Dataset"
            raise TypeError(msg)
        return _load_dataset(model, portfolios=portfolios, as_of=as_of, environment=environment, env_file=env_file, data=data, patches=patches, provider=provider, params=params)
    if provider is not None or environment is not None or params:
        extra = [*(["provider"] if provider is not None else []), *(["environment"] if environment is not None else []), *sorted(params)]
        msg = f"load(model, ...) got unexpected keyword arguments: {extra}"
        raise TypeError(msg)
    snapshot_arg = snapshots if isinstance(snapshots, str | Path) else None
    loaded = _loaded(model)
    settings_file = _settings_file(loaded.directory, env_file)
    with _environment(settings_file):
        settings = Settings()
        roots = _roots(loaded.directory, snapshot_arg, settings, settings_file)
        layers = _layers(loaded, data, roots)
        _needs_settings(loaded, layers, env_file, settings_file)
        as_of_date = _as_of(as_of, layers, settings)
        with _context(settings, settings_file, loaded) as ctx:
            found = load_model(ctx.loader, loaded, as_of_date=as_of_date, portfolio_ids=portfolios, layers=layers, patches=_patches(loaded, patches))
    return data_of(loaded, found, as_of_date)


def load_arrow(
    dataset: Dataset,
    *,
    portfolios: Sequence[str] | None = None,
    as_of: date | str | None = None,
    environment: str | None = None,
    env_file: str | Path | None = ".env",
    data: Entries = None,
    patches: Entries = None,
    provider: str | None = None,
    **params: LoadParam,
) -> pa.Table:
    """Load a single standalone `Dataset` as a canonical PyArrow Table conforming to `dataset.arrow_schema()`."""
    if "env" in params:
        msg = "pass env_file= instead of env= (or environment= for an environments.toml section name)"
        raise TypeError(msg)
    return _load_dataset_arrow(dataset, portfolios=portfolios, as_of=as_of, environment=environment, env_file=env_file, data=data, patches=patches, provider=provider, params=params)


def open_run(run: str | Path, *, snapshots: str | Path | None = None, env_file: str | Path | None = ".env") -> OpenedRun:
    """Open a saved run snapshot lazily without importing its model (`info`, `inputs`, `tables`, `portfolios`, `reasons`,
    `metrics`, `groups`, `group_metrics`). `run` may be a snapshot path/URL or a run id under `snapshots` / `snapshots/`."""
    text = str(run)
    if "://" in text:
        return open_run_folder(Root.at(text))
    direct = Path(text)
    if direct.is_dir() and is_snapshot(Root.at(direct)):
        return open_run_folder(Root.at(direct))
    base = Path.cwd()
    settings_file = _settings_file(base, env_file)
    with _environment(settings_file):
        settings = Settings()
        roots = _roots(base, snapshots, settings, settings_file)
        for root in roots:
            candidate = root / text
            if is_snapshot(candidate):
                return open_run_folder(candidate)
    msg = f"no saved run {text!r} found under {[root.location for root in roots]}"
    raise FileNotFoundError(msg)


def _load_dataset(
    dataset: Dataset,
    *,
    portfolios: Sequence[str] | None,
    as_of: date | str | None,
    environment: str | None,
    env_file: str | Path | None,
    data: Entries,
    patches: Entries,
    provider: str | None,
    params: Mapping[str, LoadParam],
) -> pd.DataFrame:
    base = Path.cwd()
    settings_file = _settings_file(base, env_file)
    with _environment(settings_file):
        settings = Settings()
        env_name = environment if environment is not None else settings.environment
        environments = settings.environments
        relative_base = settings_file.parent if settings_file is not None else base
        return core_io.load(
            dataset,
            environment=env_name,
            env_file=None,
            environments=environments,
            as_of=as_of,
            portfolios=portfolios,
            provider=provider,
            data=data,
            patches=patches,
            scope=None,
            environ=None,
            base_dir=relative_base,
            **params,
        )


def _load_dataset_arrow(
    dataset: Dataset,
    *,
    portfolios: Sequence[str] | None,
    as_of: date | str | None,
    environment: str | None,
    env_file: str | Path | None,
    data: Entries,
    patches: Entries,
    provider: str | None,
    params: Mapping[str, LoadParam],
) -> pa.Table:
    base = Path.cwd()
    settings_file = _settings_file(base, env_file)
    with _environment(settings_file):
        settings = Settings()
        env_name = environment if environment is not None else settings.environment
        environments = settings.environments
        relative_base = settings_file.parent if settings_file is not None else base
        return core_io.load_arrow(
            dataset,
            environment=env_name,
            env_file=None,
            environments=environments,
            as_of=as_of,
            portfolios=portfolios,
            provider=provider,
            data=data,
            patches=patches,
            scope=None,
            environ=None,
            base_dir=relative_base,
            **params,
        )


def decide(model: Model, data: Datasets, params: GivenParams | None = None, *, portfolios: Sequence[str] | None = None, workers: int | None = None) -> Run:
    """Decide the portfolios of `data`, the model's `Data`, as `load` returns it or `trellis.testing.data` builds it, in
    memory, saving nothing, and return the run, whose `run_id` is None. `params` is a path, relative to the model's
    folder, a mapping of the whole params, or an instance of the model's `Params`; None is its `params/default.json`.
    `portfolios` defaults to those `data` was loaded for, or else those its `portfolios` dataset lists."""
    loaded = _loaded(model)
    given = params if params is not None else "params/default.json"
    values, _ = read_params(loaded, loaded.directory / given if isinstance(given, str | Path) else given)
    chosen = list(portfolios) if portfolios is not None else data.portfolio_ids
    if chosen is None:
        if LISTING not in declared(loaded.data):
            msg = f"give the portfolios to decide: {loaded.name} lists none, and the data was not loaded for any"
            raise ValueError(msg)
        chosen = list(dict.fromkeys(data.frames[declared(loaded.data)[LISTING].name]["portfolio_id"]))
    with _environment(None):
        decided = decide_all(loaded, values, data, chosen, workers=workers or 1)
    return Run(None, None, data, loaded.results, decided.outcomes, group_outcomes=decided.group_outcomes, plan=decided.plan)


def run(
    model: Model,
    *,
    params: GivenParams = "params/default.json",
    portfolios: Sequence[str] | None = None,
    as_of: date | str | None = None,
    env_file: str | Path | None = ".env",
    data: Entries = None,
    patches: Entries = None,
    workers: int | None = None,
    labels: Mapping[str, str] = NO_LABELS,
    snapshots: str | Path | None = None,
) -> Run:
    """Decide portfolios with `model`, a model's `model.py` module, save the run, print what `trellis run` prints, and
    return the run, whose `status`, `reasons`, `metrics`, `tables` and `all` are tables.

    - `params`: a path, relative to the model's folder, a mapping of the whole params, or an instance of its `Params`.
    - `portfolios`: None decides every portfolio the model lists; a model that lists none must be given them.
    - `as_of`: a date or `YYYY-MM-DD`; None is the first entry of `data`'s date, a folder's `fixture.json` or a saved
      run's, or else today in `TRELLIS_TIMEZONE`.
    - `env_file`: the settings file, which names the environments file and the environment; None reads the process's
      environment alone. A relative environments file is the settings file's folder's.
    - `data`: one entry or a list: a folder whose files, `NAME.csv` or `NAME.parquet`, replace those datasets' sources,
      such as `tests/fixture`; a saved run's path; a run's id; or `"latest"` or `"prev"`. The first entry that has a dataset
      answers it, and a dataset none has is read from its source.
    - `patches`: a folder, or a list of them, of files that change rows by key as each dataset lands.
    - `workers`: processes that decide; None is `TRELLIS_WORKERS`, or 1, which decides in this process.
    - `snapshots`: where to save the run, a path or a URL; None is the repo's `snapshots/`."""
    loaded = _loaded(model)
    settings_file = _settings_file(loaded.directory, env_file)
    with _environment(settings_file):
        settings = Settings()
        roots = _roots(loaded.directory, snapshots, settings, settings_file)
        layers = _layers(loaded, data, roots)
        _needs_settings(loaded, layers, env_file, settings_file)
        with _context(settings, settings_file, loaded) as ctx:
            ran = run_model(
                ctx.loader,
                roots[0],
                loaded,
                loaded.directory / params if isinstance(params, str | Path) else params,
                as_of_date=_as_of(as_of, layers, settings),
                portfolio_ids=portfolios,
                layers=layers,
                patches=_patches(loaded, patches),
                workers=workers or settings.workers,
                labels=labels,
                environment=settings.environment,
            )
    sys.stdout.write(ran.summary())
    return ran


def replay(
    model: Model,
    run: str,
    *,
    params: GivenParams | None = None,
    data: Entries = None,
    patches: Entries = None,
    env_file: str | Path | None = ".env",
    workers: int | None = None,
    labels: Mapping[str, str] = NO_LABELS,
    snapshots: str | Path | None = None,
) -> Run:
    """Decide a saved run of `model` again, whole, with the code you have now and other params if given, save it as a new
    run, print what `trellis replay` prints, and return it. `run` is a run's id, in the repo's `snapshots/` or under the
    settings file's `TRELLIS_SNAPSHOT_ROOT`, such as production's, `"latest"`, `"prev"`, or a snapshot's path or URL. `data` and
    `patches` lay folders and runs over the saved run's data, and a dataset none has, as one the model has gained
    since, is read from its source. To decide a few of its portfolios, with a breakpoint, run them on its data instead:
    `run(model, data=RUN_ID, portfolios=[...], workers=1)`."""
    loaded = _loaded(model)
    settings_file = _settings_file(loaded.directory, env_file)
    with _environment(settings_file):
        settings = Settings()
        roots = _roots(loaded.directory, snapshots, settings, settings_file)
        snapshot = _saved(loaded, run, roots)
        with _context(settings, settings_file, loaded) as ctx:
            ran = replay_run(
                snapshot,
                roots[0],
                ctx.loader,
                params=loaded.directory / params if isinstance(params, str | Path) else params,
                layers=_layers(loaded, data, roots),
                patches=_patches(loaded, patches),
                workers=workers or settings.workers,
                labels=labels,
                environment=settings.environment,
            )
    sys.stdout.write(ran.summary())
    return ran


def sweep(
    model: Model,
    run: str,
    *,
    params: Sequence[str | Path | Mapping[str, object]] = (),
    grid: Mapping[str, Iterable[object]] | None = None,
    env_file: str | Path | None = ".env",
    workers: int | None = None,
    snapshots: str | Path | None = None,
) -> pd.DataFrame:
    """Decide a saved run of `model` once per variant, saving nothing, and return one table, as `trellis sweep` writes
    it: a row per variant and portfolio, with whether it was accepted, its seconds and metrics, and why it was
    rejected. A variant is a params file, relative to the model's folder, named by its stem; a mapping of the whole
    params, named by its values; or a combination of `grid`, a mapping of field to values, whose every combination
    overrides the saved run's params, named for its overrides, such as `top=5,min_score=0.2`. A grid names a field of
    a nested group by its path, such as `{"limits.cap": [0.05, 0.1]}`, and every field it does not name keeps the saved
    run's value. `run` is found as `replay` finds it."""
    loaded = _loaded(model)
    settings_file = _settings_file(loaded.directory, env_file)
    with _environment(settings_file):
        settings = Settings()
        snapshot = open_snapshot(_saved(loaded, run, _roots(loaded.directory, snapshots, settings, settings_file)))
        variants: list[tuple[str, GivenParams]] = [_variant(loaded, given) for given in params]
        variants += _grid(snapshot.params.model_dump(mode="json"), grid or {})
        if not variants:
            msg = "give the variants to sweep: params files or mappings, or a grid"
            raise ValueError(msg)
        return research.sweep(snapshot, variants, workers=workers or settings.workers)


def _grid(base: Mapping[str, object], grid: Mapping[str, Iterable[object]]) -> list[tuple[str, GivenParams]]:
    """Every combination of `grid`'s values over `base`, each named for its overrides, such as `top=5,min_score=0.2`.
    A field of a nested group is named by its path, `limits.cap`; a mapping given for a group sets the fields it names
    and keeps the rest of `base`'s, so a variant differs from the saved run only where the grid says."""
    if not grid:
        return []
    fields = list(grid)
    for field in fields:
        _at(base, field)
    variants: list[tuple[str, GivenParams]] = []
    for combination in itertools.product(*(list(values) for values in grid.values())):
        params: dict[str, object] = copy.deepcopy(dict(base))
        for field, value in zip(fields, combination, strict=True):
            *groups, last = field.split(".")
            group = params
            for name in groups:
                group = cast("dict[str, object]", group[name])
            group[last] = _merged(group[last], value)
        variants.append((",".join(f"{field}={value}" for field, value in zip(fields, combination, strict=True)), params))
    return variants


def _at(base: Mapping[str, object], field: str) -> object:
    """The saved value at `field`, a dotted path, or an error that names the fields there are."""
    value: object = base
    for depth, name in enumerate(parts := field.split(".")):
        group = cast("Mapping[str, object]", value) if isinstance(value, Mapping) else {}
        if name not in group:
            where = ".".join(parts[:depth]) or "the params"
            msg = f"grid field {field!r}: {where} has no field {name!r}" + (f"; it has {sorted(group)}" if group else "")
            raise KeyError(msg)
        value = group[name]
    return value


def _merged(saved: object, value: object) -> object:
    """`value` over `saved`: a mapping over a group sets the fields it names, and keeps the others."""
    if isinstance(saved, Mapping) and isinstance(value, Mapping):
        return {**saved, **{name: _merged(saved.get(name), field) for name, field in value.items()}}
    return value


def _variant(model: LoadedModel, given: str | Path | Mapping[str, object]) -> tuple[str, GivenParams]:
    if isinstance(given, Mapping):
        return ",".join(f"{field}={value}" for field, value in given.items()) or "defaults", given
    return Path(given).stem, model.directory / given


def _loaded(model: Model) -> LoadedModel:
    return model if isinstance(model, LoadedModel) else models.read(models.name_of(model), model)


def _settings_file(folder: Path, env: str | Path | None) -> Path | None:
    """`env` in the model's folder, or the nearest folder above it that has it, up to the repo's root; None where none
    does."""
    if env is None:
        return None
    for directory in (folder, *folder.parents):
        if (file := directory / env).exists():
            return file
        if (directory / "pyproject.toml").exists():
            break
    return None


@contextmanager
def _environment(settings_file: Path | None) -> Generator[None]:
    """The settings file's variables set in this process, as `uv run --env-file` sets them, until the block ends, and
    the environment as it was after it. Worker processes the run starts inherit them."""
    saved = dict(os.environ)
    os.environ.update({key: value for key, value in (dotenv_values(settings_file) if settings_file else {}).items() if value is not None})
    os.environ.setdefault(f"{engine.LOG_PREFIX}FORMAT", "text")
    engine.setup_logs()
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


@contextmanager
def _context(settings: Settings, settings_file: Path | None, model: LoadedModel) -> Generator[Context]:
    with open_context(settings, relative_to=settings_file.parent if settings_file else model.directory) as ctx:
        yield ctx


def _roots(folder: Path, snapshots: str | Path | None, settings: Settings, settings_file: Path | None) -> list[Root]:
    """Where runs are saved, first, and where they are found by id: `snapshots`, or else the repo's `snapshots/`, the
    folder beside the nearest `pyproject.toml` above the model's; then `TRELLIS_SNAPSHOT_ROOT`, or the environment's
    `snapshot_root`, such as production's, the environments file found from the settings file's folder."""
    if snapshots is not None:
        local = Root.at(snapshots if "://" in str(snapshots) else folder / snapshots)
    else:
        repo = next((directory for directory in (folder, *folder.parents) if (directory / "pyproject.toml").exists()), Path.cwd())
        local = Root.at(repo / "snapshots")
    try:
        shared = snapshot_root(settings, read_environment(settings, relative_to=settings_file.parent if settings_file else folder))
    except ValueError:
        return [local]
    return [local, *([shared] if shared.location != local.location else [])]


def _entries(entries: Entries) -> list[str | Path]:
    if entries is None:
        return []
    return [entries] if isinstance(entries, str | Path) else list(entries)


def _layers(model: LoadedModel, data: Entries, roots: Sequence[Root]) -> list[Layer]:
    """Each entry of `data` as a layer: a folder, relative to the model's folder; a saved run's folder; a run's id, found
    in `roots`; or `"latest"` or `"prev"`, the model's newest run that decided and the one before it."""
    layers: list[Layer] = []
    for entry in _entries(data):
        text = str(entry)
        if text in ALIASES:
            layers.append(SnapshotLayer(latest(roots, model, back=ALIASES[text])))
            continue
        root = Root.at(text if "://" in text else model.directory / text)
        if root.exists():
            layers.append(SnapshotLayer(root) if is_snapshot(root) else FolderLayer(root))
        elif "/" not in text and "\\" not in text and (found := next((r / text for r in roots if is_snapshot(r / text)), None)) is not None:
            layers.append(SnapshotLayer(found))
        else:
            msg = f"data={text!r} is neither a folder, a saved run nor a run's id in {' or '.join(r.location for r in roots)}"
            raise FileNotFoundError(msg)
    return layers


def _patches(model: LoadedModel, patches: Entries) -> Patches | None:
    folders = [Root.at(text if "://" in (text := str(entry)) else model.directory / text) for entry in _entries(patches)]
    return Patches(folders) if folders else None


def _as_of(as_of: date | str | None, layers: Sequence[Layer], settings: Settings) -> date:
    if isinstance(as_of, str):
        return date.fromisoformat(as_of)
    return as_of or first_date(layers) or today(settings.timezone)


def _needs_settings(model: LoadedModel, layers: Sequence[Layer], env: str | Path | None, settings_file: Path | None) -> None:
    """Stop before anything loads when a dataset no layer has must be read from a source, and the settings file that
    would say where it is does not exist."""
    if env is None or settings_file is not None:
        return
    if any(any(provider.source != "file" for provider in dataset.all_providers().values()) and not any(layer.answers(dataset) for layer in layers) for dataset in declared(model.data).values()):
        msg = f"there is no {env} in {model.directory} or a folder above it: copy .env.example to {env} and set the sources {model.name} reads"
        msg += ', or run on its fixture with data="tests/fixture"'
        raise FileNotFoundError(msg)


def _saved(model: LoadedModel, run: str, roots: Sequence[Root]) -> Root:
    """The snapshot `run` names, which must be of `model`: a path or URL, a run's id in `roots`, or `"latest"` or `"prev"`."""
    if run in ALIASES:
        snapshot = latest(roots, model, back=ALIASES[run])
    elif "/" in run or "\\" in run:
        snapshot = Root.at(run if "://" in run else model.directory / run)
    elif (snapshot := next((root / run for root in roots if (root / run / "run.json").exists()), None)) is None:
        msg = f"no run {run} in {' or '.join(root.location for root in roots)}: is TRELLIS_SNAPSHOT_ROOT set in the settings file?"
        raise LookupError(msg)
    if (saved := read_info(snapshot).model).module != model.module:
        msg = f"{snapshot.location} is a run of {saved.name} ({saved.module}), not of {model.name}"
        raise ValueError(msg)
    return snapshot
