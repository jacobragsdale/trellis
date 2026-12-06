"""Optional operational contract (`Meta`) for scheduled `trellis` models, aligned with `fi-job-contract`. Pure: no I/O.

`Owner`, `Sla` and `Runbook` are the pydantic faces of `fi_job_contract.meta`'s specs: each validates by building its
spec, so the rules live in one place, and asset names and URIs are `fi_job_contract.assets`'. A `Meta` runs on one
schedule (`schedule` or `consumes`), or on several named `Schedule`s, each a job of its own in `trellis manifest`."""

import re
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


SCHEDULE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
"""A `Schedule`'s name: a slug, which names its job, `<model>_<name>`, and the `schedule` label of its runs."""


class Schedule(Model):
    """One scheduled or asset-triggered run of a model, with its own params file and portfolios: the entries of
    `Meta.schedules`. Each sets `cron` or `consumes`, never both; the overrides, left unset, take `Meta`'s."""

    name: str
    """Unique within the model's `schedules`; its job is named `<model>_<name>`."""
    cron: str | None = None
    """A 5-field cron expression."""
    consumes: tuple[str, ...] = ()
    """Logical asset names or asset URIs whose update triggers the run."""
    params: str = "params/default.json"
    """The params file, relative to the model's folder unless it starts with `models/` (the repo's root) or `/`."""
    portfolios: tuple[str, ...] = ()
    """Portfolio ids, or `@file`, passed to `--portfolios`; empty for every portfolio the model lists."""
    description: str = ""
    """What the run is for, as a PM reads it."""
    sla: Sla | None = None
    """Overrides `Meta.sla`."""
    timeout_minutes: Annotated[int, Field(gt=0)] | None = None
    """Overrides `Meta.timeout_minutes`."""
    compute_profile: ComputeProfile | None = None
    """Overrides `Meta.compute_profile`."""

    @model_validator(mode="after")
    def _valid(self) -> Schedule:
        if not SCHEDULE_NAME.match(self.name):
            msg = f"schedule name {self.name!r} must match {SCHEDULE_NAME.pattern}"
            raise ValueError(msg)
        if self.cron is not None and self.consumes:
            msg = f"schedule {self.name!r} sets both cron and consumes; set one"
            raise ValueError(msg)
        if self.cron is None and not self.consumes:
            msg = f"schedule {self.name!r} sets neither cron nor consumes; set one"
            raise ValueError(msg)
        if self.cron is not None and len(self.cron.split()) != 5:  # minute, hour, day of month, month, day of week
            msg = f"schedule {self.name!r} has cron {self.cron!r}, which is not 5 fields"
            raise ValueError(msg)
        if not self.params.strip():
            msg = f"schedule {self.name!r} has an empty params path"
            raise ValueError(msg)
        for item in self.consumes:
            parse_declared_asset(item)
        return self


class Meta(Model):
    """Operational metadata exported on `model.py` as `Meta = trellis.Meta(...)`."""

    owner: Owner
    tier: Tier
    runbook: Runbook
    sla: Sla | None = None
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    schedule: str | None = None
    """A cron expression for a model with one schedule; a model with several sets `schedules` instead."""
    schedules: tuple[Schedule, ...] = ()
    """Named schedules, each a job of its own in `trellis manifest`, with its own params and portfolios."""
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
        if self.schedules and self.schedule is not None:
            msg = "Meta cannot set both schedule and schedules; put every cron in schedules"
            raise ValueError(msg)
        if self.schedules and self.consumes:
            msg = "Meta cannot set both consumes and schedules; put consumes on each Schedule"
            raise ValueError(msg)
        names = [item.name for item in self.schedules]
        if duplicated := sorted({name for name in names if names.count(name) > 1}):
            msg = f"Meta.schedules repeats the names {duplicated}"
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


def to_meta_spec(model_name: str, meta: Meta, outputs_cls: type[Outputs] | None, *, sla_override: Sla | None = None) -> MetaSpec:
    """`meta` as `fi_job_contract`'s spec; `sla_override`, a `Schedule`'s own SLA, replaces `meta.sla`."""
    blast = meta.blast_radius or tuple(ref.name for ref in derived_asset_refs(model_name, outputs_cls, meta))
    sla = sla_override if sla_override is not None else meta.sla
    return MetaSpec(owner=meta.owner.to_spec(), tier=meta.tier, sla=sla.to_spec() if sla is not None else None, runbook=meta.runbook.to_spec(), blast_radius=blast)
