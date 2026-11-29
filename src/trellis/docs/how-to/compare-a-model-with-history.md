# How to compare a model with history

Find out what a model would have traded on past dates, and set it against what the PMs really traded, across a few
hundred portfolios. It is the study to run before a model trades: run the model as of each date, on production's data,
then join its trades to the PMs' in pandas. Each date is read from production once; after that, the study reads its
snapshot alone, and so does every replay and sweep of it.

Prerequisites:

- Read access to every source the model reads, in a `.env.prod` with production's read-only credentials (see
  [how to run on live data](run-on-live-data.md)).
- The model's tests passing, and its params for the study in `models/MODEL/params/`.
- The PMs' real trades for the dates you study, in a file you can read with pandas. `trellis` does not load them: find
  them where the firm keeps them, and shape them as one row per trade with `trade_date`, `portfolio_id`,
  `security_id`, and `quantity`, positive for a buy and negative for a sale.

The whole study goes in the model's `main.py`, under its `if __name__ == "__main__":` line, and you run the file with
`uv run python -i models/MODEL/main.py`, so its tables are there to look at once it ends. Running it again reads only
the dates not yet saved. The tables' columns are in the [reference](../reference.md#snapshots).

To compare a model with history:

1. Draw a sample of portfolios that covers the sizes, tax states and mandates the model manages, and keep it in a file
   beside `main.py`, one id per line. One way is to run every portfolio once, on the last date, and take up to 50 from
   each quarter by value:

   ```python
   from pathlib import Path

   import pandas as pd
   from trellis import run

   from models.income import model

   SAMPLE = Path(__file__).parent / "sample.txt"

   if __name__ == "__main__":  # each worker process the run starts imports this file, and must not start a run itself
       dates = pd.bdate_range("2026-01-02", "2026-10-30", freq="BME")
       if not SAMPLE.exists():
           everyone = run(model, as_of=dates[-1].date(), env=".env.prod", workers=8).decisions
           everyone = everyone.assign(size=pd.qcut(everyone["value"], 4, labels=["small", "mid", "large", "largest"]))
           sample = everyone.sample(frac=1, random_state=0).groupby("size", observed=True).head(50)["portfolio_id"]
           SAMPLE.write_text("".join(f"{portfolio_id}\n" for portfolio_id in sample))
           msg = f"wrote {SAMPLE}: add the portfolios it lacks, then run again"
           raise SystemExit(msg)
       sample = SAMPLE.read_text().split()
   ```

   `dates` are month-ends, ten runs for 2026 to October. `bdate_range` knows weekends, not the firm's holidays: drop
   any date the books were closed, since its holdings are empty. The settings file is found as for any run, in the
   model's folder or a folder above it.

   Run the file, then open `sample.txt` and add, one per line, any kind of portfolio the draw missed, such as one in
   each tax state or under each mandate. That run's snapshot holds every dataset it loaded: its id is the first line
   it printed, `run RUN_ID`, and in the income example each portfolio's mandates are in
   `snapshots/RUN_ID/inputs/mandates.parquet`. The income example lists its portfolios; a model that lists none must be
   given them, so write its `sample.txt` by hand.
