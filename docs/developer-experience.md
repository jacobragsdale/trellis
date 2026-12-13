# The developer experience

This page specifies how a quant works in a model repo: where to start, how the repo is organized, how a model runs,
and where each kind of change goes. It was agreed on 2026-10-23 for `trellis` 0.2.0, and revised for 0.3.0, the
generic core, which removed finance from the package and so from the skeleton every repo starts from, and for 0.5.0,
which moved the I/O into `fi-core`, took the `FI_*` settings and a static `AGENTS.md`, and gave every model `Meta`.
[The trellis framework](design.md) is the design underneath it; this page holds its sections on the repo layout and on
running from an IDE.

The reader it is designed for is an analyst who knows Python at a high level and writes most code through an agent.
They clone a model repo, or make one, open it in PyCharm or VS Code, probably with GitHub Copilot beside them, and must
be able to see where to start, run and debug a model, and add a dataset, a table or an output without reading
`trellis`'s code.

## Principles

- The IDE is the analyst's main tool. Every everyday task starts from a file: run a model by running its `main.py`,
  debug it with a breakpoint, run its tests from the test panel. The command line is for Airflow, Docker, CI and
  agents, and both reach the same functions.
- Nothing is specific to one IDE or one agent vendor: no `.vscode/`, no `.idea/`, no params schema wiring, and the
  one agent file is `AGENTS.md`, which points at the installed `trellis`'s guide. A repo makes sense in any editor because of where things
  are and what each file says, not because of editor settings.
- One obvious place for each kind of change. Folders are what grow by adding files; a single file becomes a folder of
  the same name when it outgrows one file.
- `trellis` owns as little vocabulary as it can: tables, keys, params and portfolio ids. It defines the hooks, the
  datasets, the result tables and the outputs, never what a model solves or how.
- Everything a run uses is written out where the analyst looks: `main.py` names its params, settings file, data and
  portfolios, and nothing is inferred from where a file sits or what a column is called.
- Boilerplate is cheap when an agent writes it, so declarations beat inference: a dataset says `per`, a model declares
  its result tables, and a graph says where each need comes from.

## The repo

```text
sma-optimizer/
  README.md                  the start page: run the tests, run a model, then a "To ... edit ..." table
  AGENTS.md                  a few lines for agents: read `uv run trellis docs agent-guide`, and the checks to run
  pyproject.toml             the trellis pin, an entry point per model, and pytest, ruff and ty settings
  .env.example               copied to .env, .env.qa and .env.prod, which git ignores: credentials and the environment
  environments.example.toml  the sources and destinations, per environment; the firm's usually ships in a package
  Dockerfile, .dockerignore, azure-pipelines.yml
  snapshots/                 ignored by git: every run from Python saves here; delete it whenever you like
  deliveries/                ignored by git: where the dev environment's parquet-table destination writes
  tests/
    e2e/test_smoke.py        the QA suite, marked e2e, which runs the deployed image against QA
  models/
    __init__.py
    income/                  everything about one model
    shared/                  only once a second model exists: what two or more models use
```

Every repo's package is `models`, installed in editable mode, so `from models.income import model` works whether a
file runs from PyCharm, VS Code or a terminal. Each model is listed as an entry point,
`income = "models.income.model"`, which is how `trellis run income` and a replay find it.

## A model's folder

```text
models/income/
  __init__.py      empty
  README.md        what it solves, in business terms: its outputs, its data and its known limits
  main.py          press Run
  model.py         Params, Data, Results, Outputs, Metrics, the model's own classes, and the hooks
  outputs.py       what its runs send: each output a function of the run
  datasets/        README.md; one module per dataset, its row model and Dataset; its SQL in datasets/sql/
  params/          default.json, and variants beside it
  tests/           builders.py, test_contract.py, test_model.py, and fixture/: a CSV per dataset and fixture.json
```

`model.py` reads as the model's table of contents. Workers import `model.py` and what it imports, never `main.py` or
`tests/`, so the import check covers exactly the model's code. Every file opens with a docstring saying what it holds
and what you would change in it, and each folder that grows has a short README saying what goes there and how to add
one. A model with more logic than fits in its hooks grows folders of its own, as the fixed income starter's `rules/`
and `optimizer/` are; the skeleton has none, since it has nothing to put in them.

## The hooks

