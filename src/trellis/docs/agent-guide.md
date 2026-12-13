# Agent guide: change a model repo that runs on trellis

This page is for a coding agent working in a model repo. The repo's `AGENTS.md` points here, and
`uv run trellis docs agent-guide` prints the page for the `trellis` the repo installs, so it never goes stale. Read it
before you change a model. Then read the page this guide names for your task.

`trellis` loads each model's data in the parent process, along the graph its `Data` declares. It solves each
portfolio in worker processes and checks each portfolio's results against the tables the model declares. It saves the
run as a snapshot that replays, then renders outputs. Delivery requires an explicit command. `trellis` knows no finance. A model holds
what is particular to it, and finance code that several repos share belongs in a library they depend on.

## Change one investment rule

1. Record the owner's expected result and a boundary case in the model tests before changing the rule.
   Confirm the test catches the old behavior. Keep the expectation independent of the implementation.
2. Run the model tests, the contract tests and the checks in the repo guide. Work on a complete fixture
   or a saved run. Use `replay` with explicit inputs for any missing datasets. Leave publishing off.
3. Compare both run IDs with `trellis diff`. Check input values, parameters and portfolio IDs.
   Use `.tables` for accepted results and `.all` for diagnosis. Compare statuses and reasons separately.
   A regression test selects original runs only. Compare two fixture runs by ID.
4. Report missing data and infeasible solves separately. A timeout alone cannot establish infeasibility.
   Record each model's policy for no trades. An accepted portfolio with no rows clears its prior rows
   under `replace_portfolios`. A rejected portfolio keeps its prior rows.
5. For an optimizer, call the generated results **suggested orders**. Review and approval depend on the
   desk. Sending to the order blotter establishes neither approval nor execution.

## What a model is

A model is a folder in `models/`. Its `model.py` is listed in `pyproject.toml` under
`[project.entry-points."trellis.models"]` and exports these names:

| Name | Runs | What it is for |
|---|---|---|
| `Params(trellis.Params)` | Validated once per run, optional | The model's parameters. It is strict: unknown keys and coercion are refused. A model with no settings leaves it out. |
| `Data(trellis.Datasets)` | Loaded once per run | The datasets it reads, as typed attributes. `portfolios`, if declared, lists the portfolios the model manages. |
| `Results(trellis.Results)` | Checked once per portfolio | The tables `solve` returns, each a `trellis.Table(Row, key=(...))`. |
| `solve(portfolio, inputs, params)` | Once per portfolio | Returns the portfolio's `Results`: its tables, its `metrics`, and any `reasons` to reject it. A stateful model adds `*, state`. |
| `prepare_run(data, params)` | Once per run, optional | Fixed `RunInputs` for all portfolios. Without it, `inputs` is the run's `Data`. |
| `prepare_portfolio(data, inputs, params)` | Once per portfolio, optional | Builds the portfolio from its slice of the data. |
| `plan(data, inputs, params)` | Once, before `prepare_portfolio`, optional | A `trellis.Plan` of the listed portfolios (`data.portfolio_ids`): which solve alone, which together, and in what order. |
| `solve_group(group, inputs, params)` | Once per group of the plan, optional | Solves a `trellis.Group` of portfolios whose decisions are genuinely coupled, as one joint solve. Use `solve` unless they are. |
| `Metrics(trellis.Metrics)`, `GroupMetrics` | Optional | The metrics reported by portfolios and groups for sweeps and diffs. |
| `Outputs(trellis.Outputs)` | After the run is saved, optional | What is sent where: each `Output(render, to="destination", *, when="any_accepted", reviewed=False)`, where `render` is a function of the run in `outputs.py`. `reviewed=True` outputs require an assembled blotter before delivery. |
| `Meta = trellis.Meta(...)` | Read by `trellis manifest`, optional | Who owns the model and when a scheduler runs it. |

For [sequential decisions](how-to/solve-portfolios-in-turn.md), use an explicit plan and both
`initial_state(inputs, params)` and `next_state(results, inputs, params, *, state, portfolio_id)`.
Add required `*, state` to both solve hooks you export. Read fixed starting values from `inputs` and
current availability from `state`. Return a new value or the original unchanged. A state error stops
the run. Only accepted members update state, in plan order. A parallel join can repeat an update.
Pass callback arguments as `common=` or `each=`. Use `trellis.state_before(model, run_id, portfolio_id=...)`
to inspect a decision. Subset runs start fresh. Check their supply before publication.

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. An error in `solve` or `prepare_portfolio` rejects
that portfolio alone, with a reason that names the line of model code that raised. `raise trellis.Reject(reason)`
rejects it with that reason. In `solve_group`, `Reject` drops the group's `GroupMetrics`; return
`trellis.Decisions(reasons=..., metrics=GroupMetrics(...))` to reject the group and keep them. A result row never has a `portfolio_id`: `trellis` adds it when it stacks the portfolios'
tables.

## Rules to keep