2. Below `sample`, run the model as of each date not yet saved, and gather each saved date's trades and decisions into
   one table each:

   ```python
       saved = study_runs("history")
       for d in dates.difference(list(saved)):
           run(model, as_of=d.date(), portfolios=sample, env=".env.prod", workers=8, labels={"study": "history"})
       runs = study_runs("history")
       trades = pd.concat(pd.read_parquet(folder / "trades.parquet").assign(as_of_date=d) for d, folder in runs.items())
       decisions = pd.concat(pd.read_parquet(folder / "decisions.parquet").assign(as_of_date=d) for d, folder in runs.items())
   ```

   with this function above the `if __name__` line, and `import json` at the top:

   ```python
   SNAPSHOTS = Path(__file__).parents[2] / "snapshots"  # the repo's snapshots/, where each run is saved


   def study_runs(study: str) -> dict[pd.Timestamp, Path]:
       """The folder of each run saved with the label `study`, by its as-of date, in date order. A replay is left out."""
       infos = (json.loads(path.read_text()) for path in SNAPSHOTS.glob("*/run.json"))
       found = {pd.Timestamp(info["as_of_date"]): SNAPSHOTS / info["run_id"] for info in infos if info["labels"].get("study") == study and not info.get("replay")}
       return dict(sorted(found.items()))
   ```

   Each run prints a row per portfolio, as `trellis run` does. A portfolio the model does not list on a date, such as
   one opened since, is rejected that date with `not one of the portfolios the model lists on DATE`, and the others
   still decide. If a date stops with an error, such as a source that timed out, the dates before it are saved: run the
   file again, and it goes on from the date that stopped. Name a new study, in place of `"history"`, to start again
   with other dates or another sample.
