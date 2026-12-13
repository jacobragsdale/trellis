# Build, replay and sweep your first model

In this tutorial, we will make a model repo, run its model on its fixture from `main.py`, give it a param that can
reject a portfolio, replay the first run, and sweep two params files side by side, in about fifteen minutes. The model
is the skeleton every new model starts from: it splits each portfolio's budget across the items it holds that score
best. Everything runs on the model's fixture, a few rows of test data, so you will need no database and no
credentials.

Before you start, you need:

- [uv](https://docs.astral.sh/uv/), which installs Python 3.14 on first use, and git.
- An editor, such as PyCharm or VS Code, and a terminal: PowerShell on Windows, or any shell elsewhere. The commands
  are the same in both.
- The address of the firm's internal package index, where `trellis` is published, which we call `INDEX_URL`. If the
  index needs a login, set uv's credentials for it first, as the index's owner describes. To try a checkout of `trellis`
  instead, run `uv run trellis new repo sma-optimizer income --trellis-path . --dir DIR` in the checkout, where `DIR` is
  the folder to make the repo in, and go on from `cd DIR/sma-optimizer`.

## Make the repo

Make a model repo named `sma-optimizer`, with one model, `income`:

```sh
uvx --index INDEX_URL trellis new repo sma-optimizer income --index INDEX_URL
cd sma-optimizer
```

The first `--index` is where `uvx` finds `trellis`; the second is written into the new repo, so that its own `uv sync`
finds it too. The last line of the output names the folder it made:

```text
created /home/you/sma-optimizer: commit it once you have read it
```

`trellis` has made the repo, run `git init`, and installed its dependencies; the first commit is yours, whenever you
like. Open the folder in your editor, with `.venv` as its Python interpreter. Notice that everything about the model
is in one folder, `models/income/`: its code, its params in `params/default.json`, and its tests, with its fixture in
`tests/fixture/`, one CSV file per dataset.

## Run the tests

```sh
uv run pytest
```

The output should end with:

```text
models/income/tests/test_contract.py .........                           [ 69%]
models/income/tests/test_model.py ....                                   [100%]

======================= 13 passed, 1 deselected in 0.19s =======================
```

The nine tests in `test_contract.py` check that the model's default params are valid, that it accepts every portfolio of
its fixture, that its plan holds each portfolio once, that what it prepares can reach a worker process, that each SQL
file binds what its dataset takes, that its code cannot reach a database or an API through its imports, that its `Meta`
and the jobs `trellis manifest` makes of it are valid, and that no `.env` file is committed to git. The deselected test
is the QA suite, which runs only against QA.

## Try the model in a notebook or a Python file

Select the generated repo's Python environment. Run this from the repo root in a fresh kernel or file.
Both solves use the fixture in memory. They save nothing and send nothing.

```python
from models.income import model
import trellis

data = trellis.load(model, data="tests/fixture", env_file=None)
baseline = trellis.solve(model, data, workers=1)
changed = trellis.solve(model, data, params={"top": 1, "min_score": 0.0}, workers=1)

for result in (baseline, changed):
    print(result.status, result.reasons)
    print(result.tables.targets)
```

Compare the amounts by portfolio and item. Check the portfolio list and reasons even if a table is empty.
Set a breakpoint inside `solve` to step through the rule with a single worker.

## Look at the model

Open `models/income/model.py`. It is the model's table of contents:

- `Params`, the settings a run takes from its params file: `top`, how many items share a portfolio's budget, and
  `min_score`, the least an item must score to share it.
- `Data`, the datasets it reads: `portfolios`, which lists the portfolios it manages with each one's budget,
  `positions`, the items each portfolio holds, and `scores`, the scores of the items they hold, which it reads by the
  ids `positions` gives it: `SCORES.given(item_ids=positions["item_id"])`.
- `Results`, the table `solve` returns: `targets`, a row per item with the amount of the budget it gets.
- `Outputs`, what its runs send: `targets`, a function in `outputs.py`, to the destination `targets_file`.
- `Meta`, who owns the model and when it runs: the team paged when it fails, and a schedule of 06:30 on weekdays.
- The hooks: `prepare_run`, which runs once and indexes the scores; `prepare_portfolio`, which finds each
  portfolio's scored items; and `solve`, which splits the budget across the best of them, in proportion to score.

The fixture has two portfolios. P1 has a budget of 1,000 and holds items A, B, C and D, which score 4, 3, 2 and 1. P2
has 500 and holds B and E, which score 3 and 1.

## Run the model on its fixture

Open `models/income/main.py`. It holds one call, which solves portfolios with the data in the model's fixture,
`data="tests/fixture"`, so it runs with no database and no settings file:

```python
    results = run(model, params="params/default.json", portfolios=None, data="tests/fixture")
```

Paths are the model's folder's, wherever your editor runs the file from. Run the file: press Run in your editor, or
from a terminal:

```sh
uv run python models/income/main.py
```

The run logs what it does, then prints a row per portfolio, with each metric the model reports:

```text
run 01a22898-1c44-714e-9ae6-f05da23ce7a4
portfolio_id   status  seconds  items  allocated
          P1 accepted 0.004753    3.0     1000.0
          P2 accepted 0.003361    2.0      500.0
```

Your run id and times will differ; keep the id, which this tutorial calls `FIRST_RUN`. Both portfolios are
`accepted`. The run solved every portfolio the fixture lists, as of the fixture's date, 2026-10-16, and saved a
snapshot in the repo's `snapshots/FIRST_RUN/`, which holds every dataset as it was loaded, every portfolio's
results, and its output, `outputs/targets.parquet`. A run from `main.py` renders its outputs and delivers none.

## Look at the results

`results` holds the run's status, reasons, metrics and result tables. To see them, set a breakpoint on the
`results = run(...)` line, debug the file, and step over the line: your editor's debugger shows `results`. From a
terminal, `uv run python -i models/income/main.py` runs the file and leaves you at a Python prompt:

```text
>>> results.tables.targets
  portfolio_id item_id      amount
0           P1       A  444.444444
1           P1       B  333.333333
2           P1       C  222.222222
3           P2       B  375.000000
4           P2       E  125.000000
```

Notice that P1's budget goes to its three best items, A, B and C, in the ratio 4 to 3 to 2, and that D, its fourth,
gets nothing. P2 holds only two items, so both share its budget. `trellis` added the `portfolio_id` column when it
stacked the portfolios' tables: the model's `Target` rows have none. `results.tables` holds the accepted portfolios'
rows, and `results.all` every portfolio's.

## Reject a portfolio

A portfolio is rejected when its results carry a reason. Give the model a param that rejects a portfolio whose budget
is too small to split. In `model.py`, add it to `Params`, after `min_score`:

```python
    min_budget: Annotated[float, Field(ge=0)] = 0.0
    """The least budget worth splitting: a portfolio with less is rejected."""
```

and give the reason at the top of `solve`:

```python
def solve(portfolio: Portfolio, inputs: RunInputs, params: Params) -> Results:
    if portfolio.budget < params.min_budget:
        return Results(reasons=[f"a budget of {portfolio.budget:,.0f} is less than {params.min_budget:,.0f}"])
```

In `params/default.json`, add `"min_budget": 100.0` after `"min_score": 0.0,`. Then test the reason: in
`tests/test_model.py`, add:

```python
def test_a_portfolio_whose_budget_is_less_than_the_minimum_is_rejected_saying_so() -> None:
    results = model.solve(portfolio(*ITEMS, budget=500.0), inputs(*ITEMS), params(min_budget=600.0))

    assert results.reasons == ["a budget of 500 is less than 600"]
```

`portfolio` builds portfolio P1 from a few items, as `prepare_portfolio` makes it, and `params` is `default.json`
with the changes given. Run the tests:

```sh
uv run pytest
```

The output should end with `14 passed, 1 deselected`. Both fixture portfolios have at least 100, so the contract test
still accepts them. Had you set `min_budget` to 600 in `default.json`, it would fail, naming P2 and its reason: the
default params must accept every portfolio of the fixture.

## Replay the first run

A replay solves a saved run again from its snapshot alone, with the code you have now. In `main.py`, import `replay`
instead of `run`, and replace the call with one that names your first run's id:

```python
from trellis import replay

from models.income import model

if __name__ == "__main__":  # each worker process the run starts imports this file, and must not start a run itself
    results = replay(model, "FIRST_RUN")
```

Run the file. The output should look like this:

```text
run 01a22898-7990-7049-8eea-8422bb9fd18a
portfolio_id   status  seconds  items  allocated
          P1 accepted 0.004959    3.0     1000.0
          P2 accepted 0.003409    2.0      500.0
```

The replay read nothing but the snapshot, and saved itself as a new run beside the first. It takes its run's params,
which had no `min_budget`, so the field's default of 0 applied, and your new code solved as the old did. Add
`params="params/default.json"` to the call to solve the first run's data with today's params instead.

## Sweep two params files

A sweep solves a saved run once per params file, saves nothing, and returns one table. Make a stricter variant:
copy `params/default.json` to `params/strict.json`, and in the copy change `min_budget` to `600.0`.

In `main.py`, import `sweep` instead of `replay`, and replace the call:

```python
    table = sweep(model, "FIRST_RUN", params=["params/default.json", "params/strict.json"])
```

Run the file with `uv run python -i models/income/main.py`, and look at the table:

```text
>>> table
   variant portfolio_id  accepted   seconds  items  allocated                           reasons
0  default           P1      True  0.005066    3.0     1000.0
1  default           P2      True  0.003360    2.0      500.0
2   strict           P1      True  0.003776    3.0     1000.0
3   strict           P2     False  0.002846    NaN        NaN  a budget of 500 is less than 600
```

There is a row per params file and portfolio, with each metric the model reports. Notice that the strict variant
rejects P2, whose budget is 500, and says why.

When you are done, put `main.py`'s import and call back as they were, with `run`. Its docstring shows the `replay`
and `sweep` calls, for when you need them again.

## Next steps

You have built a model repo, run its model on its fixture, given it a reason to reject, replayed a run and swept two
params files. To run the model on real data, see [how to run a model on live data](how-to/run-on-live-data.md). To
make the model your own, see [how to add a dataset](how-to/add-a-dataset.md). For every hook, setting and command,
see the [reference](reference.md). To understand why runs replay and model code does no I/O, read
[how trellis is put together](explanation.md).
