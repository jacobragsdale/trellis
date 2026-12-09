"""Deployment and orchestration manifest export (`trellis manifest`).

Inspects a repo's models without opening any database or network connection and emits a flat, orchestrator-agnostic
`manifest.json` conforming to `fi_job_contract.manifest` (schema v2): one job for a model, or one for each of its
`Meta.schedules`, each run labelled `run_kind=scheduled` and `schedule=<job>`. `resolve_scheduled_params` reads each
job's params file, so a release record or the Console can show every schedule's params without importing the model.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from fi_core import environments
from fi_core.data.loader import Loader
from fi_core.manifest import extract_required_vars, repo_name, repo_root, write_manifest
from fi_job_contract.manifest import DateArg, JobManifest, Partitioning, RepoManifest
from pydantic import JsonValue

import trellis
from trellis import meta as meta_mod
from trellis import models
from trellis.contract import declared
from trellis.destinations import SQL_KINDS, definition_of
from trellis.labels import RUN_KIND_LABEL, SCHEDULE_LABEL
from trellis.settings import Settings

FILE = "file"
SNAPSHOT_ROOT_VAR = "TRELLIS_SNAPSHOT_ROOT"

SCHEMA_VERSION = "2"
DEFAULT_PARAMS = "params/default.json"
"""The params file of a model's one job, relative to its folder."""


@dataclass(frozen=True)
class _Job:
    """One job a model's manifest emits: its name, its params file as `Meta.schedules` names it, and the `Schedule`
    it runs, None for a model's one job."""

    name: str
    params: str | None
    """None: the model's defaults, for a model without `Params` whose default params file does not exist."""
    schedule: meta_mod.Schedule | None


def _jobs(model: models.LoadedModel) -> list[_Job]:
    schedules = model.meta.schedules if model.meta is not None else ()
    jobs = [_Job(name=f"{model.name}_{item.name}", params=item.params, schedule=item) for item in sorted(schedules, key=lambda item: item.name)]
    return [replace(job, params=_given(model, job.params)) for job in jobs or [_Job(name=model.name, params=DEFAULT_PARAMS, schedule=None)]]


def _given(model: models.LoadedModel, params: str | None) -> str | None:
    """The params file a job gives: none for the default file of a model that takes no params, where it does not exist."""
    if params == DEFAULT_PARAMS and not model.takes_params and not _params_path(model, params).is_file():
        return None
    return params


def _params_arg(model: models.LoadedModel, params: str) -> str:
    """The params path a job's command line gives, from the repo's root, where the job runs."""
    return params if params.startswith(("models/", "/")) else f"models/{model.name}/{params}"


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
    for job in _jobs(model):
        if job.params is None:
            resolved[job.name] = json.loads(model.params().model_dump_json())
            continue
        path = _params_path(model, job.params)
        if not path.is_file():
            msg = f"job {job.name!r} of model {model.name!r} names params {job.params!r}, and {path} does not exist"
            raise FileNotFoundError(msg)
        try:
            params = model.params.model_validate_json(path.read_bytes())
        except ValueError as error:
            error.add_note(f"while reading {path} as the params of job {job.name!r}")
            raise
        resolved[job.name] = json.loads(params.model_dump_json())
    return resolved


def build_repo_manifest(model_list: Sequence[models.LoadedModel], *, env: environments.Environment | None = None, image: str | None = None, repo: str | None = None) -> RepoManifest:
    """Build a typed flat v2 `RepoManifest` for `model_list`."""
    ordered = sorted(model_list, key=lambda item: item.name)
    resolved_repo = repo or (repo_name(ordered[0].directory) if ordered else "unknown")
    return RepoManifest(
        framework="trellis",
        framework_version=trellis.__version__,
        repo=resolved_repo,
        environment=env.name if env is not None else None,
        jobs=tuple(entry for item in ordered for entry in _model_entries(item, env=env, image=image)),
    )


def build_manifest(model_list: Sequence[models.LoadedModel], *, env: environments.Environment | None = None, image: str | None = None, repo: str | None = None) -> dict[str, object]:
    """Build a deterministic flat v2 manifest dictionary for `model_list`."""
    return build_repo_manifest(model_list, env=env, image=image, repo=repo).to_dict()


def export_manifest(
    model_refs: Sequence[str] | None = None, *, environments_path: str | None = None, environment: str | None = None, image: str | None = None, repo: str | None = None, output: Path | None = None
) -> dict[str, object]:
    """Load models (explicit refs, or every installed `trellis.models` entry point), build their manifest, and
    optionally write `manifest.json` atomically to `output`. The environments file and its section are the flags',
    else `FI_ENVIRONMENTS` and `FI_ENVIRONMENT` (or `TRELLIS_*`); one flag without the other is an error."""
    if (environments_path is None) != (environment is None):
        msg = "give --environments and --environment together, or neither, to read FI_ENVIRONMENTS and FI_ENVIRONMENT"
        raise ValueError(msg)
    refs = list(model_refs) if model_refs is not None and len(model_refs) > 0 else sorted(models.installed())
    loaded = [models.load(ref) for ref in refs]
    if environments_path is None:
        settings = Settings()
        environments_path, environment = settings.environments, settings.environment
    env = environments.read(environments_path, environment) if environments_path is not None and environment is not None else None
    manifest = build_repo_manifest(loaded, env=env, image=image, repo=repo)
    if output is not None:
        write_manifest(output, manifest)
    return manifest.to_dict()


