# The trellis framework

This repository is `trellis`, a Python package that quants' model repos depend on. It is structure for one shape of
program and nothing more: load many datasets for a date and a set of portfolios, compute per portfolio in parallel
with no I/O, save everything so it replays, and send the outputs somewhere. It knows tables, keys, params and portfolio
ids. It does not know what a security, a trade, a price or a solver is; finance code lives in the repos that use it.

The design was agreed on 2026-10-22 and built as `trellis` 0.1.0. `trellis` 0.2.0 reworked how a quant works in a
model repo, as [The developer experience](developer-experience.md) specifies. `trellis` 0.3.0, the generic core,
was agreed on 2026-11-29 and is what this page describes: it took the fixed income logic 0.2 held, its shared
datasets, rounding, acceptance, solver helper and orders table, out of the package. 0.4 added plans and groups solved
together. 0.5 moved the data layer, sources, storage, logging, `Meta` and the import check into `fi-core`, which
`job-framework` shares, and 0.6 the exit codes, termination log, manifest and environments file, which a separate
contract package held until then; the design below holds, with `fi-core` doing the I/O this page assigns to the parent
process. The docs for quants are in `src/trellis/docs/` and ship with the package; this page records the design and its
reasons.

## The problem it solves

Quants at a research firm write models for many small separately managed portfolios and for fewer, larger
institutional ones, and there are hundreds of them. They share one shape: load many datasets for a date and a set of
portfolios, solve each portfolio, and save and send what came out. Each repeats that shape in its own code, with I/O
anywhere, no types, no replay and inconsistent logs, so they are hard to scale to many portfolios, to describe and to
test. One engineer owns all of them in production.

`trellis` takes the shape out of each model and keeps it in one place, and a quant writes only what is particular to the
model. The guarantees come from owning the run loop. Data loads only in the parent process, so model code does no I/O,
every run can be replayed from its snapshot, and every model logs, scales and is tested the same way. The same
properties let agents drive research: an agent can rerun a saved run with a hundred variants of its parameters without
touching production data.

The people it is for write code almost entirely through agents and read it themselves. So boilerplate is cheap,
explicit declarations beat inference, and a rule is worth more when it cannot be worked around than when it is
documented.

## Structure, not finance

`trellis` 0.2 knew fixed income: it shipped the holdings and securities datasets, rounded trades to increments, checked
cash, read solver statuses and wrote an orders table. That put investment logic in the package, where every desk had to
agree with it and every change needed a release. 0.3 removed it:

| | 0.2 | 0.3 |
|---|---|---|
| Shared datasets | `HOLDINGS` and `SECURITIES` in the package, inherited by every `Data` | None. A model declares every dataset it reads |
| Field types | `Cusip`, `Isin`, `Currency`, `Price`, `Rating` and others | `Row` and `Id` only |
| Results | `Decision`: `buy`, `sell`, `solved`, `objective`, solver statistics | Tables the model declares, metrics and reasons |
| Acceptance | The core rounds and reviews every decision | Accepted means the model gave no reasons |
| Solver | `trellis.cvxpy` | Not in the package |
| Orders | One SQL Server table, written by `trellis run` | An output like any other |
| Loading | By date and portfolio ids only | A declared graph: a dataset's query may take values from other datasets |
| Sources | Four kinds, one of each | Named, any number, with adapters |
| Cache | A file cache with a lifetime per dataset, and `trellis warm` | Removed |
| Example | A fixed income model in the package | A neutral skeleton; the fixed income starter is a repo of its own |

## A package, not a template or a monorepo

Each model lives in its own repo, or in one repo with a few related models. Quants work independently, and a monorepo
of hundreds of models would be too large. A template repo would put a copy of the engine in each of hundreds of repos,
where the copies drift apart, which is the problem this replaces. A skill or a guide alone gives agents the conventions
but no guarantee at run time.

So `trellis` is one package, which the firm's pipeline publishes to the internal PyPI server when a version is tagged,
and each model repo depends on a version range. Everything that must stay the same across repos ships in the package
and upgrades with it: the run loop, the contract tests and the no-I/O check, the e2e safeguards, the skeleton the
generator copies, and the agent guide, which `uv run trellis docs agent-guide` prints from the installed package and
each repo's `AGENTS.md` points at. Finance that several repos share
lives in a starter repo the firm owns, which `trellis new --template` copies, and in libraries the starter depends on.

