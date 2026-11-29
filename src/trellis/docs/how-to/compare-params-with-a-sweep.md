# How to compare params with a sweep

Decide one saved run once per params file, and compare the outcomes in one table, to tune a limit or a weight without
touching live data. A sweep reads only the run's snapshot and saves nothing, so it can
try a hundred variants on production's data from your machine.

Prerequisites:

- A saved run of the model to sweep: its id, in the repo's `snapshots/` or under the settings file's
  `TRELLIS_SNAPSHOT_ROOT`, such as production's in `.env.prod`. Any run works, a replay included; a replay of some
  portfolios sweeps those alone.
- The model's params, which `uv run trellis describe MODEL` prints as a JSON schema, with each field's description.

To sweep params files:

1. Write one params file per variant, beside `default.json` in `models/MODEL/params/`. Copy `default.json` and change
   what the variant tries: each file is a whole params file. A variant may change any param, such as splitting each
   budget across one item in `params/narrow.json`:

   ```json
   {
     "top": 1,
     "min_score": 0.0
   }
   ```

   Params are strict: every file is validated before any variant decides, so a misspelled key or a number written as a
   string fails the sweep at once, naming the file.
2. In the model's `main.py`, import `sweep` instead of `run`, and replace the call with one that names the run and the
   files, which are the model's folder's:

   ```python
   from trellis import sweep

   from models.income import model

   if __name__ == "__main__":  # each worker process the run starts imports this file, and must not start a run itself
       table = sweep(model, "01a22897-6db2-748e-8fbe-ee84ddf7cc48", params=["params/default.json", "params/narrow.json"])
   ```

   Pass `env=".env.prod"` for a run under production's snapshot root, and `workers=8` to decide in parallel.
3. Run the file, and look at `table` in your editor's debugger, or from a terminal with
   `uv run python -i models/MODEL/main.py`:

   ```text
   >>> table
      variant portfolio_id  accepted   seconds  items  allocated reasons
   0  default           P1      True  0.004213    3.0     1000.0
   1  default           P2      True  0.003342    2.0      500.0
   2   narrow           P1      True  0.003686    1.0     1000.0
   3   narrow           P2      True  0.003248    1.0      500.0
   ```

   The table is a pandas `DataFrame`: `table.groupby("variant")["items"].sum()` totals each variant, and
   `table.to_csv("sweep.csv", index=False)` keeps it.

The table has a row per params file and portfolio, with these columns:

| Column | Holds |
|---|---|
| `variant` | The params file's name, without `.json`. |
| `portfolio_id` | The portfolio. |
| `accepted` | Whether its hooks raised nothing and its results carried no reasons. |
| `seconds` | Time to prepare and decide the portfolio. |
| one per metric | Each number the model's `Metrics` declares, such as the skeleton's `items` and `allocated`. |
| `reasons` | Why it was rejected, the reasons joined by `; `; empty when accepted. |

## Sweep a grid

To try every combination of a few values, give `grid` instead of files: a mapping of each field to its values. Each
combination overrides the saved run's params and keeps the rest of them, and is named for its overrides, such as
`top=1,min_score=0.2`:

```python
    table = sweep(model, RUN_ID, grid={"top": [1, 3], "min_score": [0.0, 0.2]})
```

A field of a nested group of params is named by its path, such as `{"rating_floors.conservative": ["AA", "A"]}`. A
mapping given for a whole group, such as `{"rating_floors": [{"conservative": "AA"}]}`, sets the fields it names and
keeps the saved run's values for the others, never the defaults. A path that names no field fails the sweep at once,
naming the fields there are.

## Sweep from the command line

`trellis sweep` sweeps every params file in a folder and writes the same table as CSV, which suits an agent or a
pipeline. Put the variants in a folder of their own, such as `models/income/params/sweep/`, then:

```sh
uv run --env-file .env trellis sweep RUN_ID models/income/params/sweep --out sweep.csv
```

`RUN_ID` is a run under `TRELLIS_SNAPSHOT_ROOT`, which `.env.example` sets to the repo's `snapshots/`, or a snapshot's
path. Without `--out`, the table is printed as CSV; `--out` writes a `.csv` or `.parquet` file, by its suffix.

To look inside one portfolio of one variant, replay it with that variant, as
[how to find out why a portfolio was rejected](find-out-why-a-portfolio-was-rejected.md) shows.
