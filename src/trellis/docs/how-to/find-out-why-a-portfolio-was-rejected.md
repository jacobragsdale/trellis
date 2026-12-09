# How to find out why a portfolio was rejected

Find out why `trellis` rejected a portfolio, or why it decided as it did, by reading its reasons and deciding it again
on its run's data, with the code you have now and a breakpoint where you need one. A run on a saved run's data reads
only the snapshot, so it decides on exactly the data the run saw, and touches no source.

Prerequisites:

- The run's id, the first line of what the run printed, such as `run 01a22897-1cbc-7257-9a93-9258aaffbdad`, and the
  portfolio's id.
- Read access to the run's snapshot. A run from `main.py` saves it in the repo's `snapshots/`. A production run saves
  it under production's snapshot root, the `snapshot_root` of the environment your `.env.prod` names, or
  `TRELLIS_SNAPSHOT_ROOT` set there, with read-only access (see [how to run a model on live data](run-on-live-data.md)).

To find out why a portfolio was rejected:

1. Read its reasons. A run prints them below its table, one line each:

   ```text
   run 01a22897-1cbc-7257-9a93-9258aaffbdad
   portfolio_id   status  seconds  items  allocated
             P1 accepted 0.005593    1.0     1000.0
             P2 rejected 0.003034    NaN        NaN
   P2: no item scores at least 3.5
   ```

   The same reasons are in `results.reasons`, from a run in `main.py`, and in the snapshot's `reasons.parquet`, one
   row per reason. `uv run --env-file .env.prod trellis show RUN_ID` prints them for a saved run, with its status and
   outputs, and `trellis show latest --model MODEL` the model's newest run. A reason is the model's own, from its `Results`, or one of `trellis`'s, which the table below
   describes.
2. Decide the portfolio again. In the model's `main.py`, replace the call with one that runs the portfolio on the
   run's data:

   ```python
   from trellis import run

   from models.income import model

   if __name__ == "__main__":  # each worker process the run starts imports this file, and must not start a run itself
       results = run(model, data="01a22897-1cbc-7257-9a93-9258aaffbdad", portfolios=["P2"], workers=1, env=".env.prod")
   ```

   Run the file. The run finds the saved run in the repo's `snapshots/`, or else under the settings file's
   `TRELLIS_SNAPSHOT_ROOT`, reads its data from it and touches no source, decides P2 again with the params you give and
   the code you have now, prints what the run printed for it, and saves itself as a new run in the repo's `snapshots/`:

   ```text
   run 01a22897-1cf6-72ac-925e-a1087f8953ba
   portfolio_id   status  seconds
             P2 rejected 0.003917
   P2: no item scores at least 3.5
   ```

   Pass the params the run used, from its `run.json`, if they are not the default ones. The run plans P2 alone, afresh:
   for a model whose plan decides P2 after other portfolios, or in a group, give `portfolios` those before it, or the
   rest of its group, too. The run's summary prints its plan, and `results.group_members` says which group P2 was in.
   `replay(model, RUN_ID)` decides every portfolio of the run again, with the run's params. In place of an id, `data`
   may be a snapshot's absolute path or its URL.
3. Look inside. Set a breakpoint on the line a reason names, or in the hook you suspect, and debug `main.py`. With
   `workers=1` the run decides in this process, where the debugger stops.
4. Optional: see the plan without deciding. `uv run --env-file .env.prod trellis plan income --data RUN_ID` prepares
   the portfolios, prints the plan, and lists each portfolio that was not ready, with its reason. A portfolio rejected
   before the plan never decided: its reason is from `prepare_portfolio`.

5. Tell the data from the model. The snapshot's `inputs/` holds every dataset as the run loaded it, one Parquet file
   each, such as `inputs/positions.parquet`; `run.json` holds the params the run decided with. Compare the portfolio's
   rows with what the model assumed.
6. Try a fix. Run again with other params, `params="params/default.json"`, or with a change to the model's code. In the example above, P2's best item scores 3, below the run's `min_score` of 3.5; with the default
   params, the run accepts P2.

## What trellis's own reasons mean

| Reason | Why |
|---|---|
| `KeyError: 'score', at models/income/model.py:84 in decide` | A hook raised: the error, and the last line of the model's own code it passed through. The run's log holds its whole traceback. |
| `ValueError: table targets.amount at item_id 'A': Input should be a valid number ...` | A table `decide` returned does not match its row model: a value of the wrong type, as here; a column the row has no field for, or lacks; or two rows with the same key. The reason names the table and the column. |
| `TypeError: models.income.model.decide returned dict, not its Results` | `decide` returned something other than the model's `Results`. |
| `not one of the portfolios the model lists on 2026-10-16` | The portfolio was given by id, and the model's `portfolios` dataset does not list it on the as-of date. |
| `RuntimeError: ..., at models/income/model.py:120 in decide_group` | `decide_group` raised, and every portfolio of its group is rejected with the same reason. |
| `TypeError: ...` or `ValueError: ...` naming `decide_group`, a stacked table or `metrics` | Its group's return was wrong as a whole, as results missing one of the group's portfolios, or rows of a portfolio not in it: every portfolio of the group is rejected. |
| `metric allocated is nan, not a finite number` | A metric the portfolio reported is null, NaN or infinite. |

A worker process that dies, as when it runs out of memory, rejects nothing: its work is tried again alone, and if a
portfolio or group kills its process again, the run fails, `portfolio P2 killed its worker process twice, the second
time alone`, with its data saved. Run that portfolio on the run's data with `workers=1` to see it fail.

Any other reason is the model's own, from the `reasons` its `Results` carry. For the snapshot's files and the result
tables' columns, see the [reference](../reference.md).