The package stays at 0.x until real models run on it in production, because the contract will change during the first
ports, and a 0.x minor release may break it, as 0.3 broke 0.2's. From 1.0 it follows semver, with a deprecation warning
in a minor release before any breaking change. Every `run.json`, and every run's first log line, records the `trellis`
version it ran with.

## The model contract

A model is a module that exports `Params`, `Data`, `Results` and `solve`, `solve_group`, or both, plus optional hooks.

| Name | Runs | What it is for |
|---|---|---|
| `Params` | Validated once per run | The model's parameters. Strict: unknown keys and coercion are refused. Params never change what is loaded |
| `Data` | Loaded once per run | The datasets the model reads, and how each one's needs are filled |
| `Results` | Checked once per decision | The tables a decision returns, each with a row model and a key |
| `prepare_run(data, params)` | Once per run, optional | What every portfolio shares |
| `prepare_portfolio(data, inputs, params)` | Once per portfolio, optional | One portfolio's inputs, from its slice of the data |
| `plan(data, inputs, params)` | Once, optional, before `prepare_portfolio` | A `Plan` of the listed portfolios: which solve alone, which together in groups, in series or in parallel. Without it, each solves alone, at once |
| `solve(portfolio, inputs, params)` | Once per portfolio the plan solves alone | Returns the portfolio's `Results`: its tables, its metrics, and any reasons to reject. Takes keyword-only `state` on a stateful model |
| `initial_state(inputs, params)` | After plan validation for a stateful run | Starting state. Fixed run inputs remain read-only. |
| `next_state(results, inputs, params, *, state, portfolio_id)` | Per accepted decision | Return the updated state. Both solve hooks receive required `*, state` on stateful models. |
| `solve_group(group, inputs, params)` | Once per group of the plan | Solves a `Group` of portfolios in one call, as a joint solve: returns `Decisions`, built from each portfolio's `Results`, `Results.stacked` or `group.solve_each` |
| `GroupMetrics` | Optional, with `solve_group` | The numbers each group reports |
| `Outputs` | After the run is saved, optional | What is sent where |

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. A hook's error rejects its
portfolio alone, with a reason that names the line. A rejected portfolio never stops the others: infeasible portfolios
are ordinary. A result row never has a `portfolio_id`: `trellis` adds the column when it stacks portfolios' tables, and
each table's key in the run is `("portfolio_id", *key)`. Each returned frame is checked against its row model in the
worker, straight after `solve`, and a failure rejects that portfolio, naming the table and the column.

`Params` subclasses a strict base class that rejects unknown keys and does not coerce types, so a misspelled key in a
variant an agent wrote fails before any data loads instead of being ignored. A run takes params as a JSON file from any
path, a mapping or an instance, validates them before loading, and records a file's path, hash and git commit.

## Datasets

A dataset is declared once, with what the data is and the rules it must meet:

```python
PRICES = Dataset("prices", Price, source="pricing_db", query=SQL / "prices.sql", key=("item_id",), needs={"item_ids": list[str]}, on_invalid="drop", max_invalid=0.01)
```

`per` names the column that slices it per portfolio, in place of 0.2's inference from a field's name. `on_invalid`
says what a row that fails validation does: fail the load, the default, because a dropped row in a table of
restrictions is worse than a failed run, or be dropped and saved, with its reason, up to `max_invalid` of the rows.
Under `drop`, every row that shares a duplicated key is dropped, since which row wins is the query's or the model's
logic and an accident of order otherwise. A column the row model lacks is ignored, and one it has that the source lacks
fails the load. A failure lists every bad row. `empty` says what no rows means, acceptable, not ready or an error, and `check(frame,
as_of_date)` holds rules across rows, such as staleness. A dataset that fails to load fails the run: there are no
optional datasets, because solving without a declared dataset is how a restricted list gets skipped. Every number is a
float or an int, or an exact `decimal128` for a `Decimal` field with its `Precision`, a `datetime` carries its timezone, and data is loaded whole into memory.

## The loading graph

