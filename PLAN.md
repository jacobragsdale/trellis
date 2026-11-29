# Plan: research across dates in trellis

Status: agreed on 2026-11-11. It replaces the proposal of the same date, and the three-step design that followed it,
which is shelved below with the reasons.

## What it is for

One question comes first: what would this model have done, against what the PMs really did, over many dates, on a few
hundred portfolios? It is the run that builds trust in a model before it trades.

## What trellis already does

`trellis.run` takes any as-of date, returns the run's trades as a table, and saves a snapshot that holds every dataset
as loaded. So the study is a loop in a quant's notebook, and it needs no change to the core:

```python
dates = pd.bdate_range("2026-01-02", "2026-10-30", freq="BME")
runs = {d: run(model, as_of=d.date(), portfolios=sample, env=".env.prod") for d in dates}
trades = pd.concat(r.trades.assign(as_of_date=d) for d, r in runs.items())
```

Each date is read from its sources once. After that, `replay` and `sweep` decide any of those dates again, with other
params, from its snapshot alone.

## The work

Two changes, independent of each other. Neither adds a command, a hook or a concept.

### 1. A how-to page: compare a model with history

New page `src/trellis/docs/how-to/compare-a-model-with-history.md`, linked from the README. It says, in this order:

- The loop above, with how to pick the dates and a sample of portfolios that covers sizes, tax states and mandates.
- How to join `trades` to a table of the PMs' real trades in pandas. That table is the quant's to find; `trellis` does
  not load it.
- How to try other params on the same dates: `sweep` each saved run, and add its date to the table.
- Where the runs are saved, the repo's `snapshots/`, and that nothing is written to production.
- Two limits, stated plainly, since nothing in the code marks them:
  - **Holdings for a past date are thought to be the book at the end of that day.** A run as of D then sees D's
    trades already done, so its decision is compared with the PMs' trades on the next business day. The page shows
    how to check it once: holdings as of D should equal holdings as of the day before, plus D's trades.
  - **Reference data carries no date.** `securities.sql` joins the undated `securities` table, so ratings and
    sectors are today's, whatever the as-of date. A rule that reads them, such as a rating floor, sees today's
    rating in 2024. The page says to read results with that in mind, and that the fix is a dated table in the SQL, if
    the firm has one.
- That this is not a backtest: every date starts from the real holdings, not from what the model would have held.

A test in `tests/test_api.py` runs the example on its fixture for two as-of dates and reads each date's trades, so the
page's loop cannot stop working unnoticed.

### 2. Older snapshots still read after a dataset gains a column

Today a saved frame must have exactly the row model's columns (`validate_columns` in `src/trellis/data/frames.py`), so
adding one column to a dataset makes every saved run unreadable. That bites as soon as someone has a folder of
past-date runs. `RunInfo` fields already follow the rule this adds.

- `data/frames.py`: `validate_columns` takes `saved: bool = False`. For a saved frame, a column the row model has and
  the file lacks is filled with the field's default, where it has one, and a column the file has and the row model
  lacks is dropped. Anything else fails as now, and the message names the dataset and the column and ends: "give the
  field a default, or run the date again".
- `data/dataset.py`: `Dataset.to_frame` passes `saved` through. `snapshots.read_inputs` reads with `saved=True`.
- A load from a source stays strict: it must return exactly the row model's columns.
- `AGENTS.md` gains the rule beside `RunInfo`'s: a field added to a row model gets a default, so saved runs still
  load. `how-to/add-a-dataset.md` and `reference.md` say the same.
- Tests in `tests/test_runs.py`: a snapshot saved before a row model gained a column with a default still opens, with
  the default; one whose new column has no default fails, naming the dataset and the column; a column the row model
  dropped is ignored; a source that returns a column short still fails.

### Checks

```sh
uv run pre-commit run --all-files
uv run pytest
```

Neither change touches the example, the templates or the skills, so no repo needs generating.

## Shelved, and why

A three-step design was agreed earlier the same day and then set aside. The loop above answers the first question
with what exists, and the firm is thought to keep end-of-day holdings for past dates, so a day that was not saved is
not lost. Each piece below added something for a quant to learn before anyone had run a study and found it missing.

| Piece | What it was | What would bring it back |
|---|---|---|
| `trellis capture` | Saving a model's inputs for a date without deciding. | A source that turns out not to return a past date, so the day must be saved on the day. |
| A history declaration on datasets | Each dataset saying how it reads a past date, with a past-date read refused or marked approximate. | A study that reached a wrong conclusion through look-ahead, or several quants running studies who cannot all be expected to read the how-to's limits. |
| `sweep` across dates, and a saved study | One call for dates and params files, returning trades, saved as one directory. | The notebook loop being copied between repos, or proving too slow or too long to write. |
| Transforms | A function that replaces a date's frames before the model sees them. | A what-if that swapping a dataset for a file, as `HOLDINGS.file(...)` does today, cannot express. |
| A closed-loop backtest | Carrying the model's own positions forward: fills, coupons, calls, maturities, tax lots. | A working prototype in a research repo, and a second model that needs the same accounting. |

Look at this list again after a real model has been run across dates once. What goes wrong then says which piece to
build.
