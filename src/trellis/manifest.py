"""Deployment and orchestration manifest export (`trellis manifest`).

Inspects a repo's models without opening any database or network connection and emits a flat, orchestrator-agnostic
`manifest.json` conforming to `fi_job_contract.manifest` (schema v2).
"""

from collections.abc import Sequence
from pathlib import Path

from fi_job_contract.env_secrets import extract_env_vars
from fi_job_contract.manifest import DateArg, JobManifest, Partitioning, RepoManifest, dump_manifest

import trellis
from trellis import meta as meta_mod
from trellis import models
from trellis.contract import declared
from trellis.sources import environments
from trellis.storage import Root

SCHEMA_VERSION = "2"


def build_repo_manifest(model_list: Sequence[models.LoadedModel], *, env: environments.Environment | None = None, image: str | None = None, repo: str | None = None) -> RepoManifest:
    """Build a typed flat v2 `RepoManifest` for `model_list`."""
    ordered = sorted(model_list, key=lambda item: item.name)
    resolved_repo = repo or (_repo_name(ordered[0].directory) if ordered else "unknown")
    return RepoManifest(
        framework="trellis",
        framework_version=trellis.__version__,
        repo=resolved_repo,
        environment=env.name if env is not None else None,
        jobs=tuple(_model_entry(item, env=env, image=image) for item in ordered),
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


def _model_entry(model: models.LoadedModel, *, env: environments.Environment | None, image: str | None) -> JobManifest:
    meta = model.meta
    sources = tuple(_used_sources(model))
    destinations = tuple(_used_destinations(model))
    env_vars, secrets = _required_vars(list(sources), list(destinations), env=env)
    partitioning: Partitioning = meta.partitioning if meta is not None else "daily"
    date_arg: DateArg | None = "--as-of" if partitioning == "daily" else None
    return JobManifest(
        name=model.name,
        framework="trellis",
        module=model.module,
        image=image,
        args=("run", model.name, "--params", f"models/{model.name}/params/default.json"),
        partitioning=partitioning,
        date_arg=date_arg,
        schedule=meta.schedule if meta is not None else None,
        consumes=meta.consumes if meta is not None else (),
        produces=meta_mod.derived_asset_refs(model.name, model.outputs, meta),
        retry_safe=meta.retry_safe if meta is not None else False,
        compute_profile=meta.compute_profile if meta is not None else "optimizer",
        timeout_minutes=meta.timeout_minutes if meta is not None else None,
        sources=sources,
        destinations=destinations,
        required_env_vars=tuple(env_vars),
        required_secrets=tuple(secrets),
        meta=meta_mod.to_meta_spec(model.name, meta, model.outputs) if meta is not None else None,
    )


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


def _repo_name(directory: Path) -> str:
    for parent in (directory, *directory.parents):
        if (parent / "pyproject.toml").exists():
            return parent.name
    return directory.name
