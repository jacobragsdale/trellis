"""Running a model from Python, as a model's `main.py` or a notebook does: `load`, `load_arrow`, `solve`, `run`,
`replay`, `state_before`, `sweep`, `open_run` and `describe`, which `trellis` exports. Each takes the model's module first,
`from models.income import model`, and runs as the command line does, through `trellis.runs`, with three differences
that suit an analyst's machine:

- A relative path is the model's folder's, wherever the IDE runs the file from, and `env_file` is found in the model's
  folder or a folder above it, up to the repo's root.
- The settings file's variables are read into an explicit `environ` mapping for the call alone (never mutating global
  `os.environ`, with `os.environ` always winning over `env_file`), and logs default to text unless the environment says
  otherwise.
- The snapshot is saved in the repo's `snapshots/`, unless `snapshots` says elsewhere; delete the folder whenever you
  like.

`run` calls `load` and `solve`, saving the inputs and results. `data=` lays folders and saved runs over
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
from fi_core import io as core_io
from fi_core import logs
from fi_core.data.dataset import Dataset
from fi_core.data.dataset import describe as describe_dataset
from fi_core.data.layers import Layer, Patches, first_date
from fi_core.data.loader import LoadBind as LoadParam
from fi_core.environments import FI_ENVIRONMENTS_ENV, discover_default_location, load_env_file
from fi_core.storage import Root

from trellis import engine, models, research
from trellis.context import Context, open_context, read_environment, snapshot_root
from trellis.contract import LISTING, Datasets, declared
from trellis.models import LoadedModel
from trellis.runs import (
    ALIASES,
    NO_LABELS,
    GivenParams,
    Run,
    Snapshot,
    data_of,
    latest,
    load_model,
    open_snapshot,
    read_params,
    replay_run,
    resolve_layers,
    resolve_snapshot,
    resolve_workers,
    run_model,
    today,
)
from trellis.settings import Settings
from trellis.snapshots import OpenedRun, is_snapshot, open_run_folder, read_info
from trellis.solving import solve_all

type Model = ModuleType | LoadedModel
type Entries = str | Path | Sequence[str | Path] | None

_DEFAULT_ENV_FILE = ".env"

__all__ = ["Entries", "Model", "OpenedRun", "Run", "describe", "load", "load_arrow", "open_run", "replay", "run", "solve", "state_before", "sweep"]


@overload
def describe(target: Dataset) -> dict[str, object]: ...


@overload
def describe(target: Model | str) -> dict[str, object]: ...


def describe(target: Model | Dataset | str) -> dict[str, object]:
    """Structured description of a `Dataset` (`fi_core.data.describe`) or a model (module, `LoadedModel`, or model name
    / module path, via `trellis.research.describe`)."""
    if isinstance(target, Dataset):
        return describe_dataset(target)
    if isinstance(target, LoadedModel):
        return dict[str, object](research.describe(target))
    if isinstance(target, ModuleType):
        return dict[str, object](research.describe(_loaded(target)))
    if isinstance(target, str):
        return dict[str, object](research.describe(models.load(target)))
    msg = f"describe expects a model (module, LoadedModel, or model name) or a Dataset, not {type(target).__name__}"
    raise TypeError(msg)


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

    Given a model module, returns an instance of its `Data` (which you can hand to `solve`). Given a `Dataset`,
    delegates to `fi_core.io.load` and returns its validated `DataFrame` directly."""
    if "env" in params:
        msg = "pass env_file= instead of env= (or environment= for an environments.toml section name)"
        raise TypeError(msg)
    if isinstance(model, Dataset):
        if snapshots is not None:
            msg = "snapshots is not accepted when loading a single Dataset"
            raise TypeError(msg)
        env_name, env_loc, relative_base, environ = _resolve_dataset_io(environment=environment, env_file=env_file)
        return core_io.load(
            model,
            environment=env_name,
            env_file=None,
            environments=env_loc,
            as_of=as_of,
            portfolios=portfolios,
            provider=provider,
            data=data,
            patches=patches,
            scope=None,
            environ=environ,
            base_dir=relative_base,
            fresh=False,
            deadline_s=None,
            cache=None,
            on_shadow=None,
            **params,
        )
    if provider is not None or environment is not None or params:
        extra = [*(["provider"] if provider is not None else []), *(["environment"] if environment is not None else []), *sorted(params)]
        msg = f"load(model, ...) got unexpected keyword arguments: {extra}"
        raise TypeError(msg)
    snapshot_arg = _check_snapshots(snapshots)
    loaded = _loaded(model)
    environ, settings_file, relative_to = _resolve_env(loaded.directory, env_file)
    _setup_api_logs()
    settings = Settings.from_environ(environ)
    roots = _roots(loaded.directory, snapshot_arg, settings, relative_to=relative_to, environ=environ)
    layers = resolve_layers(loaded, _entries(data), roots, base_dir=loaded.directory, param_name="data")
    _needs_settings(loaded, layers, env_file, settings_file, settings)
    as_of_date = _as_of(as_of, layers, settings)
    with _context(settings, relative_to=relative_to, environ=environ) as ctx:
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
    env_name, env_loc, relative_base, environ = _resolve_dataset_io(environment=environment, env_file=env_file)
    return core_io.load_arrow(
        dataset,
        environment=env_name,
        env_file=None,
        environments=env_loc,
        as_of=as_of,
        portfolios=portfolios,
        provider=provider,
        data=data,
        patches=patches,
        scope=None,
        environ=environ,
        base_dir=relative_base,
        fresh=False,
        deadline_s=None,
        cache=None,
        on_shadow=None,
        **params,
    )


