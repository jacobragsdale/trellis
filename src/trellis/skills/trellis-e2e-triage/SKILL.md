---
name: trellis-e2e-triage
description: Triage a failing or refused trellis e2e run against QA, and tell a model bug from data drift, a QA outage or an unsafe environment. Use when the e2e suite, a QA run or a smoke case fails, errors or refuses to run.
---

# Triage an e2e failure

Follow the triage section of `uv run trellis docs how-to/run-the-qa-suite`. In short, sort the failure first:

1. **Refused to run**: the `trellis_qa` fixture found `TRELLIS_ENVIRONMENT` is not QA's, or a write outside
   `trellis_e2e_writes`. Fix the settings, never the safeguard.
2. **The run failed**: its exit code says how: 3, data not ready; 4, a source unavailable after its retries, a QA
   outage; 5, invalid data; 6, an output that failed to render or deliver. Read its JSON logs, filtered on its
   `run_id`: the failing record names the root cause and where it surfaced, and a dataset that dropped rows saved them
   in the snapshot's `dropped/`.
3. **A portfolio was rejected**: its reasons are in the snapshot's `reasons.parquet`, and a hook's error names the line
   of model code that raised. Follow the `trellis-why-rejected` skill to decide it again on the run's data and tell the data from the model.
4. **The replay differs**: the model depends on something outside its snapshot, such as the clock, a random seed it
   does not set, or a time limit that stopped a search at a different point.

Report the run id, the portfolios and the reasons. Never weaken an assertion or a check to make the suite pass.
