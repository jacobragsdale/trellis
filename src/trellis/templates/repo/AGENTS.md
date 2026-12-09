# Agent guide

This repo holds portfolio models that run on `trellis`. Each model is a folder in `models/`, whose `model.py` declares
its `Params`, `Data` and `Results` and decides each portfolio in a pure `decide`.

Before you change a model, read the guide for the `trellis` this repo installs, which says how a model is written,
checked and run, and what it must never do:

```sh
uv run trellis docs agent-guide
```

Checks: `uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run ty check`.
