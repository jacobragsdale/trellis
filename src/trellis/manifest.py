"""Deployment and orchestration manifest export (`trellis manifest`).

Inspects a repo's models without opening any database or network connection and emits a flat, orchestrator-agnostic
`manifest.json`, `fi_core.manifest`'s `Manifest` (schema 3): one job for a model, or one for each of its
`Meta.schedules`, through `fi_core.manifest.scheduled`, each run labelled `run_kind=scheduled` and `schedule=<job>` and
passing `--publish`. `resolve_scheduled_params` reads each job's params file, so a release record or the Console can
show every schedule's params without importing the model.
"""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from fi_core import environments
from fi_core.manifest import JobManifest, Manifest, repo_name, repo_root, scheduled, write_manifest
from fi_core.manifest import used_sources as core_used_sources
from pydantic import JsonValue

import trellis
from trellis import meta as meta_mod
from trellis import models
from trellis.context import read_environment
from trellis.contract import declared
from trellis.destinations import SQL_KINDS, definition_of
from trellis.labels import RUN_KIND_LABEL, SCHEDULE_LABEL
from trellis.settings import Settings

SNAPSHOT_ROOT_VAR = "TRELLIS_SNAPSHOT_ROOT"

DEFAULT_PARAMS = "params/default.json"
"""The params file of a model's one job, relative to its folder."""


def _jobs(model: models.LoadedModel) -> dict[str, str | None]:
    """Each job `trellis manifest` emits for `model`, by name, with the params file it gives: one for the model, or one
    for each of its `Meta.schedules`, `<model>_<schedule>`."""
    schedules = model.meta.schedules if model.meta is not None else ()
    if not schedules:
        return {model.name: _given(model, DEFAULT_PARAMS)}
    return {f"{model.name}_{item.name}": _given(model, item.params) for item in sorted(schedules, key=lambda item: item.name)}


def _given(model: models.LoadedModel, params: str) -> str | None:
    """The params file a job gives: none for the default file of a model that takes no params, where it does not exist."""
    if params == DEFAULT_PARAMS and not model.takes_params and not _params_path(model, params).is_file():
        return None
    return params


def _manifest_params_path(model: models.LoadedModel, params: str) -> str:
    """The params file as scheduled CLI args write it, relative to the repo root (preserving hyphen-to-underscore
    directory names such as `models/real_income/params/default.json`)."""
    if params.startswith(("models/", "/")):
        return params
    try:
        return (model.directory / params).resolve().relative_to(repo_root(model.directory).resolve()).as_posix()
    except ValueError:
        return f"models/{model.directory.name}/{params}"


def _args(model: models.LoadedModel, job: str, params: str | None, portfolios: Sequence[str] = ()) -> tuple[str, ...]:
    """A job's command line: `--publish`, its params file from the repo's root, its portfolios, and its labels."""
    params_args = ("--params", _manifest_params_path(model, params)) if params is not None else ()
    portfolio_args = ("--portfolios", *portfolios) if portfolios else ()
    return ("run", model.name, "--publish", *params_args, *portfolio_args, "--label", f"{RUN_KIND_LABEL}=scheduled", "--label", f"{SCHEDULE_LABEL}={job}")


def _params_path(model: models.LoadedModel, params: str) -> Path:
    """The params file on this machine: relative to the model's folder, or to the repo's root for `models/...`."""
    if params.startswith("/"):
        return Path(params)
    if params.startswith("models/"):
        return repo_root(model.directory) / params
    return model.directory / params


def resolve_scheduled_params(model: models.LoadedModel) -> dict[str, dict[str, JsonValue]]:
    """Every job `trellis manifest` emits for `model`, by name: the params it runs with, read from its params file and
    validated by the model's `Params`, defaults included, as JSON: the defaults for a job that gives no file. Raises
    `FileNotFoundError` for a params file that does not exist, and pydantic's `ValidationError` for one the model's
    `Params` rejects."""
    resolved: dict[str, dict[str, JsonValue]] = {}
    for name, given in _jobs(model).items():
        if given is None:
            resolved[name] = json.loads(model.params().model_dump_json())
            continue
        path = _params_path(model, given)
        if not path.is_file():
            msg = f"job {name!r} of model {model.name!r} names params {given!r}, and {path} does not exist"
            raise FileNotFoundError(msg)
        try:
            params = model.params.model_validate_json(path.read_bytes())
        except ValueError as error:
            error.add_note(f"while reading {path} as the params of job {name!r}")
            raise
        resolved[name] = json.loads(params.model_dump_json())
    return resolved