A model's `Data` says where each dataset's needs come from, and is the whole graph, read top to bottom:

```python
class Data(trellis.Datasets):
    portfolios = PORTFOLIOS
    positions = POSITIONS
    scores = SCORES.given(item_ids=positions["item_id"])
    prices = PRICES.given(item_ids=positions["item_id"] | members["item_id"])
    ratings = RATINGS.given(issuers=trellis.compute(issuers_of, positions, scores))
```

A need is filled by a column of another dataset, a union of columns, or a pure function of datasets' frames and the
as-of date. Nobody writes an order or a loop: `trellis` starts each dataset as soon as what it needs has loaded, runs
independent ones at once, batches each list to its source's size, and holds to each source's limit. Before anything
runs, the class is checked: a referenced column exists, a need's type matches what fills it, every need is filled and
nothing else is given, and the graph has no cycle; the contract tests check that a SQL file's binds match its needs.
The wiring is on the model's `Data`, not on the dataset, so two models can fill the same dataset's needs differently.
What the graph cannot express, a loop until a condition or a load that depends on another call, goes inside a source
adapter.

## Sources and environments

A source is named, and a dataset refers to it by name. Its kind, address, credentials and limits belong to the
environment, in one environments file with a section per environment, kept in a package or a repo of the firm's. A
repo's settings file holds only credentials and which environment to use. `trellis` ships kinds for Oracle, SQL Server,
files and JSON over HTTP; anything else is an adapter class, named by its import path and loaded only in the parent
process. Each source sets its concurrency, its timeout per call, its row limit, its batch size and its retries. A retry
applies only to an error the adapter marks as transient, and the load as a whole may have a deadline. A failed load
says which kind of failure it is, each with its own exit code: data not ready (3), source unavailable (4), or invalid
data (5), so a scheduler can wait on the first and alert on the others. The e2e safeguards compare the declared
environment with QA's, rather than guessing from connection strings.

## Layers, patches and the public steps

There is no cache built in. Each dataset of a run is answered by the first layer that has it, a folder of files or a
saved run, then, for a dataset that says `cacheable`, by a cache the loader was given, if any, and otherwise by its
source; a patch folder on top upserts or deletes rows by key as each dataset lands. Together they
cover fixtures, replaying a saved run after the model gains a dataset, and what-ifs on production data. `trellis.load`
returns the model's `Data`, `trellis.solve` solves frames in memory, and `trellis.run` composes them, saving the inputs
as soon as they have loaded, so a run that fails while solving still replays.

## Plans: in turn, together, or both

A model's `plan` returns a `Plan`, a series-parallel tree: a leaf is a portfolio, solved alone with `solve`, or a
group, solved in one call of `solve_group`; a `series` solves its steps one after another, and a `parallel` at once.
In a stateful model each solve sees the accepted decisions on its path through model-defined state.
A group sees one incoming value and contributes accepted members in plan order. Siblings start with
the same state. At every join the parent applies their accepted contributions in plan order from
the common value. A state error stops the run before outputs. The saved plan and checked results
allow `trellis.state_before` to reconstruct incoming state without solving. A subset run starts fresh.
`plan` runs after `prepare_run` and before `prepare_portfolio`.

One walker solves the tree, with up to `workers` pieces of work in flight. A series of leaves is one piece of work,
which advances state locally. A step with nothing parallel above it solves in the parent, after the run's data
has saved, and a group there may spread `group.solve_each` across the workers. What is wrong with a group's return as
a whole rejects the group's portfolios, and what is wrong with one portfolio's rows or metrics that portfolio alone, so
a rejected portfolio never stops another step. `run.json` saves the plan, and `groups.parquet` and
`group_metrics.parquet` each group's seconds and metrics. A replay solves the whole run again, planned afresh; a few
portfolios solve again on a saved run's data with `run(model, data=RUN_ID, portfolios=[...])`.

Work lost when a worker dies is tried again alone, a series one step at a time, so the step that kills its process
alone is found; it fails the run with `WorkerDiedError`, naming that step, and the run's data is already saved.

## Outputs

