# Reference

The repo layout, the model contract, the Python API, the command line, the settings, the snapshot files,
`trellis.testing` and the pytest plugin of `trellis` 0.8.0.

## The repo

`trellis new repo REPO MODEL` makes this layout. Every repo's package is `models`, at the repo's root, installed in
editable mode, so `from models.MODEL import model` works whichever folder a file runs from.

| Path | Holds |
|---|---|
| `README.md` | The start page: a table of models, how to start, and which file each kind of change goes in. |
| `AGENTS.md` | A few lines for coding agents, pointing them at `uv run trellis docs agent-guide`, the guide of the installed `trellis`. |
| `pyproject.toml` | The `trellis` version range and its source, an entry point per model, and the pytest, ruff and ty settings. |
| `.env.example` | The settings, commented: `FI_ENVIRONMENTS`, `FI_ENVIRONMENT` and optional local credentials; copied to `.env`, `.env.qa` and `.env.prod`, which git ignores. `trellis` auto-loads `.env` at the repo root when present. |
| `environments.example.toml` | The sources and destinations, by name, with a section per environment; it stands in for the firm's, which usually ships in a package. |
| `Dockerfile`, `.dockerignore`, `.pre-commit-config.yaml`, `azure-pipelines.yml` | The multi-stage image Airflow runs (checking `ficore auth check-no-desktop`), pre-commit hooks, and a stub of the pipeline that tests, builds and runs the QA suite. |
| `snapshots/` | Every run from Python, which git ignores. Safe to delete at any time. |
| `deliveries/` | Where the example environments file's `dev` destination, a `parquet-table`, writes, which git ignores. |
| `tests/e2e/test_smoke.py` | The QA suite, marked `e2e`. |
| `models/MODEL/` | One model. |
| `models/shared/` | What two or more models use, laid out like a model's folder; `trellis new model` adds it with the second model. |

Each model is listed as `NAME = "models.MODEL.model"` under `[project.entry-points."trellis.models"]`. A command names a
model by that `NAME`, or by its module path, as does a module path that is not an entry point, such as
`trellis.example.model`. A name's hyphens become underscores in its folder.

## The model folder

| Path | Holds |
|---|---|
| `__init__.py` | Empty. |
| `README.md` | What the model does, in business terms: what it solves, its outputs, its data and its known limits. |
| `main.py` | One `trellis.run(...)` call under `if __name__ == "__main__":`, which spawned workers need, since each imports the file that started the run. Its docstring shows `replay` and `sweep`. |
| `model.py` | The module the entry point names: `Params`, `Data`, `Results`, `Outputs`, `Metrics`, the model's own classes, and the hooks. |
| `outputs.py` | Each output a function of the run, which `Outputs` names a destination for. |
| `datasets/` | One module per dataset, its row model and `Dataset`; its SQL in `datasets/sql/`. |
| `params/default.json` | The default params; other files beside it are variants. |
| `tests/` | `test_contract.py`, `builders.py`, the behaviour tests, and `fixture/`: a CSV or Parquet file per dataset and `fixture.json`, `{"as_of_date": "YYYY-MM-DD"}`. |

Workers import `model.py` and what it imports, never `main.py` or the tests.

## The model contract

`model.py` exports:

