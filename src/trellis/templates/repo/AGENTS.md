# Agent guide

This repo holds portfolio models that run on `trellis`. Each model is a folder in `models/`, whose `model.py` declares
its `Params`, `Data` and `Results` and solves each portfolio in a pure `solve`.

Before you change a model, read the guide for the `trellis` this repo installs, which says how a model is written,
checked and run, and what it must never do:

```sh
uv run trellis docs agent-guide
```

Start with one owner-supplied example and a boundary case. Compare suggested orders on frozen inputs,
check reasons for every rejected portfolio and keep publishing off during development.

For sequential models, read `uv run trellis docs how-to/solve-portfolios-in-turn`. Keep starting
values in `inputs` and current availability in `state`. Only accepted decisions change state.
A subset run starts fresh. Inspect a saved decision with `trellis.state_before`.

Run `uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run ty check`.
