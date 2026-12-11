# How trellis is put together

`trellis` owns the run loop that every portfolio model shares, so that a model holds only what is particular to it. The
loop has the same stages for every model: load, prepare, decide, check the results, and save. Loading and saving do I/O
and happen once, in the parent process. Preparing and deciding are pure computation on data already in memory, and
happen per portfolio, in worker processes. Most of the design follows from keeping those two kinds of work apart, from
owning the loop rather than offering a library a model calls, and from knowing nothing about what a model decides.

## Why the core owns the loop

Quants write models for many portfolios, and there are hundreds of them. They share one shape: load many datasets for a
date and a set of portfolios, compute each portfolio's decision, and save what came out. When each repeats that shape
in its own code, I/O ends up anywhere, nothing can be replayed, logs differ, and none of them scales or tests the same
way.

A library of helpers would not fix that, because the guarantees come from the loop, not from the helpers. Because the
core loads the data, model code does no I/O. Because the core saves every dataset as it loaded it, every run can be
replayed. Because the core checks every portfolio's results against the tables the model declared, a run's output has
one shape that downstream code can rely on. The same properties let an agent drive research: it can decide a saved run
again with a hundred variants of its params without touching production data.

`trellis` is one package that each model repo depends on, rather than a template copied into each repo, because hundreds
of copies of an engine drift apart. Everything that must stay the same across repos ships in the package and upgrades
with it: the loop, the contract tests and the import check, the e2e safeguards, the skeleton the generator copies, and
the agent guide, which `uv run trellis docs agent-guide` prints from the installed package, so a repo holds no copy
of it to fall behind. A repo depends on a version range, and every `run.json` and every run's first
log line records the version it ran. The package stays at 0.x until real models run on it in production, since a minor
release may still break the contract.

## Structure, not finance

`trellis` knows tables, keys, params and portfolio ids, and nothing about what a model's rows mean. Until 0.2 it knew
fixed income: it shipped two shared datasets, rounded trades to increments, checked cash and read optimizers'
statuses. That put investment logic in the package, where every desk had to agree with it and every change
needed a release. Finance code now lives in the repos that use `trellis`, or in a library they share, and a model's
own code decides what its results must satisfy and says why, in its `reasons`, when they do not.

## One folder per model, one place per change

An analyst opens a model repo in an editor, not a terminal, so the repo has to say where things are by how it is laid
out. Each model is one folder in `models/`, with everything about it inside: its code, its params, its tests and its
fixture. Adding a dataset then touches one folder, not three trees. The folders that grow by adding files are folders
from the start, `datasets/`, `params/` and `tests/`, and the rest are single files that become folders of the same name
when they outgrow one file.

Two files carry two jobs. `model.py` is the model, and reads as its table of contents: the params, the data, the
tables and numbers it returns, and its hooks. `main.py` is what you
run, with every value it runs written out: the params, the settings file, the portfolios. Nothing is inferred from
where a file sits, because inferences are invisible to the person debugging them. Workers import `model.py` and what it
imports, never `main.py`, which is why `main.py` may reach every source and `model.py` may not.

Nothing in a repo is specific to one editor or one agent vendor. There is no `.vscode/` or `.idea/`, no params schema
wiring, and the one agent file is `AGENTS.md`, the convention every agent reads, which points at the installed
`trellis`'s guide. The layout, a
short `README.md` in each folder that grows, and a docstring opening every file are what make a repo legible in any
editor, with or without an agent beside it.

## A model, in hooks

A model declares its `Params`, its `Data`, its `Results`, and a pure `decide(portfolio, shared, params)`. The hooks
around `decide` exist to put work where it runs best. `prepare_shared` runs once per run, in the parent, for what every
portfolio shares, such as joining reference data. `prepare_portfolio` runs once per portfolio, always in parallel: it
builds the portfolio from its slice of the data. It is a separate step from `decide` so that preparation still runs in
parallel when decisions cannot, as when a `plan` makes portfolios compete for something scarce, one at a time — and
because `plan` runs first, worker processes prefetch `prepare_portfolio` ahead in plan order while completed portfolios
decide.

`Params` is strict: an unknown key is refused and no value is coerced. A misspelled key in a variant an agent wrote, or
`"0.05"` where a number belongs, fails before any data loads instead of being ignored, which is the failure that would
otherwise surface as a quietly wrong sweep. Everything else the core validates is lax, so that a driver's `Decimal` or
Oracle's midnight `datetime` passes as the float or date it means.

