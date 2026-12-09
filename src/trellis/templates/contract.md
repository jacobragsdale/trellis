## The trellis contract

Written by `trellis sync` from trellis {version}. Edit outside this block; `uv run trellis sync` rewrites it, and
`tests/test_agent_files.py` fails when it does not match the installed trellis.

This repo holds models that run on `trellis`. `trellis` loads each model's data in the parent process, along the graph
its `Data` declares, decides each portfolio in worker processes, checks each portfolio's results against the tables the
model declares, saves the run as a snapshot that replays, and renders its outputs. `trellis` knows no finance: a model
holds what is particular to it, and finance code several repos share belongs in a library they depend on. The
README's "To change something, edit this" table says which file each kind of change goes in.

To change a model, its datasets, its logic for the whole run or for each portfolio, its decision, its outputs or its
params, follow the skill `.agents/skills/trellis-dev/`, whose references say how for each.

### What a model is

A model is a folder in `models/`, and its `model.py` is listed in `pyproject.toml` under
`[project.entry-points."trellis.models"]`. `model.py` exports:

| Name | Runs | What it is for |
|---|---|---|
| `Params(trellis.Params)` | Validated once per run | The model's parameters. Strict: unknown keys and coercion are refused. |
| `Data(trellis.Datasets)` | Loaded once per run | The datasets it reads, as typed attributes; `portfolios`, if declared, lists the portfolios it manages. |
| `Results(trellis.Results)` | Checked once per decision | The tables a decision returns, each a `trellis.Table(Row, key=(...))`. |
| `decide(portfolio, shared, params)` | Once per portfolio | Returns the portfolio's `Results`: its tables, its `metrics`, and any `reasons` to reject it. A plan that decides it after other steps gives it a keyword-only `earlier`: the accepted results of the steps before it. |
| `prepare_shared(data, params)` | Once per run, optional | What every portfolio shares. Without it, `shared` is the run's `Data`. |
| `prepare_portfolio(data, shared, params)` | Once per portfolio, optional | Builds the portfolio from its slice of the data. Without it, `portfolio` is that slice. |
| `plan(ready, shared, params)` | Once, optional | A `trellis.Plan` of the ready portfolios: which decide alone, which together, and in what order, as `Plan.series(ids)` or `Plan.groups({id: ids}, solo=ids)`. Without it, each decides alone, at once. See `uv run trellis docs how-to/decide-portfolios-in-turn`. |
| `decide_group(group, shared, params)` | Once per group of the plan | For decisions that are genuinely coupled, as a joint solve: decides a `trellis.Group` of portfolios in one call, returning `trellis.Decisions(...)`, `Results.stacked(...)` or `group.decide_each(...)`. Default to `decide`. See `uv run trellis docs how-to/decide-portfolios-together`. |
| `Metrics(trellis.Metrics)` | Optional | The numbers decisions report in `metrics`, for sweeps. |
| `GroupMetrics(trellis.Metrics)` | Optional, with `decide_group` | The numbers each group reports, such as a solve's objective. |
| `Outputs(trellis.Outputs)` | After the run is saved, optional | What is sent where: each `Output(render, to="destination")`, `render` a function of the run in `outputs.py`. |

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. A hook's error rejects its
portfolio alone, with a reason that names the line of model code that raised, and `raise trellis.Reject(reason)`
rejects it with that reason; `decide_group`'s error rejects its group's portfolios. A result row never has a `portfolio_id`:
`trellis` adds it when it stacks the portfolios' tables.

### Rules to keep

- Model code does no I/O: no files, databases or HTTP. Data arrives in `Data`; `tests/test_contract.py` fails on an
  import of `model.py`'s that can reach a source, the loader, outputs, a database driver or an HTTP client.
  `main.py` and the tests are not model code: workers never import them.
- Every query takes only the as-of date, its needs, which `Data` fills from other datasets with `.given(...)`, and for
  a dataset with `per` the portfolio ids. Params never change what is loaded: load a superset and select rows by the
  param after loading instead, so a sweep can run every variant from one snapshot.
- Every number is a float or an int. Whatever the model's results must satisfy, it checks itself, and says why in
  `reasons`.
- Code two models use goes in `models/shared/`; a model never imports another model.
- Log with `logging.getLogger(__name__)`, never `print`. Document every field with a docstring under it, and open every
  file with a docstring that says what it holds.
- Keep each model's `README.md` true: what it decides, its outputs, its data and its known limits.
- A run from Python renders its outputs and never delivers them: only `trellis run` and `trellis publish` do, to the
  destinations the environment defines. A run with patches, or on a saved run's data, is a what-if: `trellis run`
  delivers none of its outputs, and one with patches is never `latest` nor replayed by `regress`.

### Where things are

| Path | Holds |
|---|---|
| `models/MODEL/main.py` | Press Run: one `trellis.run(...)` call, whose docstring shows `replay` and `sweep`. Paths are the model's folder's. |
| `models/MODEL/model.py` | `Params`, `Data`, `Results`, `Outputs`, `Metrics`, and the hooks. |
| `models/MODEL/outputs.py` | What the model's runs send: each output a function of the run. |
| `models/MODEL/datasets/` | One module per dataset: its row model and `Dataset`; its SQL in `sql/`. |
| `models/MODEL/params/` | `default.json`, and variants beside it. |
| `models/MODEL/tests/` | `test_contract.py`, the behaviour tests, `builders.py`, and `fixture/`: a CSV per dataset and `fixture.json`. |
| `models/shared/` | What two or more models use, laid out like a model's folder. |
| `tests/` | `test_agent_files.py`, and `e2e/`, the QA suite, marked `e2e`, which runs only against QA. |
| `.env`, `.env.qa`, `.env.prod` | The settings files, copied from `.env.example`, which git ignores: the environments file, the environment, and the credentials. |
| `environments.example.toml` | The sources and destinations, by name, per environment, unless the firm's package ships them. |
| `snapshots/` | Every run from Python, which git ignores. |

### Commands

```sh
uv run python models/MODEL/main.py               # what pressing Run does: decide portfolios, print a row for each
uv run pytest                                    # behaviour and contract tests
uv run ruff check . && uv run ruff format --check . && uv run ty check   # lint, format and types
uv run trellis describe MODEL                      # params, datasets and their graph, result tables, metrics, outputs: JSON
uv run --env-file .env trellis run MODEL --params models/MODEL/params/default.json --data models/MODEL/tests/fixture
uv run --env-file .env trellis run MODEL --params FILE --data latest --patches DIR   # a what-if on the newest run: delivers nothing
uv run --env-file .env trellis load MODEL          # load and save the data, decide nothing
uv run --env-file .env trellis replay RUN_ID [--params FILE]   # decide a saved run again, whole, with this code
uv run --env-file .env trellis plan MODEL --data RUN_ID   # print a model's plan of a run's portfolios, decide nothing
uv run --env-file .env trellis sweep RUN_ID DIR    # one table: a row per params file in DIR and portfolio
uv run --env-file .env trellis runs MODEL          # the saved runs, newest first
uv run --env-file .env trellis publish RUN_ID      # deliver a run's outputs that have not been delivered
uv run trellis new model NAME [--template REPO]    # add a model, and models/shared/ with the second
uv run trellis sync                                # rewrite this block and the trellis-* skills
uv run trellis docs [PAGE]                         # trellis's own docs: tutorial, how-to, reference, explanation
```

The `trellis-*` skills in `.agents/skills/` cover starting a new model, changing one, running a research sweep, finding
out why a portfolio was rejected, and triaging an e2e failure; each points at a page of `trellis docs`.