def open_run(run: str | Path, *, snapshots: str | Path | None = None, env_file: str | Path | None = ".env") -> OpenedRun:
    """Open a saved run snapshot lazily without importing its model (`info`, `inputs`, `tables`, `dropped`, `shadow`,
    `outputs`, `portfolios`, `reasons`, `metrics`, `groups`, `group_metrics`). `run` may be a snapshot path/URL, a run
    id under `snapshots` / `snapshots/`, or `"latest"` / `"prev"`. Never mutates `os.environ` or reconfigures logging."""
    snapshot_arg = _check_snapshots(snapshots)
    text = str(run)
    if "://" in text:
        return open_run_folder(Root.at(text))
    if text not in ALIASES:
        direct = Path(text)
        if direct.is_dir() and is_snapshot(Root.at(direct)):
            return open_run_folder(Root.at(direct))
    base = Path.cwd()
    environ, _, relative_to = _resolve_env(base, env_file)
    settings = Settings.from_environ(environ)
    roots = _roots(base, snapshot_arg, settings, relative_to=relative_to, environ=environ)
    if text in ALIASES:
        return open_run_folder(latest(roots, back=ALIASES[text]))
    for root in roots:
        candidate = root / text
        if is_snapshot(candidate):
            return open_run_folder(candidate)
    msg = f"no saved run {text!r} found under {[root.location for root in roots]}"
    raise FileNotFoundError(msg)


def _resolve_dataset_io(*, environment: str | None, env_file: str | Path | None) -> tuple[str | None, str | None, Path, dict[str, str]]:
    base = Path.cwd()
    environ, _, relative_to = _resolve_env(base, env_file)
    settings = Settings.from_environ(environ)
    env_name = environment if environment is not None else settings.environment
    return env_name, settings.environments, relative_to, environ