`Data` declares each dataset as a class attribute, which is a descriptor: on the class it is the `Dataset`, and on an
instance it is the frame. So `data.positions` is a `DataFrame` that ty checks and editors complete, where a string key
would be a typo away from a `KeyError` in the morning run. A model declares every dataset it reads; none is inherited.

What the two preparing hooks return are the model's own classes. `trellis` reads nothing in them, so a model shapes them
as its problem needs.

## Results are typed tables

What a decision returns is the model's own tables, each declared on its `Results` with a row model and a key, plus its
metrics and its reasons. Declaring them is boilerplate an agent writes in seconds, and it buys three things. Every
portfolio's tables are checked in the worker, straight after `decide`, so a column misspelled or a value of the wrong
type rejects that portfolio with a reason that names the table and the column, rather than failing whoever reads the
run tomorrow. The snapshot can stack every portfolio's rows into one file per table, keyed by `portfolio_id` and the
table's key, which is what lets `regress` compare two runs row by row. And `describe` can tell an agent what a model
returns without running it.

A result row never has a `portfolio_id`: the core adds it when it stacks the tables, so a model cannot get it wrong. A
portfolio is accepted when its hooks raised nothing and its results carry no reasons. A rejected portfolio's tables are
still saved, for whoever investigates it, and `run.tables` keeps the accepted ones, which is what usually matters.

## Why workers do no I/O

Workers hold no connections. The parent ships the run's data and the shared state to each worker process once, through the
pool initializer, and each task is a portfolio id. Three things follow. Connection counts stay bounded however many
processes run. Every portfolio in a run sees the same moment of the data, so decisions are consistent with each other
and reproducible from the snapshot. And moving from one machine to a cluster would change one module, `engine.py`,
which would ship the state with `ray.put` or Dask's `scatter` and submit the same ids.

The rule is enforced, not only followed. In this package, `lint-imports` fails if a pure module, such as the contract,
`trellis.deciding` or the skeleton's `model.py`, imports `fi_core`'s loader, drivers or storage, or `trellis`'s outputs'
delivery, and if any module of the core imports the skeleton. In a model repo, each model's `tests/test_contract.py`
asks grimp, through `fi_core.testing.check_imports`, for any import chain from its `model.py` to a source, the loader,
outputs, the runs, a database driver or an HTTP client, and fails with the chain it found. A model repo
carries no import-linter configuration of its own that could drift. The contract tests are a plain test class the
model's test file subclasses, so they appear and run in an editor's test panel like any other test.

The cost is that the parent is the bottleneck for loading, and that every worker holds the whole run's data when a
model defines no `prepare_shared`. Loading is I/O-bound and batched, so the parent is the right place for it.

## One path from main.py and the command line

`main.py` calls `trellis.run`, and Airflow calls `trellis run`; both reach the same code, from loading to saving, so a
laptop run behaves as production does. They differ only where an analyst's machine and production differ. A call from
Python takes its paths from the model's folder, because an editor runs a file from wherever it likes. It names its
settings file with `env_file`, `.env`, `.env.qa` or `.env.prod`, and reads that file into an explicit mapping for the
call alone without mutating `os.environ` (with `os.environ` always winning), so a notebook that reads QA and then
production does not mix them. And it saves its snapshot in the repo's `snapshots/`, where the analyst finds it,
whichever settings file it read, so research runs never land in production's store. It renders its outputs and delivers
none: only `trellis run --publish` and `trellis publish` deliver. A laptop with read-only production credentials can
then decide real portfolios, or replay production's runs, and write nothing to a shared system.

An error raises from Python, with its traceback, so a debugger stops where it surfaced. A hook's error still rejects
only its portfolio, in both, since one bad portfolio must not stop the rest of a production run; its reason names the
line of model code that raised it, and the log holds the traceback.

## Snapshots, replay and why params never change a query

A snapshot holds the run's request and params, each dataset as it was loaded, and every portfolio's results. Nothing a
model derived from the data is stored: the hooks are pure, so a replay derives it again with the code of the day, and a
change to the code shows on replay as a change to the results. Storing what each portfolio saw instead would make
snapshots grow with the model's intermediate frames, and the parent would hold them all until the snapshot is written.

