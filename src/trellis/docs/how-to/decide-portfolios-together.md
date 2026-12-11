# How to decide portfolios together

Decide portfolios whose decisions are coupled in one call, as a joint solve across portfolios or one vectorized pass
over every portfolio's rows does. Export `decide_group(group, shared, params)` from the model's `model.py`, and, to
say which portfolios decide in which group, `plan`.

Most models need neither. Keep `decide`, which decides each portfolio alone, in parallel, and rejects one portfolio
for its own error, unless no portfolio's decision can be made without the others': a constraint across portfolios, a
shared budget split by an objective, a netting of their trades. When the portfolios only compete for something
scarce, one after another, [decide them in turn](decide-portfolios-in-turn.md) instead.

Prerequisites:

- A model made by `trellis new`, whose `decide` returns a table of what each portfolio takes, as the skeleton's
  `targets` does.

## Decide each group in one call, with a solver

This model gives each sleeve's portfolios a share of the sleeve's supply in one call per sleeve. The share is pro rata
here; a model would build and solve its problem in the same place.

1. Prepare each portfolio as before, in `prepare_portfolio`, which still runs for every portfolio in parallel. What it
   returns travels between processes, so it must pickle: build no solver object in it. The contract tests check it does.

   ```python
   @dataclass(frozen=True)
   class Portfolio:
       portfolio_id: str
       sleeve: str
       cash: float


   def prepare_portfolio(data: Data, shared: Supply, params: Params) -> Portfolio:
       row = data.portfolios.iloc[0]
       return Portfolio(str(data.portfolio_id), str(row["sleeve"]), float(row["cash"]))
   ```

2. Optional: define `plan(data, shared, params)`, which runs after `prepare_shared` and before `prepare_portfolio`,
   taking `Data` cut to the listed portfolios (`data.portfolio_ids`), and returns a `trellis.Plan`. `Plan.groups`
   prepares portfolios in parallel across workers and decides each group as soon as its members are ready, up to
   `TRELLIS_WORKERS` at once. Without `plan`, every listed portfolio is one group, `all`:

   ```python
   def plan(data: Data, shared: Supply, params: Params) -> trellis.Plan:
       """One joint solve per sleeve."""
       by_sleeve: dict[str, list[str]] = {}
       for row in data.portfolios.itertuples(index=False):
           by_sleeve.setdefault(str(row.sleeve), []).append(str(row.portfolio_id))
       return trellis.Plan.groups(by_sleeve)
   ```

   Each group's id is a str of 1 to 64 characters, as `str(key)` of a `groupby` by a column that is not one, and its
   own. No group may be empty, and each listed portfolio must be in exactly one step; anything else fails the run before
   anything prepares or decides. A portfolio that fails `prepare_portfolio` is rejected and left out of its group's
   `decide_group` call; a group with no ready members does not run.
3. Optional: declare what each group reports, on `GroupMetrics`, a subclass of `trellis.Metrics`. A field that may be
   `None` is left out when it is, as an infeasible solve's objective:

   ```python
   class GroupMetrics(trellis.Metrics):
       objective: float | None = None
       """The joint objective; null when the solve is infeasible."""
       utilization: float
       """The share of the sleeve's supply allocated."""
   ```

4. Define `decide_group(group, shared, params)`. `group.id` is the group's id, `group.portfolio_ids` its ready
   portfolios, and `group.portfolios` what each prepared, by id. Return a `trellis.Decisions` of each portfolio's
   `Results`, with the group's metrics. To reject the whole group, as when the solver finds no solution, return
   `Decisions` with reasons and no results, or `raise trellis.Reject(reason)`:

   ```python
   def decide_group(group: trellis.Group[Data, Portfolio], shared: Supply, params: Params) -> trellis.Decisions:
       if group.id in params.infeasible:
           return trellis.Decisions(reasons=[f"group {group.id}: solver infeasible"], metrics=GroupMetrics(objective=None, utilization=0.0))
       portfolios = group.portfolios
       cash = sum(portfolio.cash for portfolio in portfolios.values())
       scale = min(1.0, shared.total / cash) if cash else 0.0
       allocated = {portfolio_id: portfolio.cash * scale // 1000 * 1000 for portfolio_id, portfolio in portfolios.items()}
       results = {portfolio_id: Results(buys=pd.DataFrame({"item_id": ["NEW"], "quantity": [quantity]}), metrics=Metrics(allocated=quantity)) for portfolio_id, quantity in allocated.items()}
       metrics = GroupMetrics(objective=-sum(allocated.values()), utilization=sum(allocated.values()) / shared.total)
       return trellis.Decisions(results, metrics=metrics)
   ```

   Given results, they must hold every portfolio of the group and no other; reasons given beside them are added to each
   portfolio's. A bare mapping of `Results` is not a `Decisions`, and rejects the group: wrap it. Read the solver's
   status into reasons: a solver's "optimal" is not acceptance.