def build_repo_manifest(model_list: Sequence[models.LoadedModel], *, env: environments.Environment | None = None, image: str | None = None, repo: str | None = None) -> Manifest:
    """The `Manifest` for `model_list`."""
    ordered = sorted(model_list, key=lambda item: item.name)
    entries = tuple(entry for item in ordered for entry in _model_entries(item, env=env, image=image))
    return Manifest(
        framework="trellis",
        framework_version=trellis.__version__,
        repo=repo or (repo_name(ordered[0].directory) if ordered else "unknown"),
        environment=env.name if env is not None else None,
        jobs=entries,
    )


def build_manifest(model_list: Sequence[models.LoadedModel], *, env: environments.Environment | None = None, image: str | None = None, repo: str | None = None) -> dict[str, object]:
    """The manifest for `model_list`, as JSON."""
    dumped = build_repo_manifest(model_list, env=env, image=image, repo=repo).model_dump(mode="json")
    return {str(key): value for key, value in dumped.items()}


def export_manifest(
    model_refs: Sequence[str] | None = None,
    *,
    environments_path: str | None = None,
    environment: str | None = None,
    image: str | None = None,
    repo: str | None = None,
    output: Path | None = None,
    environ: Mapping[str, str] | None = None,
    relative_to: Path | None = None,
) -> Manifest:
    """Load models (explicit refs, or every installed `trellis.models` entry point), build their manifest, and
    optionally write `manifest.json` atomically to `output`. The environments file and its section are the flags',
    else `FI_ENVIRONMENTS` and `FI_ENVIRONMENT` (or `TRELLIS_*`); one flag without the other is an error."""
    if (environments_path is None) != (environment is None):
        msg = "give --environments and --environment together, or neither, to read FI_ENVIRONMENTS and FI_ENVIRONMENT"
        raise ValueError(msg)
    refs = list(model_refs) if model_refs is not None and len(model_refs) > 0 else sorted(models.installed())
    loaded = [models.load(ref) for ref in refs]
    if environments_path is not None and environment is not None:
        env: environments.Environment | None = environments.read(environments_path, environment, relative_to=relative_to, environ=environ)
    else:
        env = read_environment(Settings.from_environ(environ), relative_to=relative_to, environ=environ)
    manifest = build_repo_manifest(loaded, env=env, image=image, repo=repo)
    if output is not None:
        write_manifest(output, manifest)
    return manifest


def _model_entries(model: models.LoadedModel, *, env: environments.Environment | None, image: str | None) -> list[JobManifest]:
    """The model's jobs: the job as it runs unscheduled, with `trellis`'s defaults, as its `Meta` schedules it."""
    sources = used_sources(model, env)
    destinations = _used_destinations(model)
    found = environments.variables(env, sources=sources, destinations=destinations, plain=(*environments.SELECTORS, *([SNAPSHOT_ROOT_VAR] if env is None or not bool(env.snapshot_root) else [])))
    job = JobManifest(
        name=model.name,
        framework="trellis",
        module=model.module,
        image=image,
        args=_args(model, model.name, _given(model, DEFAULT_PARAMS)),
        partitioning=meta_mod.PARTITIONING,
        produces=meta_mod.produced_assets(model.name, model.outputs, model.meta),
        retry_safe=_retry_safe(model, env),
        compute_profile=meta_mod.COMPUTE_PROFILE,
        sources=tuple(sources),
        destinations=tuple(destinations),
        required_env_vars=found.plain,
        required_secrets=found.secrets,
    )
    return scheduled(job, model.meta, args=lambda item: _args(model, f"{model.name}_{item.name}", _given(model, item.params), item.portfolios))


def _retry_safe(model: models.LoadedModel, env: environments.Environment | None) -> bool:
    """Whether a scheduler may run the job again after it failed: when running it again changes nothing downstream
    that the first run did not (filtering out `reviewed=True` outputs, which automated `trellis run --publish` never
    delivers). `Meta.retry_safe`, set, wins over it."""
    destinations = _used_destinations(model)
    if env is None:
        return not destinations
    definitions = [definition_of(env, name) or {} for name in destinations]
    return all(found.get("kind") == "noop" or (found.get("kind") in SQL_KINDS and found.get("mode") in {"replace_as_of", "replace_batch", "replace_portfolios"}) for found in definitions)


def used_sources(model: models.LoadedModel, env: environments.Environment | None = None) -> list[str]:
    """The sources a run of the model reads: for a dataset with several providers, the one the environment chooses, and
    the shadow it compares it with, as the loader resolves them; without an environment, every provider's."""
    return core_used_sources(declared(model.data), env)


def _used_destinations(model: models.LoadedModel) -> list[str]:
    """Destinations automated `trellis run --publish` delivers to (excludes `reviewed=True` outputs)."""
    if model.outputs is None:
        return []
    return sorted({output.to for output in model.outputs.declared().values() if not output.reviewed})