Every query takes only the as-of date and the portfolio ids, and params never change what is loaded. A choice that
depends on params, such as which index to track, loads every row any value could need and selects rows after
loading. That rule is what makes sweeps
possible: if a variant's params could change a query, the snapshot would not hold the data that variant needs, and the
sweep would have to touch production. A run's id is a UUIDv7 the core creates, so ids sort by when their runs started,
and `run.json` is the record of the run; there is no runs table.

The snapshot root is a path or URL read and written through `pyarrow.fs`: the repo's `snapshots/` for a run from
Python, and `TRELLIS_SNAPSHOT_ROOT`, shared storage, in production, so quants and agents can replay production runs by
id. Moving to Azure Data Lake changes the URL alone. A snapshot is written under a hidden name and renamed whole, so a
reader never sees half of one, which needs a filesystem that renames: local disk, SMB and NFS mounts, and Data Lake with
a hierarchical namespace do. Snapshots never go in git, because they hold client data, and nothing prunes a repo's
`snapshots/`: deleting it is the analyst's choice, and safe at any time.

## Layers, patches, and saving in two phases

A fixture, a replay of a run after the model has gained a dataset, and a what-if on yesterday's production data are one
mechanism. Each dataset of a run is answered by the first layer that has it, a folder of files or a saved run, and
otherwise by its source; a patch folder on top changes rows by key as each dataset lands. So a fixture is a folder
layer, a replay is the saved run as a layer, with only the new dataset read from its source and its needs worked out
from the saved frames, and a what-if is yesterday's run with a patch that adds cash to one portfolio. A layer answers
a dataset whole and its needs are not computed, since a file or a saved frame is what it is; the run's record says
which layer answered each dataset and which patches applied, so a run on mixed data says so.

An environment may name data folders too, laid under the run's own layers and over its sources: a laptop's `dev`
serves its SQL datasets from files that way, with no change to the datasets, whose one query stays the SQL file.

A run given data, a fixture or a `--data` entry, or patches, is a what-if, and the core treats it as one wherever the
difference matters. It is never `latest`, so the next what-if builds on real data, and `regress` never replays it, so
a regression compares the code with what really ran; only an original run is either, one of the data its
environment's sources give, the environment's own data folders among them, which are how that environment reads its
sources. `run.json` records the layers a run was given, and `trellis runs` its kind (`run`, `what-if`, `replay`, or `blotter`).
`trellis run` is dry-run by default and refuses `--publish` on a run with `--fixture`, `--data`, or `--patches`, so a
what-if never reaches a destination unless someone publishes it on purpose: what decided on mock, patched, or saved
data is not today's delivery.

There is no cache built in. A run reads every dataset from its source or a layer, and work that reuses data, such as
iterating on code, reads a saved run. A cache would decide which data is fresh enough, which is the run's question to
answer explicitly. The loader leaves room for one a firm supplies: it answers only a dataset that opts in with
`cacheable`, by a key that changes with its provider, schema and binds, keeps only data that passed every rule, and
records that it answered, so a run still says where each dataset came from.

`run` is `load` and `decide` with a save after each. The data starts saving as soon as it has loaded, while the
portfolios decide, and the run waits for that save however deciding ends: a run that fails while deciding, as when
`prepare_shared` raises, still leaves a run that replays, and nothing a run decided is saved, rendered or delivered
unless its data saved first. `load` alone gives a notebook the model's `Data`, and `decide` decides frames in memory,
which is also what a model's contract tests use. A run that has only loaded is marked so in its `run.json`, and listings and `latest` skip it.

## The portfolios a model manages

Most runs decide every portfolio a model manages, and a model knows which those are better than its scheduler does. So
a model may declare a `portfolios` dataset, whose query takes only the as-of date and lists them, with any columns the
model wants, such as each portfolio's budget. A run given no portfolios decides every one it lists, which keeps
hundreds of ids out of Airflow's command lines and out of `main.py`, and the snapshot records the list as it does any
run's portfolios. The dataset loads first, whole, since the other per-portfolio queries need its ids, and each
portfolio's hooks then see its own row, as with any per-portfolio dataset. A portfolio given by id that the dataset
does not list is rejected rather than decided, since an id the model does not manage is usually a typo.

## Loading at the pace of each source