Loading the model fails, saying what to write, when it exports both `decide` and `decide_group` and no `plan`, or
`GroupMetrics` without `decide_group`, or when `decide_group` takes other than three positional arguments, or takes
`earlier`: a group reads the steps before it in `group.earlier`.

## Decide households together and other portfolios alone

A model that exports both `decide` and `decide_group` decides some portfolios alone and some together, as its `plan`
says, and must have one. Here a household's portfolios share one call, and a portfolio of no household decides alone,
all at once:

```python
def plan(data: Data, shared: Supply, params: Params) -> trellis.Plan:
    households: dict[str, list[str]] = {}
    alone = []
    for row in data.portfolios.itertuples(index=False):
        if row.household is None:
            alone.append(str(row.portfolio_id))
        else:
            households.setdefault(str(row.household), []).append(str(row.portfolio_id))
    return trellis.Plan.groups(households, solo=alone)
```

To decide in waves, each wave's groups and portfolios at once and each wave given what the waves before it took, give
`Plan.waves` a wave per tier, each a mapping of groups, a list of ids, or a plan:

```python
return trellis.Plan.waves([tier_plan(data, tier) for tier in sorted(tiers)])  # each tier_plan a Plan.groups(..., solo=...)
```

A step after another reads what the steps before it took: `decide` in its keyword-only `earlier`, and `decide_group` in
`group.earlier`, each a `trellis.Tables`. `earlier[Results.buys]` is the table, empty for the first wave. The plan is
any tree of `Plan.series`, `Plan.parallel`, `Plan.group` and ids; `Plan.chains` decides several series at once. A
rejected step gives nothing to the steps after it. See [plans](../reference.md#plans) for how each step runs.

## Decide each portfolio of a group alone, in parallel

A group that splits something across its portfolios, then decides each on its own share, can send each portfolio's
work to the run's workers with `group.map_portfolios` and `group.decide_each`. Each calls `fn(portfolio, shared,
params, arg)`, `arg` from `each`, by portfolio id, or `state`, for every portfolio:

```python
def asks(portfolio: Data, shared: Data, params: Params, scale: float) -> float:
    return float(portfolio.portfolios["cash"].sum()) * scale


def solve(portfolio: Data, shared: Data, params: Params, budget: float) -> Results:
    return Results(buys=pd.DataFrame({"item_id": ["NEW"], "quantity": [budget]}))


def decide_group(group: trellis.Group[Data], shared: Data, params: Params) -> trellis.Decisions:
    asked = group.map_portfolios(asks, state=1.0)
    total = sum(asked.values())
    budgets = {portfolio_id: params.supply * want / total for portfolio_id, want in asked.items()}
    return group.decide_each(solve, each=budgets, metrics=GroupMetrics(asked=total))
```

`map_portfolios` returns each value by id; an error in it fails the group, as any error of `decide_group` does.
`decide_each` returns the group's `Decisions`; an error, or a `trellis.Reject`, in one portfolio's call rejects that
portfolio alone. The function must be defined at the top level of a module, beside `decide_group`, so a worker can
import it: a lambda or a function defined inside `decide_group` is refused, even with one worker. A group decided in the
run's own process, as the one group of a model without `plan` is, sends the calls to the run's workers; a group decided
in a worker makes them there, one after another.

## Decide the whole run in pandas

Without `prepare_portfolio`, `group.portfolios` holds each portfolio's slice of the data, and `group.data` is the run's
`Data` cut to the group: each dataset with `per`, and the `portfolios` listing, holds the group's rows alone, every
other dataset is whole, and `portfolio_ids` is the group's ready portfolios, in order. Each is cut when first read.
`shared` is still the run's whole `Data`, without `prepare_shared`: reading `shared.positions` sees every group's rows.
A portfolio the listing does not list is rejected before any group decides.

Return each table stacked across the group's portfolios with `Results.stacked`: each a frame with `portfolio_id` and
the row's columns; `metrics`, a frame with `portfolio_id` and a column per metric; and `reasons`, each rejected
portfolio's, by id. `group_metrics` and `group_reasons` are the group's own, as on `Decisions`:

```python
class Data(trellis.Datasets):
    portfolios = PORTFOLIOS
    positions = POSITIONS
    scores = SCORES.given(item_ids=positions["item_id"])