| Hook | Runs | Returns |
|---|---|---|
| `prepare_run(data, params)` | Once per run, optional | What every portfolio shares. Without it, the run's `Data`. |
| `prepare_portfolio(data, inputs, params)` | Once per portfolio, optional | The portfolio: `data` is the portfolio's slice. Without it, that slice. |
| `plan(data, inputs, params)` | Once, optional, before `prepare_portfolio` | A `trellis.Plan` of the listed portfolios (`data.portfolio_ids`): which solve alone, which together in groups, and in what order, as `Plan.series(ids)`, `Plan.groups({id: ids}, solo=ids)`, `Plan.waves(...)` or `Plan.chains(...)`. Without it, each solves alone, at once. |
| `solve(portfolio, inputs, params)` | Once per portfolio the plan solves alone | The model's `Results`: its tables, its metrics, and any reasons to reject it. A stateful model takes keyword-only `state`. |
| `initial_state(inputs, params)` | After plan validation for a stateful run | Starting state. Fixed run inputs remain read-only. |
| `next_state(results, inputs, params, *, state, portfolio_id)` | Per accepted decision | Return the updated state. Both solve hooks receive required `*, state` on stateful models. |
| `solve_group(group, inputs, params)` | Once per group of the plan | For decisions that are genuinely coupled: a `trellis.Group` of portfolios solved in one call, returning `trellis.Decisions`, `Results.stacked(...)` or `group.solve_each(...)`. |

A hook may `raise trellis.Reject(reason)` to reject its portfolio, or its group, with that reason and no traceback. The
plan is checked before anything solves, and `trellis plan MODEL` prints it without solving.

Preparation hooks return ordinary model types, often frozen dataclasses. The skeleton's `RunInputs`
holds every item's score, and its `Portfolio` its id, its budget, and the items it holds that have a score.

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. Whatever a decision must
satisfy, the model checks itself and says why in `reasons`: `trellis` has no checks of its own on what a decision holds.

## Results and outputs

A decision returns typed tables, each declared on the model's `Results` with a row model and a key, plus metrics and
reasons. The snapshot stacks every portfolio's rows into one file per table, with `portfolio_id` first, and a run's
`tables.NAME` is the accepted portfolios' rows. An output is a function of the run, in `outputs.py`, declared on
`Outputs` with the name of its destination; every run renders it into its snapshot, and `trellis run` delivers it where
the environment defines that destination. A run from Python never delivers.

## Running from Python

`main.py` holds one call, under `if __name__ == "__main__":`, which spawned worker processes need, since each imports
the file that started the run:

```python
"""Solve portfolios with this model: press Run.

To solve a portfolio of a saved run again with the code you have now, call this instead:
    run(model, data="0193f2...", portfolios=["P123"], workers=1, env_file=".env.prod")
To solve the whole saved run again:
    replay(model, "0193f2...")
To compare params files on one saved run:
    sweep(model, "0193f2...", params=["params/default.json", "params/tight.json"])
"""

from trellis import run

from models.income import model

if __name__ == "__main__":
    results = run(model, params="params/default.json", portfolios=None, env_file=".env")
```

- `trellis.run(model, *, params, portfolios, as_of, env_file, data, patches, workers, labels, snapshots)` solves portfolios
  and returns the `Run`, whose `status`, `reasons`, `metrics`, `tables` and `all` are tables to inspect in the
  debugger. It prints what `trellis run` prints. `params` may be a file, a mapping or an instance of `Params`.
- `trellis.load(model, ...)` returns the model's `Data` without solving, for a notebook or a data check, and
  `trellis.solve(model, data, params)` solves frames in memory, saving nothing; `run` is the two, with a save after
  each.
- Relative paths are the model's folder's, wherever the IDE runs the file from. `env_file` is found in the model's folder or
  a folder above it, up to the repo's root, where `.env` lives.
- Data is live by default, from the sources the environment defines. `data="tests/fixture"` reads every dataset that
  has a file there instead, and then `as_of` defaults to the fixture's date. `data` may be a list of folders and saved
  runs, by path, id or `"latest"`, the first that has a dataset answering it, and `patches=` a folder of files that
  change rows by key. A run whose datasets need a source and whose settings file does not exist stops and says to copy
  `.env.example`.
- `portfolios=None` solves every portfolio the model lists (see below); a model that lists none must be given them.
- The settings file's variables are read into an explicit mapping for the run alone (without mutating `os.environ`, with
  `os.environ` always winning), so two calls in one process with different settings files do not mix.