In production a query can take minutes, so a run asks for everything it needs at the start and lets each source set
the pace. Datasets read whole load concurrently with every batch of per-portfolio datasets, in batches of the source's
size. Each source has a limit, its `max_concurrent`, which the loader holds as a semaphore around the source call
alone, so validation never waits for a slot. A run then takes about as long as its slowest
source, not the sum of its queries.

Reads that depend on each other share a read-only transaction. A portfolio's rows in two tables are only consistent if
they come from one moment: a write between the two reads would show one half of a change and not the other. So each
batch's per-portfolio datasets from one source are read in one read-only transaction
(snapshot isolation on SQL Server, `SET TRANSACTION READ ONLY` on Oracle), which holds one of the source's slots
throughout and is rolled back at the end. Consistency matters within a portfolio, not across portfolios, so batches
still load concurrently.

Every fetch is bounded: rows arrive ten thousand at a time, and a query that returns more than its source's `max_rows`
fails as soon as it passes the limit, so a query that lost its filter fails fast instead of
filling the run's memory. The first failed load stops the rest. Batched queries bind a list of ids as one JSON array,
which the SQL unpacks with `OPENJSON` or `JSON_TABLE`: one bind per batch, no `IN`-list limits, and no SQL built from
strings. A source the environment does not define fails its first load, saying how to define it; no run ever falls
back from a source to a fixture, because a real-money run must never decide on test data without saying so.

## The loading graph

Most of a run's data depends on other data: the scores of the items the portfolios hold, the prices of what they hold
and of what their benchmarks hold. A model's `Data` says so, one line per dataset, and `trellis` works out the rest: it
starts each dataset as soon as what it needs has loaded, runs the independent ones at once, batches each list to its
source's size, and holds to each source's limit. Nobody writes an order or a loop, and a failed feed cannot be
swallowed by one.

The graph is declared, not written as a `load` function the model runs, because a declaration can be checked before
anything runs, and an agent can read it: a need left unfilled, a column that does not exist, a column of the wrong
type, and a cycle fail when the class is defined, and `describe` prints the graph. The wiring sits on the model's
`Data`, not on the dataset, so two models can fill the same dataset's needs differently. A function on an edge is
model code: it receives frames and returns values, cannot reach a driver, and is tested like any function. What the
graph cannot express, a loop until a condition or a load decided by another call, goes inside a source adapter, which
may make any number of calls behind one fetch.

Each dataset loads once per run, and a reference covers the whole run: loading finishes before any portfolio is
decided, so a portfolio's hooks see the same frames whatever order the datasets landed in.

## Sources are named, and defined by the environment

A dataset names its source, such as `warehouse`, and says nothing of where it is. Its kind, address, credentials and
limits belong to the environment, in one environments file with a section per environment, which the firm keeps in a
package or a repo of its own, so that a hundred model repos read one definition of each source instead of each
holding a copy that drifts. A repo's settings file holds only credentials and which environment to use. Credentials
are `${VAR}` in the file, read when the source is first used, so a run that never reads a source never needs its
password.

`trellis` ships the kinds every desk uses: Oracle, SQL Server, files, and JSON over HTTP. Anything else, such as an API
with its own paging or an internal client library, is an adapter: a class named by its import path, loaded only in the
parent process, which may make any number of calls behind one fetch. That is also where a load that loops until a
condition belongs, since the loader's own shape is one fetch per dataset or batch.

A source that fails to connect, or a call that times out, is retried, a few times with a growing wait, because such
failures pass; nothing else is, since a query that is wrong is wrong every time. When the retries run out, or the
whole load passes its deadline, the run fails as unavailable, and its exit code says so: 3 for data not ready, 4 for
a source unavailable, 5 for invalid data. The codes are `fi-core`'s, `fi_core.errors.ExitCode`, which `job-framework`'s jobs exit with
too, so one scheduler reads both. A scheduler can then wait and try again on the first, and alert on the
others. The e2e suite's safeguard compares the environment a run declares with QA's, rather than guessing from the
text of connection strings.