def decide_group(group: trellis.Group[Data], shared: Data, params: Params) -> trellis.Decisions:
    # `group.data` is sliced to the ready portfolios; `shared` is the run's whole Data.
    ids = list(group.portfolio_ids)
    df = group.data.positions.merge(group.data.scores, on="item_id", how="inner")
    eligible = set(df["portfolio_id"])
    reasons = {portfolio_id: ["no scored positions"] for portfolio_id in ids if portfolio_id not in eligible}

    total = df.groupby("item_id")["amount"].transform("sum")
    scale = (params.pool_cap / total).clip(upper=1.0).fillna(0.0)
    targets = df[["portfolio_id", "item_id"]].assign(amount=df["amount"] * scale)
    targets = targets[targets["amount"] > 0]  # an item already at zero needs no target

    allocated = targets.groupby("portfolio_id")["amount"].sum()
    metrics = pd.DataFrame({"portfolio_id": ids, "allocated": [float(allocated.get(portfolio_id, 0.0)) for portfolio_id in ids]})
    return Results.stacked(targets=targets, metrics=metrics, reasons=reasons)
```

A portfolio with no rows in a table gets an empty one, and is accepted unless it has reasons: here a portfolio whose
positions are all zero needs no target. A merge or filter that drops a portfolio drops it silently, so check for those
it dropped, and give them reasons, as `eligible` does here.

## What rejects a group, and what one portfolio

What is wrong with a group's return as a whole rejects every portfolio of the group, with the same reason: an
exception in `decide_group`, which names the line; a `trellis.Reject`, with its reasons; a return that is not a
`Decisions`; results missing a ready portfolio or holding another; a stacked frame without `portfolio_id`, with a column
the row has no field for, or with rows, metrics or reasons of a portfolio not in the group; and a group metric that is
not a finite number. What is wrong with one portfolio's rows or metrics rejects that portfolio alone: a value its row
model refuses, two of its rows with the same key, or a metric that is null or not a finite number. Groups never reject
one another, and a portfolio that fails to prepare is rejected and left out of its group's `decide_group` call.

## Run, replay and test it

Run the model on its fixture: press Run in `main.py`, whose `run(...)` call has `data="tests/fixture"`. The run
prints its plan, `2 groups:`, a row per group with its portfolios, how many were accepted and rejected, its seconds and
its metrics, then the portfolios as before. `run.groups`, `run.group_members` and `run.group_metrics` are those as
tables, and the snapshot's `run.json` records the plan under `plan`, beside `groups.parquet` and
`group_metrics.parquet`. `trellis plan MODEL --fixture` prints the plan of its fixture without deciding.

- **Workers.** A step with nothing parallel above it, as a model's one group, decides in this process, where a
  breakpoint stops; the steps of a parallel decide in a pool. A worker that dies, as one the kernel kills for its
  memory, takes the work in flight with it: each piece is tried again alone, in a process of its own, and if a group
  dies again alone the run fails, naming it, with its data saved. Pool workers get a one-thread BLAS,
  `OPENBLAS_NUM_THREADS=1`, unless it is set; a solve in this process keeps the environment's. A solver's own threads,
  `OMP_NUM_THREADS` or its options, are the model's or the environment's to set.
- **Seconds.** A group's seconds are its call's wall time; each portfolio's are its preparation and an equal share of
  its group's call, so the portfolios' seconds add up to the run's.
- **Replay.** A replay decides every portfolio of the run again, planned afresh with the params it is given. To decide
  one group on a saved run's data, with a breakpoint, run its portfolios on that data:
  `run(model, data="RUN_ID", portfolios=["P1", "P2"], workers=1)`, which plans them afresh.
- **Research.** A sweep adds `group_id` after `portfolio_id`, empty for a portfolio decided alone, and each group metric
  as `group.NAME`; a `plan` that reads the params may group the portfolios otherwise in each variant, which `group_id`
  shows. A regression, and `trellis diff`, compares the portfolios' results and metrics and each group's metrics; solver numerics that move with the
  number of workers need `--atol` or `--rtol`.
- **Tests.** Call `decide_group` in a behaviour test with `trellis.testing.group(...)`: given `portfolios={...}`, as
  `prepare_portfolio` returns them, or without `prepare_portfolio`, `data=trellis.testing.data(Data, positions=...,
  portfolio_ids=["P1", "P4"])`. Its `map_portfolios` and `decide_each` run in the test's process. Read what it returned:
  `decisions.kind`, `decisions.tables["targets"]`, `decisions.portfolio_metrics` and `decisions.portfolio_reasons` for
  stacked frames, `decisions.portfolios` and `decisions.failed` for each portfolio's `Results`, and `decisions.metrics`
  and `decisions.reasons` for the group's. The contract tests check the plan of the fixture, and require each group to
  report every metric `GroupMetrics` requires, and none it does not declare.

For why a group shares its fate, see
[how trellis is put together](../explanation.md#portfolios-that-share-something).
