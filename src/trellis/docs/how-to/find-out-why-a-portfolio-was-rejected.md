# How to find out why a portfolio was rejected

Find out why `trellis` rejected a portfolio, or why it decided as it did, by reading its reasons and deciding it again
from its run's snapshot, with the code you have now and a breakpoint where you need one. A replay reads only the
snapshot, so it decides on exactly the data the run saw, and touches no source.

Prerequisites:

- The run's id, the first line of what the run printed, such as `run 01a22897-1cbc-7257-9a93-9258aaffbdad`, and the
  portfolio's id.
- Read access to the run's snapshot. A run from `main.py` saves it in the repo's `snapshots/`. A production run saves
  it under production's snapshot root: set that root as `TRELLIS_SNAPSHOT_ROOT` in your `.env.prod`, with read-only
  access (see [how to run a model on live data](run-on-live-data.md)).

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
   row per reason. A reason is the model's own, from its `Results`, or one of `trellis`'s, which the table below
   describes.
2. Decide the portfolio again. In the model's `main.py`, import `replay` instead of `run`, and replace the call with
   one that names the run and the portfolio:

   ```python
   from trellis import replay

   from models.income import model

   if __name__ == "__main__":  # each worker process the run starts imports this file, and must not start a run itself
       results = replay(model, "01a22897-1cbc-7257-9a93-9258aaffbdad", portfolios=["P2"], env=".env.prod")
   ```

   Run the file. The replay finds the run in the repo's `snapshots/`, or else under the settings file's
   `TRELLIS_SNAPSHOT_ROOT`, decides P2 again with the run's params and the code you have now, prints what the run
   printed for it, and saves itself as a new run in the repo's `snapshots/`:

   ```text
   run 01a22897-1cf6-72ac-925e-a1087f8953ba
   portfolio_id   status  seconds
             P2 rejected 0.003917
   P2: no item scores at least 3.5
   ```

   For a model that decides portfolios in turn, P2 is given what the portfolios before it in the run's order decided,
   as the run saved it, so it sees exactly what it saw. In place of an id, `run` may be a snapshot's absolute path or its URL.
3. Look inside. Set a breakpoint on the line a reason names, or in the hook you suspect, and debug `main.py`. The
   replay decides in this process, where the debugger stops, unless `TRELLIS_WORKERS` is above 1; pass `workers=1` to
   be sure.
4. Optional: to see what the portfolio was decided on without a breakpoint, decide it from Python with
   `trellis.research.trial`, which hands back the portfolio as `prepare_portfolio` returned it, what every portfolio
   shares, and the outcome. Run it from the repo's root:

   ```python
   from trellis.research import trial
   from trellis.runs import open_snapshot
   from trellis.storage import Root

   found = trial(open_snapshot(Root.at("snapshots/01a22897-1cbc-7257-9a93-9258aaffbdad")), "P2")
   print(found.outcome.reasons)
   print(found.portfolio.candidates)
   ```

   ```text
   ['no item scores at least 3.5']
     item_id  score
   0       B    3.0
   1       E    1.0
   ```

5. Tell the data from the model. The snapshot's `inputs/` holds every dataset as the run loaded it, one Parquet file
   each, such as `inputs/positions.parquet`; `run.json` holds the params the run decided with. Compare the portfolio's
   rows with what the model assumed.
6. Try a fix. Replay with other params, `params="params/default.json"`, or with a change to the model's code, and run
   the file again. In the example above, P2's best item scores 3, below the run's `min_score` of 3.5; with the default
   params, the replay accepts P2.

## What trellis's own reasons mean

| Reason | Why |
|---|---|
| `KeyError: 'score', at models/income/model.py:84 in decide` | A hook raised: the error, and the last line of the model's own code it passed through. The run's log holds its whole traceback. |
| `ValueError: table targets.amount at item_id 'A': Input should be a valid number ...` | A table `decide` returned does not match its row model: a value of the wrong type, as here; a column the row has no field for, or lacks; or two rows with the same key. The reason names the table and the column. |
| `TypeError: models.income.model.decide returned dict, not its Results` | `decide` returned something other than the model's `Results`. |
| `not one of the portfolios the model lists on 2026-10-16` | The portfolio was given by id, and the model's `portfolios` dataset does not list it on the as-of date. |
| `error: its worker process died` | The process deciding it died, as when it ran out of memory. |

Any other reason is the model's own, from the `reasons` its `Results` carry. For the snapshot's files and the result
tables' columns, see the [reference](../reference.md).
