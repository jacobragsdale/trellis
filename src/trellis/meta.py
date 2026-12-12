"""The optional operational contract a scheduled model exports, `Meta = trellis.Meta(...)`: `fi_core.meta`'s `Meta`,
`Owner`, `Sla`, `Runbook` and `Schedule`, which `job-framework` shares, with every cron validated as 5 fields and the
shorthands (`runbook="..."`, `sla="07:30"`, one `email`). What `trellis` adds is what a model's outputs produce: each
output is an asset, `<model>_<output>`, which the manifest lists. Pure: no I/O.

A `Meta` field left unset takes `trellis`'s default here: `compute_profile` `optimizer` and `partitioning` `daily`;
`retry_safe` is derived from the outputs' destinations."""

from fi_core import meta as core
from fi_core.meta import SCHEDULE_NAME, Asset, ComputeProfile, Meta, Owner, Partitioning, Runbook, Schedule, Sla

from trellis.outputs import Outputs

COMPUTE_PROFILE: ComputeProfile = "optimizer"
PARTITIONING: Partitioning = "daily"

__all__ = ["COMPUTE_PROFILE", "PARTITIONING", "SCHEDULE_NAME", "Meta", "Owner", "Runbook", "Schedule", "Sla", "output_assets", "produced_assets"]


def output_assets(model_name: str, outputs: type[Outputs] | None) -> tuple[Asset, ...]:
    """Only automatic outputs can be delivered by a scheduled run."""
    if outputs is None:
        return ()
    return tuple(Asset.output(model_name, name) for name, output in outputs.declared().items() if not output.reviewed)


def produced_assets(model_name: str, outputs: type[Outputs] | None, meta: Meta | None = None) -> tuple[Asset, ...]:
    """The assets a model's runs produce: its outputs', then `meta.produces`."""
    return core.produced_assets(output_assets(model_name, outputs), meta)
