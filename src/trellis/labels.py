"""The standard keys of a run's labels, which `run.json` records (`--label key=value`), so that an orchestrator, CI and
the Console read every model's runs alike. Pure: no I/O, so `trellis` exports them to model code; `trellis.snapshots`
re-exports them beside `RunInfo`, whose `labels` they key."""

from typing import Literal

type RunKind = Literal["scheduled", "on_demand", "what_if", "scenario", "sandbox"]
"""What started a run: the value of its `run_kind` label."""

RUN_KIND_LABEL = "run_kind"
"""A `RunKind`; `trellis manifest`'s jobs set `scheduled`."""
SCHEDULE_LABEL = "schedule"
"""The job that ran it: `<model>`, or `<model>_<schedule>` for a model with `Meta.schedules`."""
TRIGGERED_BY_LABEL = "triggered_by"
"""Who or what asked for the run, such as a user or a pipeline."""
ORCHESTRATOR_RUN_ID_LABEL = "orchestrator_run_id"
"""The orchestrator's id of the run, such as Airflow's DAG run id."""
REQUEST_ID_LABEL = "request_id"
"""The id of the request that asked for an on-demand run."""
STANDARD_LABELS: frozenset[str] = frozenset({RUN_KIND_LABEL, SCHEDULE_LABEL, TRIGGERED_BY_LABEL, ORCHESTRATOR_RUN_ID_LABEL, REQUEST_ID_LABEL})
"""Every standard key; a run may set others too."""
