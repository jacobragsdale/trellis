# Reference

The repo layout, the model contract, the Python API, the command line, the settings, the snapshot files,
`trellis.testing` and the pytest plugin of `trellis` 0.3.1.

## The repo

`trellis new repo REPO MODEL` makes this layout. Every repo's package is `models`, at the repo's root, installed in
editable mode, so `from models.MODEL import model` works whichever folder a file runs from.

| Path | Holds |
|---|---|
| `README.md` | The start page: a table of models, how to start, and which file each kind of change goes in. |
| `AGENTS.md` | The trellis contract, as a block between `<!-- trellis:begin -->` and `<!-- trellis:end -->` that `trellis sync` writes. |
| `.agents/skills/trellis-*/` | The skills `trellis sync` copies. |
| `pyproject.toml` | The `trellis` version range and its source, an entry point per model, and the pytest, ruff and ty settings. |
| `.env.example` | The settings, commented: the environments file, the environment and the credentials; copied to `.env`, `.env.qa` and `.env.prod`, which git ignores. |
| `environments.example.toml` | The sources and destinations, by name, with a section per environment; it stands in for the firm's, which usually ships in a package. |
| `Dockerfile`, `.dockerignore`, `azure-pipelines.yml` | The image Airflow runs, and a stub of the pipeline that tests, builds and runs the QA suite. |
| `snapshots/` | Every run from Python, which git ignores. Safe to delete at any time. |
| `deliveries/` | Where the example environments file's `dev` file destinations write, which git ignores. |
| `tests/test_agent_files.py` | Fails when the agent files do not match the installed `trellis`. |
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
| `README.md` | What the model does, in business terms: what it decides, its outputs, its data and its known limits. |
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
| `Params` | yes | a subclass of `trellis.Params` | Validated from the params file once per run, before anything loads. |
| `Data` | yes | a subclass of `trellis.Datasets` | Loaded once per run, in the parent process. |
| `Results` | yes | a subclass of `trellis.Results` | Declares the tables `decide` returns; each portfolio's are checked against it. It may declare none. |
| `decide` | yes | `decide(portfolio, shared, params) -> Results`, or `decide(portfolio, shared, params, earlier) -> Results` for a model that defines `order` | Once per portfolio, in a worker; one at a time, in the parent, in the model's order, when it defines `order`. |
| `prepare_shared` | no | `prepare_shared(data, params) -> shared` | Once per run, in the parent. Without it, `shared` is the run's `Data`. |
| `prepare_portfolio` | no | `prepare_portfolio(data, shared, params) -> portfolio` | Once per portfolio, always in parallel. `data` is the portfolio's slice of `Data`. Without it, `portfolio` is that slice. |
| `order` | no | `order(portfolios, shared, params) -> Iterable[str]` | Once, after every portfolio is prepared. `portfolios` maps each prepared portfolio's id to what `prepare_portfolio` returned. Must return each of those ids once. Defining it makes the portfolios decide in turn, in the order it returns. |
| `Metrics` | no | a subclass of `trellis.Metrics` | Declares the metrics decisions report. A model that reports metrics must declare them all. |
| `Outputs` | no | a subclass of `trellis.Outputs` | Declares what its runs send where; see [Outputs](#trellisoutputs-and-trellisoutput). |

What `prepare_shared` and `prepare_portfolio` return are the model's own classes, usually frozen dataclasses; `trellis`
reads nothing in them. They must pickle: the shared state travels to worker processes, and a portfolio comes back from
one when the model decides in turn. A model of 0.2 that defines `prepare_market`, `reserve` or `check` is refused when
it loads, with what to write instead.

A portfolio is accepted when its hooks raised nothing and its `Results` carry no reasons. An exception in
`prepare_portfolio` or `decide` rejects that portfolio alone. Its reason is the error and the last line of the model's
code it passed through, `TYPE: MESSAGE, at PATH:LINE in FUNCTION`, such as
`KeyError: 'score', at models/income/model.py:84 in decide`, where the model's code is everything beside the model's
folder, `models/shared/` included; the log holds the traceback. An exception in `prepare_shared` or `order` fails the
run. `trellis` defines no rule about what a decision may contain: whatever the results must satisfy, the
model checks itself, and says why in `reasons`.

### Deciding in turn

A model that defines `order` prepares its portfolios in parallel, then decides them one at a time, in the order it
returns. Its `decide` takes a fourth argument, `earlier`: a `trellis.Tables` with one attribute per result table, each a
frame with `portfolio_id` first, holding the accepted portfolios decided before this one, in the order decided. A
rejected portfolio's results are not in it. The model works out what is left from those rows. Loading `model.py`
fails when `decide`'s positional arguments do not fit: three without `order`, four with it. `trellis run` and
`summary()` print a line `decided in turn: P3, P1, P2`, and the portfolios' rows in that order, which `run.json`
records as `order`.

| Run | What decides |
|---|---|
| A run, a full replay, a sweep or a regression | Every portfolio, again, in order, each given the results of those before it in that run. |
| A replay of some portfolios, or `trial` | Each of those alone, given the saved run's accepted results of the portfolios before it in the saved order, so it sees exactly what it saw. A replay of a replay of some portfolios is refused: replay the run it replayed. |

### The portfolios dataset

A model may declare a dataset as `portfolios` in its `Data` (`trellis.contract.LISTING`): the portfolios it manages, one
row each, with a `portfolio_id` and any other columns. Its query takes only the as-of date, and it is read whole, before
the other datasets.

| When | What happens |
|---|---|
| A run is given no portfolios | It decides every portfolio the dataset lists, in its order. |
| A run is given portfolio ids | It decides those; one the dataset does not list is rejected, `not one of the portfolios the model lists on DATE`. |
| A portfolio's hooks run | Its slice holds its own row; `prepare_shared` sees every row. |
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

```python
Dataset(name, row, *, key, source=None, query=None, providers={}, default_provider=None, needs={}, per=None, on_invalid="fail", max_invalid=0.01, allow_empty=None, check=None, batch_size=None, timeout=None, max_rows=None, batch_on=None, cacheable=False)
Provider(source, query, *, rename={}, transform=None, batch_size=None, timeout=None, max_rows=None)
```

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | `str` | required | Names its frame, its fixture file and its snapshot file. |
| `row` | `type[trellis.Row]` | required | The row model. Field names are column names; each field's annotation sets its pandas dtype, canonical PyArrow type (`arrow_schema()`), and validation rules. A row model with a `@field_validator` or `@model_validator` is refused. A field added to it needs a default for older snapshots to load (see [Snapshots](#snapshots)). |
| `source` | `str \| None` | `None` | The name of a source the environment defines, or `"file"`. Required unless `providers` is given; mutually exclusive with `providers`. See [Sources](#sources-and-the-environments-file). |
| `query` | `str \| Path \| None` | `None` | A SQL file for `oracle` and `mssql`, a URL path for `http`, a Parquet or CSV file's path or URL for `file`, or what an adapter takes. `{as_of_date}` in a file's path becomes the run's date. Required unless `providers` is given; mutually exclusive with `providers`. |
| `providers` | `Mapping[str, Provider]` | `{}` | Named backend implementations, such as `{"legacy": Provider(...), "project_one": Provider(...)}`, each with its own `source`, `query`, optional `rename` (`{raw: field}`), optional pure `transform(columns) -> columns`, and optional `batch_size`, `timeout` and `max_rows`. |
| `default_provider` | `str \| None` | first key of `providers` | Provider used when the environment does not select one. |
| `key` | `tuple[str, ...]` | required | Columns whose values no two rows share, and none is null. |
| `needs` | `dict[str, type]` | `{}` | The values its query takes beyond the as-of date, by name, each `str`, `int`, `float`, `date`, `datetime`, or `list[...]` of one. `as_of_date` and `portfolios` are reserved. A model's `Data` fills them with `.given(...)`; see [The loading graph](#the-loading-graph). |
| `per` | `str \| None` | `None` | The column that slices it per portfolio, such as `"portfolio_id"`: it is read in batches of the run's portfolios, and each portfolio's hooks see its own rows. `None` reads it whole. |
| `on_invalid` | `"fail"` or `"drop"` | `"fail"` | What a row that fails validation does: fail the load, or be left out and saved, with its reason, in the run's `dropped/`. |
| `max_invalid` | `float`, 0 to 1 | `0.01` | With `"drop"`, the most of its rows that may be dropped before the load fails. |
| `allow_empty` | `bool \| None` | `None` | Whether no rows is acceptable. `None` is true with `per` and false without. |
| `check` | `Callable[[DataFrame, date], None] \| Callable[[DataFrame], None] \| None` | `None` | Rules across rows, called with `(frame, as_of_date)` or `(frame)` for undated datasets. It raises `ValueError` on rows that disagree, or `trellis.NotReady` when the data has not landed. |
| `batch_size`, `timeout`, `max_rows` | `int`, `float`, `int` | `None` | Overrides of its source's `batch_size`, `timeout_s` and `max_rows`. A `Provider`'s own limits take precedence over these. |
| `batch_on` | `str \| None` | `None` | The list that is sent in batches: `"portfolios"` for a dataset with `per`, otherwise its only list need. A dataset with two list needs and no `per` must name one, or it is refused when defined. |
| `cacheable` | `bool` | `False` | Whether a loader given a cache may answer a load of it from that cache, after its layers and before its source, and keep each load that passes validation and `check`. `trellis` ships no cache; see [Caching](#caching). |

`file(path)` returns the same dataset read from a file, `using(name)` pins a multi-provider dataset to one named
provider, `given(**fills)` returns the same dataset with its needs filled, `arrow_schema()` returns the canonical
`pyarrow.Schema` derived from `row`, `to_arrow(columns)` validates raw columns into a `pyarrow.Table`, and
`cache_key(provider, binds)` returns the SHA-256 hex digest that names one load of it in a cache.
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
`allow_empty` says. A dataset with `per` and no needs keeps one read-only transaction per batch of portfolios with the
other such datasets of its source; every other dataset is its own calls. Each dataset loads once per run, and the
listing, `portfolios`, needs nothing. When a run is given portfolio ids, the listing is cut to them as it lands, before
any dataset reads it.

When a `Data` class is defined, these are checked, each failure a `TypeError` that names the dataset and what to write:
every need is filled and nothing else is given; a fill reads only datasets of the same `Data`, and a column its row
has; a column fills a need of its type; and the needs form no cycle. The contract tests check that each SQL file binds
every need of its dataset, and `portfolios` with `per`, and nothing it is not given.

### Caching

`trellis` keeps no cache and decides no freshness, but its `Loader` takes one: `Loader(..., cache=CACHE)`, where `CACHE`
is any object with a `name`, `get(key, dataset)`, which returns a frame or `None`, and `put(key, dataset, frame)`, the
protocol `trellis.data.loader.Cache`. Only a dataset that says `cacheable=True` goes through it, and only where no layer
answers it. Its key is `dataset.cache_key(provider, binds)`: the dataset's name, the provider that answers it, its row
schema and every bind, so a change to any of them misses. A hit skips the source and is recorded in the run's
`run.json` with `layer` `cache:NAME`, and no rows dropped; a miss is read from the source and kept only once it has
passed validation and `check`, so a load that is not ready or is invalid is never kept. A cacheable dataset with `per`
is read on its own calls, outside its batch's read-only transaction. `Loader.load(dataset, fresh=True, ...)` and
`load_data(..., fresh=True)` neither consult nor fill the cache.

### Validation

Every load validates each row against the row model, and holds every dataset to these rules:

- A column the row model does not have is ignored. A column it has and the source lacks fails the load, whatever
  `on_invalid` says, default or not.
- A row fails when a value breaks its field's type or rules, a key column is null, or another row shares its key.
  Under `"fail"`, any failing row fails the load, with `trellis.InvalidData`, whose message lists the first 20 rows and
  the count, and whose `failures` holds every one, as text with its `reason`. Under `"drop"`, every failing row is
  left out, every row of a shared key included, since `trellis` never picks which of two rows wins; more than
  `max_invalid` of them dropped fails the load.
- A dataset loaded in batches is checked across them too: a key two batches return, as when a query ignores its
  batch's ids, fails under `"fail"` and drops every row of it under `"drop"`. A dataset from a source of the `file`
  kind is never batched: a file holds every row, so it is read in one call.
- No rows, where `allow_empty` does not allow it, fails with `trellis.NotReady`.
- `check` runs last, on the whole frame. Its `ValueError` is `trellis.InvalidData`, and its `trellis.NotReady` stays.
- A dataset that fails to load fails the run. There are no optional datasets.

A `datetime` field must carry its timezone: a naive value fails validation. Its column is `datetime64[ms, UTC]`.

Every query binds the as-of date as `as_of_date` (`:as_of_date` for Oracle, `%(as_of_date)s` for SQL Server, a query
parameter for `http`), and each of its needs by name. The SQL kinds bind a list as one JSON array, `http` as the
parameter repeated, `?ids=A&ids=B`, and an adapter receives it as a Python tuple. A dataset with `per` also binds `portfolios`, a JSON array of up to 1,000 ids per
query, which SQL Server unpacks with `OPENJSON(%(portfolios)s) WITH (id VARCHAR(64) '$')` and Oracle with `JSON_TABLE`.
Oracle refuses a bind its SQL does not use. A source of the `file` kind, `file` itself or one the environment names,
answers with every row whatever it binds: a need fills `{NAME}` in its path, if the path has one, and filters nothing,
and a dataset with `per` is cut to the run's portfolios by that column. A CSV's values are read as text and validated
into the row model's types, and an empty field is null.
Field types for rows are in `trellis.schema`: `Id`, a non-empty string of at most 64 characters, and `RunId`. A
`Literal` field becomes an ordered category in its declared order.

## `trellis.Results` and `trellis.Table`

A model's `Results` declares the tables `decide` returns, each a `Table(row, key=(...))`:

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

An unknown keyword is a `TypeError` that names the tables the class declares. `metrics`, `reasons` and `tables` cannot
name a table. On an instance, each table's attribute is its frame, `tables` maps each name to its frame, and `metrics`
and `reasons` are as given.

A table's row model is a `trellis.Row`, and never has a `portfolio_id` field: `trellis` adds the column when it stacks
the portfolios' tables, whose key is then `("portfolio_id", *key)`. `key` must name fields of the row. Straight after
`decide` returns, in the worker, each frame is checked: it must have exactly the row's columns, a field with a default
is filled where its column is missing, its values are validated by the row's types, and its key must be unique. A
failure rejects that portfolio alone, with a reason that names the table and the column, such as
`ValueError: table targets.amount at item_id 'A': Input should be a valid number`.

## `trellis.Outputs` and `trellis.Output`

A model's `Outputs` declares what its runs send where. Each output is a pure function of the run, which returns a value,
and the name of a destination the environment defines:

```python
def targets(run: trellis.Run) -> pd.DataFrame:
    return run.tables.targets.assign(run_id=run.run_id)


class Outputs(trellis.Outputs):
    targets = trellis.Output(outputs.targets, to="targets_file")
```

| Value | Rendered as |
|---|---|
| A `DataFrame` | `outputs/NAME.parquet` |
| `trellis.Excel(sheets)`, a frame per sheet's name | `outputs/NAME.xlsx`, written with openpyxl; a time with a timezone is written as UTC, without one |
| `trellis.Message(subject, body, attachments={})` | `outputs/NAME.json`, `{"subject", "body", "attachments"}`, with each attachment in `outputs/NAME/`: a frame as its file name's suffix says, `.csv`, `.parquet` or `.xlsx`, a workbook, bytes or text |
| JSON, a `dict` or a `list` | `outputs/NAME.json` |

The run an output receives is a `Run`: its `tables` hold the accepted portfolios' rows, and `all` every decided one's.
Annotate it `trellis.Run[Data]`, with the model's `Data` imported under `if TYPE_CHECKING:` since `model.py` imports
the outputs, and `run.data.NAME` is typed as that dataset's frame.
Every run renders every output into its snapshot, after it has decided, and nothing is sent by rendering; an output
that fails to render is `failed`, and the rest still render. `trellis run` then delivers each output whose destination
the environment defines, unless the run has patches, a what-if, which it renders and never delivers; `trellis.run` and
`trellis.replay` render and never deliver; and `trellis publish` delivers what has not been delivered. `outputs/status.json` holds, per output, its `state`, `kind`, `file`, `destination`, `at` and
`error`:

| State | Meaning |
|---|---|
| `rendered` | Its file is saved, and it has not been delivered. |
| `delivered` | Sent to its destination. |
| `failed` | It could not render, or deliver, as `error` says. |
| `skipped` | The environment defines no such destination. |

One output's failure stops no other.

## The Python API

`trellis.load`, `trellis.decide`, `trellis.run`, `trellis.replay` and `trellis.sweep` run a model from Python, as its
`main.py` or a notebook does. Each takes the model's `model.py` module first:

```python
from trellis import run

from models.income import model

if __name__ == "__main__":
    results = run(model, params="params/default.json", portfolios=None, env=".env")
```

`run` is two public steps and two saves: `load`, a save of the data as it loaded, `decide`, and a save of what it
decided. They run as the command line does, through the same code, with these differences:

| | From Python | From the command line |
|---|---|---|
| Relative paths | The model's folder's, wherever the process runs | The working directory's |
| Settings | The settings file `env` names, set in the process for the call alone and restored after it, over the process's environment | The process's environment |
| Snapshots saved | In the repo's `snapshots/`: the folder beside the nearest `pyproject.toml` above the model's, or `snapshots/` in the working directory without one | Under `TRELLIS_SNAPSHOT_ROOT`, which it requires |
| A run found by id | In the repo's `snapshots/`, then under `TRELLIS_SNAPSHOT_ROOT` | Under `TRELLIS_SNAPSHOT_ROOT` |
| Logs | Text, unless `TRELLIS_LOG_FORMAT` says otherwise | JSON lines, unless it says otherwise |
| Errors | Raise, with their traceback | Logged once, and exit with their code |

`env` is found in the model's folder or the nearest folder above it that has it, up to the repo's root. A run whose
datasets need a source, and whose settings file is not found, stops: `there is no .env in FOLDER or a folder above it:
copy .env.example to .env ...`. With `env=None`, a call reads the process's environment alone.

### Data layers and patches

`data=` takes one entry or a list, and `--data` may repeat. Each dataset is answered by the first entry that has it,
and a dataset none has is read from its source:

| Entry | Has a dataset when |
|---|---|
| A folder, such as `"tests/fixture"` | It has `NAME.csv` or `NAME.parquet`, named as the dataset. |
| A saved run's path | Its `inputs/NAME.parquet` exists. |
| A run's id | As a saved run: found in the repo's `snapshots/`, then under `TRELLIS_SNAPSHOT_ROOT`. |
| `"latest"` | As a saved run: the model's newest run that decided, replays and what-ifs (runs with patches) aside. |

An entry answers a dataset whole, cut to the run's portfolios where the dataset has `per`, and its needs are not
computed; a dataset read from its source after it has its needs worked out from the frames the entries gave. Without
`as_of`, the run's date is the first entry's: a folder's `fixture.json`, or a saved run's date; otherwise today in
`TRELLIS_TIMEZONE`.

`patches=` takes a folder or a list of them, and `--patches` may repeat. In each, `NAME.csv` or `NAME.parquet` upserts
rows of the dataset `NAME` by its key: a row whose key matches takes the file's columns and keeps its others, and a new
key is appended, with nulls where the file has no column. `NAME.delete.csv` lists keys to delete. A patch applies as its
dataset lands, so a dataset that needs it loads what the patch says, and the patched frame is validated again, always as
`"fail"`. A patch file must have the key's columns and none the row lacks, and one that names no dataset the model reads
is refused. The run's `run.json` records which entry answered each dataset, and each patch that applied. A run with
patches is a what-if: it is never `latest`, never replayed by `regress`, and `trellis run` delivers none of its
outputs.

### `trellis.load` and `trellis.load_arrow`

```python
load(model, *, portfolios=None, as_of=None, env=".env", data=None, patches=None, snapshots=None) -> Data
load(dataset, *, portfolios=None, as_of=None, env=".env", data=None, patches=None, provider=None, **params) -> DataFrame
load_arrow(dataset, *, portfolios=None, as_of=None, env=".env", data=None, patches=None, provider=None, **params) -> pa.Table
```

Given a model module, `load` returns the model's `Data`, loaded and saved nowhere, for a notebook or a data check, with
`portfolio_ids` set to the portfolios it loaded. Given a single `Dataset`, `load` returns its validated `DataFrame`
(and `load_arrow` returns a canonical `pyarrow.Table` conforming to `dataset.arrow_schema()`) without requiring
`portfolios` or `as_of` when the dataset does not use them; `provider` accepts a provider name or a `ShadowRoute`.

### `trellis.decide`

```python
decide(model, data, params=None, *, portfolios=None, workers=None) -> Run
```

Decides the portfolios of `data`, the model's `Data`, as `load` returns it or `trellis.testing.data` builds it, in
memory, and saves nothing. Its `Run` has no `run_id` or `info`. `params` is a path, relative to the model's folder, a
mapping of the whole params, or an instance of the model's `Params`; `None` is its `params/default.json`.
`portfolios` defaults to those `data` was loaded for, or else those its `portfolios` dataset lists.

### `trellis.run`

```python
run(model, *, params="params/default.json", portfolios=None, as_of=None, env=".env", data=None, patches=None, workers=None, labels={}, snapshots=None) -> Run
```

Decides portfolios with the model, saves the run, prints what `trellis run` prints, and returns the `Run`. The run's
data is saved as soon as it has loaded, so a run that fails while deciding still replays.

| Argument | Default | Description |
|---|---|---|
| `params` | `"params/default.json"` | A params file, relative to the model's folder; a mapping of the whole params, validated as a file is; or an instance of the model's `Params`. |
| `portfolios` | every portfolio the model lists | Portfolio ids. See [the portfolios dataset](#the-portfolios-dataset); a model that lists none must be given them. |
| `as_of` | the first `data` entry's date, or today in `TRELLIS_TIMEZONE` | A `date`, or `YYYY-MM-DD`. |
| `env` | `".env"` | The settings file, which names the environments file and the environment, and holds the sources' credentials; `None` reads the process's environment alone. |
| `data` | none | Entries that answer datasets instead of their sources; see [Data layers and patches](#data-layers-and-patches). |
| `patches` | none | Folders of files that change rows by key as each dataset lands. |
| `workers` | `TRELLIS_WORKERS`, or 1 | Processes that decide; 1 decides in this process, where a breakpoint stops. |
| `labels` | none | Recorded in `run.json`, as `--label` records them. |
| `snapshots` | the repo's `snapshots/` | Where to save the run: a path, relative to the model's folder, or a URL. |

### `trellis.replay`

```python
replay(model, run, *, params=None, portfolios=None, data=None, patches=None, env=".env", workers=None, labels={}, snapshots=None) -> Run
```

Decides a saved run of the model again, with the code you have now and other params if given, saves it as a new run,
prints what `trellis replay` prints, and returns it. `run` is a run's id, found in the repo's `snapshots/`, then under the
settings file's `TRELLIS_SNAPSHOT_ROOT`, such as production's in `.env.prod`; `"latest"`; or a snapshot's path, relative
to the model's folder, or URL. A run of another model is refused, and a run that only loaded replays as one that
decided. `params` defaults to the params the run used. Its data is the saved run's, under `data` and with `patches`, and
a dataset the saved run lacks, as one the model has gained since, is read from its source, its needs worked out from
the saved frames. `portfolios` decides those alone; for a model that decides in turn, each is given what it saw in the
saved run (see [Deciding in turn](#deciding-in-turn)).

### `trellis.sweep`

```python
sweep(model, run, *, params=(), grid=None, env=".env", workers=None, snapshots=None) -> DataFrame
```

Decides a saved run of the model once per variant, every variant validated before any decides, saves nothing, and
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
| `run_id` | The run's id, which names its snapshot; `None` for portfolios decided in memory. |
| `info` | The run's `run.json`, as a `RunInfo`; `None` for portfolios decided in memory. |
| `data` | The model's `Data`, as loaded. `Run[Data]` types it as the model's own. |
| `ok` | Every portfolio was accepted. |
| `status` | A row per portfolio, as `portfolios.parquet`: `portfolio_id`, `status` and `seconds`. |
| `reasons` | A row per reason a portfolio was rejected, as `reasons.parquet`. |
| `metrics` | A row per portfolio and metric, as `metrics.parquet`. |
| `tables` | Each result table of the accepted portfolios, as `tables.NAME`, with `portfolio_id` first. |
| `all` | Each result table of every decided portfolio, accepted or not, as `results/NAME.parquet`. |
| `outputs` | Each output's `OutputStatus`, as `outputs/status.json` records it. |
| `outcomes` | Each portfolio's `Outcome`: `portfolio_id`, `results` (its validated `Results`, or `None` when a hook raised or a table failed its check), `reasons`, `seconds` and `accepted`. |
| `summary()` | What `trellis run` prints: `run RUN_ID`, or `run (not saved)`, for a model that decides in turn a line `decided in turn: P3, P1, ...`, a row per portfolio with its status, seconds and metrics, in that order, and each reason. |

## The command line

Every command reads its settings from the process's environment, as `uv run --env-file .env trellis ...` sets them, logs
JSON lines on stderr, and logs an error once, with its root cause, and exits with its code (see
[Exit codes](#exit-codes)). Paths are the working directory's.

### `trellis run`

```text
trellis run MODEL --params FILE [--as-of DATE] [--portfolios ID ...] [--data ENTRY ...] [--patches FOLDER ...] [--label KEY=VALUE] [--workers N]
```

Validates the params, loads the model's data, saves it under `TRELLIS_SNAPSHOT_ROOT`, which it requires, decides each
portfolio, saves the results, renders the outputs, and delivers each whose destination the environment defines. It is
the one command that delivers as it runs. A run with `--patches` is a what-if: it renders its outputs, delivers none,
and says that `trellis publish RUN_ID` delivers them. Prints `run RUN_ID`, a row per portfolio, each reason, and a line
per output with its state: `output NAME: delivered now`, `skipped`, `failed (ERROR)`, or `rendered` for a what-if. Exits 0 only when every portfolio was accepted and every output delivered or skipped (see
[Exit codes](#exit-codes)).

| Option | Default | Description |
|---|---|---|
| `--params` | required | The params JSON file. |
| `--as-of` | the first `--data` entry's date, or today in `TRELLIS_TIMEZONE` | The as-of date, `YYYY-MM-DD`. |
| `--portfolios` | every portfolio the model lists | Portfolio ids, or `@FILE` with one per line. |
| `--data` | none | A folder of `NAME.parquet` or `NAME.csv` files, a saved run's path, a run id under `TRELLIS_SNAPSHOT_ROOT`, or `latest`; repeat for more, the first that has a dataset answering it. See [Data layers and patches](#data-layers-and-patches). |
| `--patches` | none | A folder of files that change rows by key as each dataset lands; repeat for more. |
| `--label` | none | `KEY=VALUE`, recorded in `run.json`; repeat for more. |
| `--workers` | `TRELLIS_WORKERS`, or 1 | Worker processes. |

### `trellis replay`

```text
trellis replay RUN [--params FILE] [--portfolios ID ...] [--data ENTRY ...] [--patches FOLDER ...] [--label KEY=VALUE] [--workers N]
```

Decides a saved run again with the code installed now, and other params if given, and saves it as a new run under
`TRELLIS_SNAPSHOT_ROOT`. `RUN` is a run id under `TRELLIS_SNAPSHOT_ROOT`, `latest`, or a snapshot's path or URL. Its data is
the saved run's, under `--data` and with `--patches`, and only a dataset the saved run lacks is read from its source. A
replay of a subset decides that subset; for a model that decides in turn, each is given what it saw in the saved run. A
replay of a replay of a subset replays that subset, except for a model that decides in turn. Exit status as `run`.

### `trellis load`

```text
trellis load MODEL [--as-of DATE] [--portfolios ID ...] [--data ENTRY ...] [--patches FOLDER ...] [--params FILE] [--label KEY=VALUE]
```

Loads the model's data, as `trellis run` does, and saves it under `TRELLIS_SNAPSHOT_ROOT` as a run that has not decided:
a check of the data, or data to replay later. Prints `run RUN_ID`, then a row per dataset with its layer, source, rows,
dropped rows, seconds and retries. `--params` records params for a later replay; without it, the run has none, and a
replay takes the defaults. Exits 0 once the data is saved, or with the code of the load's failure.

### `trellis publish`

```text
trellis publish RUN [--only NAME ...] [--again NAME ...]
```

Delivers a saved run's outputs that are `rendered` or `failed`, each to its destination as the environment defines it,
and those `--again` names, whatever their state; `--only` delivers those alone. A delivered output is never sent again
otherwise, and `status.json` is written after each delivery. Prints a line per output: `output NAME: delivered now` for
one it sent, and `output NAME: delivered before, at TIME: not sent again` for one an earlier command sent. `--only` or
`--again` naming an output the run lacks is wrong usage, exit 2. Exits 6 if one failed, and 0 otherwise.

### `trellis runs`

```text
trellis runs [MODEL] [--snapshots ROOT] [--last N] [--out FILE]
```

Lists the runs under `--snapshots` (default `TRELLIS_SNAPSHOT_ROOT`) that decided, newest first, of `MODEL` if given, up to
`--last` (default 50): `run_id`, `model`, `as_of_date`, `portfolios`, `started_at`, `replay_of` and `labels`, as CSV on
stdout or to `--out`.

### `trellis sweep`

```text
trellis sweep RUN VARIANTS [--out FILE] [--workers N]
```

Decides the run once per `*.json` params file in the directory `VARIANTS`, every file validated first, and writes one
table, as CSV on stdout or to `--out` as `.csv` or `.parquet`. Reads only the snapshot and saves none. `--workers`
defaults to 1. Columns: `variant` (the file's stem), `portfolio_id`, `accepted`, `seconds`, one column per metric, and
`reasons`, joined with `; `. Exits 0.

### `trellis regress`

```text
trellis regress MODEL [--snapshots ROOT] [--last N] [--label KEY=VALUE] [--tolerance X] [--out FILE] [--workers N]
```

Replays the model's `--last` (default 20) most recent runs under `--snapshots` (default `TRELLIS_SNAPSHOT_ROOT`), replays
and what-ifs (runs with patches) aside and only those with every `--label` given, with each run's own params, and
compares every result table by `("portfolio_id", *key)`, and each portfolio's metrics, over every decided portfolio. It
writes a row per change: `run_id`, `portfolio_id`, `status_before`, `status_after`, `table`, `key` (the row's key, as
JSON), `column`, `before` and `after` (each value as JSON). A changed value is a row; a row added or removed has no
`column`, and its other columns in `before` or `after`; a changed metric has no `table` and no `key`, and its `column`
is the metric's name; a portfolio whose status alone changed has no `table` and no `column`. `--tolerance X` takes two
floats within `X` of each other, absolutely or relative to the larger, as the same; by default only equal ones are.
Exits 1 if anything changed.

### `trellis describe`

```text
trellis describe MODEL
```

Prints JSON: `model`, `module`, `trellis_version`, `hooks` (the optional hooks it defines), `params` (the JSON schema),
`datasets` (by attribute: `name`, `source`, `per`, `key`, `needs` with their types, `filled_by`, what fills each,
`batch_on`, `loads_after`, the datasets its fills read, `on_invalid`, `max_invalid`, `allow_empty` as it applies,
`check`'s name, and `columns`), `load_order`, `results` (by table: `key` and `columns`), `metrics` (the JSON schema, or null) and `outputs`
(by name: `to`, its destination, and `render`, its function's name).

### `trellis new repo` and `trellis new model`

```text
trellis new repo NAME MODEL (--index URL | --trellis-path PATH) [--template TEMPLATE] [--dir DIR] [--no-sync]
trellis new model NAME [--template TEMPLATE] [--no-sync]
```

`new repo` makes `DIR/NAME` (default here), which must be empty or not exist: the templates, the agent files, and one
model, `models/MODEL/`, copied from trellis's skeleton, then runs `git init` and `uv sync`, and leaves the first commit to
you. The repo depends on `trellis>=0.3,<0.4`, from the source its `pyproject.toml` names: `--index`, or `UV_INDEX`, the
internal index, or `--trellis-path`, a checkout of `trellis`, editable, to try a change to it. It refuses to make a repo
with neither, or both: PyPI has an unrelated package named `trellis`, which a repo with no source would install.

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

### `trellis sync` and `trellis docs`

`trellis sync` writes the contract block into the working directory's `AGENTS.md`, keeping what is written around it, and
copies the `trellis-*` skills, each a folder of a `SKILL.md` and its `references/`, into `.agents/skills/`, deleting copies of skills `trellis` no longer ships; it prints each
path it wrote. `trellis docs [PAGE]` prints a page of these docs, such as `how-to/add-a-dataset`, or lists them, and logs
nothing, so its output pipes cleanly.

## Settings

Settings come only from `TRELLIS_*` environment variables: on the command line, the process's; from Python, the settings
file `env` names, over the process's. A settings file holds no address or limit: those are in the environments file.

| Variable | Default | Description |
|---|---|---|
| `TRELLIS_ENVIRONMENTS` | none | The environments file, which defines every source by name: a path, or `package:file.toml`, a file a package ships. From Python, a relative path is the settings file's folder's; from the command line, the working directory's. A run on files alone needs none. |
| `TRELLIS_ENVIRONMENT` | none | The section of the environments file to use, such as `qa` or `prod`. Each needs the other. |
| `FI_ENVIRONMENTS`, `FI_ENVIRONMENT` | none | The firm-wide names `etl-framework` reads too, as a shared ConfigMap sets them. `FI_ENVIRONMENTS` wins over `TRELLIS_ENVIRONMENTS`; `FI_ENVIRONMENT` is read when `TRELLIS_ENVIRONMENT` is not set. The file is the shared dialect of `fi_job_contract.environments`: a section may hold only `snapshot_root`, `sources`, `destinations`, `alerting`, `data`, `provider` and `providers`, and any other key fails. |
| `TRELLIS_SNAPSHOT_ROOT` | none | Where `trellis run` saves snapshots, and where a replay finds a run by its id: a path, or a URL `pyarrow.fs` opens, such as `abfs://...`. Required by `trellis run`, `trellis replay`, and `trellis sweep` and `trellis regress` given a run id; a run from Python saves in the repo's `snapshots/` instead. |
| `TRELLIS_WORKERS` | `1` | Worker processes per run, at least 1; `1` decides in the calling process. |
| `TRELLIS_LOAD_DEADLINE_S` | none | The most a run's whole load may take, in seconds; past it, the load fails as `trellis.Unavailable`. |
| `TRELLIS_TIMEZONE` | `America/New_York` | Where a run given no date takes today's. |
| `TRELLIS_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`, for `trellis`'s loggers and those of the model's top package, such as `models`, and so `models.adapters` too, from the start of the load. Other packages log warnings only. |
| `TRELLIS_LOG_FORMAT` | `json`; `text` from Python | `json` lines, or `text` for a person. |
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
| `oracle` | `dsn`, `user`, `password`, `mode` (`thin`, the default, or `thick`, which loads Oracle Instant Client), `client_lib_dir`, `isolation` (`read_only`, the default, or `read_committed`) | A SQL file binding `:name`. |
| `mssql` | The structured fields below, or a whole `connection_string`, never both; `isolation` (`snapshot`, the default, for which the database must allow snapshot isolation, or `read_committed`). Name the primary, not a readable secondary, where a read must include what was just written | A SQL file binding `%(name)s`. |
| `file` | `root`, a folder or URL relative queries are under | A Parquet or CSV file's path or URL, which `{as_of_date}` and a need's `{NAME}` fill. A path with `{as_of_date}` whose file is not there is `trellis.NotReady`; a missing fixed path fails at once. |
| `http` | `url`, `headers` | A path under `url`, answered by a GET with a list of records; binds are query parameters. |

An `mssql` source's structured fields build its connection string, secure by default, as `fi_job_contract.connections`
does for `etl-framework`:

| Field | Default | Description |
|---|---|---|
| `server`, `database` | required | The host, and the database on it. |
| `port` | none | Appended as `server,port`, unless `server` names one. |
| `auth` | `sql` with a `user` or `password`, else `entra` | `sql` (`UID`, `PWD`), `entra` (`Authentication=ActiveDirectoryDefault`) or `integrated` (`Trusted_Connection=yes`). |
| `user`, `password` | none | A SQL login, for `auth = "sql"`: put `${VAR}`s here, not the values. |
| `encrypt` | `yes` | `yes`, `strict` or `no`. |
| `trust_server_certificate` | `false` | Whether to skip checking the server's certificate. |
| `options` | none | Further driver keys, such as `{ ApplicationName = "sma" }`; none may change the target, the login or TLS. |

An `oracle` or `mssql` source may hold a `write` table, `etl-framework`'s login that writes, so one environments file
serves both: `trellis`, which only reads, ignores it, never replaces its `${VAR}`s, and `trellis manifest` never asks for
them.

A built-in kind raises `trellis.sources.Transient` for a failed connection and a timeout, and `http` for a reply of 502,
503 or 504 too; nothing else is retried. A connection the driver refuses for a reason connecting again cannot fix, such
as a connection string it cannot parse, fails at once, exit 70. A dataset's `batch_size`, `timeout` and `max_rows`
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
prices = { primary = "legacy", shadow = "project_one", tolerance = { price = 1e-4 } }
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
`trellis.sources.Transient` for a failure worth retrying. It is loaded only in the parent process, and may make any
number of calls behind one fetch. In a model repo, an adapter lives in `models/adapters/`, a package beside the
models, with its tests in `models/adapters/tests/`, and is named as `models.adapters.MODULE:ClassName`; `model.py`
never imports it.

### Destinations

A destination is named, as a source is, and defined in the environments file's `destinations`:

```toml
[environments.prod.destinations.order_staging]
kind = "mssql-table"
connection_string = "${ORDERS_CONNECTION_STRING}"
table = "staging.orders"
```

`${VAR}` is replaced when the output is delivered. Every destination takes `timeout_s` (default 120).

| Kind | Fields | Delivers |
|---|---|---|
| `mssql-table` | `connection_string`, a login that may insert; `table`, as `schema.table` | A frame, appended in one transaction, its columns the table's. |
| `file` | `path`, a path or URL, which may hold `{run_id}`, `{as_of_date}` and `{name}` | Any output's file, and a message's attachments in a folder beside it named as the file without its suffix, as `desk_note-RUN_ID/orders.csv` for `desk_note-RUN_ID.json` (`NAME.attachments/` where the path has no suffix). |
| `http` | `url`, `headers` | JSON, a message's JSON, or a frame as records, posted. |
| `package.module:name` | its own | A class whose `open(config)` is a context manager that yields an object with `deliver(artifact)`, or a function `fn(artifact)`, kept in a module `model.py` does not import. |

A kind given an output it cannot send, such as a message to `mssql-table`, fails that output. An `Artifact` has the
output's `name`, `kind` and rendered `file`, the run's `run_id`, `as_of_date` and `info`, its `attachments`, and
`content()`, `frame()` and `json()`, which read the rendered file, so what is sent is what was saved.

### Exit codes

`trellis run`, `trellis replay` and `trellis publish` exit with:

| Code | Meaning |
|---|---|
| 0 | Every portfolio accepted, and every output delivered or skipped. |
| 1 | Anything else: an unexpected or configuration error, or a worker process that died repeatedly. |
| 2 | Wrong usage, from `argparse`, or `publish --only` or `--again` naming an output the run lacks. |
| 3 | `trellis.NotReady`: a dataset was empty and may not be, a dated file has not landed, or a `check` raised `trellis.NotReady`. |
| 4 | `trellis.Unavailable`: a source failed after its retries, or the load passed its deadline. |
| 5 | `trellis.InvalidData`: validation failed, a `check` raised `ValueError`, or no portfolio was accepted. |
| 6 | An output failed to render or to deliver. |
| 7 | The run finished and delivered its accepted portfolios, and some portfolios were rejected. |

## Scheduling: `trellis.Meta` and `trellis manifest`

A model that runs on a schedule exports `Meta = trellis.Meta(...)` in its `model.py`: its owner, tier, runbook and SLA,
and when it runs. `trellis manifest` reads it, opening no source, and writes `manifest.json`, `fi-job-contract`'s flat
schema v2, which an orchestrator turns into jobs.

A model with one schedule sets `schedule`, a cron expression, or `consumes`, the assets whose update triggers it, never
both. A model with several sets `schedules`, a tuple of `trellis.Schedule`, and neither `schedule` nor `consumes`:

```python
Meta = trellis.Meta(
    owner=trellis.Owner(team="Contoso Quant", primary="alice"),
    tier="critical",
    runbook=trellis.Runbook(impact="Morning orders are late."),
    sla=trellis.Sla(deadline=time(7, 0)),
    schedules=(
        trellis.Schedule(name="morning", cron="30 6 * * 1-5", params="params/morning.json"),
        trellis.Schedule(name="eod", consumes=("prices_eod",), params="params/eod.json", portfolios=("P1", "P2"), sla=trellis.Sla(deadline=time(19, 0))),
    ),
)
```

| `Schedule` field | Default | Description |
|---|---|---|
| `name` | required | A slug, `^[a-z][a-z0-9_-]{0,63}$`, unique within the model's `schedules`. |
| `cron` | none | A 5-field cron expression. A schedule sets `cron` or `consumes`, exactly one. |
| `consumes` | `()` | Asset names, or asset URIs, whose update triggers the run. |
| `params` | `params/default.json` | The params file, relative to the model's folder unless it starts with `models/` or `/`. |
| `portfolios` | `()` | Portfolio ids, or `@file`, for `--portfolios`; empty for every portfolio the model lists. |
| `description` | `""` | What the run is for, as a PM reads it. |
| `sla`, `timeout_minutes`, `compute_profile` | none | Override `Meta`'s for this schedule's job. |

`trellis manifest` emits one job for a model, named after it, or one for each of its `schedules`, named
`MODEL_SCHEDULE` and ordered by name. Each job's command line is `run MODEL --params PATH`, with `--portfolios` when its
schedule names some, and `--label run_kind=scheduled --label schedule=JOB`, so every scheduled run's `run.json` says
which job ran it. `trellis.manifest.resolve_scheduled_params(model)` returns, by job name, the params each job runs
with, validated by the model's `Params`, defaults included, so a release record or a console can show them without
running the model; it raises `FileNotFoundError` for a params file that does not exist, and a `ValidationError` for one
the `Params` reject.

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

`ROOT/RUN_ID/` holds a run, and nothing changes it once it has decided. `ROOT` is `TRELLIS_SNAPSHOT_ROOT` for the
command line, and the repo's `snapshots/` for a run from Python.

```text
RUN_ID/
  run.json
  inputs/NAME.parquet        each dataset as loaded, validated on read by the model's row models
  dropped/NAME.parquet       only for a dataset that dropped rows: the rows as text, plus `reason`
  shadow/NAME.parquet        only for a shadowed dataset with differences: `key`, `kind`, `column`, `primary`, `shadow`
  portfolios.parquet         portfolio_id, status ("accepted" or "rejected"), seconds
  reasons.parquet            portfolio_id, reason
  metrics.parquet            portfolio_id, metric, value
  results/NAME.parquet       portfolio_id and the table's columns, for every decided portfolio
  outputs/NAME.EXT           each output, rendered
  outputs/status.json        each output's state
```

A replay, a sweep or `open_snapshot` reads each `inputs/` file through the row model as it is now. A column the row
model has gained since the run is filled with the field's default, and a column it has dropped is ignored. A gained
field with no default fails, naming the dataset and the column: give the field a default, or run the date again.

`run.json`:

| Key | Value |
|---|---|
| `state` | `loaded`: its data is saved, and it has not decided, or failed while it did; `decided`: every file is saved. |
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
| `started_at`, `loaded_at`, `finished_at` | UTC times: before loading, once loaded, after the last decision; `finished_at` is null until the run decides. |
| `datasets` | Per dataset: `layer` (`source`, `folder:PATH` or `run:RUN_ID`), `source`, `provider`, `rows`, `dropped`, `seconds`, `retries`, `fetched_at` and `shadow_diffs`. |
| `environment` | `TRELLIS_ENVIRONMENT`, or null for a run on files alone. |
| `patches` | Each patch file that applied: `folder`, `dataset`, `upserted` and `deleted`. |
| `order` | For a model that decides in turn, the order its portfolios decided in; otherwise null. A replay of some portfolios keeps its run's. |
| `replay` | For a replay, `of`, the run it replayed, and `portfolios`, the subset it decided; otherwise null. |

A run is saved in two phases. Once its data has loaded, while its portfolios decide: `inputs/`, `dropped/` and
`run.json`, its state `loaded`; the run waits for this phase however deciding ends. Once it has decided: the rest, then
`run.json` again, its state `decided`. Each table is Parquet compressed with zstd. Each file is written whole, under a
temporary name and renamed, and `run.json` last in each phase, once the phase's other files have landed. A listing,
`regress` and `latest` skip a run that is not `decided`; `replay` takes either. A folder without `run.json` is not a snapshot.

A result table's file holds the rows of every portfolio whose `Results` passed their check, accepted or not, with
`portfolio_id` first; `Run.tables` keeps the accepted ones.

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
| `test_its_default_params_validate` | | The params file is missing or does not validate. |
| `test_every_portfolio_of_its_fixture_is_accepted` | | The fixture lacks `fixture.json` or a file for a dataset, or deciding every portfolio it lists, or `portfolios` for a model that lists none, with the default params rejects one. Also fails when decisions report a metric `Metrics` does not declare, or do not report one it declares. |
| `test_its_queries_bind_what_its_datasets_take` | | A dataset's SQL file does not bind one of its needs, or `portfolios` with `per`, or binds a name it is not given (`check_queries`). |
| `test_its_code_cannot_reach_io_through_its_imports` | | An import chain leads from `model.py` to a source, the loader, storage, snapshots, outputs, the runs or the Python API, research, the settings, the command line, a database driver or an HTTP client (`FORBIDDEN`). The failure names the chain. |

`check_agent_files(repo)` fails when the repo's `AGENTS.md` block or its `trellis-*` skills do not match what `trellis sync`
writes; the repo's `tests/test_agent_files.py` calls it. `check_params`, `check_fixture`, `check_queries` and `check_imports` are the
checks the contract tests run, and raise `ContractError`, an `AssertionError`.

| Builder | Description |
|---|---|
| `frame(dataset, *rows, default=None) -> DataFrame` | `dataset`'s validated frame from partial rows; a row's missing fields come from `default`, and are otherwise null. |
| `data(Data, frames=None, /, *, as_of_date=AS_OF, portfolio_id=None, **more) -> Data` | A model's data from frames by attribute, in a mapping, as keywords, or both; a dataset not given has no rows. |
| `AS_OF` | 2026-10-16. |

A model's own `tests/builders.py`, copied from the skeleton, builds its portfolio from a few items, as
`prepare_portfolio` makes it, and `params(**changes)`, the default params with changes.

## `trellis.research`

| Function | Returns |
|---|---|
| `open_snapshot(root)` (from `trellis.runs`) | A `Snapshot`: its `root`, `info` (`run.json`), `model`, `params` and `data`, read with the code you have now. |
| `trial(snapshot, portfolio_id, params=None)` | A `Trial`, deciding one portfolio in this process: `portfolio_id`, `portfolio` (what `prepare_portfolio` returned), `shared` (what `prepare_shared` returned), `earlier` (for a model that decides in turn, the saved run's accepted results of the portfolios before it) and `outcome`. |
| `sweep(snapshot, variants, *, workers=1)` | The sweep table, for params files' paths. |
| `regress(model, snapshots, *, last=20, labels=None, workers=1)` | The regression table, for a loaded model and a `Root`. |
| `describe(model)` | The `trellis describe` JSON, for a loaded model. |

`trellis.storage.Root.at(location)` opens a path or URL as a `Root`, and `trellis.models.load(name)` loads a model by name or
module path.

## The pytest plugin

`trellis` registers a pytest plugin, which adds no tests of its own: a model's contract tests are
[`ContractTests`](#trellistesting). It registers the `e2e` marker and these ini options:

| Option | Default | Description |
|---|---|---|
| `trellis_e2e_environment` | `"qa"` | The environment `TRELLIS_ENVIRONMENT` must name. |
| `trellis_e2e_writes` | `[]` | The only snapshot roots the e2e suite may write to, as the environment sets them. |
| `trellis_e2e_command` | this interpreter's `-m trellis` | The command that runs the deployed `trellis`. |

The session fixture `trellis_qa` reads the settings from the process's environment and fails, naming each problem, unless
`TRELLIS_ENVIRONMENT` is the one `trellis_e2e_environment` names and every write is on the allowlist. It returns a `QA`:

| Method | Does |
|---|---|
| `listed(model, count=3)` | The first `count` portfolios the model lists in its `portfolios` dataset today, read in a read-only transaction. A model that lists none raises `LookupError`. |
| `portfolios(query, *, source, **params)` | Runs the `SELECT` or `WITH` query in the SQL file `query`, in a read-only transaction, rolled back, and returns its `portfolio_id`s. |
| `run(model, params, portfolios, *args)` | Runs `trellis run MODEL --params PARAMS --portfolios ... --label purpose=e2e` with the command, from the repo's root, and returns the run's id, exit code and snapshot. |
| `replay(run)` | Runs `trellis replay RUN_ID --label purpose=e2e` the same way. |
| `smoke(model, params, portfolios, *args)` | Fails unless the run completes, every portfolio is accepted or rejected with reasons, and its replay gives the same status and result tables. |