def solve(model: Model, data: Datasets, params: GivenParams | None = None, *, portfolios: Sequence[str] | None = None, workers: int | None = None) -> Run:
    """Solve the portfolios of `data`, the model's `Data`, as `load` returns it or `trellis.testing.data` builds it, in
    memory, saving nothing, and return the run, whose `run_id` is None. `params` is a path, relative to the model's
    folder, a mapping of the whole params, or an instance of the model's `Params`; None is its `params/default.json`.
    `portfolios` defaults to those `data` was loaded for, or else those its `portfolios` dataset lists."""
    loaded = _loaded(model)
    worker_count = resolve_workers(workers, 1)
    given = params if params is not None else "params/default.json"
    values, _ = read_params(loaded, loaded.directory / given if isinstance(given, str | Path) else given)
    chosen = list(portfolios) if portfolios is not None else data.portfolio_ids
    if chosen is None:
        if LISTING not in declared(loaded.data):
            msg = f"give the portfolios to solve: {loaded.name} lists none, and the data was not loaded for any"
            raise ValueError(msg)
        chosen = list(dict.fromkeys(data.frames[declared(loaded.data)[LISTING].name]["portfolio_id"]))
    _setup_api_logs()
    solved = solve_all(loaded, values, research.copy_data(data), chosen, workers=worker_count)
    return Run(None, None, data, loaded.results, solved.outcomes, group_outcomes=solved.group_outcomes, plan=solved.plan)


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
    """Solve portfolios with `model`, a model's `model.py` module, save the run, print what `trellis run` prints, and
    return the run, whose `status`, `reasons`, `metrics`, `tables` and `all` are tables.

    - `params`: a path, relative to the model's folder, a mapping of the whole params, or an instance of its `Params`.
    - `portfolios`: None solves every portfolio the model lists; a model that lists none must be given them.
    - `as_of`: a date or `YYYY-MM-DD`; None is the first entry of `data`'s date, a folder's `fixture.json` or a saved
      run's, or else today in `TRELLIS_TIMEZONE`.
    - `env_file`: the settings file, which names the environments file and the environment; None reads the process's
      environment alone. Default `".env"` is optional when absent; an explicit non-default missing path raises
      `FileNotFoundError`. `os.environ` always wins over `env_file`, and global `os.environ` is never mutated.
    - `data`: one entry or a list: a folder whose files, `NAME.csv` or `NAME.parquet`, replace those datasets' sources,
      such as `tests/fixture`; a saved run's path; a run's id; or `"latest"` or `"prev"`. The first entry that has a
      dataset answers it, and a dataset none has is read from its source.
    - `patches`: a folder, or a list of them, of files that change rows by key as each dataset lands.
    - `workers`: processes that solve (>= 1); None is `TRELLIS_WORKERS`, or 1, which solves in this process.
    - `snapshots`: where to save the run, a path or a URL; None is the repo's `snapshots/`."""
    snapshot_arg = _check_snapshots(snapshots)
    loaded = _loaded(model)
    environ, settings_file, relative_to = _resolve_env(loaded.directory, env_file)
    _setup_api_logs()
    settings = Settings.from_environ(environ)
    worker_count = resolve_workers(workers, settings.workers)
    roots = _roots(loaded.directory, snapshot_arg, settings, relative_to=relative_to, environ=environ)
    layers = resolve_layers(loaded, _entries(data), roots, base_dir=loaded.directory, param_name="data")
    _needs_settings(loaded, layers, env_file, settings_file, settings)
    with _context(settings, relative_to=relative_to, environ=environ) as ctx:
        ran = run_model(
            ctx.loader,
            roots[0],
            loaded,
            loaded.directory / params if isinstance(params, str | Path) else params,
            as_of_date=_as_of(as_of, layers, settings),
            portfolio_ids=portfolios,
            layers=layers,
            patches=_patches(loaded, patches),
            workers=worker_count,
            labels=labels,
            environment=settings.environment,
        )
    sys.stdout.write(ran.summary())
    return ran


