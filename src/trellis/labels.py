"""The standard keys of a run's labels, re-exported from `fi_core.meta` (`run_kind`, `schedule`, `triggered_by`,
`orchestrator_run_id`, `request_id`), `STANDARD_LABELS` and `RunKind`. Pure: no I/O, so `trellis` exports them to model
code; `trellis.snapshots` re-exports them beside `RunInfo`, whose `labels` they key."""

from fi_core.meta import ORCHESTRATOR_RUN_ID_LABEL, REQUEST_ID_LABEL, RUN_KIND_LABEL, SCHEDULE_LABEL, STANDARD_LABELS, TRIGGERED_BY_LABEL, RunKind

__all__ = ["ORCHESTRATOR_RUN_ID_LABEL", "REQUEST_ID_LABEL", "RUN_KIND_LABEL", "SCHEDULE_LABEL", "STANDARD_LABELS", "TRIGGERED_BY_LABEL", "RunKind"]