A dataset declares the rules its rows must meet, and a load holds it to them. A row that fails validation fails the
load by default, because a dropped row in a table of restrictions is worse than a failed run; a dataset that can lose
the odd bad row says `on_invalid="drop"`, and its dropped rows are saved with the run, with their reasons, up to a
share it sets. Two rows with one key are both dropped, never one picked: which row wins is the query's or the model's
logic, and an accident of order otherwise. A failure lists every bad row, not the first and a count, so one run says
everything to fix. And a failed load says which kind of failure it is, data not ready or invalid data, so a scheduler
can wait on the first and alert on the second. A dataset that fails to load fails the run: deciding without a declared
dataset is how a restricted list gets skipped.

Rows are validated column by column, one pydantic `TypeAdapter(list[T])` per field, which is about five times faster
than a model per row. The constraint is that field rules must live in the annotation, so a row model with a
`@field_validator` is refused rather than half-validated. A `Literal` field becomes an ordered category, so code can
compare its values in their declared order.

## Outputs

What a run sends is declared, as what it reads is: an output is a pure function of the saved run, and the name of a
destination the environment defines. Orders are an ordinary output, a frame for a staging table, beside a workbook for
a desk or a message to a channel. Every run renders every output into its snapshot, as files, and delivery reads those
files, so what is sent is what was saved, and a run on a laptop has the same files to look at as production's.

Delivery is separate from deciding. `trellis run` is dry-run by default: pass `--publish` to deliver non-`reviewed`
outputs to the destinations its environment defines, or use `trellis publish RUN_ID`. A run from Python never delivers.
When `--publish` is given, an environment that is set must name every non-`reviewed` output's destination, `noop` for
one it does not deliver, so a destination left out is a failure before anything loads, not an output quietly dropped.
Outputs marked `reviewed=True` require an assembled blotter (`BlotterProvenance`) before `trellis publish` will deliver
them. Each output's state is saved before and after it is sent, so `trellis publish` can deliver what has not been
delivered after a destination was down, never sends one twice unless told to, and leaves one a dead process left
mid-send, `delivering`, for a person to check, since whether it arrived is unknown. Review, compliance and submission of
what is delivered happen downstream: the loop's job ends when the output lands.

## Floats

Every value a model computes with is a float or an int, booked values included. A dataset may still read a column
exactly, as a `Decimal` field with its `trellis.Precision(p, s)`, which arrives as a `decimal128` Arrow column, not
Python objects, so a value booked to the cent stays exact from the source to the snapshot. Python `Decimal` objects
in a frame are what is avoided: with them, a quant's `amount * 0.5` raises `TypeError`, and arithmetic is slow. A model
that needs exact quantities rounds them itself, to whatever its domain trades in, before it returns them.

## Portfolios that share something

Most decisions cover one portfolio, and `decide` makes them all at once. Some cannot: portfolios that compete for
something limited, such as a scarce item's supply, must see what the others took; and a solve whose constraints span
portfolios, a budget split by a joint objective, or trades netted across portfolios, must decide them in one call. A
model says how, once, in its `plan`: a tree whose leaves are a portfolio decided alone, with `decide`, or a group decided
together, with `decide_group`, and whose branches are a `series`, one step after another, and a `parallel`, at once.
Deciding in turn is a series of portfolios; deciding in groups is a parallel of groups; a household that solves
together, beside portfolios of no household, in tiers, is a series of parallels. One shape covers them, so a model that
grows from one to another changes its plan, not its hooks, and the core has one walker to get right.

A step in a series is given `earlier`, the accepted result rows of every step before it, from which it works out what
is left. A rejected step's rows are not among them, so it leaves its supply to the next. The state that passes from one
step to the next is result rows the core already checks and saves, not an object the model builds, so nothing new has
to pickle or be saved, and the tree cannot hold a cycle. Who gets something scarce is a fairness decision, and in a
joint solve it lies in the objective and its rules: either way the plan is explicit, checked before anything decides,
recorded in `run.json`, and printed by `trellis plan` without deciding. The engines this replaces decide strictly in an
order and never decide again, so there are no rounds: a plan is decided once, down the tree.

`plan` runs after `prepare_shared` and before `prepare_portfolio`, so `trellis` knows the execution order up front and
can pipeline parallel `prepare_portfolio` workers ahead of sequential `decide` steps and groups. A portfolio that fails
to prepare is rejected when its step arrives, skipped by `decide`, and left out of its group's `decide_group` call. A
plan that places a portfolio twice, leaves one out, or puts one where the model cannot decide it, fails the run before
anything prepares or decides, since a decision made against a wrong plan would look right.

