# Logic for the whole run, and for each portfolio

Two hooks prepare what `decide` sees, each a pure function in `model.py`: no files, databases or HTTP.

| Hook | Runs | Sees | Returns |
|---|---|---|---|
| `prepare_shared(data, params)` | Once per run, in the parent process | Every dataset whole | What every portfolio shares; without it, the run's `Data` |
| `prepare_portfolio(data, shared, params)` | Once per portfolio, in worker processes | The portfolio's slice | The portfolio; without it, its slice |

## Logic for the whole run

Put in `prepare_shared` what is the same for every portfolio of the run, so it is done once: joining reference data,
indexing a table by id, a model fitted on every row.

```python
@dataclass(frozen=True)
class Shared:
    """What every portfolio shares."""

    scores: pd.Series
    """Every item's score, by its id."""


def prepare_shared(data: Data, params: Params) -> Shared:
    return Shared(scores=data.scores.set_index("item_id")["score"])
```

What it returns is shipped to every worker process, so it must pickle: a frozen dataclass of frames, series, dicts
and numbers does. Keep it to what portfolios need; every worker holds a copy. Its error fails the whole run.

## Logic for each portfolio

Put in `prepare_portfolio` what is particular to one portfolio: its rows joined to the shared state, its limits, the
items it may trade. `data` is its slice: its own rows of each dataset with `per`, its own row of `portfolios`, and every
other dataset whole.

```python
def prepare_portfolio(data: Data, shared: Shared, params: Params) -> Portfolio:
    [budget] = data.portfolios["budget"]
    items = data.positions["item_id"].drop_duplicates()
    candidates = pd.DataFrame({"item_id": items, "score": items.map(shared.scores)}).dropna(subset=["score"])
    return Portfolio(portfolio_id=str(data.portfolio_id), budget=float(budget), candidates=candidates.reset_index(drop=True))
```

Return the model's own frozen dataclass, documented field by field. A long chain of steps becomes functions in a
module beside `model.py`, each `(portfolio, shared, params) -> portfolio`, called one per line, and each tested alone.
Its error rejects that portfolio alone, with a reason that names the line.

## Portfolios that compete for something scarce

When one portfolio's decision limits the next, define `order(portfolios, shared, params)`, which returns the ids in
the order they decide, and give `decide` a fourth argument, `earlier`: the accepted results of the portfolios before
it, a frame per result table. Who goes first is a fairness rule: state it in `order`'s docstring and the README. If
the split does not depend on what each decides, allocate it in `prepare_shared` instead and keep deciding in parallel.
More: `uv run trellis docs how-to/decide-portfolios-in-turn`.

## Check

Test each hook on a few rows built with `tests/builders.py` and `trellis.testing.data`. To look inside a saved run's
portfolio, `trellis.research.trial(open_snapshot(root), "P1")` hands back what it was prepared with.
