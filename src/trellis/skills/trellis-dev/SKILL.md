---
name: trellis-dev
description: Change a trellis model in this repo: add or change a dataset, the logic shared across a run's portfolios or run per portfolio, the decision and its result tables, an output, or a param. Use when asked to add data, change how a model decides, return or send something new, or add a setting to a model, even if the request does not say trellis.
---

# Change a trellis model

A model is a folder, `models/MODEL/`, and `model.py` is its table of contents: `Params`, `Data`, `Results`,
`Outputs`, `Metrics` and the hooks. Find the change below, read its reference, and make it.

| To change | Where | Read |
|---|---|---|
| What the model reads, or what a query takes from other data | `datasets/`, `Data` in `model.py`, `tests/fixture/` | `references/datasets.md` |
| Logic for the whole run's portfolios, for each portfolio before it decides, or how they decide: alone, in turn or together | `prepare_shared`, `prepare_portfolio`, `plan` and `decide_group` in `model.py` | `references/shared-and-portfolio.md` |
| What a portfolio decides, its tables, metrics and reasons to reject | `decide`, `Results` and `Metrics` in `model.py` | `references/deciding.md` |
| What a run sends where | `outputs.py`, `Outputs` in `model.py`, the environments file | `references/outputs.md` |
| A setting a run takes | `Params` in `model.py`, `params/default.json` | `references/params.md` |

Every change keeps the rules in this repo's `AGENTS.md`: model code does no I/O, params never change what is loaded,
and a model checks whatever its results must satisfy itself, in `reasons`.

Done when `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` and `uv run ty check` pass, the model's
`README.md` still says what it reads, decides and sends, and the model runs on its fixture:
`uv run python -c 'from trellis import run; from models.MODEL import model; run(model, data="tests/fixture")'`.