| Export | Required | Signature | Runs |
|---|---|---|---|
| `Params` | no | a subclass of `trellis.Params` | Validated from the params file once per run, before anything loads. A model without it takes no params: `params` is an empty `trellis.Params`, and a params file it is given must be `{}`. |
| `Data` | yes | a subclass of `trellis.Datasets` | Loaded once per run, in the parent process. |
| `Results` | yes | a subclass of `trellis.Results` | Declares the tables `solve` returns; each portfolio's are checked against it. It may declare none. |
| `solve` | `solve`, `solve_group` or both | `solve(portfolio, inputs, params) -> Results`, or `solve(portfolio, inputs, params, *, state) -> Results` with state | Once per portfolio the plan solves alone: in a worker, or in the parent for a step with nothing parallel above it. |
| `solve_group` | `solve`, `solve_group` or both | `solve_group(group, inputs, params) -> Decisions`, adding `*, state` with state | Once per group of the plan. `group` is a [`trellis.Group`](#trellisgroup). See [Solving together](#solving-together). |
| `prepare_run` | no | `prepare_run(data, params) -> RunInputs` | Once per run, in the parent. Without it, `inputs` is the run's `Data`. |
| `initial_state` | with state | `initial_state(inputs, params) -> State` | Once after plan validation, before portfolio preparation. Skipped when nobody is listed. |
| `next_state` | with state | `next_state(results, inputs, params, *, state, portfolio_id) -> State` | For every accepted member, including empty results and the final step. Joins may repeat an update. |
| `prepare_portfolio` | no | `prepare_portfolio(data, inputs, params) -> portfolio` | Once per portfolio, always in parallel. `data` is the portfolio's slice of `Data`. Without it, `portfolio` is that slice. |
| `plan` | required with state or both `solve` and `solve_group` | `plan(data, inputs, params) -> trellis.Plan` | Once, in the parent, after `prepare_run` and before `prepare_portfolio`. `data` is the run's `Data` cut to the listed portfolios (`data.portfolio_ids`). Returns a [`trellis.Plan`](#trellisplan) that holds each of them once. Without it, a model with `solve` solves every listed portfolio alone, at once, and a model with only `solve_group` solves them in one group, `all`. |
| `Metrics` | no | a subclass of `trellis.Metrics` | Declares the metrics solves report. A model that reports metrics must declare them all. |
| `GroupMetrics` | no, and only with `solve_group` | a subclass of `trellis.Metrics` | Declares the metrics each group reports. A field that may be `None` may be left out. |
| `Outputs` | no | a subclass of `trellis.Outputs` | Declares what its runs send where; see [Outputs](#trellisoutputs-and-trellisoutput). |

What `prepare_run` and `prepare_portfolio` return are the model's own classes, usually frozen dataclasses; `trellis`
reads nothing in them. They must pickle: the fixed run inputs travel to worker processes, and a prepared portfolio travels
back from one to the step that solves it. The contract tests pickle both for the fixture.

Loading `model.py` checks the hooks against each other, and fails saying what to write when:

- it exports neither `solve` nor `solve_group`, or a hook that is not a function;
- it exports both `solve` and `solve_group`, and no `plan`, which would say which portfolios each solves;
- it exports `GroupMetrics` without `solve_group`;
- a hook cannot take the positional arguments shown above or needs extra arguments;
- either state hook or a solve argument named `state` appears without the full set of both state hooks,
  an explicit `plan` and required keyword-only `state` on every exported solve hook;
- `next_state` lacks required keyword-only `state` or `portfolio_id`. Defaults and `**kwargs` cannot supply them;
- preparation or planning takes `state`, or a hook declares the removed `earlier` argument;
- it defines a hook `trellis` no longer calls: `prepare_shared`, `decide`, `decide_group`, `prepare_market`, `reserve`, `check`, `order`, `groups` or
  `decide_together`, each with what to write instead, as is a `Metrics` or `GroupMetrics` that does not subclass
  `trellis.Metrics`.

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. An exception in
`prepare_portfolio` or `solve` rejects that portfolio alone. Its reason is the error and the last line of the model's
code it passed through, `TYPE: MESSAGE, at PATH:LINE in FUNCTION`, such as
`KeyError: 'score', at models/income/model.py:84 in solve`, where the model's code is everything beside the model's
folder, `models/shared/` included; the log holds the traceback. `raise trellis.Reject(reasons)` from either rejects the
portfolio with those reasons, logged at INFO with no traceback, as a business rule. An exception in `prepare_run` or
`plan`, or a plan that is wrong, fails the run before any portfolio solves. Every metric must be a finite number: one
that is null, NaN or infinite rejects its portfolio, `metric NAME is nan, not a finite number`. `trellis` defines no
rule about what a result may contain: whatever the results must satisfy, the model checks itself, and says why in
`reasons`.

### Plans

A plan says how the ready portfolios solve: which alone, with `solve`, which together, in a group, with
`solve_group`, and which one after another. It is a tree: a leaf is a portfolio's id or a group; a `series` solves its
steps one after another, and a `parallel` at once. A step sees only accepted decisions
from steps preceding it along its path. The [series guide](how-to/solve-portfolios-in-turn.md) shows an inventory model.

**Fixed inputs and changing state.** `inputs` holds what was available at the start. `state` holds
what is available now. Both are read-only model values that must pickle. `State` can be a scalar or
an ordinary model class. Return a non-null value from `initial_state` and the same type from
`next_state`. Returning the original value unchanged is valid. A state hook error, including
`trellis.Reject`, stops the run before rendering. Decide feasibility inside the solve.

`next_state` receives one member's checked `Results` with its metrics. Tables omit `portfolio_id`.
A group sees one incoming state. After checking the group, Trellis updates in declared member order,
skipping rejected members. A failed group contributes nothing. Each parallel child starts from the
same incoming value. At every join, including a terminal join, Trellis applies accepted contributions
to that value once in plan order. Updates may run again at a join or on retry. Never rely on
completion order. Competing branches need independent limits, a joint solve or a series.

The plan is checked before anything prepares or solves, and the run fails, naming what is wrong, unless:

- it places every listed portfolio exactly once, and no other portfolio (`places portfolios [...] more than once`,
  `which are not among the run's portfolios`, `leaves out portfolios [...]`);
- each group's id is its own (`names groups [...] more than once`);
- a portfolio solved alone has `solve`, and a group `solve_group`;
- a portfolio solved after another step has a `solve` that takes `state`.

`plan` runs after `prepare_run` and before `prepare_portfolio`, taking the run's `Data` cut to the listed portfolios.
A portfolio the model does not list is rejected before `plan` and is in no step; one that later fails `prepare_portfolio`
is rejected when its step arrives, skipped by `solve`, and left out of its group's `solve_group` call (a group with
no ready members does not call `solve_group`). With no listed portfolio, `plan` is not called, and the run saves no
plan. `trellis plan MODEL` prints a model's plan of a date's portfolios without preparing or solving.

How the plan runs:

- Each step with nothing parallel above it solves in the run's own process, after the run's data has saved, where a
  breakpoint stops; while it solves a `series`, worker processes prefetch `prepare_portfolio` ahead in plan order
  (bounded lookahead), and a group there sends its `map_portfolios` and `solve_each` calls to the run's workers.
- The steps of a `parallel` solve in a pool of up to `workers` processes. Solo `Plan.parallel` and saturated
  `Plan.chains` fuse `prepare_portfolio` and `solve` into one piece of work; groups and waves pipeline
  `prepare_portfolio` across workers and start each step as soon as its members are ready.
- A series of leaves alone, such as a chain of `Plan.chains`, is one piece of work, which advances its own state as it goes.
- A model with `solve` and no `plan` prepares and solves each portfolio in one piece of work.
- A worker that dies, as one the kernel kills for its memory, takes the work in flight with it. Each piece is tried
  again alone, in a process of its own, and a series one step at a time. A step that kills its process again, alone,
  fails the run with `WorkerDiedError` (exit 1), naming it, as `portfolio P2 killed its worker process twice, the
  second time alone`. The run's data is already saved, so the run replays, or runs again on its data with `workers=1`.
- A pool's workers get `OPENBLAS_NUM_THREADS=1` unless it is set; the parent keeps its environment. A solver's own
  threads, `OMP_NUM_THREADS` or its options, are the model's or the environment's to set.

`trellis run` and `summary()` print the plan under the run's id, as `plan: series: P1, P3, P2`, or a line per step for a
plan of more than one level, and the portfolios' rows in the plan's order. `run.json` saves it as `plan`.

### `trellis.Plan`

Built with its classmethods, frozen, and compared by value:

| Classmethod | Builds |
|---|---|
| `Plan.series(steps)` | `steps`, each a portfolio's id or a plan, one after another. |
| `Plan.parallel(steps)` | `steps` at once. |
| `Plan.group(id, portfolio_ids)` | A group, solved in one call of `solve_group`. Its id is a str of 1 to 64 characters, as `str(key)` of a `groupby` by a column that is not one. A group of no portfolios raises `ValueError`. |
| `Plan.groups({id: portfolio_ids, ...}, *, solo=())` | Each group, and each of `solo` alone, all at once. |
| `Plan.waves(waves)` | Waves one after another, the steps of each at once. A wave is a mapping of groups, as `Plan.groups` takes, a list of portfolio ids, each alone, or a plan. |
| `Plan.chains(chains)` | Chains at once, each a series of portfolio ids: a mapping of a name to ids, whose names are for the reader and not saved, or a list of lists. |

A plan is normalized as it is built, so the saved plan is the one that ran: an empty series or parallel is dropped, a
series in a series, or a parallel in a parallel, is flattened into it, and a series or parallel of one step is that
step. A bare str where a list belongs, as `Plan.series("P1")`, raises `TypeError`, as does a step that is neither an id
nor a plan. On a plan: `kind` (`portfolio`, `group`, `series` or `parallel`), `id`, `portfolio_ids` (a group's),
`steps`, `portfolios()` (every portfolio, in the plan's order), `leaves()`, `has_groups`, `summary()`, and `to_json()`
with `Plan.from_json(...)`.

```python
def plan(data: Data, inputs: RunInputs, params: Params) -> trellis.Plan:
    """Each household together, every other portfolio alone, the lower tier first."""
    tiers = sorted({int(tier) for tier in data.portfolios["tier"]})
    return trellis.Plan.waves([tier_plan(data, tier) for tier in tiers])
```

### `trellis.Group`

What `solve_group` is given. `trellis.Group[Data, Portfolio]` types it with the
model's `Data` and what its `prepare_portfolio` returns; `trellis.Group[Data]` without that hook.

| Attribute or method | Description |
|---|---|
| `id` | The group's id, as `Plan.group` named it; `all` for the default group. |
| `portfolio_ids` | Its ready portfolios, in the plan's order. |
| `portfolios` | Each one, by id: what `prepare_portfolio` returned, or without it, the portfolio's slice of the data, sliced when first read. |
| `data` | The run's data cut to the group's portfolios, cut when first read: each dataset with `per`, and the `portfolios` listing, holds their rows alone, every other dataset is whole, and `portfolio_ids` is set. |
| `map_portfolios(fn, *, common=None, each=None)` | `fn(portfolio, inputs, params, arg)` for each portfolio, a dict by id in the group's order. `arg` is `each[id]`, or `common` for every portfolio; giving both is a `TypeError`, and an `each` that misses a portfolio or names another a `ValueError`. An error raises, as from any code of `solve_group`. |
| `solve_each(fn, *, common=None, each=None, metrics=None, reasons=())` | Solves each portfolio alone with `fn`, which returns its `Results`, called as `map_portfolios` calls it, and returns the group's `Decisions` with `metrics` and `reasons`. An error in one portfolio's call rejects that portfolio alone, naming the line, and `trellis.Reject` with its reasons. |

`fn` must be a function defined at the top level of a module, so that worker processes can import it, not a lambda, a
closure or a method; anything else is a `TypeError` that names it, even with one worker, so a test finds it. A group
solved in the run's own process sends the calls to the run's workers; a group solved in a worker makes them there,
one after another.

### Solving together

`solve_group` returns a `trellis.Decisions`: of each portfolio's `Results`, from `Results.stacked(...)`, or from
`group.solve_each(...)` (see [`trellis.Decisions` and `Results.stacked`](#trellisdecisions-and-resultsstacked)).
`raise trellis.Reject(reasons)` rejects the group with those reasons, and drops its `GroupMetrics`; return
`trellis.Decisions(reasons=..., metrics=GroupMetrics(...))` instead to reject it and keep them. What is wrong with the return as a whole rejects
every portfolio of the group, with one reason: an exception, which names the line; a return that is not a `Decisions`,
as a bare mapping; results missing a portfolio of the group or holding another; a stacked frame that is not a
`DataFrame`, lacks `portfolio_id` or a required column, has a column the row has no field for, or a null or unknown
`portfolio_id`; reasons or metrics of a portfolio not in the group; and a group metric that is not a finite number. What
is wrong with one portfolio's rows or metrics rejects that portfolio alone, as for `solve`. A group's reasons are added
to each of its portfolios'. Groups never reject one another.

A group's `seconds` are the wall time of its call; each of its portfolios' are its preparation and an equal share of
the call. The run logs one INFO line per group, and one DEBUG line per portfolio of it. `trellis run` and `summary()`
print, after the plan, `N groups:`, then a row per group with `group_id`, `portfolios`, `accepted`, `rejected`, `seconds`
and its metrics.

### The portfolios dataset

A model may declare a dataset as `portfolios` in its `Data` (`trellis.contract.LISTING`): the portfolios it manages, one
row each, with a `portfolio_id` and any other columns. Its query takes only the as-of date, and it is read whole, before
the other datasets.

| When | What happens |
|---|---|
| A run is given no portfolios | It solves every portfolio the dataset lists, in its order. |
| A run is given portfolio ids | It solves those; one the dataset does not list is rejected, `not one of the portfolios the model lists on DATE`. |
| A portfolio's hooks run | Its slice holds its own row; `prepare_run` sees every row. |
| The model declares none | A run must be given its portfolios, and its contract tests name the fixture's, as `portfolios = ("P1", "P2")`. |

## `trellis.Params`

The base of a model's `Params`, and of any model nested in them. It refuses unknown keys, does not coerce types (a JSON
integer is a valid float, a string is not a number), and is frozen. Field docstrings become the field descriptions
`trellis describe` prints. A params file is one JSON object; a field it leaves out takes its default.

## `trellis.Datasets`

The base of a model's `Data`. Each class attribute that is a `trellis.Dataset` is a dataset the model reads; on an
instance, the same attribute is that dataset's `DataFrame`. It declares no datasets of its own: a model declares every
dataset it reads.

| Attribute | Type | Description |
|---|---|---|
| `frames` | `dict[str, DataFrame]` | Each dataset's frame, by the dataset's `name`. |
| `as_of_date` | `date` | The run's business date. |
| `portfolio_id` | `str \| None` | The portfolio a slice holds; `None` for the run's whole data. |

A portfolio's slice holds that portfolio's rows of each dataset with `per`, by that column, and of the `portfolios`
dataset, by its `portfolio_id`, and every other dataset whole. Each frame in a slice is a shallow copy. Two datasets of
one `Data` must not share a `name`.

## `trellis.Dataset` and `trellis.Provider`

```text
Dataset(name, row, *, key, source=None, query=None, providers={}, default_provider=None, needs={}, per=None, batch_on=None, empty=None, extra_columns="ignore", on_invalid="fail", max_invalid=0.01, check=None, batch_size=None, timeout=None, max_rows=None, cacheable=False)
Provider(source, query, *, rename={}, transform=None, batch_size=None, timeout=None, max_rows=None)
```

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | `str` | required | Names its frame, its fixture file and its snapshot file. |
| `row` | `type[trellis.Row]` | required | The row model. Field names are column names; each field's annotation sets its pandas dtype, canonical PyArrow type (`arrow_schema()`), and validation rules. A row model with a `@field_validator` or `@model_validator` is refused. A field added to it needs a default for older snapshots to load (see [Snapshots](#snapshots)). |
| `source` | `str \| None` | `None` | The name of a source the environment defines, or `"file"`. Required unless `providers` is given; mutually exclusive with `providers`. See [Sources](#sources-and-the-environments-file). |
| `query` | `str \| Path \| None` | `None` | A SQL file for `oracle` and `mssql`, a URL path for `http`, a Parquet or CSV file's path or URL for `file`, or what an adapter takes. `{as_of_date}` in a file's path becomes the run's date. Required unless `providers` is given; mutually exclusive with `providers`. |
| `providers` | `Mapping[str, Provider]` | `{}` | Named backend implementations, such as `{"legacy": Provider(...), "project_one": Provider(...)}`, each with its own `source`, `query`, optional `rename` (`{raw: field}`), optional pure `transform(table) -> table`, of a `pyarrow.Table`, and optional `batch_size`, `timeout` and `max_rows`. |
| `default_provider` | `str \| None` | first key of `providers` | Provider used when the environment does not select one. |
| `key` | `tuple[str, ...]` | required | Columns whose values no two rows share, and none is null. |
| `needs` | `dict[str, type]` | `{}` | The values its query takes beyond the as-of date, by name, each `str`, `int`, `float`, `date`, `datetime`, or `list[...]` of one. `as_of_date` and `portfolios` are reserved. A model's `Data` fills them with `.given(...)`; see [The loading graph](#the-loading-graph). |
| `per` | `str \| None` | `None` | The column that slices it per portfolio, such as `"portfolio_id"`: it is read in batches of the run's portfolios, and each portfolio's hooks see its own rows. `None` reads it whole. |
| `on_invalid` | `"fail"` or `"drop"` | `"fail"` | What a row that fails validation does: fail the load, or be left out and saved, with its reason, in the run's `dropped/`. |
| `max_invalid` | `float`, 0 to 1 | `0.01` | With `"drop"`, the most of its rows that may be dropped before the load fails. |
| `empty` | `"allow"`, `"not_ready"`, `"error"` or `None` | `None` | What no rows means: acceptable; data that has not landed, `trellis.NotReady` (exit 3); or an error, `trellis.InvalidData` (exit 5). `None` is `"allow"` with `per` and `"not_ready"` without. |
| `extra_columns` | `"ignore"` or `"forbid"` | `"ignore"` | What a source column the row model does not declare does: ignored, as from a wide view, or refused. |
| `check` | `Callable[[DataFrame, date], None] \| Callable[[DataFrame], None] \| None` | `None` | Rules across rows, called with `(frame, as_of_date)` or `(frame)` for undated datasets. It raises `ValueError` on rows that disagree, or `trellis.NotReady` when the data has not landed. |
| `batch_size`, `timeout`, `max_rows` | `int`, `float`, `int` | `None` | Overrides of its source's `batch_size`, `timeout_s` and `max_rows`. A `Provider`'s own limits take precedence over these. |
| `batch_on` | `str \| None` | `None` | The list that is sent in batches: `"portfolios"` for a dataset with `per`, otherwise its only list need. A dataset with two list needs and no `per` must name one, or it is refused when defined. |
| `cacheable` | `bool` | `False` | Whether a loader given a cache may answer a load of it from that cache, after its layers and before its source, and keep each load that passes validation and `check`. `trellis` ships no cache; see [Caching](#caching). |

`file(path)` returns the same dataset read from a file, `using(name)` pins a multi-provider dataset to one named
provider, `given(**fills)` returns the same dataset with its needs filled, `arrow_schema()` returns the canonical
`pyarrow.Schema` derived from `row`, and `cache_key(provider, binds)` returns the SHA-256 hex digest that names one
load of it in a cache.
`DATASET["column"]` is one of its columns, to fill another dataset's need. A key, `per` or `max_invalid` that its row
model cannot meet, a need whose type is none of those above, and a row field of a type no frame holds, such as
pydantic's `AwareDatetime` (use `datetime`), are refused when the dataset is defined.

### The loading graph

A model's `Data` says where each dataset's needs come from, and is the whole graph, read top to bottom:

```python
class Data(trellis.Datasets):
    portfolios = PORTFOLIOS
    positions = POSITIONS
    scores = SCORES.given(item_ids=positions["item_id"])
    prices = PRICES.given(item_ids=positions["item_id"] | members["item_id"])
    ratings = RATINGS.given(issuers=trellis.compute(issuers_of, positions, scores))
```

| Fill | Written as | Value |
|---|---|---|
| A column of another dataset | `positions["item_id"]` | Its distinct values, nulls dropped, in first-seen order. |
| A union of columns | `a["x"] \| b["y"]` | The distinct values across all of them. |
| A pure function | `trellis.compute(fn, *inputs)` | What `fn` returns from its inputs, each a dataset of the same `Data`, whose frame it receives, or `trellis.AS_OF`, the as-of date, positionally: a list of plain values, or one value. |

A column or union fills a list need of its values' type, an int column a list of floats too; a function's value is
checked against the need's type when it returns, and its failure fails the load. Fills name datasets by `name`, so a
dataset replaced with `.given(...)` or `.file(...)` still resolves.

`trellis` starts each dataset as soon as the datasets its needs read have loaded, and runs independent ones at once,
within each source's `max_concurrent`. A dataset's `batch_on` list is sent `batch_size` values a call, and the calls'
rows are joined, with the key checked across them; an empty list makes no call and an empty frame, whatever
`empty` says. A dataset with `per` and no needs keeps one read-only transaction per batch of portfolios with the
other such datasets of its source; every other dataset is its own calls. Each dataset loads once per run, and the
listing, `portfolios`, needs nothing. When a run is given portfolio ids, the listing is cut to them as it lands, before
any dataset reads it.

When a `Data` class is defined, these are checked, each failure a `TypeError` that names the dataset and what to write:
every need is filled and nothing else is given; a fill reads only datasets of the same `Data`, and a column its row
has; a column fills a need of its type; and the needs form no cycle. The contract tests check that each SQL file binds
every need of its dataset, and `portfolios` with `per`, and nothing it is not given.

### Caching

`trellis` keeps no cache and solves no freshness, but its `Loader` takes one: `Loader(..., cache=CACHE)`, where `CACHE`
is any object with a `name`, `get(key, dataset)`, which returns a frame or `None`, and `put(key, dataset, frame)`, the
protocol `fi_core.data.loader.Cache`. Only a dataset that says `cacheable=True` goes through it, and only where no layer
answers it. Its key is `dataset.cache_key(provider, binds)`: the dataset's name, the provider that answers it, its row
schema and every bind, so a change to any of them misses. A hit skips the source and is recorded in the run's
`run.json` with `layer` `cache:NAME`, and no rows dropped; a miss is read from the source and kept only once it has
passed validation and `check`, so a load that is not ready or is invalid is never kept. A cacheable dataset with `per`
is read on its own calls, outside its batch's read-only transaction. `Loader.load(dataset, fresh=True, ...)` and
`load_data(..., fresh=True)` neither consult nor fill the cache.

### Validation

Every load validates each row against the row model, and holds every dataset to these rules:

- A column the row model does not have is ignored, unless `extra_columns="forbid"`. A column it has and the source lacks fails the load, whatever
  `on_invalid` says, default or not.
- A row fails when a value breaks its field's type or rules, a key column is null, or another row shares its key.
  Under `"fail"`, any failing row fails the load, with `trellis.InvalidData`, whose message lists the first 20 rows and
  the count, and whose `failures` holds every one, as text with its `reason`. Under `"drop"`, every failing row is
  left out, every row of a shared key included, since `trellis` never picks which of two rows wins; more than
  `max_invalid` of them dropped fails the load.
- A dataset loaded in batches is checked across them too: a key two batches return, as when a query ignores its
  batch's ids, fails under `"fail"` and drops every row of it under `"drop"`. A dataset from a source of the `file`
  kind is never batched: a file holds every row, so it is read in one call.
- No rows, where `empty` does not allow it, fails with `trellis.NotReady`, or with `trellis.InvalidData` under `empty="error"`.
- `check` runs last, on the whole frame. Its `ValueError` is `trellis.InvalidData`, and its `trellis.NotReady` stays.
- A dataset that fails to load fails the run. There are no optional datasets.

A `datetime` field must carry its timezone: a naive value fails validation. Its column is `datetime64[us, UTC]`. A
`date` field's column is `datetime64[ms]`, and a `Decimal` field, annotated with its `trellis.Precision(p, s)`, is
`pd.ArrowDtype(pa.decimal128(p, s))`, exact. Every frame a model sees has these dtypes, from a source, a fixture or a
snapshot alike; `fi_core.data.row` maps each type, once, for `trellis` and `job-framework`.

Every query binds the as-of date as `as_of_date` (`:as_of_date` for Oracle, `%(as_of_date)s` for SQL Server,
`{as_of_date}` for `http`), and each of its needs by name. The SQL kinds bind a list as one JSON array, and an adapter
receives it as a Python tuple. An `http` query written as a string, such as `"/v1/items/{as_of_date}"`, is a GET of
that path with its `{bind}`s filled, and sends no query parameters: a bind its path does not name is not sent. To send
query parameters, write `trellis.Http(path, params={"as_of": "{as_of_date}", "ids": "{item_ids}"})`, in which a value
that is only `{bind}` sends a list as the parameter repeated, `?ids=A&ids=B`. A dataset with `per` also binds `portfolios`, a JSON array of up to 1,000 ids per
query, which SQL Server unpacks with `OPENJSON(%(portfolios)s) WITH (id VARCHAR(64) '$')` and Oracle with `JSON_TABLE`.
Oracle refuses a bind its SQL does not use. A source of the `file` kind, `file` itself or one the environment names,
answers with every row whatever it binds: a need fills `{NAME}` in its path, if the path has one, and filters nothing,
and a dataset with `per` is cut to the run's portfolios by that column. A CSV's values are read as text and validated
into the row model's types, and an empty field is null.
Field types and column metadata for rows are in `trellis.schema`, and exported from `trellis`: `Id`, a non-empty string
of at most 64 characters, `RunId`, `Precision`, `MaxLength`, `Zone`, `UtcDatetime`, `Format`, `FormatKind`, `Agg`,
`Aggregate`, `Step`, `ScopeBind`, `scope`, `decimal`, and `empty`. A `Literal` field becomes an ordered category in its
declared order.

## `trellis.Results` and `trellis.Table`

A model's `Results` declares the tables `solve` returns, each a `Table(row, key=(...))`:

```python
class Target(trellis.Row):
    item_id: Id
    amount: float


class Results(trellis.Results):
    targets = trellis.Table(Target, key=("item_id",))


Results(targets=frame, metrics=Metrics(items=2, allocated=700.0), reasons=[])
```

| Keyword | Type | Description |
|---|---|---|
| a declared table | `DataFrame` | The table's rows for this portfolio. A table not given is empty. |
| `metrics` | a `Metrics` instance, or a mapping of floats | Numbers for sweeps. |
| `reasons` | strings | Why the portfolio may not be accepted. Any reason rejects it. |

An unknown keyword is a `TypeError` that names the tables the class declares. `metrics`, `reasons`, `tables`,
`group_metrics`, `group_reasons`, `stacked`, `declared` and `validated` cannot name a table. On an instance, each table's attribute is its frame, `tables` maps each name to its frame, and `metrics`
and `reasons` are as given.

A table's row model is a `trellis.Row`, and never has a `portfolio_id` field: `trellis` adds the column when it stacks
the portfolios' tables, whose key is then `("portfolio_id", *key)`. `key` must name fields of the row. Straight after
`solve` returns, in the worker, each frame is checked: it must have exactly the row's columns, a field with a default
is filled where its column is missing, its values are validated by the row's types, and its key must be unique. A
failure rejects that portfolio alone, with a reason that names the table and the column, such as
`ValueError: table targets.amount at item_id 'A': Input should be a valid number`.

### `trellis.Decisions` and `Results.stacked`

What `solve_group` returns for a group (see [Solving together](#solving-together)):

```python
trellis.Decisions({portfolio_id: Results(...) for portfolio_id in group.portfolio_ids}, metrics=GroupMetrics(...), reasons=[])
trellis.Decisions(reasons=["group S1: solver infeasible"], metrics=GroupMetrics(objective=None, utilization=0.0))
Results.stacked(targets=frame, metrics=wide, reasons={"P2": ["no scored positions"]}, group_metrics=None, group_reasons=())
group.solve_each(solve_with_budget, each=budgets, metrics=GroupMetrics(...))
```

| `Decisions(...)` argument | Description |
|---|---|
| `portfolios` | Each portfolio's `Results`, by id: every portfolio of the group, and no other. Without it, `reasons` must be given, and reject the group whole. |
| `metrics` | A `GroupMetrics` instance, or a mapping of floats; a value of `None` is left out. |
| `reasons` | Why the group's portfolios may not be accepted; added to each portfolio's. |

`Decisions()` with neither results nor reasons is a `ValueError`. A plain mapping of `Results` is not a `Decisions`, and
rejects the group: wrap it, `trellis.Decisions(mapping)`.

| `Results.stacked(...)` keyword | Description |
|---|---|
| a declared table | A frame with `portfolio_id` and the row's columns, every portfolio's rows in one. A portfolio with no rows gets an empty table. A table not given is empty for every portfolio. |
| `metrics` | A frame with `portfolio_id` and a column per metric, a row per portfolio at most. |
| `reasons` | Each rejected portfolio's reasons, by id: a string or strings. |
| `group_metrics`, `group_reasons` | The group's own, as `Decisions`' `metrics` and `reasons`. |

Each stacked table is checked once, where the group solved, by its row model with `portfolio_id` added, and keyed by
`("portfolio_id", *key)`; a row that fails rejects its portfolio alone, with up to five of its reasons, then split by
portfolio. An unknown keyword is a `TypeError`.

On a `Decisions`, for a behaviour test: `kind` (`each`, `stacked` or `rejected`), `portfolios` (each portfolio's
`Results`, or `None`), `failed` (for `solve_each`, the reasons of each portfolio whose call raised, by id), `tables`
(the stacked frames, or `None`), `portfolio_metrics` (the stacked metrics frame, or `None`), `portfolio_reasons` (by
id), `metrics` (the group's, `None` values left out) and `reasons` (the group's).

### `trellis.Tables` and `trellis.Reject`

`run.tables` holds accepted results and `run.all` includes rejected results. Both are `trellis.Tables`.
Read by name as `run.tables["buys"]` or by declaration as `run.tables[Results.buys]`.
A result row in these tables has `portfolio_id` first.

`trellis.Reject(reasons)`, raised by `prepare_portfolio` or `solve`, rejects its portfolio, and raised by
`solve_group`, or by `fn` in `solve_each`, rejects its group or that portfolio. `reasons` is a str or strings, at
least one; they are the portfolio's reasons, logged at INFO with no traceback. Return `Results(reasons=...)` instead to
keep the tables and metrics a rejected portfolio reports.

## `trellis.Outputs` and `trellis.Output`

A model's `Outputs` declares what its runs send where. Each output is a pure function of the run, which returns a value,
and the name of a destination the environment defines:

```python
def targets(run: trellis.Run) -> pd.DataFrame:
    return run.tables.targets.assign(run_id=run.run_id)


class Outputs(trellis.Outputs):
    targets = trellis.Output(outputs.targets, to="targets_file")
```

`Output(render, to, *, when="any_accepted", reviewed=False)`: `when` says which runs deliver it. `"any_accepted"`, the
default, delivers it only from a run that accepted a portfolio, so a run that rejected every one (exit 5) sends nothing
downstream and leaves it `rendered`; `"always"` delivers it from every run, as an alert that every portfolio was
rejected. `reviewed=True` marks a human-approved output (such as OMS orders): `trellis run --publish` skips it and
excludes its destination from preflight and `trellis manifest` (`destinations`, `required_secrets`, and `retry_safe`).
Only a blotter snapshot assembled by `trellis.publish.assemble_blotter` — carrying a validated `BlotterProvenance` in
`run.json` — may deliver a `reviewed=True` output via `trellis publish`.

| Value | Rendered as |
|---|---|
| A `DataFrame` | `outputs/NAME.parquet` |
| `trellis.Excel(sheets)`, a frame per sheet's name | `outputs/NAME.xlsx`, written with openpyxl; a time with a timezone is written as UTC, without one |
| `trellis.Message(subject, body, attachments={})` | `outputs/NAME.json`, `{"subject", "body", "attachments"}`, with each attachment in `outputs/NAME/`: a frame as its file name's suffix says, `.csv`, `.parquet` or `.xlsx`, a workbook, bytes or text |
| JSON, a `dict` or a `list` | `outputs/NAME.json` |

The run an output receives is a `Run`: its `tables` hold the accepted portfolios' rows, and `all` every solved one's.
Annotate it `trellis.Run[Data]`, with the model's `Data` imported under `if TYPE_CHECKING:` since `model.py` imports
the outputs, and `run.data.NAME` is typed as that dataset's frame.
Every run renders every output into its snapshot, after it has solved, and nothing is sent by rendering; an output
that fails to render is `failed`, and the rest still render. `trellis run` is **dry-run by default**: it renders outputs
into the snapshot and delivers nothing unless given `--publish`, which delivers every non-`reviewed` output to the
destination the environment defines for it (`--publish` is refused with `--fixture`, `--data`, or `--patches`).
`trellis.run` and `trellis.replay` render and never deliver; `trellis publish` delivers what has not been delivered (and
delivers `reviewed=True` outputs only from an assembled blotter snapshot). When `--publish` is given, an environment
that does not define a non-`reviewed` output's destination fails `trellis run` before it loads anything; one that
defines it as `kind = "noop"` skips it on purpose; with no environment set, every output is skipped.
`outputs/status.json` holds, per output, its `state`, `kind`, `file`, `destination`, `when`, `reviewed`, `at` and
`error`, and is written before and after each delivery:

| State | Meaning |
|---|---|
| `rendered` | Its file is saved, and it has not been delivered. |
| `delivering` | A delivery began, and is not known to have arrived: the process died during it, or it raised part way to a destination that sending it again is not safe for, as `error` says. Whether it arrived is for someone to check at the destination. `trellis publish` never sends it again unless told to with `--again`. |
| `delivered` | Sent to its destination. |
| `failed` | It could not render, or its delivery raised before sending (validation / opening), or to a destination that sending it again is safe for, as `error` says. `trellis publish` sends it again (unless rendering failed, in which case `file` is null). |
| `skipped` | Its destination is `noop`, or no environment is set. |

Sending an output again is safe for a `file` destination, which writes the same bytes to the same path, a table with
`mode` `"replace_as_of"`, `"replace_batch"`, or `"replace_portfolios"`, and an `http` destination with
`idempotent = true`. It is not for a table that appends, an
`http` endpoint that is not idempotent, or an adapter, unless the object its `open` yields has `resend_safe = True`.
One output's failure stops no other. One process delivers a run's outputs at a time: `trellis run` and `trellis
publish` hold `publish.lock` in the run's folder while they deliver, and read `status.json` once they hold it.

## The Python API

`trellis.load`, `trellis.load_arrow`, `trellis.open_run`, `trellis.solve`, `trellis.describe`, `trellis.run`,
`trellis.replay`, `trellis.state_before` and `trellis.sweep` run or inspect a model from Python, as its `main.py` or a notebook does. Each
model function takes the model's `model.py` module first:

```python
from trellis import run

from models.income import model

if __name__ == "__main__":
    results = run(model, params="params/default.json", portfolios=None, data="tests/fixture")
```

As `trellis new` writes it, `main.py` runs on the model's fixture; drop `data` and pass `env_file=".env"` (the default)
for live data.

`run` is two public steps and two saves: `load`, a save of the data as it loaded, `solve`, and a save of what it
solved. They run as the command line does, through the same code, with these differences:

| | From Python | From the command line |
|---|---|---|
| Relative paths | The model's folder's, wherever the process runs | The working directory's |
| Settings | `env_file` is read into an explicit mapping for the call alone (never mutating `os.environ`); `os.environ` always wins | Auto-loads `<repo_root>/.env` if present, or `--env-file PATH`; `os.environ` always wins |
| Snapshots saved | In the repo's `snapshots/`: the folder beside the nearest `pyproject.toml` above the model's, or `snapshots/` in the working directory without one | Under `--snapshot-root`, else `TRELLIS_SNAPSHOT_ROOT`, else the environment's `snapshot_root`; a command that delivers nothing falls back to `./snapshots` |
| A run found by id | In the repo's `snapshots/`, then under the snapshot root | Under the snapshot root |
| Logs | Text, unless `TRELLIS_LOG_FORMAT` says otherwise (`open_run` never reconfigures logging) | Text on a terminal, JSON lines otherwise, unless it says otherwise |
| Errors | Raise, with their traceback | Logged once, and exit with their code |

`env_file` is found in the model's folder or the nearest folder above it that has it, up to the repo's root. Default
`env_file=".env"` is optional when absent (and never fails when `FI_ENVIRONMENTS`/`FI_ENVIRONMENT` are already set in
`os.environ`); an explicit non-default path such as `env_file=".env.qa"` raises `FileNotFoundError` if missing. A run
whose datasets need a source, with neither `.env` nor environment selectors set, stops: `there is no .env in FOLDER or
a folder above it: copy .env.example to .env ...`. With `env_file=None`, a call reads the process's environment alone.

### Data layers and patches

`data=` takes one entry or a list, and `--data` may repeat. Each dataset is answered by the first entry that has it,
and a dataset none has is read from its source:

| Entry | Has a dataset when |
|---|---|
| A folder, such as `"tests/fixture"` | It has `NAME.csv` or `NAME.parquet`, named as the dataset. |
| A saved run's path | Its `inputs/NAME.parquet` exists. |
| A run's id | As a saved run: found in the repo's `snapshots/`, then under the snapshot root. |
| `"latest"`, `"prev"` | As a saved run: the model's newest original run that solved, replays and what-ifs aside, and the one before it. |

An entry answers a dataset whole, cut to the run's portfolios where the dataset has `per`, and its needs are not
computed; a dataset read from its source after it has its needs worked out from the frames the entries gave. Without
`as_of`, the run's date is the first entry's: a folder's `fixture.json`, or a saved run's date; otherwise today in
`TRELLIS_TIMEZONE`.

`patches=` takes a folder or a list of them, and `--patches` may repeat. In each, `NAME.csv` or `NAME.parquet` upserts
rows of the dataset `NAME` by its key: a row whose key matches takes the file's columns and keeps its others, and a new
key is appended, with nulls where the file has no column. `NAME.delete.csv` lists keys to delete. A patch applies as its
dataset lands, so a dataset that needs it loads what the patch says, and the patched frame is validated again, always as
`"fail"`. A patch file must have the key's columns and none the row lacks, and one that names no dataset the model reads
is refused. The run's `run.json` records which entry answered each dataset, the entries it was given, as `layers`, and
each patch that applied. A run given data, its fixture or any `--data` entry, or patches is a what-if: it is never
`latest` or `prev`, and never replayed by `regress` (neither is an assembled blotter); only an original run is, one of
the data its environment's sources give, the environment's own `data` folders among them. `trellis runs` says which each
run is. `trellis run` is dry-run by default and refuses `--publish` combined with `--fixture`, `--data`, or `--patches`:
Trellis never publishes results from mock, patched, or saved data automatically.

### `trellis.load` and `trellis.load_arrow`

```text
load(model, *, portfolios=None, as_of=None, env_file=".env", data=None, patches=None, snapshots=None) -> Data
load(dataset, *, portfolios=None, as_of=None, environment=None, env_file=".env", data=None, patches=None, provider=None, **params) -> DataFrame
load_arrow(dataset, *, portfolios=None, as_of=None, environment=None, env_file=".env", data=None, patches=None, provider=None, **params) -> pa.Table
```

Given a model module, `load` returns the model's `Data`, loaded and saved nowhere, for a notebook or a data check, with
`portfolio_ids` set to the portfolios it loaded. Given a single `Dataset`, `load` returns its validated `DataFrame`
(and `load_arrow` returns a canonical `pyarrow.Table` conforming to `dataset.arrow_schema()`) without requiring
`portfolios` or `as_of` when the dataset does not use them; `provider` accepts a provider name (`str`), while shadow
reconciliation is configured in `environments.toml` or compared with `fi_core.io.compare`.

### `trellis.open_run` and `trellis.describe`

```text
open_run(run, *, snapshots=None, env_file=".env") -> OpenedRun
describe(target) -> dict[str, object]
```

`open_run` opens a saved snapshot lazily without importing its model, never mutates `os.environ`, and never reconfigures
logging. `run` may be a snapshot path or URL, a run id under `snapshots` / `snapshots/`, `"latest"`, or `"prev"`. The
returned frozen `OpenedRun` exposes `folder`, `info` (`RunInfo`), and cached lazy accessors for `inputs`, `tables`,
`dropped`, `shadow`, `outputs` (`outputs/status.json`), `portfolios`, `reasons`, `metrics`, `groups`, and
`group_metrics`. Both `open_run` and `solve` expose accepted rows through `.tables` and every result row
through `.all`. Use `.status` and `.reasons` to account for portfolios without rows. `.portfolios` remains
available on a reopened run.

`describe(target)` returns a JSON-serializable description for either a `Dataset` (via `fi_core.data.describe`) or a
model (a module, `LoadedModel`, or installed model name / module path, via `trellis.research.describe`).

### `trellis.solve`

```text
solve(model, data, params=None, *, portfolios=None, workers=None) -> Run
```

Solves the portfolios of `data`, the model's `Data`, as `load` returns it or `trellis.testing.data` builds it, in
memory, and saves nothing. Its `Run` has no `run_id` or `info`. `params` is a path, relative to the model's folder, a
mapping of the whole params, or an instance of the model's `Params`; `None` is its `params/default.json`.
`portfolios` defaults to those `data` was loaded for, or else those its `portfolios` dataset lists.

### `trellis.run`

```text
run(model, *, params="params/default.json", portfolios=None, as_of=None, env_file=".env", data=None, patches=None, workers=None, labels={}, snapshots=None) -> Run
```

Solves portfolios with the model, saves the run, prints what `trellis run` prints, and returns the `Run`. The run's
data is saved as soon as it has loaded, so a run that fails while solving still replays.

| Argument | Default | Description |
|---|---|---|
| `params` | `"params/default.json"` | A params file, relative to the model's folder; a mapping of the whole params, validated as a file is; or an instance of the model's `Params`. |
| `portfolios` | every portfolio the model lists | Portfolio ids. See [the portfolios dataset](#the-portfolios-dataset); a model that lists none must be given them. |
| `as_of` | the first `data` entry's date, or today in `TRELLIS_TIMEZONE` | A `date`, or `YYYY-MM-DD`. |
| `env_file` | `".env"` | The settings file, which names the environments file and the environment; `None` reads the process's environment alone. Default `".env"` is optional when absent; an explicit non-default missing path raises `FileNotFoundError`. `os.environ` always wins. |
| `data` | none | Entries that answer datasets instead of their sources; see [Data layers and patches](#data-layers-and-patches). |
| `patches` | none | Folders of files that change rows by key as each dataset lands. |
| `workers` | `TRELLIS_WORKERS`, or 1 | Processes that solve (>= 1); 1 solves in this process, where a breakpoint stops. |
| `labels` | none | Recorded in `run.json`, as `--label` records them. |
| `snapshots` | the repo's `snapshots/` | Where to save the run: a path, relative to the model's folder, or a URL. |

### `trellis.replay`

```text
replay(model, run, *, params=None, data=None, patches=None, env_file=".env", workers=None, labels={}, snapshots=None) -> Run
```

Solves a saved run of the model again, whole, with the code you have now and other params if given, saves it as a new
run, prints what `trellis replay` prints, and returns it. `run` is a run's id, found in the repo's `snapshots/`, then
under the settings file's `TRELLIS_SNAPSHOT_ROOT`, such as production's in `.env.prod`; `"latest"`; or a snapshot's path,
relative to the model's folder, or URL. A run of another model is refused, and a run that only loaded replays as one
that solved. `params` defaults to the params the run used. Its data is the saved run's, under `data` and with
`patches`. Supply any new dataset explicitly in `data`. Replay fails before solving if an input is missing.
Use `run(model, data=RUN_ID)` to allow fresh reads. Every portfolio of the run solves again, prepared and planned afresh, so a step sees
the state computed in this replay. To solve a few of its portfolios, with a breakpoint,
run them on its data instead: `run(model, data=RUN_ID, portfolios=["P1"], workers=1)`, which plans those alone.

### `trellis.state_before`

```text
state_before(model, run_id, *, portfolio_id=None, group_id=None, env_file=".env", snapshots=None) -> object
```

Give exactly one ID. A portfolio in a group sees the state on entry to the group. The model's current
`prepare_run`, `initial_state` and `next_state` reconstruct that value from all saved inputs, settings,
plan, status, metrics and checked result rows. No planning, portfolio preparation, solving, snapshot
write or delivery occurs. A completed stateful run with a supported contract version is required.
Blotters and targets outside the saved plan are refused. Compare the logged saved and current code versions.
A dirty, different or unknown version makes the reconstruction unverified. A new subset run starts
with fresh state. Check its supply before publishing.

### `trellis.sweep`

```text
sweep(model, run, *, params=(), grid=None, env_file=".env", workers=None, snapshots=None) -> DataFrame
```

Solves a saved run of the model once per variant, every variant validated before any solves, saves nothing, and
returns the [sweep table](#trellis-sweep). A variant is a params file, relative to the model's folder, named by its
stem; a mapping of the whole params, named by its values; or a combination of `grid`, a mapping of field to values,
whose every combination overrides the saved run's params, named for its overrides, such as `top=5,min_score=0.2`. A grid
names a field of a nested group by its path, such as `{"limits.cap": [0.05, 0.1]}`; a mapping given for a group sets
the fields it names and keeps the saved run's values for the rest; every field the grid does not name keeps the saved
run's value; and a path that names no field raises `KeyError`, naming the fields there are. `run` is found as `replay`
finds it. `workers` defaults to `TRELLIS_WORKERS`, or 1.

### `Run`

| Attribute | Description |
|---|---|
| `run_id` | The run's id, which names its snapshot; `None` for portfolios solved in memory. |
| `info` | The run's `run.json`, as a `RunInfo`; `None` for portfolios solved in memory. |
| `data` | The model's `Data`, as loaded. `Run[Data]` types it as the model's own. |
| `ok` | Every portfolio was accepted. |
| `status` | A row per portfolio, as `portfolios.parquet`: `portfolio_id`, `status` and `seconds`. |
| `reasons` | A row per reason a portfolio was rejected, as `reasons.parquet`. |
| `metrics` | A row per portfolio and metric, as `metrics.parquet`. |
| `tables` | Each result table of the accepted portfolios, as `tables.NAME`, with `portfolio_id` first. |
| `all` | Each result table of every solved portfolio, accepted or not, as `results/NAME.parquet`. |
| `outputs` | Each output's `OutputStatus`, as `outputs/status.json` records it. |
| `outcomes` | Each portfolio's `Outcome`: `portfolio_id`, `results` (its validated `Results`, or `None` when a hook raised or a table failed its check), `metrics`, `reasons`, `seconds`, `accepted` and `group_id`, the group it solved in, if any. |
| `plan` | The `trellis.Plan` the run solved by, as `run.json` saves it; `None` for a model with `solve` and no `plan`, or a run with no portfolio ready. |
| `group_outcomes` | Each group's `GroupOutcome`: `group_id`, `portfolio_ids`, `metrics`, `reasons` (the group's own, or its call's error) and `seconds`; empty for a plan of no group. |
| `groups` | A row per group: `group_id`, `portfolios`, `accepted`, `rejected` and `seconds`; no rows for a plan of no group. |
| `group_members` | A row per portfolio solved in a group: `group_id` and `portfolio_id`, to join onto `tables` or `status`. |
| `group_metrics` | A row per group and metric, as `group_metrics.parquet`: `group_id`, `metric` and `value`. |
| `summary()` | What `trellis run` prints: `run RUN_ID`, or `run (not saved)`, the plan, as `plan: series: P3, P1, P2`, its groups, a row per portfolio with its status, seconds and metrics, in the plan's order, and each reason. |

## The command line

Every command auto-loads `<repo_root>/.env` if present (using `fi_core.environments.load_env_file`), or accepts
`--env-file PATH` (before or after the subcommand; fails fast if missing), with the process's environment always winning.
`trellis --version` prints the installed version. For desktop development against Azure Key Vault or Entra sources, sign
in once with `ficore auth login`. Commands log on stderr, as text on a terminal and JSON lines otherwise, and log an
error once, with its root cause, and exit with its code (see [Exit codes](#exit-codes)). Paths are the working
directory's. `run`, `load`, `replay` and `publish` write each phase to the termination log (see
[Exit codes](#exit-codes)); the commands that only read, `list`, `runs`, `show`, `diff`, `plan`, `describe` and
`doctor`, write none. `replay` writes its own outcome, `invalid_data` with exit 5 when it is, and `regress`, which
replays, writes none. SIGTERM, which a scheduler stops a run with, unwinds the command as Ctrl-C does: its worker
processes are terminated, an open transaction rolls back, `publish.lock` is released, the termination log records the
stop, the previous SIGTERM handler is restored, and it exits 1. A process killed outright (SIGKILL) does none of that.

Where a command names a saved run, `RUN` is a run id under the snapshot root, `latest`, the newest original run that
solved (replays, what-ifs, and blotters aside), `prev`, the one before it, or a snapshot's path or URL. Every
snapshot-touching command accepts `--snapshot-root ROOT` (`--snapshots` is kept as an alias on `runs` and `regress`).
Without it, the snapshot root is `TRELLIS_SNAPSHOT_ROOT`, else the environment's `snapshot_root`; a command that
delivers nothing falls back to `./snapshots`.

### `trellis run`

```text
trellis run MODEL [--fixture] [--params FILE] [--param PATH=VALUE ...] [--as-of DATE] [--portfolios ID ...] [--data ENTRY ...] [--patches FOLDER ...] [--publish] [--label KEY=VALUE] [--workers N] [--snapshot-root ROOT]
```

Validates the params, loads the model's data, saves it under the snapshot root, solves each portfolio, saves the
results, and renders the outputs into the snapshot. **Dry-run is the default**: `trellis run` delivers nothing unless
given `--publish`, which delivers every non-`reviewed` output to the destination the environment defines for it.
Combining `--publish` with `--fixture`, `--data`, or `--patches` is refused. A run with `--publish` fails before it
loads anything, exit 1, when any non-`reviewed` output's destination cannot open in its environment, as
`fi_core.environments.preflight` finds without opening it: one the environment does not define, a `${VAR}` its
definition names that is not set, or a `parquet-table` in `prod`. Prints `run RUN_ID`, a row per portfolio, each reason,
and a line per output with its state: `output NAME: delivered now`, `skipped`, `failed (ERROR)`, `delivering (ERROR)`,
or `rendered`; and on stderr, for an output not known to be delivered, what to do about it, as `publish` does. Exits 0
only when every portfolio was accepted and every output rendered (and, with `--publish`, delivered or skipped) (see
[Exit codes](#exit-codes)).

| Option | Default | Description |
|---|---|---|
| `--fixture` | off | Run on the model's `tests/fixture`, before any `--data`, and save in `./snapshots` when no snapshot root is set: a run with no settings at all. Cannot be combined with `--publish`. |
| `--params` | the model's `params/default.json`, or none for a model without `Params` | The params JSON file. |
| `--param` | none | `PATH=VALUE`: one param set over the params file, by field or a nested group's path, as `limits.cap=0.1`; parsed with `fi_core.params.apply_overrides`, preserving exact string/Decimal field types. A path that names no field fails before anything loads. Repeat for more. |
| `--as-of` | the first `--data` entry's date, or today in `TRELLIS_TIMEZONE` | The as-of date, `YYYY-MM-DD`. |
| `--portfolios` | every portfolio the model lists | Portfolio ids, or `@FILE` with one per line. |
| `--data` | none | A folder of `NAME.parquet` or `NAME.csv` files, a saved run's path, a run id under the snapshot root (falling back to `./snapshots`), `latest` or `prev`; repeat for more, the first that has a dataset answering it. See [Data layers and patches](#data-layers-and-patches). Cannot be combined with `--publish`. |
| `--patches` | none | A folder of files that change rows by key as each dataset lands; repeat for more. Cannot be combined with `--publish`. |
| `--publish` | off | Deliver every non-`reviewed` output to the destination the environment defines. Without it, outputs are rendered only. |
| `--label` | none | `KEY=VALUE`, recorded in `run.json`; repeat for more. |
| `--workers` | `TRELLIS_WORKERS`, or 1 | Worker processes (>= 1). |
| `--snapshot-root` | `TRELLIS_SNAPSHOT_ROOT`, else environment's `snapshot_root` | Override where snapshots are read and saved. |

### `trellis replay`

```text
trellis replay RUN [--params FILE] [--param PATH=VALUE ...] [--data ENTRY ...] [--patches FOLDER ...] [--label KEY=VALUE] [--workers N] [--snapshot-root ROOT]
```

Solves a saved run again, whole, with the code installed now, and other params if given, and saves it as a new run
under the snapshot root. `--param` sets a param over `--params`, or over the run's own params. Its data is the saved
run's, under `--data` and with `--patches`, and any missing input must be supplied with `--data`. Every
portfolio of the run solves again, planned afresh; a replay takes no `--portfolios`. To solve some of them on its
data, run them: `trellis run MODEL --data RUN_ID --portfolios P1`, a what-if. A replay delivers nothing. Exit status as
`run`.

### `trellis plan`

```text
trellis plan MODEL [--fixture] [--params FILE] [--param PATH=VALUE ...] [--as-of DATE] [--portfolios ID ...] [--data ENTRY ...] [--patches FOLDER ...] [--snapshot-root ROOT]
```

Loads the model's data, as `trellis run` does, saving nothing, runs `prepare_run`, calls `plan(data, inputs, params)`,
checks the plan, and prints it without calling state hooks, preparing portfolios or solving. A model with `solve` and no `plan` prints
`plan: each ready portfolio alone, at once, with solve`. `--fixture`, `--params` and `--param` are as for `run`. A plan
that is wrong fails, as it would fail the run, with exit 1.

### `trellis load`

```text
trellis load MODEL [--as-of DATE] [--portfolios ID ...] [--data ENTRY ...] [--patches FOLDER ...] [--params FILE] [--label KEY=VALUE] [--snapshot-root ROOT]
```

Loads the model's data, as `trellis run` does, and saves it under the snapshot root (falling back to `./snapshots` when
unset) as a run that has not solved: a check of the data, or data to replay later. Prints `run RUN_ID`, then a row per
dataset with its layer, source, rows, dropped rows, seconds and retries. `--params` records params for a later replay;
without it, the run has none, and a replay or sweep with explicit params still works. Exits 0 once the data is saved, or
with the code of the load's failure.

### `trellis publish`

```text
trellis publish RUN [--only NAME ...] [--again NAME ...] [--snapshot-root ROOT]
```

Delivers a saved run's outputs that are `rendered` or `failed` (excluding outputs that failed to render, whose `file` is
null), each to its destination as the environment defines it, and those `--again` names, whatever their state (also
overriding `when="any_accepted"` on a run with zero accepted portfolios); `--only` delivers those alone. Outputs marked
`reviewed=True` are refused up front (before any output is sent) unless `RUN` is an assembled blotter snapshot with a
valid `BlotterProvenance`. A delivered output is never sent again otherwise, nor one left `delivering`, and
`status.json` is written before and after each delivery. Prints a line per output: `output NAME: delivered now` for one
it sent, and `output NAME: delivered before, at TIME: not sent again` for one an earlier command sent. `--only` or
`--again` naming an output the run lacks is wrong usage, exit 2. A run that loaded and did not solve has nothing to
publish, and fails, exit 1: replay it. While another process delivers the run's outputs, it fails, exit 1, naming that
process from `publish.lock`.

Exits 6 while an output is `failed` or `delivering`, and says on stderr what to do about each: `outputs failed: NAME:
trellis publish RUN sends it again`, and `outputs delivering: NAME: it may have arrived: check its destination, then
trellis publish RUN --again NAME if it did not`. Exits 0 otherwise. An output declared `when="any_accepted"` of a run
that accepted no portfolio stays `rendered` unless named in `--again`.

The termination log's `recover_cmd` is `trellis publish RUN` while a command can finish the delivery: once delivering
begins, so a process that dies while delivering leaves it, and at the end only while a deliverable output is `failed`
(its rendered file exists and it is not blocked on blotter approval). It is unset for a dry run, a run that delivered
everything, one that failed before it delivered (replay it), one that only failed to render, and one whose only
unresolved outputs are `delivering`, which someone checks first.

`publish.lock` holds its holder's host, pid and start time, and is deleted however delivering ends, a SIGTERM
included. A process killed outright (SIGKILL, out of memory) leaves it, and leaves its output `delivering`: check that
the process named in the file is gone, check the output's destination, delete the file, then `trellis publish RUN
--again NAME` if the output did not arrive.

### `trellis list`

```text
trellis list
```

Lists every installed model registered under `[project.entry-points."trellis.models"]`, one per line (`NAME  MODULE`),
sorted by name. Exits 0.

### `trellis runs`

```text
trellis runs [MODEL] [--snapshot-root ROOT] [--last N] [--out FILE]
```

Lists the runs under `--snapshot-root` (alias `--snapshots`; default the snapshot root, or `./snapshots` when none is
set) that solved, newest first, of `MODEL` if given, up to `--last` (default 50): `run_id`, `model`, `as_of_date`,
`portfolios`, `started_at`, `kind`, `replay_of` and `labels`, as CSV on stdout or to `--out`. `kind` is `run`, an
original run, `what-if`, a run given data (`--fixture`, `--data`) or patches, `replay`, or `blotter`.

### `trellis show`

```text
trellis show RUN [--model MODEL] [--json] [--snapshot-root ROOT]
```

Prints a saved run in brief: its id, model, date, state, where it is saved, when it started and finished, the run it
replays, its labels and environment; how many portfolios were accepted and rejected, and every reason for each rejected
one; each result table's rows; and each output's state and destination, with its error. `--model` picks `latest` and
`prev` among that model's runs alone. `--json` prints the same as one JSON object. Exits 0.

### `trellis diff`

```text
trellis diff BEFORE AFTER [--model MODEL] [--atol X] [--rtol X] [--samples N] [--snapshot-root ROOT]
```

Compares two solved saved runs' results, by `fi_core.diff.diff_frames`: `portfolios` (each portfolio's status), `reasons` (including repeated reasons),
`metrics`, the union of their result tables (matched by `("portfolio_id", *key)`, or as an exact multiset when a table has no
key, reading `fi.key` from Parquet metadata without validating `Params`), and `group_metrics` whenever either run has
them. Prints a line per table with its counts, matched, added, removed and changed, and the first `--samples` (default
5) differences. `--atol X` and `--rtol X` (both default `0.0`) set absolute and relative float tolerances. Unsolved
snapshots fail fast. Exits 5 if the runs differ, and 0 if not.

### `trellis doctor`

```text
trellis doctor MODEL [--snapshot-root ROOT]
```

Checks what a run of the model needs, loading no data: its default params validate, or it takes none; its `Meta`; the
environment the settings name, if any; that every source its datasets read and every destination its outputs go to can
open there, as `fi_core.environments.preflight` finds without opening one: defined, every `${VAR}` it names set, and no
`parquet-table` in `prod`; that the snapshot root resolves and takes a file (using a unique probe filename),
`./snapshots` when no environment is set, as for `run --fixture`; and that it has a fixture. Prints `ok` or `FAIL` and a
line per check, and exits 1 if any failed. When the environment cannot be read, it prints `skip` for the checks that
need it, `sources`, `destinations` and `snapshots`, and still checks the rest.

### `trellis sweep`

```text
trellis sweep RUN VARIANTS [--out FILE] [--workers N] [--snapshot-root ROOT]
```

Solves the run once per `*.json` params file in the directory `VARIANTS`, every file validated first, and writes one
table, as CSV on stdout or to `--out` as `.csv` or `.parquet`. Reads only the snapshot and saves none. `--workers`
defaults to 1 (parallelizes variants across one worker pool when `workers > 1` and multiple variants are swept).
Columns: `variant` (the file's stem), `portfolio_id`, `accepted`, `seconds`, one column per metric, and `reasons`,
joined with `; `. For a model with `solve_group`, `group_id` follows `portfolio_id`, empty for a portfolio solved
alone, and each group metric follows the metrics as `group.NAME`; a `plan` that reads the params may group the
portfolios otherwise in each variant, which `group_id` shows. Every variant solves every portfolio of the run. Exits 0.

### `trellis regress`

```text
trellis regress MODEL [--snapshot-root ROOT] [--last N] [--label KEY=VALUE] [--atol X] [--rtol X] [--samples N] [--out FILE] [--workers N]
```

Replays the model's `--last` (default 20) most recent original runs under `--snapshot-root` (alias `--snapshots`;
default the snapshot root, falling back to `./snapshots`), replays, what-ifs, and blotters aside and only those with
every `--label` given, with each run's own params, and compares the union of every result table by
`("portfolio_id", *key)` (or keyless when `key=()`), and each portfolio's metrics, over every solved portfolio via
`fi_core.diff.diff_frames`. It writes a row per change: `run_id`, `portfolio_id`, `status_before`, `status_after`,
`table`, `key` (the row's key, as JSON), `column`, `before` and `after` (each value as JSON). A changed value is a row;
a row added or removed has no `column`, and its other columns in `before` or `after`; a changed metric has no `table`
and no `key`, and its `column` is the metric's name; a portfolio whose status alone changed has no `table` and no
`column`. `--atol X` and `--rtol X` (both default `0.0`) set absolute and relative float tolerances. For a model that
solves together, each group's metrics are compared too: a change is a row with no `portfolio_id`, its `table`
`group_metrics` and its `key` the group's id. `--samples N` keeps at most `N` changes per run and table. Exits 5 if
anything changed, as a check of data does, and 1 if it could not compare.

### `trellis describe`

```text
trellis describe MODEL
```

Prints JSON: `model`, `module`, `trellis_version`, `solve` (which of `solve` and `solve_group` it defines), `uses_state` (whether the state hooks are active), `hooks` (the optional hooks it defines, `plan` among them), `params` (the JSON schema),
`datasets` (by attribute: `name`, `source`, `per`, `key`, `needs` with their types, `filled_by`, what fills each,
`batch_on`, `loads_after`, the datasets its fills read, `on_invalid`, `max_invalid`, `empty` as it applies,
`check`'s name, and `columns`), `load_order`, `results` (by table: `key` and `columns`), `metrics` (the JSON schema, or null), `group_metrics` (likewise), `outputs`
(by name: `to`, its destination, `when`, `reviewed`, and `render`, its function's name) and `meta` (null without `Meta`;
else `owner`, `tier`, `runbook`, `sla`, `retry_safe`, `compute_profile`, `timeout_minutes`, `partitioning`, `produces`,
`consumes`, `blast_radius`, `schedule`, `schedule_timezone` and `schedules`).

### `trellis new repo` and `trellis new model`

```text
trellis new repo NAME MODEL (--index URL | --trellis-path PATH) [--template TEMPLATE] [--dir DIR] [--no-sync]
trellis new model NAME [--template TEMPLATE] [--no-sync]
```

`new repo` makes `DIR/NAME` (default here), which must be empty or not exist: the templates (including a multi-stage
`Dockerfile` with `ficore auth check-no-desktop` and `.pre-commit-config.yaml`), `AGENTS.md`, and one model,
`models/MODEL/`, copied from trellis's skeleton, then runs `git init` and `uv sync`, and leaves the first commit to you.
The repo depends on `trellis>=0.7,<0.8`, and through it `fi-core`, from the source its `pyproject.toml` names: `--index`,
or `UV_INDEX`, the internal index, or `--trellis-path`, a checkout of `trellis`, editable, to try a change to it. It
refuses to make a repo with neither, or both: PyPI has an unrelated package named `trellis`, which a repo with no source
would install.

`new model` adds `models/NAME/`, copied from the skeleton, to the repo in the working directory, with its entry point
and a row in the `README.md`'s table of models, and adds `models/shared/`, with a `README.md`, when it is the repo's
second model; then it runs `uv sync`. A name that is taken, or cannot name a Python module, is refused. `--no-sync`
leaves `uv sync` out.

`--template` copies a template instead of the skeleton: a model repo, at a path or a git URL, which is cloned
shallowly, whose `pyproject.toml` has `[tool.trellis.template]` with `model = "NAME"`, the model to copy. `new repo`
copies the whole repo, without `.git`, `.venv`, `snapshots`, `uv.lock`, caches and settings files other than
`.env.example`, renames `models/NAME/` and `models.NAME` to the new model, sets the project's name and the model's entry
point, drops `[tool.trellis.template]` and the comment lines just above it, and writes where `trellis` comes from. The
rename reaches every whole `models/NAME/` and `models.NAME` in the copied files, the README's table of models
included. `new model` copies `models/NAME/` alone.
Copied code does not update: a fix in the template reaches new repos only, and code that must be fixed everywhere at
once belongs in a library the template depends on.

### `trellis docs`

`trellis docs [PAGE]` prints a page of these docs, such as `how-to/add-a-dataset`, or lists them, and logs
nothing, so its output pipes cleanly. `trellis docs agent-guide` is the page a coding agent reads first: a model
repo's `AGENTS.md` points at it, so the guide always matches the installed `trellis`.

## Settings

Settings come from environment variables and an optional `.env` file (`fi_core.environments.load_env_file`): on the
command line, `<repo_root>/.env` is auto-loaded when present (or `--env-file PATH`); from Python, `env_file` (default
`".env"`) is read into an explicit mapping without mutating `os.environ`. In both, `os.environ` always wins, and blank
values for `FI_ENVIRONMENTS`, `FI_ENVIRONMENT`, `TRELLIS_ENVIRONMENTS`, `TRELLIS_ENVIRONMENT`, and
`TRELLIS_SNAPSHOT_ROOT` are treated as unset. A settings file holds no address or limit: those are in the environments
file.

| Variable | Default | Description |
|---|---|---|
| `FI_ENVIRONMENTS` | bundled `fi_core.environments` entry point, if installed | The environments file, which defines every source and destination by name: a path, or `package:file.toml`, a file a package ships. From Python, a relative path is the settings file's folder's; from the command line, the working directory's. A run on files alone needs none. `job-framework` reads the same variable. The file is the shared dialect of `fi_core.environments`: a section may hold only `snapshot_root`, `sources`, `destinations`, `alerting`, `data`, `provider`, `providers` and `keyvault`, and any other key fails. |
| `FI_ENVIRONMENT` | none | The section of the environments file to use, such as `qa` or `prod`. When set without `FI_ENVIRONMENTS`, `trellis` falls back to `fi_core.environments.discover_default_location()`. |
| `TRELLIS_ENVIRONMENTS`, `TRELLIS_ENVIRONMENT` | none | Their names before 0.5, read where the `FI_*` variable is not set. |
| `TRELLIS_SNAPSHOT_ROOT` | the environment's `snapshot_root` | Where `trellis run` saves snapshots, and where a replay finds a run by its id: a path, or a URL `pyarrow.fs` opens, such as `abfs://runs@ACCOUNT.dfs.core.windows.net/trellis?credential_kind=cli`: Azure Data Lake by the storage account's full host, with the hierarchical namespace on, since a write renames into place, and a container that exists. It wins over the environment's `snapshot_root`; with neither, `trellis run` fails, unless it delivers nothing, when it saves in `./snapshots`. A run from Python saves in the repo's `snapshots/` instead. |
| `TRELLIS_WORKERS` | `1` | Worker processes per run, at least 1; `1` solves in the calling process. |
| `TRELLIS_LOAD_DEADLINE_S` | none | The most a run's whole load may take, in seconds; past it, the load fails as `trellis.Unavailable`. |
| `TRELLIS_TIMEZONE` | `America/New_York` | Where a run given no date takes today's. |
| `TRELLIS_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`, for `trellis`'s loggers and those of the model's top package, such as `models`, and so `models.adapters` too, from the start of the load. Other packages log warnings only. |
| `TRELLIS_LOG_FORMAT` | `text` on a terminal and from Python, `json` otherwise | `json` lines, or `text` for a person. |
| `TRELLIS_GIT_SHA`, `TRELLIS_IMAGE` | none | Set in an image: the commit and image a run records. |

A setting of `trellis` 0.2, `TRELLIS_ORACLE__*`, `TRELLIS_MSSQL__*`, `TRELLIS_REST__*`, `TRELLIS_ORDERS__*` or
`TRELLIS_CACHE_ROOT`, fails a run that opens its sources, saying where it goes now.

## Sources and the environments file

A dataset names its source, such as `source="warehouse"`. The environments file defines each source, with a section
per environment, and the source named `file`, files by path or URL, always exists:

```toml
[environments.prod.sources.warehouse]
kind = "mssql"
server = "sql.contoso.com"
database = "warehouse"
user = "${WAREHOUSE_RO_USER}"
password = "${WAREHOUSE_RO_PWD}"
max_concurrent = 4
timeout_s = 120
max_rows = 5000000
batch_size = 1000
retries = 2
```

`${VAR}` is replaced from the process's environment when the source is first used, so a run need not set an unused
source's credentials; a variable a used source needs and the environment lacks fails, naming it. Every source takes:

| Field | Default | Description |
|---|---|---|
| `kind` | required | `oracle`, `mssql`, `file`, `http`, or an adapter class, `package.module:ClassName`. |
| `max_concurrent` | `4` | Calls a run has open to the source at once; the loader holds the rest. |
| `timeout_s` | `120` | Seconds every call may take, a database's login included, which never waits more than 30. |
| `max_rows` | `1000000` | The most rows a call may return; a call that returns more fails. |
| `batch_size` | `1000` | How many values of a list a call sends, such as portfolio ids. A `file` source ignores it: it is read in one call. |
| `retries` | `2` | How many times a transient failure is retried, waiting 1, 2, 4 seconds and so on, to 30 at most. When they run out, the load fails as `trellis.Unavailable`. |

| Kind | Fields | Queries |
|---|---|---|
| `oracle` | `dsn`, `user`, `password`, `mode` (`thin`, the default, or `thick`, which loads Oracle Instant Client), `client_lib_dir`, `isolation` (`read_only`, the default, or `read_committed`, which a read that ORA-01466 fails, after a table's TRUNCATE, may need) | A SQL file binding `:name`. A list's JSON array longer than 4,000 bytes binds as a CLOB, which `JSON_TABLE` reads. |
| `mssql` | The structured fields below, or a whole `connection_string`, never both; `isolation` (`snapshot`, the default, for which the database must allow snapshot isolation, `read_committed`, or `none`, which begins no transaction). Azure Synapse's serverless pool needs `none`, and its dedicated pool `read_committed` or `none`, and has no `OPENJSON`, so no list binds. Name the primary, not a readable secondary, where a read must include what was just written | A SQL file binding `%(name)s`. |
| `file` | `root`, a folder or URL relative queries are under; `credential_kind`, how a root on Azure Data Lake signs in: `cli`, as `az login` did, on a desktop, or `workload_identity` in an AKS pod | A Parquet or CSV file's path or URL, which `{as_of_date}` and a need's `{NAME}` fill. A path with `{as_of_date}` whose file is not there is `trellis.NotReady`; a missing fixed path fails at once. |
| `http` | `url`, `headers` | A path under `url`, answered by a GET with a list of records. A string query fills its `{bind}`s in the path and sends no query parameters; `trellis.Http(path, params=...)` sends them. |

An `mssql` source's structured fields build its connection string, secure by default, as `fi-core` does for
`job-framework`:

| Field | Default | Description |
|---|---|---|
| `server`, `database` | required | The host, and the database on it. |
| `port` | none | Appended as `server,port`, unless `server` names one. |
| `auth` | `sql` with a `user` or `password`, else `entra` | `sql` (`UID`, `PWD`), `entra` (`Authentication=ActiveDirectoryDefault`), `entra_msi` (a managed identity), `entra_interactive`, `entra_device_code`, `entra_integrated`, or `integrated` (`Trusted_Connection=yes`). |
| `user`, `password` | none | A SQL login, for `auth = "sql"`: put `${VAR}`s here, not the values. |
| `encrypt` | `yes` | `yes`, `strict` or `no`. |
| `trust_server_certificate` | `false` | Whether to skip checking the server's certificate. |
| `options` | none | Further driver keys, such as `{ ApplicationName = "sma" }`; none may change the target, the login or TLS. |

An `oracle` or `mssql` source may hold a `write` table, `job-framework`'s login that writes, so one environments file
serves both: `trellis`, which only reads, ignores it, never replaces its `${VAR}`s, and `trellis manifest` never asks for
them.

The built-in kinds are `fi_core`'s, in `fi_core.drivers` and `fi_core.http`. Each raises `fi_core.data.source.Transient`
for a failed connection and a timeout, and `http` for a reply of 502, 503 or 504 too; nothing else is retried. A
connection the driver refuses for a reason connecting again cannot fix, such as a connection string it cannot parse,
fails at once, exit 1. A dataset's `batch_size`, `timeout` and `max_rows`
override its source's.

An environment may also configure `data`, folders laid out as a `--data` folder is, a file per dataset, which answer
a dataset after a run's own layers and before its source, as well as `provider` (an environment-wide default provider
name for multi-provider datasets) and `[environments.<env>.providers]` (per-dataset provider overrides or shadow
reconciliation routes):

```toml
[environments.dev]
data = ["mock/warehouse"]
provider = "legacy"

[environments.dev.providers]
prices = { primary = "legacy", shadow = "project_one", atol = { price = 1e-4 } }
```

A relative `data` path is the environments file's folder's, and a folder that does not exist fails when the environment
is read. Shadow reconciliation fetches both `primary` and `shadow`, returns `primary`'s validated rows, isolates any
shadow failure into `ShadowReport.error`, and saves non-empty diffs to `shadow/NAME.parquet` in a run's snapshot.

An adapter class is opened with `ClassName.open(config)`, a context manager that yields the source; `config` is the
source's definition, a dict with `${VAR}` replaced: its own fields, and `kind`, `max_concurrent`, `timeout_s`,
`max_rows`, `batch_size` and `retries`, each with its default where the file leaves it out. The loader enforces
`max_concurrent`, `batch_size` and `retries` itself; `timeout_s` and `max_rows` are the adapter's to honour. The source
has `fetch(query, binds)`, which returns a `pyarrow.Table` or columns of Python values, `{"column": [values]}`, and
`read_only()`, a context manager that yields a source whose fetches see one moment. `binds` holds `as_of_date` as a
`date`, each scalar need as its type, and each list, a list need or `portfolios`, as a `tuple`. It raises
`fi_core.data.source.Transient` for a failure worth retrying. It is loaded only in the parent process, and may make any
number of calls behind one fetch. In a model repo, an adapter lives in `models/adapters/`, a package beside the
models, with its tests in `models/adapters/tests/`, and is named as `models.adapters.MODULE:ClassName`; `model.py`
never imports it.

### Destinations

A destination is named, as a source is, and defined in the environments file's `destinations`, which
`fi_core.environments` opens:

```toml
[environments.prod.destinations.order_staging]
kind = "mssql"
server = "sql.contoso.com"
database = "orders"
user = "orders_writer"
password = "${ORDERS_WRITE_PWD}"
table = "staging.orders"
mode = "replace_as_of"
```

`${VAR}` is replaced when the output is delivered. Every destination takes `timeout_s` (default 120).

| Kind | Fields | Delivers |
|---|---|---|
| `mssql`, `oracle` | A login that may write, as a source of the kind names one; `table`, as `schema.table`; `mode`, `append` (the default), `replace_as_of`, `replace_batch`, or `replace_portfolios`; `date_column` (default `as_of_date`); `portfolio_column` (default `portfolio_id`); `batch_column` (default `batch_id`) | A frame, written in one transaction, its columns the table's, rolled back if any row fails. `replace_as_of` deletes the run's date's rows first; `replace_batch` replaces by `batch_column` (`blotter.blotter_id` when present, else `run_id`); `replace_portfolios` replaces rows for the run's date and every accepted portfolio in the run (including those with 0 output rows) unioned with the frame's portfolios. `mssql-table`, its spelling before 0.5, is still read as `mssql`. |
| `parquet-table` | `root`, a folder or URL; `table`, `mode`, `date_column`, `portfolio_column`, `batch_column` as above | The same, into `root/TABLE.parquet`: a stand-in for a SQL table in `dev`. Refused in `prod`. |
| `file` | `root`, a folder or URL, or `path` (anchored to the environments file's folder when relative), as before 0.5, which may hold `{run_id}`, `{as_of_date}` and `{name}` | Any output's file, under `root` as `{as_of_date}/{name}-{run_id}.SUFFIX`, or to `path`; a message's attachments in a folder beside it named as the file without its suffix, as `desk_note-RUN_ID/orders.csv` for `desk_note-RUN_ID.json`. |
| `http` | `url`, `headers`, `path`, `batch_size`, `idempotent` (default `false`, strictly boolean) | A frame's rows posted as JSON records to `path` under `url`, `batch_size` at a time, each request with `Idempotency-Key: RUN_ID:NAME`, and retried only where `idempotent = true`; any other JSON, or a message's, posted as it is. |
| `noop` | none | Nothing: the output is `skipped`, as an environment that does not deliver it on purpose says. |
| `package.module:name` | its own | A class whose `open(config)` is a context manager that yields an object with `deliver(artifact)`, or a function `fn(artifact)`, kept in a module `model.py` does not import. |

`retry_safe` in a model's `Meta` defaults from its non-`reviewed` outputs: a model whose every automated output goes to
`noop`, or to a SQL table in `replace_as_of`, `replace_batch`, or `replace_portfolios` mode, may run again safely, and
one with none is safe too.

### Blotters (`assemble_blotter` and `BlotterProvenance`)

For outputs marked `reviewed=True`, a downstream workbench (such as `trellis-console`) assembles an approved blotter
snapshot with `trellis.publish.assemble_blotter(root, *, blotter_id, base_info, approver, sources, outcomes, data, results, outputs, run_builder, overrides_hash=None, clock=logs.utc_now)`.
It writes a new immutable snapshot (`kind="blotter"`, `original=False`, never overwriting an existing folder) whose
`run.json` carries a validated `BlotterProvenance` (`blotter_id`, `approver`, `approved_at`, `content_hash`, `sources`,
`overrides_hash`), where `content_hash` is a SHA-256 over metadata plus the actual rendered result tables and output
files. `trellis publish` verifies that provenance and recomputes `content_hash` before delivering any `reviewed=True`
output.

A kind given an output it cannot send, such as a message to `mssql`, fails that output. An `Artifact` has the
output's `name`, `kind` and rendered `file`, the run's `run_id`, `as_of_date` and `info`, its `attachments`, and
`content()`, `frame()` and `json()`, which read the rendered file, so what is sent is what was saved.

### Exit codes

Every command exits with these codes, `fi_core.errors.ExitCode`, which `job-framework` shares:

| Code | Meaning |
|---|---|
| 0 | Every portfolio accepted, and every output delivered or skipped. |
| 1 | Anything else: an unexpected or configuration error, a worker process that died repeatedly, or a stop by SIGTERM. |
| 2 | Wrong usage, from `argparse`, or `publish --only` or `--again` naming an output the run lacks. |
| 3 | `trellis.NotReady`: a dataset was empty and may not be, a dated file has not landed, or a `check` raised `trellis.NotReady`. |
| 4 | `trellis.Unavailable`: a source failed after its retries, or the load passed its deadline. |
| 5 | `trellis.InvalidData`: validation failed, a `check` raised `ValueError`, a dataset with `empty="error"` was empty, or no portfolio was accepted; and for `trellis diff` and `trellis regress`, a change. |
| 6 | An output failed to render or to deliver, or was left `delivering`. |
| 7 | The run finished and delivered its accepted portfolios, and some portfolios were rejected. |

## Scheduling: `trellis.Meta` and `trellis manifest`

A model that runs on a schedule exports `Meta = trellis.Meta(...)` in its `model.py`: its owner, tier, runbook and SLA,
and when it runs. `trellis manifest` reads it, opening no source, and writes `manifest.json`, `fi-core`'s flat
`fi_core.manifest.Manifest`, schema 3, which an orchestrator turns into jobs. Each job carries its `owner`, `tier`,
`runbook`, `sla` and `blast_radius` as fields of its own.

A model with one schedule sets `schedule`, a cron expression, or `consumes`, the assets whose update triggers it, never
both. A model with several sets `schedules`, a tuple of `trellis.Schedule`, and neither `schedule` nor `consumes`:

```python
from datetime import time

import trellis

Meta = trellis.Meta(
    owner=trellis.Owner(team="Contoso Quant", primary="alice", slack="#contoso-quant-alerts", email="quant@contoso.com"),
    tier="critical",
    runbook=trellis.Runbook(impact="Morning orders are late.", steps=("trellis show latest", "trellis doctor MODEL")),
    sla=trellis.Sla(deadline=time(7, 0)),
    schedules=(
        trellis.Schedule(name="morning", cron="30 6 * * 1-5", params="params/morning.json"),
        trellis.Schedule(name="eod", consumes=("prices_eod",), params="params/eod.json", portfolios=("P1", "P2"), sla=trellis.Sla(deadline=time(19, 0))),
    ),
)
```

`trellis.Meta` is `fi_core.meta.Meta`, which `job-framework`'s jobs declare too:

| `Meta` field | Default | Description |
|---|---|---|
| `owner` | required | `trellis.Owner(team, primary, backup=None, slack=None, email=())`: who is paged, with a Slack channel or an email, at least one. |
| `runbook` | required | `trellis.Runbook(impact, upstream="", steps=(), url=None)`, or a string, its `impact`. |
| `tier` | `"standard"` | `"critical"`, `"standard"` or `"best_effort"`: how urgently a failure is acted on. A `"critical"` model needs an `sla` and a runbook with `steps`. |
| `sla` | none | `trellis.Sla(deadline, timezone="America/New_York", warn_before_minutes=15)`. |
| `schedule`, `schedule_timezone`, `consumes`, `schedules` | none | When it runs, as above (`schedule_timezone` is an IANA zone such as `"America/New_York"`). |
| `produces` | `()` | The assets a run updates, which other jobs may consume. |
| `retry_safe` | from the non-`reviewed` outputs | Whether the orchestrator may run it again after a failure. Left out, `trellis manifest` derives it from the environment it is given: true for a model with no automated outputs, or whose every non-`reviewed` output goes to `noop` or to a SQL table in `replace_as_of`, `replace_batch`, or `replace_portfolios` mode; without an environment, true only for a model with no non-`reviewed` outputs. |
| `compute_profile` | `"optimizer"` in the manifest | The size of the job's pod. |
| `timeout_minutes` | none | The most a run may take. |
| `partitioning` | `"daily"` in the manifest | How runs divide time. |
| `blast_radius` | `()` | What a failure holds up, for whoever is paged. |

The contract tests check `Meta` where the model has one, and its manifest; `require_meta = True` on the model's
`ContractTests` fails a model without one.

| `Schedule` field | Default | Description |
|---|---|---|
| `name` | required | A slug, `^[a-z][a-z0-9_-]{0,63}$`, unique within the model's `schedules`. |
| `cron` | none | A 5-field cron expression. A schedule sets `cron` or `consumes`, exactly one. |
| `consumes` | `()` | Asset names, or `Asset` objects / URIs, whose update triggers the run (emitted as `tuple[Asset, ...]` in `JobManifest`). |
| `timezone` | none | Optional IANA timezone for `cron` (`schedule_timezone` on the emitted `JobManifest`). |
| `params` | `params/default.json` | The params file, relative to the model's folder unless it starts with `models/` or `/`. |
| `portfolios` | `()` | Portfolio ids, or `@file`, for `--portfolios`; empty for every portfolio the model lists. |
| `description` | `""` | What the run is for, as a PM reads it. |
| `sla`, `timeout_minutes`, `compute_profile` | none | Override `Meta`'s for this schedule's job. |

`trellis manifest` emits one job for a model, named after it, or one for each of its `schedules`, named
`MODEL_SCHEDULE` and ordered by name (enforcing unique job names across the repo). Each job's command line is
`run MODEL --publish --params PATH`, without `--params` for a model without `Params` whose `params/default.json` does
not exist, which runs with its defaults, with `--portfolios` when its schedule names some, and
`--label run_kind=scheduled --label schedule=JOB`, so every scheduled run's `run.json` says which job ran it. Automated
jobs exclude `reviewed=True` outputs from `destinations`, `required_secrets`, and `retry_safe`.
`trellis.manifest.resolve_scheduled_params(model)` returns, by job name, the params each job runs with, validated by
the model's `Params`, defaults included, so a release record or a console can show them without running the model; it
raises `FileNotFoundError` for a params file that does not exist, unless that is the default file of a model without
`Params`, and a `ValidationError` for one the `Params` reject.

### Run labels

`trellis` exports the standard keys of `run.json`'s `labels`, so that every model's runs are labelled alike; a run may
set others too.

| Constant | Key | Value |
|---|---|---|
| `trellis.RUN_KIND_LABEL` | `run_kind` | A `trellis.RunKind`: `scheduled`, `on_demand`, `what_if`, `scenario` or `sandbox`. |
| `trellis.SCHEDULE_LABEL` | `schedule` | The job that ran it: `MODEL`, or `MODEL_SCHEDULE`. |
| `trellis.TRIGGERED_BY_LABEL` | `triggered_by` | Who or what asked for the run. |
| `trellis.ORCHESTRATOR_RUN_ID_LABEL` | `orchestrator_run_id` | The orchestrator's id of the run, such as a DAG run's. |
| `trellis.REQUEST_ID_LABEL` | `request_id` | The id of the request behind an on-demand run. |

`trellis.STANDARD_LABELS` is the set of the five keys.

## Snapshots

`ROOT/RUN_ID/` holds a run, and nothing changes it once it has solved. `ROOT` is the snapshot root for the command
line, `TRELLIS_SNAPSHOT_ROOT` or the environment's `snapshot_root`, and the repo's `snapshots/` for a run from Python.

```text
RUN_ID/
  run.json
  inputs/NAME.parquet        each dataset as loaded, validated on read by the model's row models
  dropped/NAME.parquet       only for a dataset that dropped rows: the rows as text, plus `reason`
  shadow/NAME.parquet        only for a shadowed dataset with differences: `key`, `kind`, `column`, `before`, `after`
  portfolios.parquet         portfolio_id, status ("accepted" or "rejected"), seconds
  reasons.parquet            portfolio_id, reason
  metrics.parquet            portfolio_id, metric, value
  results/NAME.parquet       portfolio_id and the table's columns, for every solved portfolio
  groups.parquet             only for a plan with a group: group_id, seconds
  group_metrics.parquet      only for a plan with a group: group_id, metric, value
  outputs/NAME.EXT           each output, rendered
  outputs/status.json        each output's state
```

A replay, a sweep or `open_snapshot` reads each `inputs/` file through the row model as it is now. A column the row
model has gained since the run is filled with the field's default, and a column it has dropped is ignored. A gained
field with no default fails, naming the dataset and the column: give the field a default, or run the date again.

`run.json` (persisted with `extra="ignore"` so older readers tolerate newer fields):

| Key | Value |
|---|---|
| `schema_version` | Snapshot metadata schema version (default `1`). |
| `state_contract_version` | 1 for a completed stateful solve. The model state itself is never saved. |
| `state` | `loaded`: the inputs are saved. `solved`: the results are also saved, including any rejections. Older snapshots with state `decided` load as `solved`. |
| `run_id` | A UUIDv7. |
| `trellis_version` | The `trellis` the run ran. |
| `model` | `name`, as the run named it, and `module`. |
| `as_of_date` | The as-of date. |
| `portfolios` | Every portfolio the run loaded, in the order asked or listed; a replay keeps its run's. |
| `params` | Every param, defaults included; `{}` for a run `trellis load` saved without params. |
| `params_file` | `path`, `sha256` and `git_commit` of the file they came from; null for params given as a mapping or an instance. |
| `labels` | The labels given; [the standard keys](#run-labels) say how it was started. |
| `code` | `git_sha`, `image` and `dirty` of the model's code. |
| `workers` | Worker processes. |
| `started_at`, `loaded_at`, `finished_at` | UTC times: before loading, once loaded, after the last solve; `finished_at` is null until the run solves. |
| `datasets` | Per dataset: `layer` (`source`, `folder:PATH` or `run:RUN_ID`), `source`, `provider`, `rows`, `dropped`, `seconds`, `retries`, `fetched_at` and `shadow_diffs`. |
| `environment` | `FI_ENVIRONMENT`, or null for a run on files alone. |
| `patches` | Each patch file that applied: `folder`, `dataset`, `upserted` and `deleted`. |
| `plan` | The plan the run solved by, as JSON: a portfolio's id, `{"group": ID, "portfolios": [...]}`, or `{"series": [...]}` or `{"parallel": [...]}` of plans. Null for a model with `solve` and no `plan`, and for a run with no portfolio ready. A snapshot from before 0.4 that saved `order` reads it as `{"series": order}`. |
| `replay` | For a replay, `of`, the run it replayed; otherwise null. |
| `blotter` | For an assembled blotter (`kind == "blotter"`, `original == False`), a `BlotterProvenance` (`blotter_id`, `approver`, `approved_at`, `content_hash`, `sources`, `overrides_hash`); otherwise null. |

A run is saved in two phases. Once its data has loaded, while its portfolios solve: `inputs/`, `dropped/` and
`run.json`, its state `loaded`; the run waits for this phase however solving ends. Once it has solved: the rest, then
`run.json` again, its state `solved`. Each table is Parquet compressed with zstd. Each file is written whole, under a
temporary name and renamed, and `run.json` last in each phase, once the phase's other files have landed. A listing,
`regress` and `latest` skip a run that is not `solved`; `replay` takes either. A folder without `run.json` is not a snapshot.

A result table's file holds the rows of every portfolio whose `Results` passed their check, accepted or not, with
`portfolio_id` first; `Run.tables` keeps the accepted ones. `trellis.snapshots.read_results(root)` reads the results as a
`Saved`: `portfolios`, `reasons`, `metrics`, `tables`, and `groups` and `group_metrics`, which are `None` for a snapshot
without those files.

## `trellis.testing`

What a model repo's tests use from `trellis`.

`ContractTests` holds one model's contract tests. A model's `tests/test_contract.py` subclasses it:

```python
from trellis.testing import ContractTests

from models.income import model


class TestContract(ContractTests):
    model = model
```

| Attribute or test | Default | Fails when |
|---|---|---|
| `model` | required | The model's `model.py` module. |
| `params` | `"params/default.json"` | Relative to the model's folder. |
| `fixture` | `"tests/fixture"` | Relative to the model's folder. |
| `portfolios` | `None` | The fixture's portfolio ids, for a model that lists none. |
| `require_meta` | `False` | Whether a model without `Meta` fails `test_its_meta_and_scheduled_params_are_valid`. |
| `test_its_default_params_validate` | | The params file is missing or does not validate. |
| `test_every_portfolio_of_its_fixture_is_accepted` | | The fixture lacks `fixture.json` or a file for a dataset, or solving every portfolio it lists, or `portfolios` for a model that lists none, with the default params rejects one. Also fails when a `weighted_mean` aggregation weight column has negative values (`check_agg_weights`), when solves report a metric `Metrics` does not declare, or do not report one it declares, or when a group reports a metric `GroupMetrics` does not declare, or leaves out one it requires (`check_group_metrics`). |
| `test_its_plan_of_its_fixture_holds_each_portfolio_once` | | The model's plan of its fixture's portfolios, with the default params, places one twice or leaves one out, or puts one in a step the model cannot solve (`check_plan`). |
| `test_what_it_prepares_pickles` | | `prepare_portfolio` raises, or what `prepare_run` or `prepare_portfolio` for the fixture's first portfolio returns does not pickle, as a solver's model, an open file or a lambda does not, so it cannot reach a worker process (`check_pickles`). |
| `test_its_state_reconstructs_without_mutation` | | On a small stateful fixture, `check_state` detects changed arguments, checks initial and evolved values survive pickling, compares each incoming state with a scratch snapshot and re-solves whole steps in reverse order. Override `assert_state_equal(self, expected, actual, where)` for opaque state. |
| `test_its_queries_bind_what_its_datasets_take` | | A dataset's SQL file does not bind one of its needs, or `portfolios` with `per`, or binds a name it is not given (`check_queries`). |
| `test_its_code_cannot_reach_io_through_its_imports` | | An import chain leads from `model.py` to I/O (`FORBIDDEN`): `fi_core`'s loader, layers, storage, files, HTTP, drivers, environments, logs, manifest, status, testing, io, auth or cli; a module of `trellis` that does I/O, its snapshots, destinations, outputs' delivery, runs, Python API, research, settings, command line or manifest; a database driver, an HTTP client, `dotenv` or openpyxl. It runs `fi_core.testing.check_imports`, then checks the chains into `trellis` itself. The failure names the chain. |
| `test_its_meta_and_scheduled_params_are_valid` | | The model's `Meta`, where it has one, schedules a params file that is missing or does not validate; or it has none and `require_meta` is set (`check_meta`). |
| `test_its_manifest_builds` | | `trellis manifest` cannot build the model's jobs, with no environment (`check_manifest`). |
| `test_no_env_files_are_committed_to_git` | | In a git checkout, any `.env*` file other than `.env.example` is tracked, or `.env` is not ignored by `.gitignore` (`check_no_committed_env_files`). |

`check_params`, `check_fixture`, `check_agg_weights`, `check_plan`, `check_pickles`, `check_state`, `check_queries`, `check_imports`,
`check_meta`, `check_manifest` and `check_no_committed_env_files` are the checks the contract tests run, and raise
`ContractError`, an `AssertionError`, which `trellis` exports.

| Builder | Description |
|---|---|
| `frame(dataset, *rows, default=None) -> DataFrame` | `dataset`'s validated frame from partial rows; a row's missing fields come from `default`, and are otherwise null. |
| `data(Data, frames=None, /, *, as_of_date=AS_OF, portfolio_id=None, portfolio_ids=None, **more) -> Data` | A model's data from frames by attribute, in a mapping, as keywords, or both; a dataset not given has no rows. `portfolio_ids` makes it a group's slice, as `group.data` is. |
| `group(*, data=None, portfolios=None, id="all", inputs=None, params=None) -> Group` | The `trellis.Group` that `solve_group` is given: its `portfolios`, by id, as `prepare_portfolio` returns them, or without them, each portfolio's slice of `data`, which needs `portfolio_ids`. `inputs` and `params` are what its `map_portfolios` and `solve_each` pass their function, which run in the test's process, one after another. Pass `state=` directly to the solve hook. |
| `AS_OF` | 2026-10-16. |

A model's own `tests/builders.py`, copied from the skeleton, builds its portfolio from a few items, as
`prepare_portfolio` makes it, and `params(**changes)`, the default params with changes.

## `trellis.research`

| Function | Returns |
|---|---|
| `open_snapshot(root)` (from `trellis.runs`) | A `Snapshot`: its `root`, `info` (`run.json`), `model`, `params` and `data`, read with the code you have now. |
| `sweep(snapshot, variants, *, workers=1)` | The sweep table, for params files' paths. |
| `regress(model, snapshots, *, last=20, labels=None, atol=0.0, rtol=0.0, samples=None, workers=1)` | The regression table, for a loaded model and a `Root`. |
| `describe(model)` | The `trellis describe` JSON, for a loaded model. |

`fi_core.storage.Root.at(location)` opens a path or URL as a `Root`, and `trellis.models.load(name)` loads a model by name or
module path. To solve one portfolio of a saved run in this process, with a breakpoint, run it on the run's data:
`trellis.run(model, data=RUN_ID, portfolios=["P1"], workers=1)`. Its plan is made afresh, of that portfolio alone, so a
portfolio that solved after others in the run solves first: give `data` the run, and `portfolios` every portfolio
before it in the plan as well, to see what it saw.

## The pytest plugin

`trellis` registers a pytest plugin, which adds no tests of its own: a model's contract tests are
[`ContractTests`](#trellistesting). It registers the `e2e` marker and these ini options:

| Option | Default | Description |
|---|---|---|
| `trellis_e2e_environment` | `"qa"` | The environment `FI_ENVIRONMENT` must name. |
| `trellis_e2e_writes` | `[]` | The only snapshot roots the e2e suite may write to, as the environment sets them. |
| `trellis_e2e_command` | this interpreter's `-m trellis` | The command that runs the deployed `trellis`. |

The session fixture `trellis_qa` reads the settings from the process's environment and fails, naming each problem, unless
`FI_ENVIRONMENT` is the one `trellis_e2e_environment` names and every write is on the allowlist. It returns a `QA`:

| Method | Does |
|---|---|
| `listed(model, count=3)` | The first `count` portfolios the model lists in its `portfolios` dataset today, read in a read-only transaction. A model that lists none raises `LookupError`. |
| `portfolios(query, *, source, **params)` | Runs the `SELECT` or `WITH` query in the SQL file `query`, in a read-only transaction, rolled back, and returns its `portfolio_id`s. |
| `run(model, params, portfolios, *args, timeout=600.0)` | Runs `trellis run MODEL --params PARAMS --portfolios ... --label purpose=e2e` with the command, from the repo's root, and returns the run's id, exit code and snapshot. |
| `replay(run, *, timeout=600.0)` | Runs `trellis replay RUN_ID --label purpose=e2e` the same way. |
| `smoke(model, params, portfolios, *args)` | Fails unless the run completes with exit 0 or 7, every portfolio is accepted or rejected with reasons, and its replay gives the same exit code, status, and result tables. |
