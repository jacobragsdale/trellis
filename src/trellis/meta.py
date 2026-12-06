"""Optional operational contract (`Meta`) for scheduled `trellis` models, aligned with `fi-job-contract`. Pure: no I/O.

`Owner`, `Sla` and `Runbook` are the pydantic faces of `fi_job_contract.meta`'s specs: each validates by building its
spec, so the rules live in one place, and asset names and URIs are `fi_job_contract.assets`'."""

from datetime import time
from typing import Annotated

from fi_job_contract.assets import AssetRef, model_asset_uri, normalize_asset_name, parse_declared_asset
from fi_job_contract.manifest import ComputeProfile, Partitioning
from fi_job_contract.meta import MetaSpec, OwnerSpec, RunbookSpec, SlaSpec, Tier
from pydantic import Field, model_validator

from trellis.outputs import Outputs
from trellis.schema import Model


class Owner(Model):
    team: str
    primary: str
    backup: str | None = None
    slack: str | None = None
    email: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _valid(self) -> Owner:
        self.to_spec()
        return self

    def to_spec(self) -> OwnerSpec:
        return OwnerSpec(team=self.team, primary=self.primary, backup=self.backup, slack=self.slack, email=self.email)


class Sla(Model):
    deadline: time
    timezone: str = "America/New_York"
    warn_before_minutes: int = 15

    @model_validator(mode="after")
    def _valid(self) -> Sla:
        self.to_spec()
        return self

    def to_spec(self) -> SlaSpec:
        return SlaSpec(deadline=self.deadline, timezone=self.timezone, warn_before_minutes=self.warn_before_minutes)


class Runbook(Model):
    impact: str
    upstream: str = ""
    steps: tuple[str, ...] = ()
    url: str | None = None

    @model_validator(mode="after")
    def _valid(self) -> Runbook:
        self.to_spec()
        return self

    def to_spec(self) -> RunbookSpec:
        return RunbookSpec(impact=self.impact, upstream=self.upstream, steps=self.steps, url=self.url)


class Meta(Model):
    """Operational metadata exported on `model.py` as `Meta = trellis.Meta(...)`."""

    owner: Owner
    tier: Tier
    runbook: Runbook
    sla: Sla | None = None
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    schedule: str | None = None
    retry_safe: bool = False
    """Defaults to False because built-in destinations (`TableDestination`, `HttpDestination`) are not yet idempotent."""
    compute_profile: ComputeProfile = "optimizer"
    timeout_minutes: Annotated[int, Field(gt=0)] | None = None
    partitioning: Partitioning = "daily"
    blast_radius: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_orchestration(self) -> Meta:
        if self.schedule is not None and self.consumes:
            msg = "Meta cannot set both schedule and consumes; use schedule (cron) OR consumes (assets), and put deadlines in Meta.sla"
            raise ValueError(msg)
        for item in (*self.consumes, *self.produces):
            parse_declared_asset(item)
        return self


def derived_asset_refs(model_name: str, outputs_cls: type[Outputs] | None, meta: Meta | None = None) -> tuple[AssetRef, ...]:
    refs: list[AssetRef] = []
    seen: set[str] = set()
    if outputs_cls is not None:
        for attr_name in outputs_cls.declared():
            name = normalize_asset_name(f"{model_name}_{attr_name}")
            if name not in seen:
                refs.append(AssetRef(name=name, uri=model_asset_uri(model_name, attr_name)))
                seen.add(name)
    if meta is not None:
        for item in meta.produces:
            ref = parse_declared_asset(item)
            if ref.name not in seen:
                refs.append(ref)
                seen.add(ref.name)
    return tuple(refs)


def to_meta_spec(model_name: str, meta: Meta, outputs_cls: type[Outputs] | None) -> MetaSpec:
    blast = meta.blast_radius or tuple(ref.name for ref in derived_asset_refs(model_name, outputs_cls, meta))
    return MetaSpec(owner=meta.owner.to_spec(), tier=meta.tier, sla=meta.sla.to_spec() if meta.sla is not None else None, runbook=meta.runbook.to_spec(), blast_radius=blast)
