# Split each budget by score

Splits each portfolio's budget across the items it holds that score best, in proportion to their scores. It is the
skeleton `trellis new` starts every model from: it uses each part of the contract, and every line of it is meant to be
replaced by your own.

| File | Holds |
|---|---|
| `main.py` | Press Run: decides portfolios with the default params on `tests/fixture` (drop `data=` to use `.env` sources). |
| `model.py` | The params, the data, the result tables, the outputs, the metrics, and the hooks. |
| `datasets/` | The datasets the model reads, with their SQL. |
| `outputs.py` | What the model's runs send: each output a function of the run. |
| `params/default.json` | The default params; files beside it are variants. |
| `tests/` | The tests, and `fixture/`, a CSV per dataset, which the contract tests decide. |

## What it decides

For each portfolio, a target amount for each of the `top` items it holds that score best, among those scoring at least
`min_score`. The amounts split the portfolio's budget in proportion to score, so they add up to the budget. A
portfolio with no item scoring at least `min_score` is rejected, with that reason.

## Outputs

`targets`: every accepted portfolio's targets, with the run's id and date, to the destination `targets_file`.

## Data

The portfolios the model manages, with each one's budget (`portfolios`); each portfolio's positions (`positions`); and
every item's score (`scores`).

## Known limits

- An item without a score is left out.
- Ties in score go to the item whose id sorts first.
