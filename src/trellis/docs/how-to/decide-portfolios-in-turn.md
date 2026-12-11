# How to decide portfolios one at a time

Make portfolios that compete for something limited, such as an item's scarce supply, decide one at a time, each
seeing what the portfolios before it took. Define `plan` in the model's `model.py`, returning `trellis.Plan.series` of
the ready portfolios, and give `decide` a keyword-only argument, `earlier`, the accepted results of the portfolios
before it.

Prerequisites:

- A model made by `trellis new`, whose `decide` returns a table of what each portfolio takes, as the skeleton's
  `targets` does.
- A dataset of what is limited, read whole, such as `supply`, with an `item_id` and a `quantity` per row (see
  [how to add a dataset](add-a-dataset.md)).

To decide portfolios one at a time:

1. Give what every portfolio shares the supply, in `prepare_shared`. It travels to worker processes, so it must pickle,
   as a frozen dataclass of frames, dicts and numbers does:

   ```python
   @dataclass(frozen=True)
   class Shared:
       scores: pd.Series
       supply: dict[str, float]
       """Each item's whole supply, by item id."""


   def prepare_shared(data: Data, params: Params) -> Shared:
       supply = dict(zip(data.supply["item_id"], data.supply["quantity"], strict=True))
       return Shared(scores=data.scores.set_index("item_id")["score"], supply=supply)
   ```

2. Define `plan(data, shared, params)`. `plan` runs right after `prepare_shared` and before `prepare_portfolio`, taking
   the run's `Data` cut to the listed portfolios (`data.portfolio_ids` holds them in load order). Return the ids in the
   order they decide, as a series. Who gets something scarce is a fairness decision, so state the rule in its docstring
   and in the model's `README.md`:

   ```python
   def plan(data: Data, shared: Shared, params: Params) -> trellis.Plan:
       """Largest budget first, then by id."""
       ordered = data.portfolios.sort_values(["budget", "portfolio_id"], ascending=[False, True])
       return trellis.Plan.series(ordered["portfolio_id"].tolist())
   ```

   It must hold every listed portfolio once, and no other, or the run fails before anything prepares or decides. A
   portfolio that later fails `prepare_portfolio` is rejected when its turn arrives and leaves its supply to the next.
3. Give `decide` a keyword-only `earlier`, and take only what is left. `earlier` is a `trellis.Tables` of each result
   table, a frame with `portfolio_id` first, holding the accepted portfolios decided before this one, in the order
   decided. Read a table by the `Table` your `Results` declares, which is empty, with its columns, for the first
   portfolio:

   ```python
   def decide(portfolio: Portfolio, shared: Shared, params: Params, *, earlier: trellis.Tables) -> Results:
       taken = earlier[Results.targets].groupby("item_id")["amount"].sum()
       left = {item: quantity - float(taken.get(item, 0.0)) for item, quantity in shared.supply.items()}
       ...
   ```

   A rejected portfolio's results are not in `earlier`, so it leaves its supply to the next. Loading the model fails when
   `decide` takes `earlier` positionally, or takes it and the model has no `plan`, saying what to write; a plan that puts
   a portfolio after another fails the run when `decide` does not take `earlier`.
4. Test the sequence in a behaviour test: build `earlier` with
   `trellis.contract.stack(Results, [("P1", results)])`, from the results of a portfolio before it, and assert on what
   `decide` takes. Test the plan with `trellis.testing.data(Data, ..., portfolio_ids=[...])`.

Because `plan` runs before `prepare_portfolio`, `trellis` pipelines them: worker processes run `prepare_portfolio` in
parallel ahead of the series while the run's own process decides completed portfolios one after another. A series with
nothing parallel above it decides in the run's own process, where a breakpoint stops.

To confirm it worked, run the model on its fixture: press Run in `main.py`, whose `run(...)` call has
`data="tests/fixture"`. The run prints `plan: series: ...`, the order, and a row per portfolio in that order; the second takes only
what the first left. The run's `run.json`, in the repo's `snapshots/RUN_ID/`, records it under `plan`, as
`{"series": [...]}`. `trellis plan MODEL --fixture` prints the plan of its fixture without deciding.

## Several series at once

When portfolios compete only within a sleeve, decide each sleeve's in turn and the sleeves at once, with `Plan.chains`:

```python
def plan(data: Data, shared: Shared, params: Params) -> trellis.Plan:
    """Each sleeve's portfolios largest budget first; the sleeves at once."""
    ordered = data.portfolios.sort_values(["budget", "portfolio_id"], ascending=[False, True])
    sleeves: dict[str, list[str]] = {}
    for row in ordered.itertuples(index=False):
        sleeves.setdefault(str(row.sleeve), []).append(str(row.portfolio_id))
    return trellis.Plan.chains(sleeves)
```

Each chain is one piece of work, in a worker, which builds `earlier` as it goes; a portfolio sees only what its own
chain took. For portfolios decided together, and waves of them, see
[how to decide portfolios together](decide-portfolios-together.md).

## Replay and debug such a run

A replay decides every portfolio of the run again, planned afresh with the params it is given, so each sees what the
portfolios before it decide now. To decide one portfolio on a saved run's data, with a breakpoint, run it on that
data, `run(model, data="RUN_ID", portfolios=["P3"], workers=1)`: its plan is made afresh, of P3 alone, so P3 decides
first. Give `portfolios` the portfolios before it in the plan as well, to see what it saw.

If the allocation rule does not depend on what each portfolio decides, such as pro rata by size, allocate the supply in
`prepare_shared` instead, and keep `decide` parallel. If no portfolio's decision can be made without the others', as
in one solve across them, [decide them together](decide-portfolios-together.md) instead. For the trade-off, see
[how trellis is put together](../explanation.md#portfolios-that-share-something).