3. Below the tables, read the PMs' trades and join the model's to them. A run as of a date compares with the PMs'
   trades on the next business day: check that holds for your holdings once, as
   [what the comparison cannot tell you](#what-the-comparison-cannot-tell-you) shows.

   ```python
       real = pd.read_parquet(PM_TRADES)
       real = real.assign(trade_date=pd.to_datetime(real["trade_date"]))
       keys = ["trade_date", "portfolio_id", "security_id"]
       accepted = decisions.loc[decisions["status"] == "accepted", ["as_of_date", "portfolio_id"]]
       accepted = accepted.assign(trade_date=accepted["as_of_date"] + pd.offsets.BDay(1))
       modelled = trades[trades["quantity"] > 0].merge(accepted, on=["as_of_date", "portfolio_id"], validate="many_to_one")
       modelled = modelled.assign(quantity=modelled["quantity"].where(modelled["side"] == "buy", -modelled["quantity"]))
       pm = real.merge(accepted[["trade_date", "portfolio_id"]], on=["trade_date", "portfolio_id"], validate="many_to_one")
       pm = pm.groupby(keys, as_index=False)["quantity"].sum()
       compared = modelled[[*keys, "quantity"]].merge(pm, on=keys, how="outer", suffixes=("_model", "_pm"), validate="one_to_one", indicator="who")
   ```

   `PM_TRADES` is the PMs' trades file; use `pd.read_csv` for a CSV. The model's `trades` hold an unsigned `quantity`
   and a `side`, `buy` or `sell`, so `modelled` signs it as the PMs' is. The PMs' trades are kept only for the
   portfolios and days the model accepted, since a rejected portfolio has no trades to compare, and a trade that
   rounding left at zero is left out. `pd.offsets.BDay` knows weekends alone too: for a day after a holiday, use
   `pd.offsets.CustomBusinessDay(holidays=...)` with the firm's calendar.

`compared` has a row per portfolio, security and day that either side traded: `who` is `both`, `left_only` (the model
alone) or `right_only` (the PMs alone), and `quantity_model` and `quantity_pm` are what each traded.
`compared.groupby("trade_date")["who"].value_counts().unstack()` counts them by day, and where `who` is `both`,
`(compared["quantity_model"] * compared["quantity_pm"] > 0)` is true when both traded the same way. To confirm the
comparison is sound, take a few portfolios whose PMs you can ask, and check their rows of `compared` against the trades
the PMs remember making.

## Try other params on the same dates

A sweep decides a saved run again once per params file, from its snapshot alone, so trying a variant across every date
reads nothing from production. Write each variant beside `default.json`, as
[how to compare params with a sweep](compare-params-with-a-sweep.md) shows, then, below `runs`, sweep each date's run
and add its date to the table:

```python
    table = pd.concat(sweep(model, folder.name, params=["params/default.json", "params/loose.json"], workers=8).assign(as_of_date=d) for d, folder in runs.items())
    turnover = table.pivot_table(index="as_of_date", columns="variant", values="turnover", aggfunc="sum")
```

with `from trellis import replay, run, sweep` at the top. A run's folder is named by its id, so `folder.name` is the
run's id. The table has a row per params file and portfolio, with its turnover, how many trades and its metrics, not
the trades themselves. To join a variant's trades to the PMs', replay each run with it,
`replay(model, folder.name, params="params/loose.json")`, and gather each replay's `trades` as step 2 does.

## Where the runs go

Every run is saved in the repo's `snapshots/RUN_ID/`, which git ignores: its `run.json` records the date, the
portfolios, the params and the `study` label, and `inputs/` holds each dataset as loaded. Keep the folders as long as
you study the dates; delete them when you are done, and the next run of `main.py` reads every date again.

A run from Python reads production's sources, read-only, and writes nothing to production: whatever `.env.prod`
configures, it writes no orders, and it saves its snapshot in the repo, not under `TRELLIS_SNAPSHOT_ROOT`.

## What the comparison cannot tell you

Nothing in the code marks these limits, so read every result with them in mind.

**Holdings for a past date are thought to be the book at the end of that day.** A run as of a date then sees that
day's trades already done, and its decision is what the model would have traded the next business day, which is why
step 3 compares it with the PMs' trades then. Check it once, on a few portfolios and two business days in a row: the
holdings as of the second day should be those of the first plus the PMs' trades on the second. Below `real`:

```python
first, second = (run(model, as_of=day, portfolios=sample[:10], env=".env.prod") for day in ("2026-10-29", "2026-10-30"))


def held(folder: Path) -> pd.Series:
    holdings = pd.read_parquet(folder / "inputs" / "holdings.parquet")
    return holdings.set_index(["portfolio_id", "security_id"])["quantity"]


def gaps(on: str) -> pd.Series:
    """Each holding as of the second day less the first day's and the PMs' trades `on` that day, cash aside."""
    traded = real[(real["trade_date"] == on) & real["portfolio_id"].isin(sample[:10])].groupby(["portfolio_id", "security_id"])["quantity"].sum()
    gap = held(SNAPSHOTS / second.run_id).sub(held(SNAPSHOTS / first.run_id).add(traded, fill_value=0), fill_value=0)
    securities = pd.read_parquet(SNAPSHOTS / second.run_id / "inputs" / "securities.parquet")
    gap = gap.drop(securities.loc[securities["asset_class"] == "cash", "security_id"], level="security_id", errors="ignore")
    return gap[gap.abs() > 0.01]


end_of_day, start_of_day = gaps("2026-10-30"), gaps("2026-10-29")
```

Cash is left out, since coupons and the cash side of each trade move it too, and a bond that matured or was called on
the second day shows a gap of its own. If `end_of_day` is otherwise empty, holdings are the end of the day. If instead
`start_of_day` is, holdings as of a date are its start, and step 3 should compare each run with the PMs' trades that
same day: drop the `pd.offsets.BDay(1)`. Delete the check from `main.py` once it has answered: each run of the file
reads the two days from production again.

**Reference data carries no date.** `securities.sql` joins the undated `securities` table, so every run reads today's
ratings, sectors and issuers, whatever its date; only prices and accrued interest are the date's. A rule that reads
them, such as a rating floor, sees today's rating in January: a bond downgraded in June is held to its lower rating in
January too. Where the comparison turns on such a rule, look at what each security was on the date before trusting the
result. The fix is a dated table in the SQL, joined on the as-of date, if the firm keeps one: copy `SECURITIES` into
the model's `datasets/` with that query, as [how to add a dataset](add-a-dataset.md) shows.

**It is not a backtest.** Every date starts from the PMs' real holdings, not from what the model would have held had it
traded the dates before. A difference on one date does not carry into the next, so the study says how the model would
have decided each date from where the book was, not what its portfolios would have earned.
