# How to decide portfolios one at a time

Make portfolios that compete for something limited, such as an item's scarce supply, decide one at a time, each seeing
what the portfolios before it left. Define `reserve` in the model's `model.py`, and `order` to choose who goes first.

Prerequisites:

- A model made by `trellis new`, whose `prepare_market` returns its own class, as the skeleton's does.
- A dataset of what is limited, read whole, such as `supply`, with an `item_id` and a `quantity` per row (see
  [how to add a dataset](add-a-dataset.md)).

To decide portfolios one at a time:

1. Give the market the supply, in `model.py`. The market travels to worker processes, so it must pickle, as a frozen
   dataclass of frames, dicts and numbers does:

   ```python
   @dataclass(frozen=True)
   class Shared:
       scores: pd.Series
       left: dict[str, float]
       """Quantity still to be had, by item id."""


   def prepare_market(data: Data, params: Params) -> Shared:
       left = dict(zip(data.supply["item_id"], data.supply["quantity"], strict=True))
       return Shared(scores=data.scores.set_index("item_id")["score"], left=left)
   ```

2. Cap what `decide` takes by what is left, `market.left`, and return what it took as a result table, such as
   `targets`.
3. Define `reserve(market, results)`, which takes the market and an accepted portfolio's `Results`, and returns the
   market the next portfolio decides with. Return a new market rather than changing the old one:

   ```python
   def reserve(market: Shared, results: Results) -> Shared:
       taken = results.targets.groupby("item_id")["amount"].sum()
       return replace(market, left={item: left - float(taken.get(item, 0.0)) for item, left in market.left.items()})
   ```

   Defining `reserve` is what makes the portfolios decide in turn. Only an accepted portfolio reserves, so a rejected
   one leaves its supply to the next.
4. Define `order(portfolios, market, params)`, which takes what `prepare_portfolio` returned for each portfolio, by id,
   the market and the params, and returns the ids in the order they decide. Who gets something scarce is a fairness
   decision, so state the rule in its docstring and in the model's `README.md`:

   ```python
   def order(portfolios: Mapping[str, Portfolio], market: Shared, params: Params) -> list[str]:
       """Largest budget first, then by id."""
       return sorted(portfolios, key=lambda portfolio_id: (-portfolios[portfolio_id].budget, portfolio_id))
   ```

   It must return every id once, or the run fails. Without `order`, portfolios decide in the run's order: the order
   given, or the order the model's `portfolios` dataset lists them in.

`prepare_portfolio` still runs for every portfolio in parallel, before any decides; only `decide` and `reserve` run one
at a time, in the run's own process, so a run of many portfolios takes about the sum of their decisions.

To confirm it worked, run the model on its fixture: add `data="tests/fixture"` to the `run(...)` call in `main.py` and
press Run. The second portfolio in the order takes only what the first left. The run's `run.json`, in the repo's
`snapshots/RUN_ID/`, records the order under `order`.

Replaying one portfolio of such a run decides the portfolios before it again, so it sees the supply it saw:
`replay(model, "RUN_ID", portfolios=["PORTFOLIO_ID"])`.

If the allocation rule does not depend on what each portfolio decides, such as pro rata by size, allocate the supply in
`prepare_market` instead, and keep `decide` parallel. For the trade-off, see
[how trellis is put together](../explanation.md#portfolios-that-compete-for-supply).