- A run from Python saves its snapshot in the repo's `snapshots/`, whichever settings file it reads, renders its
  outputs there, and delivers none. `snapshots=` saves elsewhere.
- `trellis.replay(model, run, ...)` reads the run from the repo's `snapshots/` or the snapshot root of the settings
  file's environment, such as production's in `.env.prod`, or from a path, solves it again with the code you have
  now, whole, and saves the replay in `snapshots/`. `trellis.run(model, data=RUN_ID, portfolios=[...])` solves a few
  of its portfolios on its data, a what-if that `trellis run` never delivers. `trellis.sweep(model, run, params=[...], grid={...})` returns the
  comparison table.
- `workers` defaults to `TRELLIS_WORKERS`, or 1, which solves in this process, where a breakpoint stops.
- A hook's error rejects only its portfolio, and its reason names the line of model code that raised, as in
  `KeyError: 'score', at models/income/model.py:84 in solve`; the log holds the full traceback.

## Production

`trellis run MODEL [--params FILE] [--portfolios ...] [--as-of DATE] [--data ENTRY ...] [--patches FOLDER ...] [--publish]`
auto-loads `<repo_root>/.env` if present (or `--env-file PATH`, with `os.environ` always winning), saves the snapshot
under the snapshot root (`--snapshot-root`, `TRELLIS_SNAPSHOT_ROOT`, or the environment's `snapshot_root`), renders the
outputs, and — only when given `--publish` (refused with `--fixture`, `--data`, or `--patches`) — delivers each
non-`reviewed` output to the destination the environment defines. Its paths are the working directory's, as
any command's are. It and `trellis.run` share everything from loading to rendering. It exits with `fi-core`'s
codes, `fi_core.errors.ExitCode`: 0 when every portfolio was accepted and every output delivered or skipped, 3 when a dataset's data is not ready,
4 when a source is unavailable, 5 when data is invalid or no portfolio was accepted, 6 when an output failed, and 7
when some were rejected, so a scheduler can wait on 3 and alert on the rest. `trellis publish RUN` delivers what a run
has not delivered. `trellis manifest` writes the scheduler's jobs from each model's `Meta`, its owner, runbook and
schedule. `trellis run MODEL --fixture` runs on the fixture with no settings, `trellis doctor MODEL` checks what a live
run needs, `trellis show latest` prints the newest run, and `trellis diff prev latest` what changed.

## Settings files and the environments file

`.env`, `.env.qa` and `.env.prod` sit at the repo's root, and git ignores all of them but `.env.example`. `main.py`
picks one with `env_file=`. Each names the environments file, `FI_ENVIRONMENTS`, and the section of it to use,
`FI_ENVIRONMENT`, the names `job-framework` reads too, and holds the credentials its sources and destinations name as
`${VAR}`; nothing else about a source is in a model repo. The environment's `snapshot_root`, or
`TRELLIS_SNAPSHOT_ROOT` over it, is where `trellis run` saves and where a replay looks for a run id; a run from Python
does not need it. A dataset whose source the environment does not define fails its load, saying how to
define it. No run ever falls back from a source to the fixture.

## The portfolios dataset

A model may give its `Data` a `portfolios` attribute, declared like any dataset, whose query takes only the as-of date
and whose rows are the portfolios the model manages, one each, with any columns the model wants. `portfolios=None`, or
`trellis run` without `--portfolios`, then solves every portfolio it lists. Each portfolio's hooks see only its own row,
and `prepare_run` sees every row. A portfolio given by id that the dataset does not list is rejected as not one of
the model's portfolios on that date. The fixture holds `portfolios.csv`. A model without the dataset solves the
portfolios it is given, and its contract tests name the fixture's.

## Tests

- `models/income/tests/test_contract.py` holds `class TestContract(trellis.testing.ContractTests)` with `model` set to
  the model's module. Its tests check that the default params validate, that every portfolio of the fixture is
  accepted and reports exactly the metrics `Metrics` declares, that its plan holds each portfolio once, that what it
  prepares pickles, that each SQL file binds what its dataset takes, that the model's code cannot reach I/O through
  its imports, and that its `Meta` and manifest are valid. They appear and run in the IDE's test panel like any test;
  `trellis` injects no tests. They load and solve through `trellis.load` and `trellis.solve`.
- `models/income/tests/builders.py` builds what a model's tests need in a line: the portfolio a run would prepare from a
  few items, and `params(**changes)`, `default.json` with changes. `trellis.testing` keeps the builders for what
  `trellis` owns: `frame` and `data`.
- The QA suite, `tests/e2e/`, solves the first three portfolios each model lists, through the deployed image, and
  refuses to run unless `FI_ENVIRONMENT` is QA's.

## Shared code

`trellis new model` creates `models/shared/`, with a README, when it adds a repo's second model. It is laid out like a
model's folder, without `model.py`, `main.py` or `params/`. Models import from it and never from each other. Code
moves there when a second model needs it, and into a library both depend on when a second repo does. Each model's
fixture still has a file for every dataset it reads. A repo with one model keeps everything in the model's folder.

## How a repo explains itself

- The repo's `README.md` is the start page: run the tests, which need no credentials, then copy `.env.example` and run
  a model's `main.py`, then a table that maps each task to the files to edit and the guide (`trellis docs PAGE`).
- `AGENTS.md` points an agent at `uv run trellis docs agent-guide`, which holds the contract (the hooks, the rules to
  keep, the commands) for the installed `trellis`, and at the how-to guides for the long procedures, so the steps
  exist once and never fall behind the package. Until 0.5, `trellis sync` copied a contract block and skills into
  each repo instead.
- The docs that ship with `trellis`: a tutorial that runs on the fixture, how-to guides (add a dataset, wire a need, run
  on mock data, write a patch, add an output, solve portfolios in turn, solve portfolios together, compare params with a sweep, find out why a
  portfolio was rejected, run on live data, share code between models, and run the QA suite), the reference, and the
  explanation.

## Making a repo

`trellis new repo REPO MODEL (--index URL | --trellis-path PATH) [--template TEMPLATE]` makes `REPO/` with
`models/MODEL/` copied from the skeleton, runs `git init` and `uv sync`, and leaves the first commit to the quant.
`trellis new model NAME [--template TEMPLATE]`, in a repo, adds `models/NAME/`, its entry point and its README row, and
`models/shared/` with the second model. The skeleton is a neutral model that uses every part of the contract and
nothing from finance: it splits each portfolio's budget across its best-scoring items, from three datasets
(`portfolios`, the listing with each budget; `positions`, per portfolio; `scores`, which needs the items' ids from the
positions), returns a `targets` table, outputs it to `targets_file`, and declares a `Meta`.

A template is a model repo the firm keeps, such as the fixed income starter, at a path or a git URL, whose
`pyproject.toml` marks the model to copy with `[tool.trellis.template]`. `--template` copies it instead of the skeleton,
with its model renamed. Copied code does not update: a fix in the template reaches new repos only, so code that must
be fixed everywhere at once belongs in a library the template depends on.

## What 0.3.0 removes

The shared `holdings` and `securities` datasets and the finance field types; `trellis.Decision`, `SolverStats` and
`trellis.cvxpy`; the core's rounding and acceptance checks, and the `check` hook; the orders table and its settings;
the cache and `trellis warm`; the `TRELLIS_ORACLE__*`, `TRELLIS_MSSQL__*` and `TRELLIS_REST__*` settings; `reserve`, now replaced by the state hooks; `prepare_market`, now `prepare_run`; the inference of a per-portfolio dataset from a `portfolio_id`
column, for `per`; the fallback to every portfolio in a holdings file; the QA markers matched in connection strings,
for the declared environment; and the fixed income example, with its `prep.py`, `rules/`, `optimizer/` and the guides
about rules, constraints, objectives and porting, which move to the starter.

## Alternatives considered

| Option | Why not |
|---|---|
| A `.vscode/` folder, PyCharm notes, a params JSON schema, Copilot's `.github/` files | Vendor-specific; the layout and the docstrings must carry the repo in any editor. |
| `trellis.ide.run(__file__)`, which inferred params, fixture and repo from the file's place | Invisible to the analyst; `main.py` writes every value out instead. |
| A second file per model for replays | The docstring of `main.py` shows the other calls where the analyst looks first. |
| Raising a hook's error in a run from Python, so the debugger stops there | Debugging that way is uncommon; a reason that names the line, and the logged traceback, are enough. |
| Pruning old snapshots automatically | `snapshots/` is safe to delete by hand, and deletion stays the analyst's choice. |
| `models/shared/` in every new repo | An empty folder raises a question before there is an answer. |
| A skeleton with `rules/` and `optimizer/` folders | They are the fixed income starter's conventions; a neutral model has nothing to put in them. |
