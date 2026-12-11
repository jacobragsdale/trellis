# {{repo}}

Portfolio models that run on `trellis`, which loads their data, decides each portfolio, checks each one's results, and
saves every run as a snapshot that replays. Each model is a folder in `models/`, and its own `README.md` says what it does in
business terms.

| Model | Folder |
|---|---|
| `{{model}}` | `models/{{module}}/` |

## Start here

1. Install [uv](https://docs.astral.sh/uv/), which installs Python on first use, then install the repo and run its
   tests, which need no database:

   ```sh
   uv sync
   uv run pytest
   ```

2. Open the repo in your editor, with `.venv` as its Python interpreter.
3. Copy `.env.example` to `.env`, and set the sources your machine reads: it says which variables each source needs.
4. Open `models/{{module}}/main.py` and press Run. It decides portfolios with live data and prints a row for each.
   Add `data="tests/fixture"` to its `run(...)` to run on the model's fixture instead, with no database.

Each run from `main.py` saves its snapshot in `snapshots/`, which git ignores; delete it whenever you like.

## To change something, edit this

Paths are in a model's folder, `models/MODEL/`. `uv run trellis docs PAGE` prints each guide.

| To | Edit | Guide |
|---|---|---|
| change a param | `params/default.json`; a new param is a field of `Params` in `model.py` | `reference` |
| add a dataset | a module in `datasets/`, an attribute of `Data` in `model.py`, and a CSV in `tests/fixture/` | `how-to/add-a-dataset` |
| read only the rows other data needs | `needs` on the dataset, and `.given(...)` on `Data` in `model.py` | `how-to/wire-a-need` |
| change what a portfolio decides | `decide`, and the hooks before it, in `model.py` | `reference` |
| return another table | a row model and a `Table` on `Results` in `model.py` | `reference` |
| send results somewhere | a function in `outputs.py`, an `Output` on `Outputs` in `model.py`, and a destination in the environments file | `how-to/add-an-output` |
| run on QA or production data | `env_file=".env.qa"` or `env_file=".env.prod"` in `main.py` | `how-to/run-on-live-data` |
| run on data you make | `data="mock"` in `main.py`, a folder of a file per dataset | `how-to/run-on-mock-data` |
| try a what-if on real data | `patches="whatif"` in `main.py`, a folder of files that change rows by key; a what-if is never delivered | `how-to/write-a-patch` |
| find out why a portfolio was rejected | `run(model, data=RUN_ID, portfolios=[...])` in `main.py`, as its docstring shows | `how-to/find-out-why-a-portfolio-was-rejected` |
| compare params | `sweep(...)` in `main.py`, as its docstring shows | `how-to/compare-params-with-a-sweep` |
| add a model | `uv run trellis new model NAME` | `how-to/share-code-between-models` |
| share code between models | `models/shared/`, which the second model brings | `how-to/share-code-between-models` |

`uv run trellis docs` lists every guide, and `uv run trellis docs tutorial` is the place to start. `AGENTS.md` holds the
contract every model keeps, for people and agents alike.