An output is a pure function of a saved run that returns a frame, a workbook, a message or JSON, and the name of a
destination the environment defines, as a source is. Every run renders every output into its snapshot, as files;
nothing is sent by rendering. `trellis run` delivers where the environment defines the destination, never a run from
Python, and `trellis publish` delivers what has not been delivered and never sends twice. Orders are an ordinary output.
Review, compliance and submission happen downstream.

## One run

Every run, in Airflow or on a laptop, takes the same steps:

1. Validate the params against the model's `Params`.
2. Create the run's id, a UUIDv7. Airflow's DAG run and try number arrive as labels.
3. Load the model's `Data` in the parent process, along the graph, from layers and sources, with patches.
4. Save the data, with `run.json` in state `loaded`, in a thread while steps 5 and 6 run. The run waits for it
   however they end, and before step 7.
5. Run `prepare_run` once, then `prepare_portfolio` for each portfolio in worker processes.
6. Run `plan`, check it, and solve each step of it, with `solve` or `solve_group`, and check each one's results
   where it was made.
7. Save the results, with `run.json` in state `solved`.
8. Render the outputs into the snapshot, and, from `trellis run`, deliver them.

Models log with the standard library's `logging.getLogger(__name__)`. The core's handler adds the run id, the model and
the portfolio id to every record, worker processes included, and writes JSON lines.

## Where runs happen

Airflow runs `trellis run MODEL --params FILE --as-of DATE [--portfolios ...]` in the model repo's image. A repo lists its
models as entry points. Quants run the same model from its `main.py` on their laptops, which are mostly Windows, often
against production data with their own read-only credentials; such a run saves in the repo's `snapshots/` and delivers
nothing.

Worker processes start with `spawn` on every platform: `forkserver` does not exist on Windows, and one start method
means laptops behave like production. The fixed run inputs go to each worker once, through the pool initializer. The
package requires Python 3.14 and is set up with uv only.

**Idea for distributed runs.** Models with compatible Python, Trellis and solver dependencies could share a
worker image maintained by engineering. Each run would start its own workers with a separately versioned model
package and record the image digest and model version in the snapshot. Models with special dependencies could
extend the base image.

## Snapshots, replay and research

A snapshot holds the run's record, each dataset as loaded, the rows each dataset dropped, the result tables, the
rendered outputs and their delivery status. The record has one entry per dataset: the layer or source that answered
it, its rows, rows dropped, seconds and retries. `TRELLIS_SNAPSHOT_ROOT` is a path or URL read and written through
`pyarrow.fs`. Production snapshots go to shared storage, so quants and agents can replay them by run id.

`replay` and `sweep` work from the snapshot alone. `sweep` reports each variant's status, metrics and reasons, and
from Python takes params as files, mappings or a grid. `regress` diffs every result table by its key. A run on a
saved run's data solves a few of its portfolios again, with a breakpoint, and `trellis plan` prints a model's plan
without solving. A run can be named `latest`, and `trellis runs` lists saved
runs. `trellis describe MODEL` prints the model's params schema, datasets with their needs and rules, the load order,
the result tables, the metrics and the outputs, as JSON, so an agent can drive research without reading the model's
code.

## Tests

1. Contract tests: each model's `tests/test_contract.py` subclasses `trellis.testing.ContractTests`. It checks that the
   default params validate, that every portfolio of the fixture is accepted through `trellis.load` and
   `trellis.solve`, that its plan holds each portfolio once, that what it prepares pickles, that each SQL file binds
   what its dataset takes, that the model's modules cannot reach a source, the loader, outputs, a database driver or
   an HTTP client through their imports, and that its `Meta` and manifest are valid.
2. Behaviour tests are the quant's own, on small inputs built with the core's builders.
3. `trellis regress MODEL` replays the model's recent production snapshots with the working tree's code and installed
   `trellis`, lists every result that changed, and exits 5 if any did; `trellis diff A B` compares two saved runs.
4. An e2e pytest suite in each repo runs the deployed image's `trellis run` against QA. It refuses to run unless
   `FI_ENVIRONMENT` is QA's and every write is on an allowlist. Every model gets a smoke case: the run completes,
   each portfolio is accepted or rejected with reasons, and replaying the snapshot gives the same results.

## Agents

