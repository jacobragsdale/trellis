---
name: trellis-research-sweep
description: Run a research sweep of params variants over a saved trellis run and compare the outcomes, without touching production data. Use when asked to try, tune, compare or sweep parameters, constraints or limits of a model.
---

# Run a research sweep

Follow `uv run trellis docs how-to/compare-params-with-a-sweep`. In short:

1. Learn what the model takes and reports: `uv run trellis describe MODEL` prints its params schema, datasets, result
   tables, metrics and outputs as JSON.
2. Pick a saved run to sweep: a run id in the repo's `snapshots/`, or under the settings file's `TRELLIS_SNAPSHOT_ROOT`,
   such as production's in `.env.prod`.
3. Write one params file per variant beside `default.json`, in `models/MODEL/params/`, each a whole, valid params file.
   A variant changes params alone, such as a limit or a weight; anything else is code. Params are strict: a misspelled
   key fails the sweep before anything decides.
4. Sweep from Python, `sweep(model, RUN, params=[...])`, or a grid of values, `sweep(model, RUN, grid={"top": [1, 3]})`,
   whose every combination overrides the run's params; a nested group's field is named by its path,
   `grid={"limits.cap": [0.05, 0.1]}`, and every field the grid leaves out keeps the run's value; or `uv run --env-file .env trellis sweep RUN DIR --out
   sweep.csv`. Each row is a variant and a portfolio: whether it was accepted, its seconds, the model's metrics and
   its reasons.

A sweep reads only the snapshot and saves nothing. `uv run trellis docs reference` describes the sweep table.
