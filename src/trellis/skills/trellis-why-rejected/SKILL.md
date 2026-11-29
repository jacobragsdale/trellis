---
name: trellis-why-rejected
description: Find out why trellis rejected a portfolio, by reading its reasons and deciding it again from the run's snapshot, and tell bad data from a model bug. Use when asked why a portfolio was rejected, did not trade, failed, or traded unexpectedly.
---

# Find out why a portfolio was rejected

Follow `uv run trellis docs how-to/find-out-why-a-portfolio-was-rejected`. In short:

1. Read its reasons: the run's summary, `results.reasons` from `main.py`, or the snapshot's `reasons.parquet`. A
   hook's error names the line of model code that raised; the run's log holds its traceback.
2. Decide it again from the run's snapshot with the code you have now, in the model's `main.py`:
   `replay(model, RUN_ID, portfolios=["P1"], env=".env.prod")`, where `.env.prod` sets production's
   `TRELLIS_SNAPSHOT_ROOT`. The replay saves in the repo's `snapshots/` and reads nothing live.
3. To look inside, put a breakpoint in a hook and debug `main.py`, or decide it from Python with
   `trellis.research.trial(open_snapshot(root), "P1")`, which hands back the portfolio, what every portfolio
   shares, what the portfolios before it decided, for a model that decides in turn, and the outcome.
4. Tell the data from the model: compare the portfolio's rows in the snapshot's `inputs/` with what the model assumed.

Report the reason, its cause and the fix. Never loosen a check to make a portfolio pass.