def state_before(model: Model, run_id: str, *, portfolio_id: str | None = None, group_id: str | None = None, env_file: str | Path | None = ".env", snapshots: str | Path | None = None) -> object:
    """Reconstruct the incoming model state for one portfolio or group without solving. A member sees group entry."""
    if (portfolio_id is None) == (group_id is None):
        msg = "Give exactly one of portfolio_id or group_id"
        raise ValueError(msg)
    loaded = _loaded(model)
    environ, _, relative_to = _resolve_env(loaded.directory, env_file)
    _setup_api_logs()
    roots = _roots(loaded.directory, _check_snapshots(snapshots), Settings.from_environ(environ), relative_to=relative_to, environ=environ)
    root = _saved(loaded, run_id, roots)
    return research.state_before(Snapshot(root, read_info(root), loaded), portfolio_id=portfolio_id, group_id=group_id)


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
    """Solve a saved run of `model` again, whole, with the code you have now and other params if given, save it as a new
    run, print what `trellis replay` prints, and return it. `run` is a run's id, in the repo's `snapshots/` or under the
    settings file's `TRELLIS_SNAPSHOT_ROOT`, such as production's, `"latest"`, `"prev"`, or a snapshot's path or URL.
    Only the saved inputs and explicit `data` layers are used. Supply any new datasets explicitly.
    `patches` changes those inputs by key. To solve a few portfolios with a breakpoint, use a new run
    instead: `run(model, data=RUN_ID, portfolios=[...], workers=1)`."""
    snapshot_arg = _check_snapshots(snapshots)
    loaded = _loaded(model)
    environ, _, relative_to = _resolve_env(loaded.directory, env_file)
    _setup_api_logs()
    settings = Settings.from_environ(environ)
    worker_count = resolve_workers(workers, settings.workers)
    roots = _roots(loaded.directory, snapshot_arg, settings, relative_to=relative_to, environ=environ)
    snapshot = _saved(loaded, run, roots)
    ran = replay_run(
        snapshot,
        roots[0],
        deadline_s=settings.load_deadline_s,
        params=loaded.directory / params if isinstance(params, str | Path) else params,
        layers=resolve_layers(loaded, _entries(data), roots, base_dir=loaded.directory, param_name="data"),
        patches=_patches(loaded, patches),
        workers=worker_count,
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
    """Solve a saved run of `model` once per variant, saving nothing, and return one table, as `trellis sweep` writes
    it: a row per variant and portfolio, with whether it was accepted, its seconds and metrics, and why it was
    rejected. A variant is a params file, relative to the model's folder, named by its stem; a mapping of the whole
    params, named by its values; or a combination of `grid`, a mapping of field to values, whose every combination
    overrides the saved run's params, named for its overrides, such as `top=5,min_score=0.2`. A grid names a field of
    a nested group by its path, such as `{"limits.cap": [0.05, 0.1]}`, and every field it does not name keeps the saved
    run's value. `run` is found as `replay` finds it."""
    snapshot_arg = _check_snapshots(snapshots)
    loaded = _loaded(model)
    environ, _, relative_to = _resolve_env(loaded.directory, env_file)
    _setup_api_logs()
    settings = Settings.from_environ(environ)
    worker_count = resolve_workers(workers, settings.workers)
    snapshot = open_snapshot(_saved(loaded, run, _roots(loaded.directory, snapshot_arg, settings, relative_to=relative_to, environ=environ)))
    variants: list[tuple[str, GivenParams]] = [_variant(loaded, given) for given in params]
    if grid is not None and len(grid) > 0:
        variants += _grid(snapshot.params.model_dump(mode="json"), grid)
    if not variants:
        msg = "give the variants to sweep: params files or mappings, or a grid"
        raise ValueError(msg)
    return research.sweep(snapshot, variants, workers=worker_count)


def _grid(base: Mapping[str, object], grid: Mapping[str, Iterable[object]]) -> list[tuple[str, GivenParams]]:
    """Every combination of `grid`'s values over `base`, each named for its overrides, such as `top=5,min_score=0.2`.
    A field of a nested group is named by its path, `limits.cap`; a mapping given for a group sets the fields it names
    and keeps the rest of `base`'s, so a variant differs from the saved run only where the grid says."""
    if not grid:
        return []
    fields = list(grid)
    for field, values in grid.items():
        if isinstance(values, str | bytes):
            msg = f"grid field {field!r}: expected an iterable of values (such as [{values!r}]), not a bare {type(values).__name__}"
            raise TypeError(msg)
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


def _check_snapshots(snapshots: object) -> str | Path | None:
    if snapshots is None:
        return None
    if not isinstance(snapshots, str | Path):
        msg = f"snapshots must be a str or Path, not {type(snapshots).__name__}"
        raise TypeError(msg)
    return snapshots


def _settings_file(folder: Path, env: str | Path | None) -> Path | None:
    """`env` as an absolute path, or in the model's folder or the nearest folder above it that has it, up to the repo's
    root; None where none does."""
    if env is None:
        return None
    candidate = Path(env)
    if candidate.is_absolute():
        return candidate if candidate.is_file() else None
    for directory in (folder, *folder.parents):
        if (file := directory / candidate).is_file():
            return file
        if (directory / "pyproject.toml").exists():
            break
    return None


def _resolve_env(folder: Path, env_file: str | Path | None) -> tuple[dict[str, str], Path | None, Path]:
    """Load `env_file` (default `".env"` optional; explicit non-default required) into an explicit `environ` dict
    without mutating `os.environ`. `os.environ` always wins over `env_file`."""
    process_env = dict(os.environ)
    if env_file is None:
        return process_env, None, Path.cwd() if _has_selector(process_env) else folder
    found = _settings_file(folder, env_file)
    if found is None:
        if env_file != _DEFAULT_ENV_FILE:
            msg = f"env_file={env_file}: there is no {env_file} in {folder} or a folder above it"
            raise FileNotFoundError(msg)
        return process_env, None, Path.cwd() if _has_selector(process_env) else folder
    merged, env_base = load_env_file(found, base_dir=found.parent, environ=process_env, required=True)
    from_env_file = not _has_selector(process_env) and _has_selector(merged)
    relative_to = env_base if from_env_file else Path.cwd()
    return merged, found, relative_to


def _has_selector(env: Mapping[str, str]) -> bool:
    return any(bool((env.get(name) or "").strip()) for name in (FI_ENVIRONMENTS_ENV, "TRELLIS_ENVIRONMENTS"))


def _setup_api_logs() -> None:
    logs.setup(env_prefix=engine.LOG_PREFIX, packages=("trellis",), default_format="text")


@contextmanager
def _context(settings: Settings, *, relative_to: Path, environ: Mapping[str, str]) -> Generator[Context]:
    with open_context(settings, relative_to=relative_to, environ=environ) as ctx:
        yield ctx


def _same_root(a: Root, b: Root) -> bool:
    return str(a.fs.type_name) == str(b.fs.type_name) and a.path == b.path


def _roots(folder: Path, snapshots: str | Path | None, settings: Settings, *, relative_to: Path, environ: Mapping[str, str]) -> list[Root]:
    """Where runs are saved, first, and where they are found by id: `snapshots`, or else the repo's `snapshots/`, the
    folder beside the nearest `pyproject.toml` above the model's; then `TRELLIS_SNAPSHOT_ROOT`, or the environment's
    `snapshot_root`, such as production's, deduplicated by `(fs.type_name, path)`."""
    if snapshots is not None:
        local = Root.at(snapshots if "://" in str(snapshots) else folder / snapshots)
    else:
        repo = next((directory for directory in (folder, *folder.parents) if (directory / "pyproject.toml").exists()), Path.cwd())
        local = Root.at(repo / "snapshots")
    try:
        shared = snapshot_root(settings, read_environment(settings, relative_to=relative_to, environ=environ), environ=environ)
    except ValueError, LookupError:
        return [local]
    return [local, *([shared] if not _same_root(shared, local) else [])]


def _entries(entries: Entries) -> list[str | Path]:
    if entries is None:
        return []
    return [entries] if isinstance(entries, str | Path) else list(entries)


def _patches(model: LoadedModel, patches: Entries) -> Patches | None:
    folders = [Root.at(text if "://" in (text := str(entry)) else model.directory / text) for entry in _entries(patches)]
    return Patches(folders) if folders else None


def _as_of(as_of: date | str | None, layers: Sequence[Layer], settings: Settings) -> date:
    if isinstance(as_of, str):
        return date.fromisoformat(as_of)
    return as_of or first_date(layers) or today(settings.timezone)


def _needs_settings(model: LoadedModel, layers: Sequence[Layer], env: str | Path | None, settings_file: Path | None, settings: Settings) -> None:
    """Stop before anything loads when a dataset no layer has must be read from a source, no environment is configured
    in `os.environ` or via a bundled default, and the default `.env` file does not exist."""
    if env is None or settings_file is not None:
        return
    if settings.environments is not None or settings.environment is not None or discover_default_location() is not None:
        return
    if any(any(provider.source != "file" for provider in dataset.all_providers().values()) and not any(layer.answers(dataset) for layer in layers) for dataset in declared(model.data).values()):
        msg = f"there is no {env} in {model.directory} or a folder above it: copy .env.example to {env} and set the sources {model.name} reads"
        msg += ', or run on its fixture with data="tests/fixture"'
        raise FileNotFoundError(msg)


def _saved(model: LoadedModel, run: str, roots: Sequence[Root]) -> Root:
    """The snapshot `run` names, which must be of `model`: a path or URL, a run's id in `roots`, or `"latest"` or `"prev"`."""
    snapshot = resolve_snapshot(run, roots, model=model, base_dir=model.directory)
    if (saved := read_info(snapshot).model).module != model.module:
        msg = f"{snapshot.location} is a run of {saved.name} ({saved.module}), not of {model.name}"
        raise ValueError(msg)
    return snapshot
