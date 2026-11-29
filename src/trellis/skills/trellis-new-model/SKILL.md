---
name: trellis-new-model
description: Start a new trellis model in this repo, from trellis's skeleton, through to passing contract tests. Use when asked to add, create or scaffold a model, optimizer or strategy that runs on trellis.
---

# Start a new trellis model

1. Read the tutorial: `uv run trellis docs tutorial`. It builds a model from a new repo to a run, a replay and a sweep.
2. Add the model: `uv run trellis new model NAME`, or `--template REPO` to copy the firm's starter's model instead. It
   writes `models/NAME/`, copied from trellis's skeleton, with its `main.py`, `model.py`, `outputs.py`, `datasets/`,
   `params/default.json` and `tests/`, a fixture included, and lists it in `pyproject.toml` and the README. With the
   repo's second model, it adds `models/shared/`.
3. Change it from the inside out: `Params` and `params/default.json`; `Data`, one module per dataset in `datasets/`
   (`uv run trellis docs how-to/add-a-dataset`), and what each needs from the others
   (`uv run trellis docs how-to/wire-a-need`); `Results`, the tables `decide` returns; the hooks; then `Outputs`, what
   is sent where (`uv run trellis docs how-to/add-an-output`). Whatever a decision must satisfy, `decide` checks and
   says why in its `reasons`.
4. Keep the fixture, the default params, the folder READMEs and the model's `README.md` true as you go, and write a
   behaviour test per hook, on a few rows built with `tests/builders.py`. To see a change work, run the model on its
   fixture: `run(model, data="tests/fixture")` in its `main.py`, or `uv run python models/NAME/main.py`.
5. Done when `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` and `uv run ty check` pass: the model's `tests/test_contract.py`
   decides every portfolio of the fixture, checks each SQL file binds what its dataset takes, and refuses any import
   that reaches I/O.

The contract is in this repo's `AGENTS.md`; `uv run trellis docs reference` holds every hook, setting and command.