def _model_entries(model: models.LoadedModel, *, env: environments.Environment | None, image: str | None) -> list[JobManifest]:
    """The model's jobs: one, or one for each of its `Meta.schedules`, ordered by name. Each overrides `Meta`'s SLA,
    timeout and compute profile with its schedule's own, when set."""
    meta = model.meta
    sources = tuple(used_sources(model, env))
    destinations = tuple(_used_destinations(model))
    env_vars, secrets = _required_vars(list(sources), list(destinations), env=env)
    partitioning: Partitioning = (meta.partitioning if meta is not None else None) or meta_mod.PARTITIONING
    date_arg: DateArg | None = "--as-of" if partitioning == "daily" else None
    produces = meta_mod.derived_asset_refs(model.name, model.outputs, meta)
    entries: list[JobManifest] = []
    for job in _jobs(model):
        sched = job.schedule
        portfolios = ("--portfolios", *sched.portfolios) if sched is not None and sched.portfolios else ()
        labels = ("--label", f"{RUN_KIND_LABEL}=scheduled", "--label", f"{SCHEDULE_LABEL}={job.name}")
        if meta is None:
            schedule, consumes, compute_profile, timeout_minutes, spec = None, (), meta_mod.COMPUTE_PROFILE, None, None
        elif sched is None:
            schedule, consumes, compute_profile, timeout_minutes = meta.schedule, meta.consumes, meta.compute_profile or meta_mod.COMPUTE_PROFILE, meta.timeout_minutes
            spec = meta_mod.to_meta_spec(model.name, meta, model.outputs)
        else:
            schedule, consumes = sched.cron, sched.consumes
            compute_profile = sched.compute_profile or meta.compute_profile or meta_mod.COMPUTE_PROFILE
            timeout_minutes = sched.timeout_minutes if sched.timeout_minutes is not None else meta.timeout_minutes
            spec = meta_mod.to_meta_spec(model.name, meta, model.outputs, sla_override=sched.sla)
        entries.append(
            JobManifest(
                name=job.name,
                framework="trellis",
                module=model.module,
                image=image,
                args=("run", model.name, *(("--params", _params_arg(model, job.params)) if job.params is not None else ()), *portfolios, *labels),
                partitioning=partitioning,
                date_arg=date_arg,
                schedule=schedule,
                consumes=consumes,
                produces=produces,
                retry_safe=_retry_safe(model, env),
                compute_profile=compute_profile,
                timeout_minutes=timeout_minutes,
                sources=sources,
                destinations=destinations,
                required_env_vars=tuple(env_vars),
                required_secrets=tuple(secrets),
                meta=spec,
            )
        )
    return entries


def _retry_safe(model: models.LoadedModel, env: environments.Environment | None) -> bool:
    """Whether a scheduler may run the job again after it failed: as `Meta.retry_safe` says, else when running it again
    changes nothing downstream that the first run did not: it delivers nothing, or only to tables whose rows for the
    date it replaces, and to `noop`s, as the environment defines them."""
    if model.meta is not None and model.meta.retry_safe is not None:
        return model.meta.retry_safe
    destinations = _used_destinations(model)
    if env is None:
        return not destinations
    definitions = [definition_of(env, name) or {} for name in destinations]
    return all(found.get("kind") == "noop" or (found.get("kind") in SQL_KINDS and found.get("mode") == "replace_as_of") for found in definitions)


def used_sources(model: models.LoadedModel, env: environments.Environment | None = None) -> list[str]:
    """The sources a run of the model reads: for a dataset with several providers, the one the environment chooses, and
    the shadow it compares it with, as the loader resolves them; without an environment, every provider's."""
    names: set[str] = set()
    routes = Loader({}, default_provider=env.provider, providers=env.providers) if env is not None else None
    for dataset in declared(model.data).values():
        if routes is None:
            names.update(provider.source for provider in dataset.all_providers().values())
            continue
        names.add(routes.resolve(dataset)[1].source)
        if (shadow := routes.shadow_route(dataset)) is not None:
            names.add(dataset.provider(shadow.shadow).source)
    return sorted(names - {FILE})


def _used_destinations(model: models.LoadedModel) -> list[str]:
    if model.outputs is None:
        return []
    return sorted({output.to for output in model.outputs.declared().values()})


def _required_vars(sources: list[str], destinations: list[str], *, env: environments.Environment | None) -> tuple[list[str], list[str]]:
    """The variables a model's run reads, as plain settings (a ConfigMap) and secrets, through
    `fi_core.manifest.extract_required_vars`: `FI_ENVIRONMENTS`, `FI_ENVIRONMENT`, every `${VAR}` the environment's
    definitions of its sources and destinations name, and its `snapshot_root`'s, or `TRELLIS_SNAPSHOT_ROOT` where it
    has none. A model only reads: a source's `write` login is never its to ask for."""
    if env is None:
        return extract_required_vars(sources, destinations, snapshot_root_var=SNAPSHOT_ROOT_VAR)
    return extract_required_vars(
        sources, destinations, env_sources=env.sources, env_destinations=env.destinations, env_snapshot_root=env.snapshot_root, snapshot_root_var=None if env.snapshot_root else SNAPSHOT_ROOT_VAR
    )
