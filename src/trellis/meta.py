"""The optional operational contract a scheduled model exports, `Meta = trellis.Meta(...)`: `fi_core.meta`'s `Meta`,
`Owner`, `Sla`, `Runbook` and `Schedule`, which `job-framework` shares, with every cron validated as 5 fields and the
shorthands (`runbook="..."`, `sla="07:30"`, one `email`). What `trellis` adds is what a model's outputs produce: each
output is an asset, `<model>_<output>`, which the manifest lists. Pure: no I/O.

A `Meta` field left unset takes `trellis`'s default here: `retry_safe` False, `compute_profile` `optimizer`, and
`partitioning` `daily`."""

from fi_core import meta as core
from fi_core.meta import SCHEDULE_NAME, Meta, Owner, Runbook, Schedule, Sla
from fi_job_contract.assets import AssetRef, model_asset_uri, normalize_asset_name
from fi_job_contract.manifest import ComputeProfile, Partitioning
from fi_job_contract.meta import MetaSpec

from trellis.outputs import Outputs

COMPUTE_PROFILE: ComputeProfile = "optimizer"
PARTITIONING: Partitioning = "daily"

__all__ = ["COMPUTE_PROFILE", "PARTITIONING", "SCHEDULE_NAME", "Meta", "Owner", "Runbook", "Schedule", "Sla", "derived_asset_refs", "to_meta_spec"]


def output_assets(model_name: str, outputs: type[Outputs] | None) -> tuple[AssetRef, ...]:
    """The asset each output of a model produces, `<model>_<output>`, in declared order."""
    declared = outputs.declared() if outputs is not None else {}
    return tuple(AssetRef(name=normalize_asset_name(f"{model_name}_{name}"), uri=model_asset_uri(model_name, name)) for name in declared)


def derived_asset_refs(model_name: str, outputs: type[Outputs] | None, meta: Meta | None = None) -> tuple[AssetRef, ...]:
    """The assets a model's runs produce: its outputs', then `meta.produces`."""
    return core.derived_asset_refs(output_assets(model_name, outputs), meta)


def to_meta_spec(model_name: str, meta: Meta, outputs: type[Outputs] | None, *, sla_override: Sla | None = None) -> MetaSpec:
    """`meta` as `fi_job_contract`'s spec; `sla_override`, a `Schedule`'s own SLA, replaces `meta.sla`."""
    return core.to_meta_spec(meta, output_assets(model_name, outputs), sla=sla_override)
