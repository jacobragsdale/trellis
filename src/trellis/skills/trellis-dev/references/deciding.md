# Deciding

`decide(portfolio, shared, params)` returns the model's `Results`: the tables one portfolio decided, the numbers it
reports, and any reasons to reject it. It is pure, and runs once per portfolio, in parallel. A model whose portfolios' decisions are genuinely coupled, as one solve across them, exports
`decide_group(group, shared, params)` and a `plan` (`uv run trellis docs how-to/decide-portfolios-together`).

## The tables it returns

Declare each table on `Results`, with a row model and a key:

```python
class Target(trellis.Row):
    """What one item of a portfolio gets."""

    item_id: Id
    amount: float
    """The part of the portfolio's budget the item gets."""


class Results(trellis.Results):
    targets = Table(Target, key=("item_id",))
```

A row model never has `portfolio_id`: `trellis` adds it when it stacks the portfolios' tables. Each frame `decide`
returns is checked straight after: exactly the row's columns, a field with a default filled where its column is
missing, values of the row's types, and the key unique. A table that fails rejects the portfolio, naming the table
and the column. A table not given is empty.

## What it returns

```python
def decide(portfolio: Portfolio, shared: Shared, params: Params) -> Results:
    if portfolio.budget < params.min_budget:
        return Results(reasons=[f"a budget of {portfolio.budget:,.0f} is less than {params.min_budget:,.0f}"])
    ...
    return Results(targets=targets, metrics=Metrics(items=len(targets), allocated=float(targets["amount"].sum())))
```

- **Reasons.** Whatever the results must satisfy, `decide` checks itself, and any reason rejects the portfolio:
  `trellis` has no checks of its own. Say what was wrong in the portfolio's terms, with the numbers.
- **Errors.** An exception rejects that portfolio alone, with a reason that names the line; the rest still decide. A
  portfolio with nothing to decide is ordinary: return a reason, or `raise trellis.Reject(reason)` from a helper, which
  rejects it with that reason and logs no traceback.
- **Metrics.** Declare each on `Metrics`, a float with a docstring; the contract tests fail when decisions report
  metrics `Metrics` does not declare, or leave out one it does. Sweeps compare them.
- **Numbers** are floats or ints. Round to whatever the domain deals in before returning.

A decision with a solver builds and solves its problem here, or in a module beside `model.py`, and reads the solver's
status into its reasons: a solver's "optimal" is not acceptance.

## Check

Test `decide` on a portfolio built with `tests/builders.py`, asserting on its tables, metrics and reasons. Run on the
fixture, and every portfolio of it must be accepted with the default params. After changing how it decides, replay a
saved run to see what changed: `replay(model, RUN_ID)`, or `uv run trellis regress MODEL`, which lists every changed
value of every table and every changed metric; `--tolerance 1e-9` ignores float noise. More: `uv run trellis docs reference` and `uv run trellis docs
how-to/find-out-why-a-portfolio-was-rejected`.