- **Model code does no I/O.** It reads no files, databases or HTTP. Its data arrives in `Data`, and replay depends on
  that. What is enforced is its imports: the contract test `test_its_code_cannot_reach_io_through_its_imports` fails
  on any import from `model.py` that can reach a source, the loader, storage, outputs, a database driver or an HTTP
  client, `fi_core`'s I/O modules included. A builtin such as `open(...)` passes it, so keep to the rule yourself.
  `main.py` and the tests are not model code, because workers never import them.
- **Params never change what is loaded.** A query takes only the as-of date, its needs, and, for a dataset with
  `per`, the portfolio ids. `Data` fills each need from another dataset with `.given(...)`. To filter by a param, load
  a superset, then select rows by the param after loading. That way a sweep runs every variant from one snapshot.
- **Every number is a float or an int.** Whatever the model's results must satisfy, the model checks itself, and it
  says why in `reasons`.
- **Models stay separate.** Code that two models use goes in `models/shared/`. A model never imports another model.
- **Log and document.** Log with `logging.getLogger(__name__)`, never `print`. Document every field with a docstring
  under it, and open every file with a docstring that says what it holds.
- **Keep each model's `README.md` true.** It says what the model solves, its outputs, its data and its known limits.
- **A field added to a row model gets a default.** Then runs saved before the change still replay.
- **Only explicit publishing delivers.** A run from Python renders its outputs and never delivers them. On the command
  line, `trellis run` is **dry-run by default** (renders into the snapshot and delivers nothing) — pass `--publish` to
  deliver non-`reviewed` outputs, or use `trellis publish RUN_ID`. `--publish` is refused with `--fixture`, `--data`, or
  `--patches`, and `reviewed=True` outputs are delivered only from an assembled blotter snapshot.

## Where things are

| Path | Holds |
|---|---|
| `models/MODEL/main.py` | Press Run: one `trellis.run(...)` call, on the fixture as generated. Paths are relative to the model's folder. |
| `models/MODEL/model.py` | `Params`, `Data`, `Results`, `Outputs`, `Metrics`, `Meta`, and the hooks. |
| `models/MODEL/outputs.py` | What the model's runs send: each output is a function of the run. |
| `models/MODEL/datasets/` | One module per dataset: its row model and `Dataset`, with its SQL in `sql/`. |
| `models/MODEL/params/` | `default.json`, and variants beside it. |
| `models/MODEL/tests/` | `test_contract.py`, the behaviour tests, `builders.py`, and `fixture/`: a CSV per dataset and `fixture.json`. |
| `models/shared/` | What two or more models use, laid out like a model's folder. |
| `tests/e2e/` | The QA suite, marked `e2e`, which runs only against QA. |
| `.env`, `.env.qa`, `.env.prod` | Settings files copied from `.env.example`, which git ignores. They hold `FI_ENVIRONMENTS`, `FI_ENVIRONMENT` and optional credentials. `trellis` auto-loads `.env` at the repo root (`--env-file PATH` overrides it); sign in to Azure once with `ficore auth login` when secrets come from Key Vault. |
| `environments.example.toml` | The sources, destinations and `snapshot_root` of each environment, by name, unless the firm's package ships them. |
| `snapshots/` | Every run from Python, and every `--fixture` run, which git ignores. |

## Commands

```sh
uv run trellis list                                # list installed models in this repo
uv run trellis run MODEL --fixture                 # solve the fixture's portfolios; delivers nothing, saves in ./snapshots
uv run trellis run MODEL --fixture --param top=2   # the same with one param changed, by field or dotted path
uv run trellis runs MODEL                          # the saved runs, newest first, each with its kind: run, what-if, replay or blotter
uv run trellis show RUN_ID                         # a run: its portfolios, tables and outputs; --json for agents
uv run trellis diff RUN_A RUN_B                    # how B's results differ from A's (--atol / --rtol); exits 5 if they do
uv run trellis show latest                         # the newest original run, which a fixture run, what-if, replay or blotter never is
uv run trellis describe MODEL                      # params, meta, datasets and their graph, tables, metrics and outputs, as JSON
uv run trellis doctor MODEL                        # check params, meta, environment, sources, destinations, snapshot root
uv run pytest                                      # behaviour and contract tests
uv run ruff check . && uv run ruff format --check . && uv run ty check
uv run trellis run MODEL                           # live data (auto-loads .env), solved and saved, dry-run by default
uv run trellis run MODEL --publish                 # live data, delivering non-reviewed outputs
uv run trellis run MODEL --data latest --patches DIR   # a what-if on the newest run
uv run trellis replay latest --param min_score=2.5     # solve a saved run again, whole, with this code
uv run trellis regress MODEL --atol 1e-6           # run a regression test on original runs; exits 5 on changes
uv run trellis sweep RUN_ID DIR                    # one table: a row per params file in DIR and portfolio
uv run trellis publish RUN_ID                      # deliver a run's outputs that have not been delivered
uv run trellis new model NAME                      # add a model, and models/shared/ with the second
uv run trellis docs [PAGE]                         # trellis's own docs, such as tutorial or reference
```

