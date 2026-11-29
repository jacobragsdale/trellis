# How to decide portfolios one at a time

Make portfolios that compete for something limited, such as an item's scarce supply, decide one at a time, each
seeing what the portfolios before it took. Define `order` in the model's `model.py`, and give `decide` a fourth
argument, `earlier`, the accepted results of the portfolios before it.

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

2. Define `order(portfolios, shared, params)`, which takes what `prepare_portfolio` returned for each portfolio, by id,
   what they share, and the params, and returns the ids in the order they decide. Who gets something scarce is a
   fairness decision, so state the rule in its docstring and in the model's `README.md`:

   ```python
   def order(portfolios: Mapping[str, Portfolio], shared: Shared, params: Params) -> list[str]:
       """Largest budget first, then by id."""
       return sorted(portfolios, key=lambda portfolio_id: (-portfolios[portfolio_id].budget, portfolio_id))
   ```

   It must return every id once, or the run fails. Defining it is what makes the portfolios decide in turn.
3. Give `decide` its fourth argument, `earlier`, and take only what is left. `earlier` has one attribute per result
   table, each a frame with `portfolio_id` first, holding the accepted portfolios decided before this one, in the order
   decided:

   ```python
   def decide(portfolio: Portfolio, shared: Shared, params: Params, earlier: trellis.Tables) -> Results:
       taken = earlier.targets.groupby("item_id")["amount"].sum()
       left = {item: quantity - float(taken.get(item, 0.0)) for item, quantity in shared.supply.items()}
       ...
   ```

   A rejected portfolio's results are not in `earlier`, so it leaves its supply to the next. Loading the model fails
   when `decide` takes three arguments and the model defines `order`, or four and it does not, saying which to write.
4. Test the sequence in a behaviour test: build `earlier` with `trellis.contract.stack(Results, [("P1", results)])`, from
   the results of a portfolio before it, and assert on what `decide` takes.

`prepare_portfolio` still runs for every portfolio in parallel, before any decides; only `decide` runs one at a time,
in the run's own process, so a run of many portfolios takes about the sum of their decisions.

To confirm it worked, run the model on its fixture: add `data="tests/fixture"` to the `run(...)` call in `main.py` and
press Run. The run prints `decided in turn: ...`, the order, and a row per portfolio in that order; the second takes
only what the first left. The run's `run.json`, in the repo's `snapshots/RUN_ID/`, records the order under `order`.

## Replay one portfolio of such a run

Replaying some portfolios of a run that decided in turn decides each of them alone, given the saved run's accepted
results of the portfolios before it in the saved order. It sees exactly what it saw, even if the code that decided the
portfolios before it has changed since. In `main.py`, call this instead of `run`, importing `replay` from `trellis`:

```python
replay(model, "RUN_ID", portfolios=["PORTFOLIO_ID"])
```

A full replay, a sweep and a regression decide every portfolio again, in order. A replay of a replay of some portfolios
is refused, since that replay lacks the others' results: replay the run it replayed. `trellis.research.trial` decides
one portfolio from Python the same way, and hands back its `earlier`.

If the allocation rule does not depend on what each portfolio decides, such as pro rata by size, allocate the supply in
`prepare_shared` instead, and keep `decide` parallel. For the trade-off, see
[how trellis is put together](../explanation.md#portfolios-that-compete-for-supply).