A solve could hide in `prepare_shared` instead, with `decide` looking up each portfolio's slice, but that fails in five
ways. An error in `prepare_shared` fails the whole run, where a group's error rejects its portfolios with a reason. It
runs before `prepare_portfolio`, so per-portfolio preparation and its fault isolation cannot feed the solve. It is one
call in the parent, with no groups to spread across workers. It has nowhere to report the solve's own numbers, where
`GroupMetrics` are saved per group. And it hides the decision in a hook named for preparing.

The price of a group is isolation. "A rejected portfolio never stops the others" holds across steps, and while
portfolios prepare, but not inside one group's call: an exception there, or a return wrong as a whole, rejects every
portfolio of the group. What is wrong with one portfolio's rows or metrics still rejects it alone, and
`group.decide_each` decides each portfolio of a group alone, an error rejecting it alone. That is why `decide` stays
the default, and `decide_group` is for decisions that are genuinely coupled.

Allocating the supply up front in `prepare_shared`, pro rata or by rotation, is the other way to handle competition.
It keeps `decide` parallel, and is the better choice when the allocation rule does not depend on what each portfolio
decides.

### Why a series runs as one piece of work

A series of leaves, such as each chain of `Plan.chains`, runs as one piece of work, in one worker, which builds
`earlier` as it goes. Sending each step to the pool would cost a round trip and a copy of `earlier` per step, which for
many small portfolios costs more than deciding them; and the steps cannot overlap anyway. A step with nothing parallel
above it decides in the run's own process, once the run's data has saved, so a breakpoint stops there, and a group
there spreads `decide_each` across the run's workers. A model with `decide` and no plan prepares and decides each
portfolio in one piece of work, as before plans.

A worker that dies, as one the kernel kills for its memory, takes all the work in flight with it, and which piece
killed it is not known. So each piece is tried again alone, in a process of its own, and a series one step at a time, so
that the step that kills its process alone is found, and named when the run fails. Nothing guesses: a second death
alone is that step's, and the run's data is already saved, so it reproduces with `workers=1`.

### Why a replay is whole

A replay decides every portfolio of the run again, planned afresh. Deciding some of them alone, against the saved
results of the steps before them, would replay a step of a series exactly, but it gives a replay two meanings, a
snapshot that holds results it did not decide, and a group that must be kept whole against a plan that may have
changed. A replay instead answers one question, what today's code decides on that day's data, and a run on a saved
run's data, `run(model, data=RUN_ID, portfolios=[...], workers=1)`, decides a few portfolios with a breakpoint. Such a
run is a what-if, which `trellis run` renders and never delivers.

## One start method, and Windows laptops

Worker processes start with `spawn` on every platform. `forkserver` does not exist on Windows, where most quants'
laptops are, and one start method means a laptop behaves as production does. Each worker imports numpy, pandas and
the model itself, which adds a second or two to a run that starts a pool; a run with one worker decides in its own process
and starts none, which is also where a breakpoint stops. A spawned worker imports the file that started the run, which
is why `main.py` keeps its call under `if __name__ == "__main__":`. Workers share the cores, so each worker of a pool
gets a one-thread BLAS, set while the pool runs; work in the run's own process keeps the environment's.

Settings come only from `TRELLIS_*` variables and the environments file they name, the same for every model, so no
model repo holds a connection string in its code and moving storage is one deployment change. A laptop keeps its
credentials in its settings files, which git ignores.

## Logs are written for agents

Every record from the command line is one JSON object per line on stderr, because the main reader is an agent, and log
platforms parse the same lines; a run from Python logs text, for the person at the editor, unless `TRELLIS_LOG_FORMAT`
says otherwise. Models log with `logging.getLogger(__name__)`, and the core's handler adds the run id, the model and the
portfolio id to every record, worker processes' records included, so one filter on `run_id` finds the whole run, even
one that died before writing its snapshot. Records stay small: bulk data goes in the snapshot. An exception is logged
once, where its traceback is whole, with the notes added on the way up, its root cause, and the line where it surfaced.

## Known limits

- **Snapshots write every dataset every run.** Store each once per content hash if storage grows too fast; until then,
  delete a repo's `snapshots/` by hand.
- **Consistency is per batch and per source.** A batch's per-portfolio datasets from one source are read at one moment;
  the datasets read whole, and other sources, are each their own moment.