A model repo's `AGENTS.md` is a few static lines that point a coding agent at `uv run trellis docs agent-guide`, the
guide that ships with the installed `trellis`. Until 0.5, `trellis sync` copied a contract block and `trellis-*`
skills into each repo, and a test failed when the copies fell behind; a pointer to the installed package cannot fall
behind, so 0.5 removed `trellis sync`, the skills and that test. Porting a legacy optimizer belongs to the fixed income
starter.

## The skeleton and the starter

`trellis new` copies a neutral skeleton by default and takes `--template`, a path or a git URL. The skeleton serves the
package's tests and tutorial: it uses every part of the contract and nothing from finance. The fixed income model that
was 0.2's example moves, nearly as it was, to a starter repo the firm owns, with the guides and skills about rules,
constraints, objectives and porting. Copied code does not update: a fix in the starter reaches new repos only. Code
that must be fixed everywhere at once belongs in a library the starter depends on, which `trellis` neither provides nor
needs to know about.

## Where the implementation differs

0.3 and later follow [the generic core's design](#structure-not-finance) and its build plan, with these differences, each the
smallest change that kept the design's intent:

| Where | What the code does | Why |
|---|---|---|
| `trellis/solving.py` | The module that solves portfolios is `solving`, not `solve`. | `trellis.solve` is the public function, and a submodule of that name would shadow it as the package's attribute. |
| `trellis.Tables` | Stacked results in `run.tables` and `run.all`. | Reporting and inspection use checked result rows. |
| Old hooks | A model that defines `prepare_market`, `reserve` or `check` is refused when it loads, saying what to write. | 0.3 would otherwise ignore them, and a model would silently lose its checks. |
| Old settings | `TRELLIS_ORACLE__*`, `TRELLIS_MSSQL__*`, `TRELLIS_REST__*`, `TRELLIS_ORDERS__*` and `TRELLIS_CACHE_ROOT` fail a run that opens its sources, saying where each goes now. | Ignored, they would leave a source silently undefined. |
| `regress` | `before` and `after` are JSON, as `key` is; a row added or removed holds its other columns. It compares each portfolio's metrics too, and takes a `tolerance` for floats. | One column holds values of every column's type, and a file must hold it. A change that moved only metrics would otherwise read as no change. |
| Result validation | A table's failure is its rejected portfolio's reason, the failing rows' reasons joined, deduplicated, five at most. | A reason is one line in a run's summary. |
| Replay | Always whole: no `--portfolios` or `--groups`. A few portfolios solve again with `run(model, data=RUN_ID, portfolios=[...])`, planned afresh. | A replay of some steps against saved results gave a replay two meanings, and needed groups kept whole against a plan that may have changed. |
| `order` and 0.4's drafts | `order`, and the drafts' `groups` and `decide_together`, are refused when a model loads, saying how to write `plan` and `solve_group`. | Silently ignoring them would solve every portfolio alone, at once. |
| `trellis load` | Takes `--params` to record for a later replay; without it, the run records none, and a replay takes the defaults. | A run that only loads solved nothing with any params. |
| `latest` | The newest original run of the model that solved: not a replay, and given no layers (`--fixture`, `--data`) and no patches; `regress` replays only original runs too, and `trellis runs` shows each run's kind. | A replay of an older date would otherwise be yesterday's run, and the next what-if would build on patched data. |
| A what-if from the command line | `trellis run` with patches, or with a saved run among its `--data` entries, renders its outputs and delivers none; `trellis publish` sends them on purpose. | A patched run, or a run on another day's data, is not what happened, and must never reach a destination by accident. |
| `file` sources | A source of the `file` kind, named `file` or not, is read in one call, never in batches, and cut to the run's portfolios. A dated file that has not landed is `NotReady`. | A file answers every call with every row, so batches would read the same keys again. |
| An environment's `data` | An environment may name data folders, which answer datasets after a run's own layers and before their sources. | A dataset has one query, so a laptop's environment could not otherwise serve its SQL datasets from files. |
| A template's copy | Leaves out `.env` files, besides `.git`, `.venv`, `snapshots`, `uv.lock` and caches, and drops `[tool.trellis.template]`. | A checkout's settings files hold credentials, and the new repo is not a template. |
| `compare-a-model-with-history` | The guide is gone from the package, with the four the plan named; the starter takes it. | It is built on holdings and the PMs' trades. |
| Shared libraries | From 0.5 the data layer, sources, storage, logging, `Meta`, the import check and the frames' types are `fi-core`'s, and from 0.6 the exit codes, termination log, manifest and environments file too; `trellis` re-exports the names a model uses. | `job-framework` reads the same datasets and environments, and one copy cannot drift. |
| Settings | `FI_ENVIRONMENTS` and `FI_ENVIRONMENT` name the environments file and its section, `TRELLIS_*` the fallback; an environment may set `snapshot_root`, which `TRELLIS_SNAPSHOT_ROOT` overrides. | One ConfigMap serves `trellis` and `job-framework`. |
| Delivery | An environment that is set must define every output's destination, `noop` for one it does not deliver, or `trellis run` fails before it loads; with no environment, outputs are skipped. Each output's state is written before and after it is sent, and one left `delivering` is never sent again unasked. | An output quietly skipped in production is worse than a failed run, and a send whose outcome is unknown must not repeat by accident. |
| Source limits | A source's `max_concurrent`, `timeout_s`, `max_rows`, `batch_size` and `retries` default to 4, 120, 1,000,000, 1,000 and 2. | 0.2 required every limit of every source; an environments file that states only what differs is easier to keep. |

## What is not done

- **The starter repo.** Making the fixed income starter from the 0.3 skeleton, porting 0.2's example and its finance
  code into it from commit `0267ed5`, with the four deleted guides, `compare-a-model-with-history` and the porting
  skill, waits for the maintainer's go-ahead and answers on its name, where it lives, and whether it is public.
- **Confirmation.** The maintainer agreed the scope, the graph, results as typed tables, solving in turn, the shape of outputs,
  and removing the cache. These were proposed and built, but not explicitly confirmed: the shared file of source
  definitions, retries per source, a failed dataset always failing the run, dropping every row of a duplicated key,
  the starter repo, and keeping params out of loading.
- **Not verified from here.** The Oracle and SQL Server adapters against real databases since sources were named, the
  `mssql` and `oracle` destinations against real tables, a run of the tests on Windows, publishing by tag, and the real
  pipeline templates in the `azure-pipelines.yml` stub.
- **Not yet settled.** Whether datasets wired by needs from one source can share a read-only transaction, as a batch's
  `per` datasets do, waits for a model that needs it. Each worker holds a full copy of the data, which is internal and
  can change without touching the contract.

## Alternatives considered

| Option | Why not |
|---|---|
| One monorepo for every model | Hundreds of models, and quants work independently. |
| A template repo with the engine copied in | Hundreds of copies drift apart. |
| A `load` function a model writes | Order, parallelism and failure handling become each author's; a failed feed can be swallowed; nothing is known without running it. It can be added later as an escape hatch without breaking the graph. |
| Wiring on the dataset | A shared dataset would be tied to one upstream. |
| Columns and unions only, no functions | Filtering would be pushed into SQL or an adapter. |
| Rounding, cash or holdings checks in the core | Investment logic. |
| A solver helper in the core | Optimization logic. |
| A finance package beside `trellis` | Finance code belongs to the repos that use it. |
| A cache | A saved run serves reuse. |
| Serving stale data when a source is down | It hides an outage. |
| Optional datasets | Solving without a declared dataset is how a restricted list gets skipped. Additive later, given a real case. |
| Keeping the first or last of a duplicated key | Which row wins becomes an accident of order. |
| Rounds that re-solve | The engines this replaces never re-solve; a plan's waves each solve once. |
| Params that reach a load | A sweep could fail on the variant that differs. A model-declared request field can be added later. |
| Decimals and nested columns | Floats stay; adapters flatten. |
| Joint decisions as the default | One decision per portfolio stays the default, and portfolios that compete solve in a series; since 0.4 a model whose decisions are genuinely coupled solves them in groups of its plan, a group per call, at the cost of isolation within a group. |
| Submitting orders to an OMS | Orders are an output; review and submission happen downstream. |
| A runs table | `run.json` is the record of a run, and the core creates its id. |
| Symlinked skills | Git on Windows checks symlinks out as text files by default. |
