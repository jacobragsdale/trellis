# How to solve portfolios one at a time

Use a series when one portfolio's decision changes the choices available to the next.
**`inputs` tells you what was available at the start of the run. `state` tells you what is
available for this solve.** Read both. Return the proposed orders in `Results`. Trellis checks
those results and asks for a new state only after acceptance.

For example, four portfolios request units of item X in priority order.

| Portfolio | Available before | Proposed units | Outcome | Available after |
|---|---:|---:|---|---:|
| P1 | 100 | 60 | Accepted | 40 |
| P2 | 40 | 25 | Rejected by a model rule | 40 |
| P3 | 40 | 0 | Accepted | 40 |
| P4 | 40 | 40 | Accepted | 0 |

P2's proposal can appear in diagnostics. It never consumes supply. P3 still counts as an
acceptance if you also track a rotation. Acceptance is separate from publication or execution.

## Write the hooks

Suppose your [datasets](add-a-dataset.md) include a listing with a priority, requested item and
nonnegative integer request per portfolio, and a whole-run table of starting units keyed by item.
Your `Results.orders` table has `item_id` and nonnegative integer `units`, keyed by item.
Use a deterministic tie-breaker. A saved dataset can arrive sorted by its portfolio key.

```python
from dataclasses import dataclass

import pandas as pd
import trellis


@dataclass(frozen=True)
class RunInputs:
    starting_units: dict[str, int]


@dataclass(frozen=True)
class State:
    reserved_units: dict[str, int]


def prepare_run(data: Data, params: Params) -> RunInputs:
    return RunInputs(dict(zip(data.supply.item_id, data.supply.units, strict=True)))


def plan(data: Data, inputs: RunInputs, params: Params) -> trellis.Plan:
    ordered = data.portfolios.sort_values(["priority", "portfolio_id"])
    return trellis.Plan.series(ordered.portfolio_id.tolist())


def initial_state(inputs: RunInputs, params: Params) -> State:
    return State(reserved_units={})


def solve(portfolio: Data, inputs: RunInputs, params: Params, *, state: State) -> Results:
    request = portfolio.portfolios.iloc[0]
    item = request.item_id
    available = inputs.starting_units[item] - state.reserved_units.get(item, 0)
    units = min(request.requested_units, available)
    if units == 0:
        return Results()
    orders = pd.DataFrame({"item_id": [item], "units": [units]})
    return Results(orders=orders)


def next_state(results: Results, inputs: RunInputs, params: Params, *, state: State, portfolio_id: str) -> State:
    reserved = state.reserved_units.copy()
    for order in results.orders.itertuples(index=False):
        item = order.item_id
        used = reserved.get(item, 0)
        available = inputs.starting_units[item] - used
        if order.units > available:
            raise ValueError(f"{portfolio_id} requested {order.units} of {item} with {available} left")
        reserved[item] = used + order.units
    return State(reserved)
```

Here `portfolio` is one slice of `Data`. Add `prepare_portfolio(data, inputs, params)` if a portfolio
needs more preparation. It may run ahead of the previous solve, so it cannot depend on state.
The other hooks can use any ordinary model types. No base class is needed.

Handle an infeasible request in `solve` by raising `trellis.Reject` or returning reasons, as in
P2 above. A failure in a state hook, including `Reject`, **stops the run before outputs**.
The check in `next_state` guards an invariant even at the last step. Never silently trim a checked
order. If a choice such as a particular lot matters to the update, record it in a result table.
The checked tables contain just that member's rows. The ID is passed separately as `portfolio_id=`.

## Choose what to carry

Keep settings in `params`, starting quantities and lookups in `inputs`, and only the facts that
change as portfolios are accepted in `state`. For another cap, put the limit in `params`, usage
in `state` and this portfolio's contribution in a checked table or metric. Keep all arguments
read-only. A frozen dataclass still allows changes to a dictionary or frame inside it.

A series updates once per accepted portfolio. Copying a growing dictionary on every update can
still get expensive. Measure your model at realistic sizes. A compact array indexed by a fixed
item lookup or a persistent mapping can help. Nothing in state needs to contain all past orders.

## Combine steps

For independent pools, use `trellis.Plan.chains([["A", "B"], ["C", "D"]])`. Each chain starts
from the same incoming state. B sees A and D sees C. At the join Trellis starts from the common
value once and applies accepted results in plan order A, B, C, D. This also happens at a terminal
join. The same update can run locally and again at the join. Keep it deterministic and free of
side effects. A worker retry starts from the original incoming value.

Parallel branches cannot see each other's orders. If both can claim the same units, use a series,
assign independent budgets up front or [solve them together](solve-portfolios-together.md).
A group receives one incoming value in `solve_group(group, inputs, params, *, state)`. Trellis
checks the entire return first and applies accepted members in the plan's order. A rejected
group contributes nothing. Every exported solve hook on a stateful model needs `*, state`.

## Test and inspect a decision

Pin cases like P1 through P4 in a behaviour test. Assert the orders and balances independently,
including a depleted item, an unknown item and the minimum allowed quantity. The model's
`ContractTests` also checks mutation, serialization and reconstruction on its small fixture.

```python
before = trellis.state_before(model, run_id, portfolio_id="P4")
remaining = 100 - before.reserved_units.get("X", 0)
assert remaining == 40
```

This uses the completed run's saved inputs, settings, plan and checked decisions with today's
hooks. It never calls the optimizer. For a member, the answer is the state at group entry.
Use `group_id=` to identify a group directly. Check the logged code versions before relying on
a reconstruction marked unverified.

`trellis.replay(model, run_id)` plans and solves the entire run again.
`trellis.run(model, data=run_id, portfolios=["P4"])` plans a **new subset** with starting supply.
Check this before publishing a subset. State never carries between runs. Load existing reservations
as data when they should reduce the starting supply.
