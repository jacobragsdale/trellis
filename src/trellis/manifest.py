"""Deployment and orchestration manifest export (`trellis manifest`).

Inspects a repo's models without opening any database or network connection and emits a flat, orchestrator-agnostic
`manifest.json` conforming to `fi_job_contract.manifest` (schema v2): one job for a model, or one for each of its
`Meta.schedules`, each run labelled `run_kind=scheduled` and `schedule=<job>`. `resolve_scheduled_params` reads each
job's params file, so a release record or the Console can show every schedule's params without importing the model.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from fi_job_contract.env_secrets import extract_env_vars
from fi_job_contract.manifest import DateArg, JobManifest, Partitioning, RepoManifest, dump_manifest
from pydantic import JsonValue

import trellis
from trellis import meta as meta_mod
from trellis import models
from trellis.contract import declared
from trellis.labels import RUN_KIND_LABEL, SCHEDULE_LABEL
from trellis.sources import environments
from trellis.storage import Root

SCHEMA_VERSION = "2"
DEFAULT_PARAMS = "params/default.json"
"""The params file of a model's one job, relative to its folder."""


@dataclass(frozen=True)
class _Job:
    """One job a model's manifest emits: its name, its params file as `Meta.schedules` names it, and the `Schedule`
    it runs, None for a model's one job."""

    name: str
    params: str
    schedule: meta_mod.Schedule | None


def _jobs(model: models.LoadedModel) -> list[_Job]:
    schedules = model.meta.schedules if model.meta is not None else ()
    if not schedules:
        return [_Job(name=model.name, params=DEFAULT_PARAMS, schedule=None)]
    return [_Job(name=f"{model.name}_{item.name}", params=item.params, schedule=item) for item in sorted(schedules, key=lambda item: item.name)]


def _params_arg(model: models.LoadedModel, params: str) -> str:
    """The params path a job's command line gives, from the repo's root, where the job runs."""
    return params if params.startswith(("models/", "/")) else f"models/{model.name}/{params}"


def _params_path(model: models.LoadedModel, params: str) -> Path:
    """The params file on this machine: relative to the model's folder, or to the repo's root for `models/...`."""
    if params.startswith("/"):
        return Path(params)
    if params.startswith("models/"):
        return _repo_root(model.directory) / params
    return model.directory / params


def resolve_scheduled_params(model: models.LoadedModel) -> dict[str, dict[str, JsonValue]]:
    """Every job `trellis manifest` emits for `model`, by name: the params it runs with, read from its params file and
    validated by the model's `Params`, defaults included, as JSON. Raises `FileNotFoundError` for a params file that
    does not exist, and pydantic's `ValidationError` for one the model's `Params` rejects."""
    resolved: dict[str, dict[str, JsonValue]] = {}
    for job in _jobs(model):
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
    resolved_repo = repo or (_repo_name(ordered[0].directory) if ordered else "unknown")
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
    optionally write `manifest.json` atomically to `output`."""
    refs = list(model_refs) if model_refs is not None and len(model_refs) > 0 else sorted(models.installed())
    loaded = [models.load(ref) for ref in refs]
    env = environments.read(environments_path, environment) if environments_path is not None and environment is not None else None
    manifest = build_repo_manifest(loaded, env=env, image=image, repo=repo)
    if output is not None:
        Root.at(output).write_bytes(dump_manifest(manifest).encode("utf-8"))
    return manifest.to_dict()


def _model_entries(model: models.LoadedModel, *, env: environments.Environment | None, image: str | None) -> list[JobManifest]:
    """The model's jobs: one, or one for each of its `Meta.schedules`, ordered by name. Each overrides `Meta`'s SLA,
    timeout and compute profile with its schedule's own, when set."""
    meta = model.meta
    sources = tuple(_used_sources(model))
    destinations = tuple(_used_destinations(model))
    env_vars, secrets = _required_vars(list(sources), list(destinations), env=env)
    partitioning: Partitioning = meta.partitioning if meta is not None else "daily"
    date_arg: DateArg | None = "--as-of" if partitioning == "daily" else None
    produces = meta_mod.derived_asset_refs(model.name, model.outputs, meta)
    entries: list[JobManifest] = []
    for job in _jobs(model):
        sched = job.schedule
        portfolios = ("--portfolios", *sched.portfolios) if sched is not None and sched.portfolios else ()
        labels = ("--label", f"{RUN_KIND_LABEL}=scheduled", "--label", f"{SCHEDULE_LABEL}={job.name}")
        if meta is None:
            schedule, consumes, compute_profile, timeout_minutes, spec = None, (), "optimizer", None, None
        elif sched is None:
            schedule, consumes, compute_profile, timeout_minutes = meta.schedule, meta.consumes, meta.compute_profile, meta.timeout_minutes
            spec = meta_mod.to_meta_spec(model.name, meta, model.outputs)
        else:
            schedule, consumes = sched.cron, sched.consumes
            compute_profile = sched.compute_profile or meta.compute_profile
            timeout_minutes = sched.timeout_minutes if sched.timeout_minutes is not None else meta.timeout_minutes
            spec = meta_mod.to_meta_spec(model.name, meta, model.outputs, sla_override=sched.sla)
        entries.append(
            JobManifest(
                name=job.name,
                framework="trellis",
                module=model.module,
                image=image,
                args=("run", model.name, "--params", _params_arg(model, job.params), *portfolios, *labels),
                partitioning=partitioning,
                date_arg=date_arg,
                schedule=schedule,
                consumes=consumes,
                produces=produces,
                retry_safe=meta.retry_safe if meta is not None else False,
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


def _used_sources(model: models.LoadedModel) -> list[str]:
    names: set[str] = set()
    for dataset in declared(model.data).values():
        if dataset.source is not None and dataset.source != environments.FILE:
            names.add(dataset.source)
        for provider in dataset.providers.values():
            if provider.source != environments.FILE:
                names.add(provider.source)
    return sorted(names)


def _used_destinations(model: models.LoadedModel) -> list[str]:
    if model.outputs is None:
        return []
    return sorted({output.to for output in model.outputs.declared().values()})


def _required_vars(sources: list[str], destinations: list[str], *, env: environments.Environment | None) -> tuple[list[str], list[str]]:
    """The variables a model's run reads, as plain settings (a ConfigMap) and secrets, classified fail-closed by
    `fi_job_contract.env_secrets`: a variable is a secret unless its name or the key that holds it is provably safe."""
    env_vars: set[str] = {"TRELLIS_SNAPSHOT_ROOT"}
    secrets: set[str] = set()
    if env is not None:
        env_vars.update({"TRELLIS_ENVIRONMENTS", "TRELLIS_ENVIRONMENT"})
        used = {
            # a model only reads: a source's `write` table, `etl-framework`'s login that writes, is never its to ask for
            "sources": {name: {k: v for k, v in env.sources[name].model_dump().items() if k != environments.WRITE} for name in sources if name in env.sources},
            "destinations": {name: env.destinations[name] for name in destinations if name in env.destinations},
        }
        plain, secret = extract_env_vars(used)
        env_vars.update(plain)
        secrets.update(secret)
    env_vars -= secrets
    return sorted(env_vars), sorted(secrets)


def _repo_root(directory: Path) -> Path:
    """The nearest folder above a model's that holds a `pyproject.toml`; a model's folder is `models/<model>/` in it."""
    for parent in (directory, *directory.parents):
        if (parent / "pyproject.toml").exists():
            return parent
    return directory.parent.parent


def _repo_name(directory: Path) -> str:
    for parent in (directory, *directory.parents):
        if (parent / "pyproject.toml").exists():
            return parent.name
    return directory.name