Exit codes: `0` means every portfolio was accepted and every output was delivered or skipped. The others:

| Code | Means |
|---|---|
| `1` | An unexpected error. |
| `2` | Wrong usage. |
| `3` | Data not ready. |
| `4` | A source was unavailable. |
| `5` | Invalid data, or no portfolio accepted. For `diff` and `regress`, a result changed. |
| `6` | An output failed, or may not have been delivered. |
| `7` | Some portfolios were rejected. |

## Tasks

### Start a new model

1. Read the tutorial: `uv run trellis docs tutorial`.
2. Add the model with `uv run trellis new model NAME`. It copies trellis's skeleton, fixture and tests included, and
   lists the model in `pyproject.toml` and the README.
3. Change the model from the inside out:
   1. `Params` and `params/default.json`.
   2. `Data`: one module per dataset ([add a dataset](how-to/add-a-dataset.md)), and what each needs from the others
      ([wire a need](how-to/wire-a-need.md)).
   3. `Results` and the hooks.
   4. `Outputs` ([add an output](how-to/add-an-output.md)).
4. Keep the fixture, the default params and the `README.md` true as you go. Write a behaviour test per hook, on a few
   rows built with `tests/builders.py`.

### Change a model

| To change | Where | Read |
|---|---|---|
| What the model reads, or what a query takes from other data | `datasets/`, `Data`, `tests/fixture/` | [add a dataset](how-to/add-a-dataset.md), [wire a need](how-to/wire-a-need.md) |
| How portfolios solve: alone, in turn or together | `prepare_run`, `prepare_portfolio`, `plan`, `solve_group` | [solve portfolios in turn](how-to/solve-portfolios-in-turn.md), [solve portfolios together](how-to/solve-portfolios-together.md) |
| What a portfolio solves, its tables, metrics and reasons | `solve`, `Results`, `Metrics` | [reference](reference.md) |
| What a run sends where | `outputs.py`, `Outputs`, the environments file | [add an output](how-to/add-an-output.md) |
| A setting a run takes | `Params`, `params/default.json` | [reference](reference.md) |
| Code two models share | `models/shared/` | [share code between models](how-to/share-code-between-models.md) |

After changing how a model solves, see what changed on real data. Run `uv run trellis regress MODEL`, or replay a
run and diff it: `trellis replay latest`, then `trellis diff latest REPLAY_ID`.

### Run a research sweep

1. Learn what the model takes: run `uv run trellis describe MODEL`.
2. Write one whole, valid params file per variant beside `default.json`. A variant changes only params; anything else
   is a code change.
3. Sweep a saved run with `sweep(model, RUN, params=[...])`, or `grid={"top": [1, 3]}`, from Python. Or run
   `uv run trellis sweep RUN DIR --out sweep.csv`.

A sweep reads only the snapshot and saves nothing. See [compare params with a sweep](how-to/compare-params-with-a-sweep.md).

### Find out why a portfolio was rejected

1. Read its reasons, with `uv run trellis show RUN_ID`, or from the snapshot's `reasons.parquet`.
2. Solve it again on the run's data, with one worker so a breakpoint stops in it:
   `run(model, data=RUN_ID, portfolios=["P1"], workers=1)`.
3. Tell the data from the model:
   - Compare the portfolio's rows in the snapshot's `inputs/` with what the model assumed.
   - Look in `dropped/` for rows that a dataset left out.
   - To try a fix to the data, run with a patch.

See [find out why a portfolio was rejected](how-to/find-out-why-a-portfolio-was-rejected.md) and
[write a patch](how-to/write-a-patch.md). Report the reason, its cause and the fix. Never loosen a check to make a
portfolio pass.

### Triage an e2e failure

Follow [run the QA suite](how-to/run-the-qa-suite.md). First sort the failure:

- **It refused to run.** `FI_ENVIRONMENT` is not QA's, or a write fell outside `trellis_e2e_writes`.
- **The run failed.** Its exit code says how.
- **A portfolio was rejected.** Its reasons name why.
- **The replay differs.** The model depends on something outside its snapshot.

Never weaken an assertion or a safeguard to make the suite pass.

## Done

A change is done when all of these hold:

- `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` and `uv run ty check` pass.
- `uv run trellis run MODEL --fixture` accepts every portfolio.
- The model's `README.md` still says what it reads, solves and sends.

The contract tests check the following conditions.

- the default params validate, and so do `Meta` and each scheduled job's params;
- every portfolio of the fixture is accepted (including non-negative aggregation weights), and the plan places each one once;
- prepared values pickle and stateful models reproduce decisions from a scratch snapshot without mutating arguments;
- each SQL file binds what its dataset takes;
- the manifest builds;
- no import reaches I/O;
- no `.env` file (other than `.env.example`) is committed to git, and `.env` is ignored.
